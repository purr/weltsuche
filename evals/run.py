"""weltsuche's eval suite: verified research cases with expected answers
(evals/cases.jsonl) and random smoke checks, run against the real mcp tool
layer, built in-process the way `python -m weltsuche serve` builds it.

    uv run --frozen python evals/run.py [options]      (in the checkout)

    --sample N          N random cases of the selection (0: none, smoke checks only)
    --seed S            seed of --sample and --smoke; default a fresh one, printed
    --category C ...    only these categories
    --id ID ...         only these ids (shell patterns work: 'files-*')
    --difficulty D ...  only easy, medium, hard or obscure cases
    --smoke N           also N random smoke checks
    --data DIR          weltsuche's data directory (default: data/ in the checkout)
    --timeout S         per-call timeout, seconds (default: weltsuche's own bound for the call + 30)
    --json OUT          also write the full results to OUT
    --min-pass R        exit 1 below this pass rate (default 0.7)
    --fresh             ignore cache entries written before this run
    --list              list the selected cases and exit
    --validate          check the selected cases against the tool schemas, no network

every expected answer was established independently of weltsuche, on a page
a person can open (the case's evidence_url). a failing case is information:
the runner shows what came back, and the results file keeps every raw reply.
"""

import argparse
import asyncio
import fnmatch
import json
import logging
import logging.handlers
import os
import queue
import random
import re
import subprocess
import sys
import time
import traceback
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    # run as a script, sys.path starts at evals/; weltsuche lives one level up
    sys.path.insert(0, str(ROOT))

# below the sys.path entry above, which they need
from weltsuche import engines as engines_mod
from weltsuche import research as research_mod
from weltsuche import search as search_mod
from weltsuche import settings
from weltsuche.runtime import Runtime
from weltsuche.server import build

CASES_FILE = HERE / "cases.jsonl"
RESULTS_DIR = HERE / "results"

DIFFICULTIES = ("easy", "medium", "hard", "obscure")
CASE_KEYS = ("id", "category", "task", "lang", "difficulty", "calls", "expect", "evidence_url", "notes")
REQUIRED_KEYS = ("id", "category", "task", "lang", "difficulty", "calls", "expect", "evidence_url")
EXPECT_KEYS = ("any", "all", "page_text", "hosts", "regex", "min_ok_pages")
MAX_CALLS = 3
MAX_READ = 8
# tools whose replies carry read pages, for min_ok_pages
PAGE_TOOLS = ("research", "search", "fetch", "fetch_many")
# what weltsuche writes into a reply when it caught one of its own exceptions
BUG_MARK = "a weltsuche bug"
# a call that has not stopped this long after its timeout cancelled it is
# left behind, so one stuck call cannot hold the whole run
CANCEL_GRACE_S = 30
# a call may take this much longer than weltsuche's own bound for it
MARGIN_S = 30
# the timeout of a call to a tool whose bound call_bound does not know
DEFAULT_TIMEOUT_S = 300
PREVIEW_CHARS = 600
NOTE_CHARS = 300
_RELATIVE_DAY = re.compile(r"\+(\d{1,4})d")

# -- smoke pools -----------------------------------------------------------------

# random engine x random language: everyday and technical words, written natively
WORDS = {
    "en": ["weather", "battery", "recipe", "firmware", "bicycle", "coffee", "telescope", "datasheet", "history", "injector"],
    "de": ["Wetter", "Akku", "Rezept", "Fahrrad", "Kaffee", "Bahnhof", "Schaltplan", "Werkstatt", "Einspritzdüse", "Geschichte"],
    "fr": ["météo", "batterie", "recette", "vélo", "café", "bibliothèque", "moteur", "histoire"],
    "es": ["tiempo", "batería", "receta", "bicicleta", "café", "biblioteca", "motor", "historia"],
    "it": ["meteo", "batteria", "ricetta", "bicicletta", "caffè", "biblioteca", "motore", "storia"],
    "pt": ["previsão do tempo", "bateria", "receita", "bicicleta", "café", "biblioteca", "motor", "história"],
    "pl": ["pogoda", "akumulator", "przepis", "rower", "kawa", "historia", "silnik"],
    "cs": ["počasí", "baterie", "recept", "kolo", "káva", "historie", "motor"],
    "ru": ["погода", "аккумулятор", "рецепт", "велосипед", "кофе", "форсунка", "схема", "история"],
    "uk": ["погода", "акумулятор", "рецепт", "велосипед", "кава", "історія"],
    "tr": ["hava durumu", "pil", "tarif", "bisiklet", "kahve", "tarih"],
    "ar": ["طقس", "بطارية", "وصفة", "دراجة", "قهوة", "تاريخ"],
    "he": ["מזג אוויר", "סוללה", "מתכון", "אופניים", "קפה", "היסטוריה"],
    "hi": ["मौसम", "बैटरी", "नुस्खा", "साइकिल", "कॉफ़ी", "इतिहास"],
    "zh": ["天气", "电池", "菜谱", "自行车", "咖啡", "喷油器", "数据手册", "历史"],
    "ja": ["天気", "電池", "レシピ", "自転車", "コーヒー", "説明書", "歴史", "修理"],
    "ko": ["날씨", "배터리", "레시피", "자전거", "커피", "설명서", "역사", "수리"],
    "vi": ["thời tiết", "pin", "công thức", "xe đạp", "cà phê", "lịch sử"],
    "th": ["อากาศ", "แบตเตอรี่", "สูตรอาหาร", "จักรยาน", "กาแฟ", "ประวัติศาสตร์"],
    "el": ["καιρός", "μπαταρία", "συνταγή", "ποδήλατο", "καφές", "ιστορία"],
}

