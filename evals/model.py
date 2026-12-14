"""the eval of what a model does with weltsuche: each case's task alone goes
to `claude -p` with this checkout as its plugin, and the run is scored on
the answer (the case's expectations, checked on the model's final text,
page_text on the pages its tools returned), on whether the evidence page
came back, and on the queries the model wrote.

    uv run --frozen python evals/model.py [options]      (in the checkout)

    --sample N          N random cases of the selection
    --seed S            seed of --sample; default a fresh one, printed
    --category C ...    only these categories
    --id ID ...         only these ids (shell patterns work: 'files-*')
    --difficulty D ...  only easy, medium, hard or obscure cases
    --model M           the model claude runs (default sonnet)
    --timeout S         seconds per case (default 900)
    --json OUT          also write the full results to OUT

run.py checks the tools with the calls a good model would make; this one
checks the calls a model does make. each case starts a claude session, so it
costs model usage: start with a few.
"""

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from statistics import median
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from run import (CASES_FILE, DIFFICULTIES, RESULTS_DIR, ROOT, describe_check, evaluate, load_cases, pages_of, reply_data, say,
                 select, strings, write_json)

PLUGIN_TOOLS = "mcp__plugin_weltsuche_weltsuche"
# what the model may use besides weltsuche: claude code's own web tools stay in, so the run shows which it picks
TOOLS = [PLUGIN_TOOLS, "WebSearch", "WebFetch", "ToolSearch", "Read", "Grep", "Glob", "Skill", "TodoWrite"]
PROMPT = "{task}\n\nanswer with the facts asked for and the url of each source."
# the expectations checked: any, all, regex and hosts on the final answer, page_text on the pages the tools
# returned; min_ok_pages counts pages read by the case's own calls, which a model need not make
CHECKED_KEYS = ("any", "all", "regex", "hosts", "page_text")
DEFAULT_TIMEOUT_S = 900
LONG_QUERY_WORDS = 8
# ')' stays in for urls like doi 10.1016/S0021-9258(19)52451-6, '*' and a backslash end a **bold** or json-escaped url (review 2026-12-09)
# full-width punctuation ends a url cited in a ja, zh or ko answer: a real url carries it percent-encoded (review 2026-12-09)
_URL = re.compile(r"https?://[^\s\]>\"'`*\\。、，：；（）「」『』【】]+")


def _urls(text):
    """the urls in a text, without the punctuation after them and the ')'
    that closes a parenthesis or a markdown link around them."""
    out = []
    for u in _URL.findall(text):
        u = u.rstrip(".,;:")
        while u.endswith(")") and u.count(")") > u.count("("):
            u = u[:-1].rstrip(".,;:")
        out.append(u)
    return out


def _norm(url):
    """host without www, decoded path without its trailing slash and the
    sorted query, lowercase: how the evidence url is matched."""
    try:
        parts = urlsplit(url.strip().rstrip(".,;"))
    except ValueError:
        return ""
    # the query names the page in item?id= or drugInfo.cfm?setid= urls, and a cited unicode path comes decoded (review 2026-12-09)
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return f"{(parts.hostname or '').removeprefix('www.')}{unquote(parts.path).rstrip('/')}{'?' + query if query else ''}".lower()


def query_stats(q):
    """what a query a model wrote looks like."""
    text = q.get("query") or ""
    return {"query": text, "words": len(text.split()), "quoted": text.count('"') >= 2,
            "numbers": len(re.findall(r"\d+", text)), "engines": q.get("engines"), "lang": q.get("lang"),
            "sites": q.get("sites")}


def read_stream(lines):
    """the tool calls, their results' text and the final answer of a
    stream-json run, and weltsuche's status in its init event."""
    calls, results, answer, status = [], {}, "", ""
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "system" and e.get("subtype") == "init":
            status = next((s.get("status", "") for s in e.get("mcp_servers", []) if "weltsuche" in s.get("name", "")), "")
        elif e.get("type") == "assistant":
            for b in e.get("message", {}).get("content", []):
                if b.get("type") == "tool_use":
                    calls.append({"id": b.get("id"), "name": b.get("name", ""), "input": b.get("input") or {}})
        elif e.get("type") == "user":
            for b in (e.get("message", {}).get("content") or []):
                # an error result read nothing: a failed WebFetch would count as its url read (review 2026-12-09)
                if isinstance(b, dict) and b.get("type") == "tool_result" and not b.get("is_error"):
                    c = b.get("content")
                    text = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                    results[b.get("tool_use_id")] = text
        elif e.get("type") == "result":
            answer = e.get("result") or ""
    return calls, results, answer, status


