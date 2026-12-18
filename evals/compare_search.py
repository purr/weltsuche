"""Compare ranked search results over MCP stdio. Without --live, print the cases and exit."""

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from contextlib import AsyncExitStack
from pathlib import Path
from statistics import median
from urllib.parse import parse_qsl, unquote_to_bytes, urlsplit


HERE = Path(__file__).resolve().parent
SERVERS = ("weltsuche", "sharp-search")
LIMIT = 5
IDS = (
    "science-pile-dataset-size",
    "dev-gh-pydantic-recursive-guard",
    "general-de-geg-2023-bgbl",
    "general-zh-wch-ch340k-spec",
    "social-hn-dropbox-curlftpfs",
    "files-mpu6050-register-map",
    "general-ru-kommersant-ssj100-2008",
    "social-hatena-hoikuen-ochita",
)


def cases():
    lines = (HERE / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    by_id = {c["id"]: c for c in map(json.loads, filter(str.strip, lines))}
    return [{"id": key, "query": by_id[key]["calls"][0]["args"]["queries"][0]["query"],
             "expected": by_id[key]["evidence_url"]} for key in IDS]


def url_key(url):
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username is not None:
        raise ValueError("invalid result URL")
    port = None if p.port == (443 if p.scheme == "https" else 80) else p.port
    # an encoded slash belongs to the segment that contains it.
    path = tuple(unquote_to_bytes(part) for part in p.path.rstrip("/").split("/"))
    return p.hostname.removeprefix("www."), port, path, sorted(parse_qsl(p.query, keep_blank_values=True))


def ranked_urls(server, text):
    if server == "weltsuche":
        answer = json.loads(text)
        if answer.get("error"):
            raise ValueError("tool error")
        search, = answer["searches"]
        rows = search["results"]
        if not rows and search.get("engines") and not any(e["ok"] for e in search["engines"]):
            raise ValueError("all engines failed")
        return [r["url"] for r in rows[:LIMIT]]

    # sharp-search prints optional answer boxes, then numbered titles with a URL on the next line.
    if text.startswith("No results found. Engines that failed:"):
        raise ValueError("engine failures")
    if not text.strip():
        raise ValueError("malformed results")
    lines = text.splitlines()
    urls = []
    # A numbered answer box can precede the list. Require a real first result after it.
    first = next((i for i, line in enumerate(lines[:-1]) if re.match(r"^1\.[ \t]+\S", line)
                  and re.fullmatch(r"[ \t]+https?://\S+[ \t]*", lines[i + 1])), -1)
    for i, line in enumerate(lines):
        item = re.match(r"^(\d+)\.(?:[ \t]+|$)(.*)$", line)
        if not item:
            continue
        if i < first and not re.match(r"(?:[ \t]+\S|https?://)", lines[i + 1]):
            continue
        if int(item[1]) != len(urls) + 1 or not item[2].strip() or i + 1 == len(lines):
            raise ValueError("invalid rank or missing result")
        link = re.fullmatch(r"[ \t]+(https?://\S+)[ \t]*", lines[i + 1])
        if not link:
            raise ValueError("malformed result URL")
        urls.append(link[1])
        if len(urls) == LIMIT:
            break
    return urls


async def measure(client, server, case, timeout):
    query = case["query"]
    args = ({"queries": [{"query": query, "max_results": LIMIT}], "read": 0}
            if server == "weltsuche" else {"query": query, "limit": LIMIT})
    started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout):
            reply = await client.call_tool("search", args)
    except TimeoutError:
        status = "timeout"
    except Exception:  # noqa: BLE001 - keep the other measurements after an MCP transport failure
        status = "error"
    else:
        status = "error" if reply.isError else "ok"
    row = {"status": status, "seconds": round(time.perf_counter() - started, 4), "rank": None}
    if status == "ok":
        try:
            text = "\n".join(b.text for b in reply.content if b.type == "text")
            urls = [url_key(u) for u in ranked_urls(server, text)]
            expected = url_key(case["expected"])
            row["count"] = len(urls)
            row["status"] = "hit" if expected in urls else "miss" if urls else "empty"
            row["rank"] = urls.index(expected) + 1 if expected in urls else None
        except (ValueError, KeyError, TypeError, AttributeError):
            row["status"] = "error"
    return row


async def compare(clients, selection, timeout, reverse=False):
    rows = []
    for i, case in enumerate(selection):
        order = SERVERS[::-1] if (i + reverse) % 2 else SERVERS
        row = {**case, "first": order[0]}
        for server in order:
            row[server] = await measure(clients[server], server, case, timeout)
        rows.append(row)

    paired = [r for r in rows if all(r[s]["status"] in ("hit", "miss") for s in SERVERS)]
    summary = {}
    for server in SERVERS:
        counts = {k: sum(r[server]["status"] == k for r in rows) for k in ("hit", "miss", "empty", "error", "timeout")}
        timings = [r[server]["seconds"] for r in paired]
        summary[server] = {**counts, "paired_median_s": median(timings) if timings else None}
    return {"limit": LIMIT, "timeout_s": timeout, "paired": len(paired), "summary": summary, "rows": rows}


async def live(args, selection):
    with open(os.devnull, "w") as quiet:
        return await _sessions(args, selection, quiet)


async def _sessions(args, selection, quiet):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async with AsyncExitStack() as stack:
        data = stack.enter_context(tempfile.TemporaryDirectory())
        commands = {"weltsuche": [sys.executable, "-B", "-m", "weltsuche", "--data", data, "serve"],
                    "sharp-search": args.sharp_search}
        clients, versions = {}, {}
        for name, argv in commands.items():
            params = StdioServerParameters(command=argv[0], args=argv[1:], cwd=HERE.parent)
            async with asyncio.timeout(args.timeout):
                streams = await stack.enter_async_context(stdio_client(params, errlog=quiet))
                client = await stack.enter_async_context(ClientSession(*streams))
                init = await client.initialize()
                versions[name] = init.serverInfo.version
                tools = await client.list_tools()
                if not any(t.name == "search" for t in tools.tools):
                    raise ValueError("search tool missing")
            clients[name] = client
        report = await compare(clients, selection, args.timeout, args.reverse)
        return {"versions": versions, **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="start both servers and send the queries")
    parser.add_argument("--reverse", action="store_true", help="swap which server searches first for each case")
    parser.add_argument("--timeout", type=int, default=120, help="seconds per startup or search")
    parser.add_argument("--sharp-search", nargs=argparse.REMAINDER, help="last option, followed by the stdio command and args")
    args = parser.parse_args(argv)
    if args.timeout <= 0 or args.live != bool(args.sharp_search):
        parser.error("use a positive timeout and supply --live and --sharp-search COMMAND together")
    selection = cases()
    if not args.live:
        print(json.dumps(selection, indent=2))
        return 0
    try:
        report = asyncio.run(live(args, selection))
    except Exception as e:  # noqa: BLE001 - child errors can include private arguments and paths
        print(f"MCP session failed ({type(e).__name__}). Check both stdio commands.", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return int(any(s["error"] or s["timeout"] for s in report["summary"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