# random urls: news, docs, forums, shops, social, pdfs, javascript apps and
# walled pages, reference, code, archives, government sites
URLS = [
    ("news", "https://www.bbc.com/news"),
    ("news", "https://www.tagesschau.de/"),
    ("news", "https://www.lemonde.fr/"),
    ("news", "https://www3.nhk.or.jp/news/"),
    ("news", "https://www.yna.co.kr/index"),
    ("news", "https://ria.ru/"),
    ("news", "https://www.kommersant.ru/doc/893595"),
    ("docs", "https://docs.python.org/3/library/asyncio.html"),
    ("docs", "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/String/padStart"),
    ("docs", "https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew"),
    ("docs", "https://doc.rust-lang.org/std/vec/struct.Vec.html"),
    ("docs", "https://curl.se/docs/manpage.html"),
    ("forum", "https://news.ycombinator.com/item?id=8863"),
    ("forum", "https://stackoverflow.com/questions/11227809"),
    ("forum", "https://www.reddit.com/r/IAmA/comments/z1c9z/i_am_barack_obama_president_of_the_united_states/"),
    ("forum", "https://forum.teamhack.de/thread/54442-geschirrsp%C3%BCler-bosch-smv63m30-pumpt-nicht-ab-nach-pumpentopftausch/"),
    ("forum", "https://www.v2ex.com/"),
    ("forum", "https://www.clien.net/service/board/use/13240024"),
    ("forum", "https://habr.com/ru/companies/yandex/articles/303282/"),
    ("shop", "https://www.amazon.de/dp/B0BZSW5TMJ"),
    ("shop", "https://www.ebay.de/sch/i.html?_nkw=raspberry+pi"),
    ("shop", "https://geizhals.de/samsung-ssd-990-pro-2tb-mz-v9p2t0bw-a2795958.html"),
    ("shop", "https://www.kleinanzeigen.de/s-leipzig/lastenrad/k0l4233r10"),
    ("shop", "https://www.aliexpress.com/"),
    ("social", "https://x.com/NASA"),
    ("social", "https://www.instagram.com/spacex/"),
    ("social", "https://www.youtube.com/watch?v=UF8uR6Z6KLc"),
    ("social", "https://bsky.app/profile/bsky.app"),
    ("social", "https://t.me/durov_russia/41"),
    ("social", "https://mastodon.social/@Mastodon"),
    ("social", "https://www.tiktok.com/@nasa"),
    ("social", "https://medium.com/@karpathy/software-2-0-a64152b37c35"),
    ("pdf", "https://arxiv.org/pdf/1706.03762"),
    ("pdf", "https://cdn.sparkfun.com/datasheets/Sensors/Accelerometers/RM-MPU-6000A.pdf"),
    ("pdf", "https://www.mhlw.go.jp/content/10900000/000687163.pdf"),
    ("pdf", "https://www.etsi.org/deliver/etsi_en/300300_300399/300328/02.00.20_20/en_300328v020020a.pdf"),
    ("pdf", "https://static.nhtsa.gov/odi/tsbs/2020/MC-10174266-9999.pdf"),
    ("js", "https://www.wch.cn/products/ch340.html"),
    ("js", "https://www.airbnb.com/s/Ljubljana/homes"),
    ("js", "https://www.booking.com/hotel/ca/montreal-1228-sherbrooke.html"),
    ("js", "https://www.zhihu.com/"),
    ("js", "https://crates.io/crates/serde"),
    ("ref", "https://ja.wikipedia.org/wiki/%E5%AF%8C%E5%A3%AB%E5%B1%B1"),
    ("ref", "https://zh.wikipedia.org/wiki/%E9%95%BF%E5%9F%8E"),
    ("code", "https://github.com/python/cpython"),
    ("code", "https://github.com/nothings/stb/blob/master/stb_image.h"),
    ("code", "https://www.npmjs.com/package/left-pad"),
    ("code", "https://pypi.org/project/requests/"),
    ("archive", "https://web.archive.org/web/1999/http://home.netscape.com/newsref/pr/newsrelease558.html"),
    ("archive", "https://bitsavers.org/components/intel/8086/"),
    ("gov", "https://www.stats.gov.cn/sj/zxfb/202302/t20230203_1901004.html"),
    ("gov", "https://www.recht.bund.de/bgbl/1/2023/280/VO.html"),
]

# how often each kind of smoke check is drawn
SMOKE_KINDS = {"search": 5, "fetch": 3, "fetch_many": 1, "links": 1}
TIMES = ("day", "week", "month", "year")


def say(*parts):
    print(*parts, flush=True)


def cut(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


# -- cases: loading, placeholders, static checks ----------------------------------

def load_cases(path):
    """(cases, errors): one json object per line; blank lines are allowed."""
    cases, errors = [], []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        return [], [f"{path}: {e}"]
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as e:
            errors.append(f"{path.name}:{n}: not json: {e}")
            continue
        if not isinstance(case, dict):
            errors.append(f"{path.name}:{n}: not a json object")
            continue
        case["_line"] = n
        cases.append(case)
    return cases, errors


def resolve(value, today):
    """"+Nd" anywhere in a call's arguments becomes today + N days as
    yyyy-mm-dd, so dated cases (flights, stays) never expire."""
    if isinstance(value, str):
        m = _RELATIVE_DAY.fullmatch(value.strip())
        return (today + timedelta(days=int(m.group(1)))).isoformat() if m else value
    if isinstance(value, list):
        return [resolve(v, today) for v in value]
    if isinstance(value, dict):
        return {k: resolve(v, today) for k, v in value.items()}
    return value


def static_problems(case, seen):
    """what is wrong with a case on its own, before any tool is asked."""
    p = []
    missing = [k for k in REQUIRED_KEYS if k not in case]
    if missing:
        p.append(f"missing keys: {', '.join(missing)}")
    unknown = sorted(k for k in case if k not in CASE_KEYS and not k.startswith("_"))
    if unknown:
        p.append(f"unknown keys: {', '.join(unknown)} (known: {', '.join(CASE_KEYS)})")
    cid, cat = case.get("id"), case.get("category")
    if not isinstance(cid, str) or not cid.strip():
        p.append("id: a non-empty string")
    elif cid in seen:
        p.append(f"id {cid!r} is also on line {seen[cid]}")
    if isinstance(cid, str) and isinstance(cat, str) and not cid.startswith(cat + "-"):
        p.append(f"id must start with its category: {cat}-...")
    if "difficulty" in case and case["difficulty"] not in DIFFICULTIES:
        p.append(f"difficulty {case['difficulty']!r} is not one of {', '.join(DIFFICULTIES)}")
    calls = case.get("calls")
    if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_CALLS:
        p.append(f"calls: 1 to {MAX_CALLS} tool calls")
        calls = []
    for i, call in enumerate(calls, 1):
        if not isinstance(call, dict) or not isinstance(call.get("tool"), str) or not isinstance(call.get("args"), dict):
            p.append(f"call {i}: needs tool (a string) and args (an object)")
            continue
        read = call["args"].get("read")
        if call["tool"] in ("research", "search") and isinstance(read, int) and read > MAX_READ:
            p.append(f"call {i}: read={read}, at most {MAX_READ} in a case")
    expect = case.get("expect")
    if not isinstance(expect, dict) or not expect:
        p.append("expect: a non-empty object")
        expect = {}
    extra = sorted(k for k in expect if k not in EXPECT_KEYS)
    if extra:
        p.append(f"expect: unknown keys {', '.join(extra)} (known: {', '.join(EXPECT_KEYS)})")
    for key in ("any", "all", "page_text", "hosts"):
        v = expect.get(key)
        if key in expect and (not isinstance(v, list) or not v or not all(isinstance(s, str) and s.strip() for s in v)):
            p.append(f"expect.{key}: a non-empty list of non-empty strings")
        elif isinstance(v, list) and len(set(v)) != len(v):
            p.append(f"expect.{key}: repeated entries {sorted({s for s in v if v.count(s) > 1})}")
    if "regex" in expect:
        if not isinstance(expect["regex"], str) or not expect["regex"]:
            p.append("expect.regex: a non-empty string")
        else:
            try:
                re.compile(expect["regex"])
            except re.error as e:
                p.append(f"expect.regex does not compile: {e}")
    reads = any(isinstance(c, dict) and c.get("tool") in PAGE_TOOLS for c in calls)
    if "min_ok_pages" in expect:
        v = expect["min_ok_pages"]
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            p.append("expect.min_ok_pages: an integer >= 0")
        elif not reads:
            p.append("expect.min_ok_pages needs a research, search (read > 0), fetch or fetch_many call")
    if "page_text" in expect and not reads:
        p.append("expect.page_text needs a research, search (read > 0), fetch or fetch_many call")
    if not str(case.get("evidence_url", "")).startswith(("http://", "https://")):
        p.append("evidence_url: the http(s) page where the expected answer was seen")
    return p


# -- tool schemas -------------------------------------------------------------------

def _deref(schema, defs):
    seen = 0
    while isinstance(schema, dict) and "$ref" in schema and seen < 20:
        schema = defs.get(schema["$ref"].rsplit("/", 1)[-1], {})
        seen += 1
    return schema if isinstance(schema, dict) else {}


_KINDS = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None),
          "integer": int, "number": (int, float)}