def _returned(call, text):
    """what a call's result gave back: its text, where the evidence url is
    looked for, and the pages it read, for page_text. weltsuche's pages and
    replies that could not be read (walls are errors) are left out of both:
    they only echo the url asked for."""
    if call["name"].startswith(PLUGIN_TOOLS + "__"):
        tool = call["name"].removeprefix(PLUGIN_TOOLS + "__")
        try:
            data = reply_data(tool, json.loads(text))
        except ValueError:
            return text, []
        pages = []
        if tool == "fetch":
            data = pages = [p for p in pages_of(tool, data) if not p.get("error")]
        elif isinstance(data, dict):
            # links, browse, paper and http_request answer a wall or a failed read with the url asked (review 2026-12-09)
            if data.get("error") or data.get("wall"):
                return "", []
            if isinstance(data.get("pages"), list):
                pages = [p for p in data["pages"] if isinstance(p, dict) and not p.get("error")]
                data = {**data, "pages": pages}
            elif data.get("text") or data.get("snapshot"):
                # what browse, paper and http_request read is their own page for page_text (review 2026-12-09)
                pages = [{"title": data.get("title"), "text": data.get("text") or data.get("snapshot")}]
        return "\n".join(strings(data, [])), pages
    if call["name"] == "WebFetch":
        return f"{call['input'].get('url', '')}\n{text}", [{"text": text}]
    return text, []


def score(case, calls, results, answer, status):
    searches = [c for c in calls if c["name"].startswith(PLUGIN_TOOLS) and c["name"].endswith("__search")]
    queries = [query_stats(q) for c in searches for q in c["input"].get("queries", []) if isinstance(q, dict)]
    web = [c["name"] for c in calls if c["name"] in ("WebSearch", "WebFetch")]
    first = next((c["name"] for c in calls if c["name"] in ("WebSearch", "WebFetch") or c["name"].startswith(PLUGIN_TOOLS)), "")
    evidence = _norm(case.get("evidence_url") or "")
    # only what the tools gave back counts: the task and the model's own input name the url of every walls case (review 2026-12-09)
    returned = [_returned(c, results[c["id"]]) for c in calls if c["id"] in results]
    seen = "\n".join(text for text, _ in returned)
    expect = {k: v for k, v in case["expect"].items() if k in CHECKED_KEYS}
    checks = evaluate(expect, [answer], _urls(answer), [p for _, pages in returned for p in pages])
    # an answer repeats a url the task gave, so citing it proves nothing (review 2026-12-09)
    given = bool(evidence) and any(_norm(u) == evidence for u in _urls(case.get("task") or ""))
    return {
        "id": case["id"], "category": case.get("category"), "difficulty": case.get("difficulty"),
        "weltsuche_at_start": status, "first_web_tool": first.removeprefix(PLUGIN_TOOLS + "__"),
        "passed": bool(checks) and all(c["ok"] for c in checks),
        "checks": [describe_check(c, expect) for c in checks],
        "evidence_seen": bool(evidence) and any(_norm(u) == evidence for u in _urls(seen)),
        "evidence_cited": None if given else bool(evidence) and any(_norm(u) == evidence for u in _urls(answer)),
        "weltsuche_calls": sum(c["name"].startswith(PLUGIN_TOOLS) for c in calls), "web_tool_calls": len(web),
        "queries": queries, "answer": answer,
    }


def run_case(case, args, work):
    cmd = ["claude", "-p", PROMPT.format(task=case["task"]), "--model", args.model, "--setting-sources", "project",
           "--output-format", "stream-json", "--verbose", "--max-turns", "40", "--allowedTools", *TOOLS,
           "--plugin-dir", str(ROOT)]
    started = time.monotonic()
    try:
        done = subprocess.run(cmd, check=False, cwd=work, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=args.timeout)
        lines, error = done.stdout.splitlines(), "" if done.returncode == 0 else f"claude exited {done.returncode}"
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        lines, error = out.splitlines(), f"timed out after {args.timeout:.0f}s"
    except FileNotFoundError:
        raise SystemExit("evals/model.py: the claude command is not on PATH") from None
    row = score(case, *read_stream(lines))
    row.update(seconds=round(time.monotonic() - started), error=error)
    return row