def _fits_kind(schema, value, defs):
    t = _deref(schema, defs).get("type")
    if t is None:
        return True
    return any(isinstance(value, _KINDS.get(k, object)) for k in (t if isinstance(t, list) else [t]))


def unknown_keys(schema, value, defs, path=""):
    """argument names, at any depth, that the tool's json schema does not
    declare. fastmcp ignores them silently, so a misspelled argument would
    simply not happen."""
    schema = _deref(schema, defs)
    options = schema.get("anyOf") or schema.get("oneOf")
    if options:
        fit = next((o for o in options if _fits_kind(o, value, defs)), None)
        return unknown_keys(fit, value, defs, path) if fit is not None else []
    out = []
    if isinstance(value, dict) and "properties" in schema:
        props, extra = schema["properties"], schema.get("additionalProperties")
        for k, v in value.items():
            if k in props:
                out += unknown_keys(props[k], v, defs, f"{path}.{k}")
            elif extra is not True and not isinstance(extra, dict):
                out.append(f"{path}.{k}".lstrip("."))
    elif isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            out += unknown_keys(schema["items"], v, defs, f"{path}[{i}]")
    return out


def tool_problems(mcp, tools, call, today):
    """what the live tool would refuse or ignore in one call of a case."""
    name, args = call["tool"], resolve(call["args"], today)
    if name not in tools:
        return [f"unknown tool {name!r} (the server has {', '.join(sorted(tools))})"]
    schema = tools[name].inputSchema or {}
    out = [f"{name}: unknown argument {k}" for k in unknown_keys(schema, args, schema.get("$defs", {}))]
    try:
        meta = mcp._tool_manager.get_tool(name).fn_metadata  # the arg model fastmcp validates with
        meta.arg_model.model_validate(meta.pre_parse_json(args))
    except AttributeError:
        pass  # another mcp sdk: the schema check above still ran
    except ValidationError as e:
        for err in e.errors():
            loc = ".".join(str(x) for x in err.get("loc", ()))
            out.append(f"{name}: {loc}: {err.get('msg')}")
    return out


# -- one tool call ------------------------------------------------------------------

_ABANDONED = []  # calls that ignored their cancellation; kept so they are not collected mid-flight


def reply_text(out):
    """the text of a call_tool answer: a list of content blocks, or (blocks,
    structured) when a tool declares an output schema."""
    blocks = out[0] if isinstance(out, tuple) else out
    if isinstance(blocks, dict):
        return json.dumps(blocks, ensure_ascii=False)
    return "\n".join(t for t in (getattr(b, "text", None) for b in blocks or []) if t is not None)


def reply_data(tool, data):
    """a parsed reply as the checks read it: without the untrusted line (no
    expectation should match the warning), and with the lists search_many and
    fetch_many send under searches and pages taken out of their wrapper."""
    if not isinstance(data, dict) or "untrusted" not in data:
        return data
    rest = {k: v for k, v in data.items() if k != "untrusted"}
    key = {"search_many": "searches", "fetch_many": "pages"}.get(tool)
    return rest[key] if key and set(rest) == {key} else rest


def bug_reports(node, out=None):
    """every string in a reply where weltsuche reports one of its own exceptions."""
    out = [] if out is None else out
    if isinstance(node, str):
        if BUG_MARK in node:
            out.append(cut(node, NOTE_CHARS))
    elif isinstance(node, dict):
        for v in node.values():
            bug_reports(v, out)
    elif isinstance(node, list):
        for v in node:
            bug_reports(v, out)
    return list(dict.fromkeys(out))


async def invoke(mcp, tool, args, timeout):
    """one tool call through fastmcp, timed. status: ok, crash (it raised, or
    the reply is not json) or hang (no reply within `timeout`)."""
    rec = {"tool": tool, "args": args, "status": "ok", "error": "", "bugs": [], "elapsed_s": 0.0, "reply": ""}
    started = time.monotonic()
    task = asyncio.ensure_future(mcp.call_tool(tool, args))
    try:
        done, _ = await asyncio.wait({task}, timeout=timeout)
    except asyncio.CancelledError:
        task.cancel()
        raise
    if not done:
        task.cancel()
        stopped, _ = await asyncio.wait({task}, timeout=CANCEL_GRACE_S)
        rec["elapsed_s"] = round(time.monotonic() - started, 1)
        rec["status"] = "hang"
        rec["error"] = f"no reply within {timeout:.0f}s" + (
            "" if stopped else f"; still running {CANCEL_GRACE_S}s after it was cancelled, left behind")
        if stopped and not task.cancelled():
            task.exception()  # retrieved, so asyncio does not warn about it
        elif not stopped:
            _ABANDONED.append(task)
        return rec
    rec["elapsed_s"] = round(time.monotonic() - started, 1)
    if task.cancelled():
        rec["status"], rec["error"] = "crash", "the call was cancelled from inside"
        return rec
    exc = task.exception()
    if exc is not None:
        rec["status"], rec["error"] = "crash", f"{type(exc).__name__}: {exc}"
        rec["traceback"] = "".join(traceback.format_exception(exc))[-4000:]
        return rec
    rec["reply"] = text = reply_text(task.result())
    try:
        # parsed, for the checks; the results file keeps the raw text only
        rec["_data"] = reply_data(tool, json.loads(text))
    except ValueError as e:
        rec["status"], rec["error"] = "crash", f"the reply is not json ({e})"
        return rec
    rec["bugs"] = bug_reports(rec["_data"])
    return rec


def call_summary(rec):
    """one line on what a call came back with."""
    if rec["status"] != "ok":
        return rec["error"]
    data, tool = rec.get("_data"), rec["tool"]
    if isinstance(data, dict) and isinstance(data.get("summary"), str) and data["summary"]:
        return data["summary"]
    if isinstance(data, dict) and set(data) == {"error"}:
        return f"error: {data['error']}"
    if tool == "fetch" and isinstance(data, dict):
        if data.get("error"):
            return f"error: {data['error']}"
        return f"ok, {data.get('chars_total', 0)} chars" + (f" via {data['via']}" if data.get("via") else "")
    if tool == "fetch_many" and isinstance(data, list):
        ok = sum(1 for p in data if isinstance(p, dict) and not p.get("error"))
        return f"{ok} of {len(data)} pages read"
    if tool == "links" and isinstance(data, dict):
        return f"error: {data['error']}" if data.get("error") else f"{data.get('total', 0)} links"
    if tool == "flights" and isinstance(data, dict):
        if data.get("error"):
            return f"error: {data['error']}"
        return f"{data.get('total', len(data.get('flights') or []))} flights; cheapest: {data.get('cheapest', '')}"
    return ""


# -- what a reply holds ---------------------------------------------------------------

def strings(node, out):
    """every string value of a reply, decoded: the text the expectations read
    (titles, snippets, page text, notes, errors, echoed queries)."""
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for v in node.values():
            strings(v, out)
    elif isinstance(node, list):
        for v in node:
            strings(v, out)
    return out