def summary(rows):
    qs = [q for r in rows for q in r["queries"]]
    words = [q["words"] for q in qs]
    return {
        "cases": len(rows), "passed": sum(r["passed"] for r in rows),
        "evidence_seen": sum(r["evidence_seen"] for r in rows), "evidence_cited": sum(r["evidence_cited"] is True for r in rows),
        "weltsuche_connected_at_start": sum(r["weltsuche_at_start"] == "connected" for r in rows),
        "first_web_tool_weltsuche": sum(bool(r["first_web_tool"]) and r["first_web_tool"] not in ("WebSearch", "WebFetch")
                                        for r in rows),
        "queries": len(qs), "median_words": median(words) if words else 0,
        f"over_{LONG_QUERY_WORDS}_words": sum(w > LONG_QUERY_WORDS for w in words),
        "quoted": sum(q["quoted"] for q in qs), "pinned_engines": sum(bool(q["engines"]) for q in qs),
    }


def parse_args(argv):
    p = argparse.ArgumentParser(prog="evals/model.py", description="run eval cases through claude -p with weltsuche as its plugin")
    p.add_argument("--sample", type=int, metavar="N", help="N random cases of the selection")
    p.add_argument("--seed", type=int, metavar="S", help="seed of --sample (default: a fresh one, printed)")
    p.add_argument("--category", nargs="+", action="extend", metavar="C", help="only these categories")
    p.add_argument("--id", nargs="+", action="extend", metavar="ID", help="only these case ids (shell patterns: 'files-*')")
    p.add_argument("--difficulty", nargs="+", action="extend", choices=DIFFICULTIES, metavar="D")
    p.add_argument("--model", default="sonnet", help="the model claude runs (default sonnet)")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, metavar="S", help="seconds per case (default 900)")
    p.add_argument("--json", metavar="OUT", help="also write the full results to OUT")
    args = p.parse_args(argv)
    if args.sample is not None and args.sample < 1:
        p.error("--sample must be 1 or more")
    return args


def main(argv=None):
    # a check line quotes cjk or cyrillic text, which a cp1252 console or pipe cannot print (review 2026-12-09)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    args = parse_args(argv)
    cases, errors = load_cases(CASES_FILE)
    for e in errors:
        say(f"note: {e}")
    seed = args.seed if args.seed is not None else int.from_bytes(os.urandom(4), "big")
    chosen = select(cases, args, random.Random(seed))
    if not chosen:
        raise SystemExit("evals/model.py: no case selected")
    say(f"{len(chosen)} cases, model {args.model}, seed {seed}")
    work = RESULTS_DIR / "model-work"
    work.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rows = []
    for i, case in enumerate(chosen, 1):
        row = run_case(case, args, work)
        rows.append(row)
        # written after every case: a crash or ctrl-c in a later one keeps the cases already paid for (review 2026-12-09)
        payload = {"seed": seed, "model": args.model, "argv": sys.argv[1:], "summary": summary(rows), "cases": rows}
        for out in (RESULTS_DIR / f"model-{stamp}.json", args.json):
            if out:
                write_json(out, payload)
        qs = row["queries"]
        say(f"[{i}/{len(chosen)}] {'PASS' if row['passed'] else 'FAIL'} {row['id']} ({row['seconds']}s"
            f"{', ' + row['error'] if row['error'] else ''}): weltsuche {row['weltsuche_at_start'] or 'absent'} at start, "
            f"first web tool {row['first_web_tool'] or 'none'}, {len(qs)} queries"
            f"{' of median ' + str(median(q['words'] for q in qs)) + ' words' if qs else ''}, evidence "
            f"{'cited' if row['evidence_cited'] else 'seen' if row['evidence_seen'] else 'not found'}")
        for c in row["checks"]:
            say(f"    {c}")
    say(json.dumps(summary(rows)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