def urls(node, out):
    """every result, page and link url of a reply (its `url` fields)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "url" and isinstance(v, str):
                out.append(v)
            else:
                urls(v, out)
    elif isinstance(node, list):
        for v in node:
            urls(v, out)
    return out


def pages_of(tool, data):
    """the pages a reply read: research (and search with read) list them,
    fetch is one, fetch_many a list."""
    if tool in ("research", "search") and isinstance(data, dict) and isinstance(data.get("pages"), list):
        return [p for p in data["pages"] if isinstance(p, dict)]
    if tool == "fetch" and isinstance(data, dict) and "url" in data:
        return [data]
    if tool == "fetch_many" and isinstance(data, list):
        return [p for p in data if isinstance(p, dict)]
    return []


def host_of(url):
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def on_hosts(url, wanted):
    h = host_of(url)
    return bool(h) and any(h == w or h.endswith("." + w) for w in wanted)


def context(hay, needle, width=70):
    m = re.search(re.escape(needle), hay, re.IGNORECASE)
    if not m:
        return ""
    return cut(hay[max(0, m.start() - width): m.end() + width], 2 * width + len(needle) + 2)


def evaluate(expect, texts, url_list, pages):
    """each expectation of a case against the combined replies: any/all as
    case-insensitive substrings, page_text the same over the title and text
    of the pages read, hosts against every url field, regex as written
    (python re.search), min_ok_pages over the pages read."""
    hay = "\n".join(texts)
    folded = hay.casefold()
    checks = []
    if "any" in expect:
        found = [s for s in expect["any"] if s.casefold() in folded]
        checks.append({"check": "any", "ok": bool(found), "found": found,
                       "context": context(hay, found[0]) if found else ""})
    if "all" in expect:
        missing = [s for s in expect["all"] if s.casefold() not in folded]
        checks.append({"check": "all", "ok": not missing, "missing": missing})
    if "page_text" in expect:
        # the title and text of the pages read, without the echoed url, focus or notes
        read = "\n".join(f"{p.get('title') or ''}\n{p.get('text') or ''}" for p in pages if not p.get("error")).casefold()
        missing = [s for s in expect["page_text"] if s.casefold() not in read]
        checks.append({"check": "page_text", "ok": not missing, "missing": missing})
    if "hosts" in expect:
        wanted = [h.lower().removeprefix("www.") for h in expect["hosts"]]
        matching = sorted({u for u in url_list if on_hosts(u, wanted)})
        seen = Counter(host_of(u) for u in set(url_list))
        checks.append({"check": "hosts", "ok": bool(matching), "matching": matching[:5],
                       "urls_seen": len(set(url_list)), "hosts_seen": [f"{h} ({n})" for h, n in seen.most_common(8)]})
    if "regex" in expect:
        m = re.search(expect["regex"], hay)
        checks.append({"check": "regex", "ok": m is not None, "match": cut(m.group(0), 200) if m else "",
                       "context": cut(hay[max(0, m.start() - 60): m.end() + 60], 300) if m and m.end() > m.start() else ""})
    if "min_ok_pages" in expect:
        ok = sum(1 for p in pages if not p.get("error"))
        checks.append({"check": "min_ok_pages", "ok": ok >= expect["min_ok_pages"], "ok_pages": ok,
                       "pages": len(pages), "needed": expect["min_ok_pages"]})
    return checks


def describe_check(c, expect):
    if c["check"] == "any":
        return f"any: found {c['found'][0]!r}" if c["ok"] else f"any: none of {len(expect['any'])} found ({cut(', '.join(map(repr, expect['any'])), 160)})"
    if c["check"] == "all":
        return "all: every one found" if c["ok"] else f"all: missing {', '.join(map(repr, c['missing']))}"
    if c["check"] == "page_text":
        return "page_text: every one in a page read" if c["ok"] else f"page_text: no page read holds {', '.join(map(repr, c['missing']))}"
    if c["check"] == "hosts":
        if c["ok"]:
            return f"hosts: {c['matching'][0]}"
        return (f"hosts: none of {', '.join(expect['hosts'])} among {c['urls_seen']} urls"
                + (f" (seen: {', '.join(c['hosts_seen'])})" if c["hosts_seen"] else ""))
    if c["check"] == "regex":
        return f"regex: matched {c['match']!r}" if c["ok"] else f"regex: no match for {cut(expect['regex'], 140)}"
    if c["check"] == "min_ok_pages":
        return f"min_ok_pages: {c['ok_pages']} of {c['pages']} pages read without error, {c['needed']} needed"
    return str(c)


# -- the reply contract: nothing fails or goes missing without a word -------------------

def requested_engines(config, q):
    """the engines a search asks, as weltsuche expands sets and defaults."""
    try:
        lang, _ = search_mod.parse_lang(config, q.get("lang"), q.get("region"))
        return search_mod.pick_engines(config, lang, q.get("engines"))
    except Exception:  # noqa: BLE001 - an api change in weltsuche turns this one check off, not the run
        return None


def _audit_search(s, q, config, label):
    if not isinstance(s, dict):
        return [f"{label}: not an object"]
    out = []
    statuses = [st for st in s.get("engines") or [] if isinstance(st, dict)]
    for st in statuses:
        name, note = st.get("engine", "?"), str(st.get("note") or "").strip()
        if not st.get("ok") and not note:
            out.append(f"{label}: engine {name} failed without a reason")
        elif st.get("ok") and not st.get("count") and not note:
            out.append(f"{label}: engine {name} answered nothing and says nothing")
    if str(q.get("query") or "").strip():
        wanted = requested_engines(config, q)
        if wanted:
            named = {st.get("engine") for st in statuses}
            missing = [e for e in wanted if e not in named]
            if missing:
                out.append(f"{label}: no status for engine(s) {', '.join(missing)}")
        hits = sum(int(st.get("count") or 0) for st in statuses if st.get("ok"))
        if hits and not s.get("results") and not (q.get("sites") or q.get("exclude_sites") or q.get("filetype")):
            out.append(f"{label}: the engines reported {hits} hits, the reply lists none")
    if not str(s.get("summary") or "").strip():
        out.append(f"{label}: no summary")
    return out


def _audit_page(p):
    if not isinstance(p, dict):
        return ["a page that is not an object"]
    url = cut(p.get("url") or "?", 120)
    if "error" in p and not str(p["error"]).strip():
        return [f"page {url}: an empty error"]
    if not p.get("error") and not str(p.get("text") or "").strip() and not p.get("notes"):
        return [f"page {url}: no text, no error and no note"]
    return []


def audit(tool, args, data, config):
    """contract breaks in one reply: an item that failed without saying why,
    an item that went missing without a word ([] when there are none)."""
    if isinstance(data, dict) and set(data) == {"error"}:
        return [] if str(data["error"]).strip() else ["an error reply without a message"]
    out = []
    if tool == "research" or (tool == "search" and isinstance(data, dict) and "pages" in data):
        queries = args.get("queries") if tool == "research" else [args]
        queries = queries if isinstance(queries, list) else []
        searches = data.get("searches") if isinstance(data, dict) else None
        if not isinstance(searches, list):
            return ["a research reply without searches"]
        if len(searches) != len(queries):
            out.append(f"{len(queries)} queries asked, {len(searches)} searches answered")
        for i, s in enumerate(searches):
            q = queries[i] if i < len(queries) and isinstance(queries[i], dict) else {}
            out += _audit_search(s, q, config, f"search {i + 1}")
        for p in data.get("pages") or []:
            out += _audit_page(p)
        return out
    if tool == "search":
        return _audit_search(data, args, config, "search")
    if tool == "search_many":
        queries = args.get("queries") or []
        if not isinstance(data, list):
            return ["a search_many reply that is not a list"]
        if len(data) != len(queries):
            out.append(f"{len(queries)} queries asked, {len(data)} searches answered")
        for i, s in enumerate(data):
            out += _audit_search(s, queries[i] if i < len(queries) else {}, config, f"search {i + 1}")
        return out
    if tool == "fetch":
        return _audit_page(data)
    if tool == "fetch_many":
        asked = args.get("requests") or []
        if not isinstance(data, list):
            return ["a fetch_many reply that is not a list"]
        if len(data) != len(asked):
            out.append(f"{len(asked)} urls asked, {len(data)} pages answered")
        for p in data:
            out += _audit_page(p)
        return out
    if tool in ("links", "flights"):
        if not isinstance(data, dict):
            return [f"a {tool} reply that is not an object"]
        items = data.get("links") if tool == "links" else data.get("flights")
        if "error" in data and not str(data["error"]).strip():
            out.append("an empty error")
        elif not data.get("error") and not items and not data.get("notes"):
            out.append(f"no {tool}, no error and no note")
    return out


def digest(tool, data):
    """what came back, line by line: engine notes, page errors, tried lists."""
    lines = []

    def search_lines(s):
        if not isinstance(s, dict):
            return
        where = s.get("lang", "") + (f"/{s['region']}" if s.get("region") else "")
        lines.append(f"search {cut(s.get('query', ''), 120)!r} [{where}]: {cut(s.get('summary', ''), 240)}")
        for st in s.get("engines") or []:
            note = cut(st.get("note", ""), NOTE_CHARS)
            lines.append(f"  {st.get('engine', '?')}: {'ok' if st.get('ok') else 'FAILED'} {st.get('count', 0)}"
                         + (" cached" if st.get("cached") else "") + (f" - {note}" if note else ""))

    def page_lines(p):
        if not isinstance(p, dict):
            return
        url = cut(p.get("url", "?"), 160)
        if p.get("error"):
            lines.append(f"page {url}: ERROR {cut(p['error'], NOTE_CHARS)}")
        else:
            lines.append(f"page {url}: ok, {p.get('chars_total', len(p.get('text', '')))} chars"
                         + (f" via {cut(p['via'], 100)}" if p.get("via") else "")
                         + (f", {cut(p['title'], 80)!r}" if p.get("title") else ""))
        for t in p.get("tried") or []:
            lines.append(f"  tried: {cut(t, NOTE_CHARS)}")
        for n in (p.get("notes") or [])[:3]:
            lines.append(f"  note: {cut(n, NOTE_CHARS)}")

    if isinstance(data, dict) and set(data) == {"error"}:
        lines.append(f"ERROR {cut(data['error'], NOTE_CHARS)}")
    elif isinstance(data, dict) and "searches" in data:
        for s in data.get("searches") or []:
            search_lines(s)
        for p in data.get("pages") or []:
            page_lines(p)
    elif tool == "search" and isinstance(data, dict):
        search_lines(data)
    elif tool == "search_many" and isinstance(data, list):
        for s in data:
            search_lines(s)
    elif tool == "fetch" and isinstance(data, dict):
        page_lines(data)
    elif tool == "fetch_many" and isinstance(data, list):
        for p in data:
            page_lines(p)
    elif tool in ("links", "flights") and isinstance(data, dict):
        head = (f"links {cut(data.get('url', ''), 120)}: {data.get('total', 0)} links" if tool == "links"
                else f"flights: {data.get('total', 0)} flights; cheapest: {cut(data.get('cheapest', ''), 160)}")
        lines.append(head + (f"; ERROR {cut(data['error'], NOTE_CHARS)}" if data.get("error") else ""))
        for n in (data.get("notes") or [])[:4]:
            lines.append(f"  note: {cut(n, NOTE_CHARS)}")
        for link in (data.get("links") or [])[:5]:
            lines.append(f"  {cut(link.get('url', ''), 140)} {cut(link.get('text', ''), 60)!r}")
    return lines


# -- running cases and smoke checks -----------------------------------------------------

def refresh_cache_window(rt, fresh_since):
    """--fresh: cache entries older than this run read as misses, while the
    ones this run writes stay usable. weltsuche reads CACHE_TTL_S at every
    lookup, so a ttl of "seconds since the run began" does exactly that;
    nothing is deleted."""
    if fresh_since is not None:
        rt.config.CACHE_TTL_S = max(1.0, time.time() - fresh_since + 1.0)


async def run_case(mcp, rt, case, args, today, fresh_since):
    started = time.monotonic()
    calls = []
    for n, call in enumerate(case["calls"], 1):
        refresh_cache_window(rt, fresh_since)
        call_args = resolve(call["args"], today)
        rec = await invoke(mcp, call["tool"], call_args,
                           args.timeout or call_timeout(call["tool"], call_args, rt.config))
        rec["n"] = n
        rec["summary"] = cut(call_summary(rec), 400)
        calls.append(rec)
    texts, url_list, pages, silent = [], [], [], []
    for rec in calls:
        data = rec.get("_data")
        if data is None:
            if rec.get("reply"):
                texts.append(rec["reply"])
            continue
        strings(data, texts)
        urls(data, url_list)
        pages += pages_of(rec["tool"], data)
        silent += [f"call {rec['n']} {rec['tool']}: {s}" for s in audit(rec["tool"], rec["args"], data, rt.config)]
    checks = evaluate(case["expect"], texts, url_list, pages)
    return {
        "id": case["id"], "category": case["category"], "difficulty": case["difficulty"], "lang": case.get("lang"),
        "task": case.get("task"), "evidence_url": case.get("evidence_url"),
        "status": "pass" if all(c["ok"] for c in checks) else "fail",
        "crashed": any(r["status"] == "crash" or r["bugs"] for r in calls),
        "hung": any(r["status"] == "hang" for r in calls),
        "silent": silent, "problems": [], "elapsed_s": round(time.monotonic() - started, 1),
        "expect": case["expect"], "checks": checks, "calls": calls,
    }


def invalid_result(case, problems):
    return {"id": case.get("id"), "category": case.get("category"), "difficulty": case.get("difficulty"),
            "lang": case.get("lang"), "task": case.get("task"), "evidence_url": case.get("evidence_url"),
            "status": "invalid", "crashed": False, "hung": False, "silent": [], "problems": problems,
            "elapsed_s": 0.0, "expect": case.get("expect"), "checks": [], "calls": []}


def smoke_plan(rng, n, engine_names, set_names):
    """n random checks: a random engine (or engine set) asked a random query
    in a random language, a random url read, a few urls read together, a
    page's links. drawn from `rng`, so a seed repeats them exactly."""
    kinds, weights = list(SMOKE_KINDS), list(SMOKE_KINDS.values())
    plan = []
    for _ in range(n):
        kind = rng.choices(kinds, weights)[0]
        if kind == "search":
            engine = rng.choice(engine_names + set_names)
            lang = rng.choice(sorted(WORDS))
            query = " ".join(rng.sample(WORDS[lang], k=rng.choice((1, 1, 2))))
            a = {"query": query, "lang": lang, "engines": [engine], "max_results": rng.choice((5, 10))}
            if rng.random() < 0.15:
                a["time"] = rng.choice(TIMES)
            if rng.random() < 0.1:
                a["filetype"] = "pdf"
            plan.append({"kind": kind, "label": f"{engine} x {lang} {query!r}", "tool": "search", "args": a})
        elif kind == "fetch":
            group, url = rng.choice(URLS)
            a = {"url": url}
            if rng.random() < 0.25:
                a["max_chars"] = rng.choice((800, 3000))
            plan.append({"kind": kind, "label": f"{group} {url}", "tool": "fetch", "args": a})
        elif kind == "fetch_many":
            picks = rng.sample(URLS, k=rng.choice((2, 3)))
            plan.append({"kind": kind, "label": " + ".join(g for g, _ in picks), "tool": "fetch_many",
                         "args": {"requests": [{"url": u} for _, u in picks]}})
        else:
            group, url = rng.choice(URLS)
            plan.append({"kind": kind, "label": f"{group} {url}", "tool": "links", "args": {"url": url, "max_links": 40}})
    return plan


def call_bound(tool, call_args, config):
    """weltsuche's own upper bound for one call, in seconds, or None for a
    tool without one known here: searches run SEARCH_MANY_CONCURRENCY at a
    time, each within SEARCH_ENGINE_DEADLINE_S; the pages are read within
    FETCH_MANY_DEADLINE_S, then research gives long ones as passages."""
    engine = float(config.SEARCH_ENGINE_DEADLINE_S)
    reading = float(config.FETCH_MANY_DEADLINE_S) + research_mod.REFOCUS_WAIT_S
    rounds = -(-max(1, len(call_args.get("queries") or [])) // search_mod.SEARCH_MANY_CONCURRENCY)
    if tool == "search":
        return engine + (reading if call_args.get("read") else 0.0)
    if tool == "search_many":
        return rounds * engine
    if tool == "research":
        return rounds * engine + reading
    if tool == "links":
        return float(config.FETCH_MANY_DEADLINE_S if call_args.get("sitemap") else config.FETCH_DEADLINE_S)
    if tool == "fetch":
        return float(config.FETCH_DEADLINE_S)
    if tool == "fetch_many":
        return float(config.FETCH_MANY_DEADLINE_S)
    return None


def call_timeout(tool, call_args, config):
    """the runner's timeout for a call without --timeout: weltsuche's own
    bound plus MARGIN_S, DEFAULT_TIMEOUT_S for a tool without one."""
    bound = call_bound(tool, call_args, config)
    return DEFAULT_TIMEOUT_S if bound is None else bound + MARGIN_S


async def run_smoke(mcp, rt, check, args, fresh_since):
    # a smoke check never waits past weltsuche's own bound, even with a longer --timeout
    own = call_timeout(check["tool"], check["args"], rt.config)
    deadline = min(args.timeout, own) if args.timeout else own
    refresh_cache_window(rt, fresh_since)
    rec = await invoke(mcp, check["tool"], check["args"], deadline)
    rec["summary"] = cut(call_summary(rec), 400)
    problems, silent = [], []
    if rec["status"] == "hang":
        problems.append(f"hang: {rec['error']} (weltsuche's own bound plus {MARGIN_S}s)")
    elif rec["status"] == "crash":
        problems.append(f"crash: {rec['error']}")
    else:
        problems += [f"bug: {b}" for b in rec["bugs"]]
        silent = audit(check["tool"], check["args"], rec["_data"], rt.config)
        problems += [f"silent: {s}" for s in silent]
    return {**check, "deadline_s": deadline, "status": "pass" if not problems else "fail", "problems": problems,
            "crashed": rec["status"] == "crash" or bool(rec["bugs"]), "hung": rec["status"] == "hang",
            "silent": len(silent), "elapsed_s": rec["elapsed_s"], "call": rec}


# -- output -------------------------------------------------------------------------------

def print_case(i, total, r):
    flags = "".join(f"+{f}" for f, on in (("CRASH", r["crashed"]), ("HANG", r["hung"])) if on)
    calls = len(r["calls"])
    say(f"[{i:>{len(str(total))}}/{total}] {r['status'].upper() + flags:<11} {r['id']}  "
        f"{r['category']}/{r['difficulty']}  {calls} call{'s' if calls != 1 else ''}  {r['elapsed_s']}s")
    if r["status"] == "invalid":
        for p in r["problems"]:
            say(f"      invalid: {p}")
        return
    if r["status"] == "pass" and not flags:
        return
    for c in r["checks"]:
        say(f"      {'ok  ' if c['ok'] else 'FAIL'} {describe_check(c, r['expect'])}")
    for s in r["silent"][:10]:
        say(f"      silent: {s}")
    for rec in r["calls"]:
        say(f"      call {rec['n']} {rec['tool']} {rec['elapsed_s']}s {rec['status']}: {rec['summary']}")
        for b in rec["bugs"]:
            say(f"        bug: {b}")
        for line in digest(rec["tool"], rec.get("_data")):
            say(f"        {line}")
        if rec.get("reply"):
            say(f"        reply[:{PREVIEW_CHARS}]: {rec['reply'][:PREVIEW_CHARS]}")


def print_smoke(i, total, r):
    say(f"smoke [{i:>{len(str(total))}}/{total}] {r['status'].upper():<4} {r['kind']:<10} {cut(r['label'], 90)}  "
        f"{r['elapsed_s']}s  {cut(r['call']['summary'], 120)}")
    for p in r["problems"]:
        say(f"      {cut(p, 400)}")
    if r["status"] != "pass":
        for line in digest(r["tool"], r["call"].get("_data"))[:30]:
            say(f"        {line}")
        if r["call"].get("reply"):
            say(f"        reply[:{PREVIEW_CHARS}]: {r['call']['reply'][:PREVIEW_CHARS]}")


def tally(rows):
    t = {"total": len(rows), "passed": 0, "failed": 0, "invalid": 0, "crashes": 0, "hangs": 0}
    for r in rows:
        t["passed" if r["status"] == "pass" else "invalid" if r["status"] == "invalid" else "failed"] += 1
        t["crashes"] += bool(r["crashed"])
        t["hangs"] += bool(r["hung"])
    t["pass_rate"] = round(t["passed"] / t["total"], 3) if t["total"] else None
    return t


def scoreboard(case_results, smoke_results):
    by_cat, by_diff, by_kind = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in case_results:
        by_cat[r["category"]].append(r)
        by_diff[r["difficulty"]].append(r)
    for r in smoke_results:
        by_kind[r["kind"]].append(r)

    def smoke_tally(rows):
        t = tally(rows)
        t["silent_drops"] = sum(1 for r in rows if r["silent"])
        return t

    return {
        "cases": tally(case_results),
        "by_category": {k: tally(v) for k, v in sorted(by_cat.items())},
        # the known difficulties in their order, then any an invalid case names
        "by_difficulty": {str(k): tally(by_diff[k]) for k in [*(d for d in DIFFICULTIES if d in by_diff),
                                                               *sorted((d for d in by_diff if d not in DIFFICULTIES), key=str)]},
        "smoke": smoke_tally(smoke_results),
        "smoke_by_kind": {k: smoke_tally(v) for k, v in sorted(by_kind.items())},
    }


def print_scoreboard(sb):
    def row(name, t, silent=False):
        rate = f"{t['pass_rate']:.0%}" if t["pass_rate"] is not None else "-"
        extra = f" {t['silent_drops']:>6}" if silent else f" {t['invalid']:>7}"
        return (f"  {name:<16} {t['total']:>5} {t['passed']:>5} {t['failed']:>5} {t['crashes']:>6} {t['hangs']:>5}"
                f"{extra} {rate:>6}")

    if sb["cases"]["total"]:
        say("\nscoreboard: cases")
        say(f"  {'category':<16} {'cases':>5} {'pass':>5} {'fail':>5} {'crash':>6} {'hang':>5} {'invalid':>7} {'rate':>6}")
        for name, t in sb["by_category"].items():
            say(row(name, t))
        say(row("all", sb["cases"]))
        say(f"  {'difficulty':<16} {'cases':>5} {'pass':>5} {'fail':>5} {'crash':>6} {'hang':>5} {'invalid':>7} {'rate':>6}")
        for name, t in sb["by_difficulty"].items():
            say(row(name, t))
    if sb["smoke"]["total"]:
        say("\nscoreboard: smoke checks")
        say(f"  {'kind':<16} {'checks':>5} {'pass':>5} {'fail':>5} {'crash':>6} {'hang':>5} {'silent':>6} {'rate':>6}")
        for name, t in sb["smoke_by_kind"].items():
            say(row(name, t, silent=True))
        say(row("all", sb["smoke"], silent=True))


# -- the run ------------------------------------------------------------------------------

def setup_logging(config, data_dir, log_path):
    """weltsuche's log to the run's own file and, as every weltsuche process
    does, to weltsuche.log in the data directory; the console keeps the
    runner's lines only. written by a listener thread, as in app.py."""
    level = str(getattr(config, "LOG_LEVEL", "INFO")).upper()
    fmt = logging.Formatter("%(asctime)s %(process)d %(levelname).1s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    writers = [logging.FileHandler(log_path, encoding="utf-8"),
               logging.FileHandler(Path(data_dir) / "weltsuche.log", encoding="utf-8")]
    for w in writers:
        w.setFormatter(fmt)
    listener = logging.handlers.QueueListener(queue.SimpleQueue(), *writers)
    root = logging.getLogger()
    root.handlers[:] = [logging.handlers.QueueHandler(listener.queue)]
    root.setLevel(level)
    for noisy in ("trafilatura", "htmldate", "charset_normalizer", "mcp"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    listener.start()
    return listener


def git_state():
    def git(*a):
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True, timeout=15, check=False).stdout.strip()
    try:
        return {"commit": git("rev-parse", "--short", "HEAD") or None,
                "dirty": bool(git("status", "--porcelain", "--untracked-files=no"))}
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "dirty": None}


def repeat_command(argv, seed):
    """the command line of this run with its seed, to repeat it exactly."""
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
        elif a == "--seed":
            skip = True
        elif not a.startswith("--seed="):
            out.append(a)
    out += ["--seed", str(seed)]
    quoted = [a if re.fullmatch(r"[\w@%+=:,./\\*-]+", a) else '"' + a.replace('"', '\\"') + '"' for a in out]
    return f"uv run --directory {ROOT} --frozen python evals/run.py " + " ".join(quoted)


def strip_private(node):
    """the results as written: no private keys, among them the parsed
    replies (each call keeps its raw reply text)."""
    if isinstance(node, dict):
        return {k: strip_private(v) for k, v in node.items() if not k.startswith("_")}
    if isinstance(node, list):
        return [strip_private(v) for v in node]
    return node


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def select(cases, args, rng):
    chosen = list(cases)
    if args.category:
        wanted = {c.lower() for c in args.category}
        known = {str(c.get("category", "")).lower() for c in cases}
        for c in sorted(wanted - known):
            say(f"note: no case has the category {c!r} (categories: {', '.join(sorted(known))})")
        chosen = [c for c in chosen if str(c.get("category", "")).lower() in wanted]
    if args.id:
        for pat in args.id:
            if not any(fnmatch.fnmatchcase(str(c.get("id", "")), pat) for c in cases):
                say(f"note: no case id matches {pat!r}")
        chosen = [c for c in chosen if any(fnmatch.fnmatchcase(str(c.get("id", "")), pat) for pat in args.id)]
    if args.difficulty:
        chosen = [c for c in chosen if c.get("difficulty") in args.difficulty]
    if args.sample is not None:
        if args.sample > len(chosen):
            say(f"note: --sample {args.sample}, but only {len(chosen)} cases are selected; running all of them")
        chosen = rng.sample(chosen, min(args.sample, len(chosen)))
    return chosen


async def run_all(args, cases, selected, problems_by_line, seed, argv):
    data_dir = Path(args.data) if args.data else settings.DEFAULT_DATA
    try:
        config, config_path, unknown = settings.load(data_dir)
    except (settings.ConfigError, OSError) as e:
        say(f"weltsuche config: {e}")
        return 2
    started = datetime.now(timezone.utc)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    log_path = None
    listener = None
    if not args.validate:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        log_path = RESULTS_DIR / f"{stamp}.log"
        listener = setup_logging(config, data_dir, log_path)
    rt = Runtime(config, data_dir)
    today = date.today()
    case_results, smoke_results, interrupted = [], [], False
    try:
        await rt.start()
        mcp = build(rt)
        tools = {t.name: t for t in await mcp.list_tools()}
        problems = {}
        for case in selected:
            p = list(problems_by_line.get(case["_line"], []))
            if not p:
                for call in case["calls"]:
                    p += tool_problems(mcp, tools, call, today)
            problems[case["_line"]] = p
        if args.validate:
            bad = 0
            for case in selected:
                p = problems[case["_line"]]
                bad += bool(p)
                say(f"{'ok     ' if not p else 'INVALID'} {case.get('id')}" + "".join(f"\n        {x}" for x in p))
            say(f"\n{len(selected) - bad} of {len(selected)} cases are valid against the live tool schemas "
                f"({', '.join(sorted(tools))})")
            return 1 if bad else 0

        git = git_state()
        say(f"weltsuche {git['commit'] or '?'}{' (uncommitted changes)' if git['dirty'] else ''} · data {data_dir} · "
            f"tools: {', '.join(sorted(tools))}")
        if unknown:
            say(f"note: {config_path} sets keys weltsuche does not know: {', '.join(unknown)}")
        fresh_since = time.time() if args.fresh else None
        smoke_rng = random.Random(f"smoke-{seed}")
        sets = sorted(getattr(config, "ENGINE_SETS", {}))
        plan = smoke_plan(smoke_rng, args.smoke, list(engines_mod.names(config)), sets) if args.smoke else []
        timeout = f"{args.timeout:.0f}s" if args.timeout else f"weltsuche's own bound for each call + {MARGIN_S}s"
        say(f"{len(selected)} case(s), {len(plan)} smoke check(s); per-call timeout {timeout}"
            + ("; cache entries from before this run are ignored (--fresh)" if args.fresh else "") + "\n")
        try:
            for i, case in enumerate(selected, 1):
                p = problems[case["_line"]]
                r = invalid_result(case, p) if p else await run_case(mcp, rt, case, args, today, fresh_since)
                case_results.append(r)
                print_case(i, len(selected), r)
            if plan and selected:
                say("")
            for i, check in enumerate(plan, 1):
                r = await run_smoke(mcp, rt, check, args, fresh_since)
                smoke_results.append(r)
                print_smoke(i, len(plan), r)
        except asyncio.CancelledError:
            # ctrl+c: what ran so far is still scored and written
            interrupted = True
            task = asyncio.current_task()
            if task is not None and hasattr(task, "uncancel"):
                task.uncancel()
            say("\ninterrupted: scoring what ran so far")
    finally:
        try:
            await rt.close()
        except Exception:  # a failed close must not lose the results
            logging.getLogger("weltsuche.evals").exception("closing the runtime failed")

    sb = scoreboard(case_results, smoke_results)
    print_scoreboard(sb)
    reasons = []
    crashes = sb["cases"]["crashes"] + sb["smoke"]["crashes"]
    hangs = sb["cases"]["hangs"] + sb["smoke"]["hangs"]
    if crashes:
        reasons.append(f"{crashes} with a crash (an exception, a reply that is not json, or a weltsuche bug in the reply)")
    if hangs:
        reasons.append(f"{hangs} with a hang (past the timeout)")
    for name, t in (("case", sb["cases"]), ("smoke", sb["smoke"])):
        if t["total"] and t["pass_rate"] < args.min_pass:
            reasons.append(f"{name} pass rate {t['pass_rate']:.0%} is below --min-pass {args.min_pass:.0%}")
    if interrupted:
        reasons.append("interrupted")
    code = 130 if interrupted else 1 if reasons else 0
    finished = datetime.now(timezone.utc)
    payload = {
        "suite": "weltsuche evals", "started": started.isoformat(timespec="seconds"),
        "finished": finished.isoformat(timespec="seconds"), "seed": seed, "argv": argv,
        "repeat": repeat_command(argv, seed), "today": today.isoformat(), "data_dir": str(data_dir),
        "fresh": bool(args.fresh), "timeout_s": args.timeout, "min_pass": args.min_pass, "git": git,
        "cases_file": str(Path(args.cases).resolve()), "cases_in_file": len(cases),
        "selected": [c.get("id") for c in selected], "smoke_requested": args.smoke,
        "interrupted": interrupted, "exit_code": code, "exit_reasons": reasons,
        "scoreboard": sb, "cases": case_results, "smoke": smoke_results,
    }
    out = RESULTS_DIR / f"{stamp}.json"
    write_json(out, strip_private(payload))
    if args.json:
        write_json(args.json, strip_private(payload))
    say(f"\nseed {seed} · repeat: {payload['repeat']}")
    say(f"results: {out}" + (f" and {Path(args.json).resolve()}" if args.json else "") + f" · log: {log_path}")
    say("exit 0: every check held" if code == 0 else f"exit {code}: " + "; ".join(reasons))
    if listener is not None:
        listener.stop()
    return code


def parse_args(argv):
    p = argparse.ArgumentParser(prog="evals/run.py", description=(
        "run weltsuche's verified eval cases and random smoke checks against the real mcp tool layer"))
    p.add_argument("--sample", type=int, metavar="N", help="N random cases of the selection; 0 for smoke checks only")
    p.add_argument("--seed", type=int, metavar="S",
                   help="seed of --sample and --smoke (default: a fresh one from os.urandom, printed)")
    p.add_argument("--category", nargs="+", action="extend", metavar="C", help="only these categories")
    p.add_argument("--id", nargs="+", action="extend", metavar="ID", help="only these case ids (shell patterns: 'files-*')")
    p.add_argument("--difficulty", nargs="+", action="extend", choices=DIFFICULTIES, metavar="D",
                   help="only these difficulties: " + ", ".join(DIFFICULTIES))
    p.add_argument("--smoke", type=int, default=0, metavar="N",
                   help="also N random smoke checks: random engine x language searches, random urls")
    p.add_argument("--data", metavar="DIR", help="weltsuche's data directory (default: data/ in the checkout)")
    p.add_argument("--timeout", type=float, metavar="S",
                   help=f"per-call timeout, seconds (default: weltsuche's own bound for the call + {MARGIN_S})")
    p.add_argument("--min-pass", type=float, default=0.7, metavar="R", help="exit 1 below this pass rate (default 0.7)")
    p.add_argument("--json", metavar="OUT", help="also write the full results to OUT")
    p.add_argument("--cases", default=str(CASES_FILE), metavar="FILE", help="the cases file (default: evals/cases.jsonl)")
    p.add_argument("--fresh", action="store_true", help="ignore cache entries written before this run (nothing is deleted)")
    p.add_argument("--list", action="store_true", help="list the selected cases and exit")
    p.add_argument("--validate", action="store_true",
                   help="check the selected cases against the live tool schemas and exit; no network")
    args = p.parse_args(argv)
    if args.sample is not None and args.sample < 0:
        p.error("--sample must be 0 or more")
    if args.smoke < 0:
        p.error("--smoke must be 0 or more")
    if args.timeout is not None and args.timeout <= 0:
        p.error("--timeout must be more than 0")
    return args


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parse_args(argv)
    seed = args.seed if args.seed is not None else int.from_bytes(os.urandom(4), "big")
    rng = random.Random(seed)

    cases, errors = load_cases(Path(args.cases))
    for e in errors:
        say(e)
    if errors:
        return 2
    seen, problems_by_line = {}, {}
    for case in cases:
        problems_by_line[case["_line"]] = static_problems(case, seen)
        if isinstance(case.get("id"), str):
            seen.setdefault(case["id"], case["_line"])
    selected = select(cases, args, rng)
    sampled = f", {len(selected)} drawn with seed {seed}" if args.sample is not None else ""
    say(f"seed {seed} (repeat with --seed {seed}) · {len(cases)} cases in {Path(args.cases).name}{sampled}")

    if args.list:
        for case in selected:
            tools = "+".join(str(c.get("tool")) for c in case.get("calls") or [] if isinstance(c, dict))
            bad = " INVALID" if problems_by_line.get(case["_line"]) else ""
            say(f"  {case.get('id', '?'):<52} {case.get('category', '?'):<13} {case.get('difficulty', '?'):<8} "
                f"{case.get('lang', '?'):<3} {tools}{bad}")
        if args.smoke:
            # the smoke checks this seed draws: engine names come from weltsuche, nothing is asked
            config, _, _ = settings.load(Path(args.data) if args.data else settings.DEFAULT_DATA)
            plan = smoke_plan(random.Random(f"smoke-{seed}"), args.smoke, list(engines_mod.names(config)),
                              sorted(getattr(config, "ENGINE_SETS", {})))
            for check in plan:
                say(f"  smoke {check['kind']:<10} {check['label']}")
        return 0
    if not selected and not args.smoke and not args.validate:
        say("nothing to run: no case matches the selection, and no --smoke")
        return 2
    try:
        return asyncio.run(run_all(args, cases, selected, problems_by_line, seed, argv))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
