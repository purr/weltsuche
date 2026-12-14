"""the command line, and the mcp server's entry point.

    python -m weltsuche serve                 the mcp server over stdio (what claude code starts)
    python -m weltsuche search WORDS...       one search, results as text
    python -m weltsuche fetch URL             one page, text as it would reach the model
    python -m weltsuche call TOOL '{...}'     one mcp tool with json arguments, its reply as a model gets it
    python -m weltsuche status                engines resting, cache size, tor, where the data lives
    python -m weltsuche check                 prove the install works, change no setting
    python -m weltsuche drift                 what searxng and 4get changed in the engines weltsuche shares with them

run from a checkout with `uv run python -m weltsuche ...`; uv builds the
environment on first use. `--data DIR` picks the data directory (the plugin
passes ${CLAUDE_PLUGIN_DATA}); `--debug` logs everything, and to stderr too
(without it only `serve` writes log lines to stderr).
"""

import argparse
import asyncio
import json
import logging
import logging.handlers
import os
import queue
import sys
from pathlib import Path

from mcp.server.fastmcp.exceptions import ToolError

from . import boot, drift, engines, ocr, proc, settings, state, ui
from .engines import github
from .fetch import fetch
from .runtime import Runtime
from .search import search
from .server import build, log_moved, open_log, serve

log = logging.getLogger("weltsuche.app")

# onnxruntime is not here: it has no build for macos on intel, where the ocr
# line of `check` says so instead of failing the install
REQUIRED = ("mcp", "curl_cffi", "trafilatura", "selectolax", "pypdf", "charset_normalizer", "pydantic", "pypdfium2",
            "rapidocr", "PIL", "numpy", "olefile", "xlrd")

# exit codes: 0 fine, 1 a check or a command failed, 2 the command line or
# the config file is wrong (argparse exits 2 for usage errors itself)
OK, FAILED, CONFIG = 0, 1, 2

# claude code keeps only the startup lines of an mcp server's stderr, so a
# failure mid-session used to leave nothing but a breaker's one-line reason
# (the startpage toll failures of 2026-09 could not be traced). every process
# appends to weltsuche.log in the data directory too; the writer that sees
# it pass this size renames it to weltsuche.log.1 (SharedLog).
LOG_ROTATE_BYTES = 5_000_000
# windows: another process holds the file without FILE_SHARE_DELETE
_ERROR_SHARING_VIOLATION = 32


def _param(text):
    """NAME=VALUE as (name, value); anything else stops the command, where it
    was dropped without a word."""
    name, sep, value = text.partition("=")
    if not sep or not name.strip():
        raise argparse.ArgumentTypeError(f"{text!r} is not NAME=VALUE")
    return name.strip(), value


def _setting(text):
    """KEY=VALUE as (key, value), the value read as json (true, 3, "x") and
    else kept as text; settings.load checks its shape against the default."""
    key, sep, value = text.partition("=")
    if not sep or not key.strip():
        raise argparse.ArgumentTypeError(f"{text!r} is not KEY=VALUE")
    try:
        return key.strip(), json.loads(value)
    except ValueError:
        return key.strip(), value


def _arguments(text):
    """a tool's arguments: one json object, as an mcp client sends them."""
    try:
        value = json.loads(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"not json: {e}") from None
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("the arguments must be a json object, {...}")
    return value


def _parser():
    p = argparse.ArgumentParser(prog="weltsuche", description="multilingual web search and page reading, as an mcp server for claude code")
    p.add_argument("--data", metavar="DIR", help=f"data directory: config.py, state, cache, cookies, ocr models, log (default: {boot.DEFAULT_DATA})")
    p.add_argument("--debug", action="store_true", help="log everything, and to stderr too")
    p.add_argument("--set", action="append", default=[], type=_setting, metavar="KEY=VALUE",
                   help="a setting of config.py for this run, over the file (repeatable)")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")
    sub.add_parser("serve", help="run the mcp server over stdio (claude code starts this)")
    s = sub.add_parser("search", help="one search, results as text")
    s.add_argument("words", nargs="+", help="the query, in the language of --lang")
    s.add_argument("--lang", help="iso 639-1 language, or a tag like zh-TW")
    s.add_argument("--region", help="iso 3166-1 alpha-2 country")
    s.add_argument("--engines", help="comma-separated engine names")
    s.add_argument("--max", type=int, help="merged results to show")
    s.add_argument("--param", action="append", default=[], type=_param, metavar="NAME=VALUE",
                   help="a filter for the engines that take one, e.g. price_max=300 (repeatable)")
    f = sub.add_parser("fetch", help="one page, its text as the model would get it")
    f.add_argument("url")
    f.add_argument("--lang", help="accept-language, and a youtube transcript's language")
    f.add_argument("--max-chars", type=int, help="characters to show")
    f.add_argument("--offset", type=int, default=0, help="where in the text to start")
    f.add_argument("--raw", action="store_true", help="the html source instead of the text")
    f.add_argument("--focus", help="only the passages that mention these words")
    c = sub.add_parser("call", help="one mcp tool with its json arguments, its reply exactly as a model gets it")
    c.add_argument("tool", help="the tool's name, as the mcp server lists it (search, fetch, links, ...)")
    c.add_argument("arguments", nargs="?", default="{}", type=_arguments,
                   help="the arguments as one json object, e.g. '{\"query\": \"uv workspaces\"}'")
    sub.add_parser("status", help="engines resting, cache size, where the data lives")
    sub.add_parser("check", help="prove the install works, change no setting")
    sub.add_parser("drift", help="what searxng and 4get changed in the engines weltsuche shares with them since the "
                                 "last look (one api request each); read before debugging a parser")
    return p


def _utf8_streams():
    """utf-8 on stdout and stderr: a cp1252 windows console raises on the
    first chinese or cyrillic character, from inside a logging call."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


# rotated only at start and only if no other server held the file: with overlapping servers it never ran (2026-12-10)
class SharedLog(logging.FileHandler):
    """weltsuche.log, which every running weltsuche process appends to. the
    writer whose file passes LOG_ROTATE_BYTES renames it to weltsuche.log.1
    under a lock; every other writer sees at its next record that the name
    points at a new file, and opens that."""

    blocked = False  # the last rotation failed; warned once, every record tries again

    def _open(self):
        return open_log(self.baseFilename)

    def emit(self, record):
        try:
            if self.stream is not None and (log_moved(self.stream, self.baseFilename) or self._rotated()):
                # a close that fails (a full disk) left the closed stream here, and the next fstat raised (2026-12-11)
                stream, self.stream = self.stream, None  # FileHandler.emit opens the file the name points at now
                stream.close()
        except OSError:
            self.handleError(record)
        super().emit(record)

    def _rotated(self):
        """true when this writer's file passed LOG_ROTATE_BYTES and is now
        weltsuche.log.1, renamed by this writer or by another."""
        if os.fstat(self.stream.fileno()).st_size < LOG_ROTATE_BYTES:
            return False
        path, backup = self.baseFilename, self.baseFilename + ".1"
        try:
            with state.file_lock(path):
                if log_moved(self.stream, path):
                    return True  # another writer rotated it while this one waited for the lock
                try:
                    os.replace(path, backup)
                except PermissionError as e:
                    # windows refuses to replace a backup that another server still writes to, but deletes it (it
                    # shares delete, server.open_log); a writer without that share on the log itself keeps both
                    if getattr(e, "winerror", None) == _ERROR_SHARING_VIOLATION or not os.path.exists(backup):
                        raise
                    os.remove(backup)
                    os.replace(path, backup)
        except OSError as e:
            if not self.blocked:
                log.warning("log: could not rotate %s, trying again at each record: %s", path, e)
            self.blocked = True
            return False
        self.blocked = False
        return True


def _setup_logging(config, debug, data_dir, to_stderr):
    """logs to weltsuche.log, and to stderr when `to_stderr`, written by a
    listener thread: a log call on the event loop only queues the record,
    and the file and the pipe are written off the loop. returns the
    listener, which `run` stops, and so flushes, on the way out."""
    level = "DEBUG" if debug else str(config.LOG_LEVEL).upper()
    formatter = logging.Formatter("%(asctime)s %(process)d %(levelname).1s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    writers = [SharedLog(data_dir / "weltsuche.log"), *([logging.StreamHandler(sys.stderr)] if to_stderr else [])]
    for writer in writers:
        writer.setFormatter(formatter)
    listener = logging.handlers.QueueListener(queue.SimpleQueue(), *writers)
    enqueue = logging.handlers.QueueHandler(listener.queue)
    # the queue handler formats a record before queueing it, and basicConfig
    # gives a handler without a formatter its "LEVEL:name:message" one: every
    # line carried its level and name twice (seen 2026-11-24)
    enqueue.setFormatter(logging.Formatter("%(message)s"))
    logging.basicConfig(handlers=[enqueue], level=level)
    for noisy in ("trafilatura", "htmldate", "charset_normalizer", "mcp"):
        logging.getLogger(noisy).setLevel(logging.ERROR if level != "DEBUG" else logging.INFO)
    listener.start()
    return listener


def _engine_problems(config):
    """(key, fault) for every engine name the config uses that does not
    exist, and for set or site engine entries of the wrong shape."""
    problems = []
    modules = engines.MODULES
    known = set(engines.names(config))
    for name, value in config.SITE_ENGINES.items():
        key = f"SITE_ENGINES[{name!r}]"
        carrier, domains = engines.site_engine(value)
        if name in modules:
            problems.append((key, "shadows the engine of the same name"))
        if carrier not in modules:
            problems.append((key, f"carrier {carrier!r} is not a web engine: {', '.join(sorted(modules))}"))
        if not domains:
            problems.append((key, "names no domain"))
        for domain in domains:
            if not domain or "/" in domain or " " in domain:
                problems.append((key, f"{domain!r} is not a bare domain"))
    groups = [("ENGINES_BY_LANG", config.ENGINES_BY_LANG)]
    for set_name, by_lang in config.ENGINE_SETS.items():
        if set_name in known:
            problems.append((f"ENGINE_SETS[{set_name!r}]", "has the name of an engine"))
        groups.append((f"ENGINE_SETS[{set_name!r}]", by_lang))
    for key, by_lang in groups:
        if "*" not in by_lang:
            problems.append((key, 'needs a "*" fallback entry'))
        for lang, names in by_lang.items():
            bad = [n for n in names if n not in known]
            if bad:
                problems.append((f"{key}[{lang!r}]", f"unknown engine(s): {', '.join(bad)}"))
    if config.GITHUB_AUTH not in ("gh", "none"):
        problems.append(("GITHUB_AUTH", f'{config.GITHUB_AUTH!r} is neither "gh" nor "none"'))
    return problems


def check(config, config_path, unknown, data_dir):
    """every requirement importable, the config sound, every configured
    engine known, the data directory writable. one line per check."""
    problems = []
    for name in REQUIRED:
        try:
            mod = __import__(name)
            ui.ok(name, getattr(mod, "__version__", "installed"))
        except ImportError as e:
            problems.append((name, f"not importable: {e}"))

    if unknown:
        problems.append(("config", f"{config_path} sets keys weltsuche does not know: {', '.join(unknown)}"))
    else:
        ui.ok("config", str(config_path))

    problems += _engine_problems(config)
    ui.ok("engines", ", ".join(sorted(engines.names(config))))
    if config.GITHUB_AUTH == "gh":
        signed_in = bool(asyncio.run(github.read_gh_token()))
        (ui.ok if signed_in else ui.warn)("github", "signed in through the gh cli" if signed_in else
                                          "gh cli missing or not logged in: anonymous, no github_code (gh auth login)")

    try:
        ui.ok("ocr", ocr.status())
    except ocr.OcrError as e:
        # scans and images go unread, everything else works: a warning, not a failed install
        ui.warn("ocr", str(e))

    # the faults load() and Runtime refuse, also for a config that did not come through load()
    problems += [("config", fault) for fault in settings.config_faults(config)]
    # check itself runs uncapped, so the line also says what a command gets
    ui.info("memory cap", f"MEMORY_CAP_MB {config.MEMORY_CAP_MB} for every other command; this check: {proc.describe()}")

    try:
        probe = data_dir / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        ui.ok("data", str(data_dir))
    except OSError as e:
        problems.append(("data", f"{data_dir} is not writable: {e}"))

    ui.ok("python", f"{sys.version.split()[0]} at {sys.executable}")
    for label, detail in problems:
        ui.fail(label, detail)
    ui.write("\n")
    if problems:
        ui.fail("Not ready", f"{len(problems)} problem(s)")
        return FAILED
    ui.ok("Ready", "every check passed")
    return OK


def _print_search(res):
    ui.info("query", f"{res.query!r} lang={res.lang} region={res.region}")
    for s in res.engines:
        line = f"{s.count} hits" + (" (cached)" if s.cached else "") + (f" — {s.note}" if s.note else "")
        (ui.ok if s.ok and s.count else ui.warn)(s.engine, line)
    ui.write("\n")
    for rank, r in enumerate(res.results, 1):
        # a paper's doi, which a hit carries since 2026-11-28, was in the json reply only
        doi = f"  doi:{r.doi}" if r.doi else ""
        ui.write(f"{rank:>2}. {r.title}\n    {r.url}{doi}\n    [{', '.join(r.engines)}] {r.snippet[:220]}\n")
    ui.write("\n")
    ui.info("summary", res.summary)


# a report line's kind, as ui prints it (drift.Report)
_LINES = {"ok": ui.ok, "info": ui.info, "warn": ui.warn, "fail": ui.fail}


def _print_page(page):
    for key in ("url", "via", "status", "kind", "title", "author", "date", "sitename", "description",
                "chars_total", "chars_returned", "next_offset", "error"):
        value = getattr(page, key)
        if value not in (None, "", 0) or key in ("status", "chars_total"):
            (ui.fail if key == "error" else ui.info)(key, str(value))
    for note in page.notes:
        ui.info("note", note)
    for failure in page.tried:
        ui.warn("tried", failure)
    ui.write("\n" + page.text + "\n")


async def _command(args, config, data_dir):
    rt = Runtime(config, data_dir)
    await rt.start()
    try:
        if args.command == "serve":
            await serve(rt)
            return OK
        if args.command == "search":
            engines_arg = [e for e in args.engines.split(",") if e] if args.engines else None
            params = dict(args.param)
            _print_search(await search(rt, " ".join(args.words), args.lang, args.region, engines_arg, args.max, params))
            return OK
        if args.command == "fetch":
            page = await fetch(rt, args.url, args.lang, args.max_chars, args.offset, args.raw, args.focus)
            _print_page(page)
            return FAILED if page.error else OK
        if args.command == "call":
            # through the server's own call_tool, so the arguments meet the same checks as a model's
            try:
                out = await build(rt).call_tool(args.tool, args.arguments)
            except ToolError as e:
                sys.stderr.write(f"weltsuche: call {args.tool}: {e}\n")
                return FAILED
            blocks = out[0] if isinstance(out, tuple) else out
            text = "\n".join(t for b in blocks if (t := getattr(b, "text", None)) is not None)
            ui.write(text + "\n")
            # a refused argument or a failed tool is a reply with an error at
            # its top, which exited 0 like an answer (review 2026-11-25)
            return FAILED if _top_error(text) else OK
        if args.command == "drift":
            report = await drift.watch(rt, data_dir)
            for kind, label, detail in report.lines:
                _LINES[kind](label, detail)
            return FAILED if report.failed else OK
        # status
        ui.info("data", str(data_dir))
        ui.info("engines", ", ".join(engines.names(config)))
        ui.info("engine sets", ", ".join(config.ENGINE_SETS))
        for name, b in (await rt.engine_breakers()).items():
            (ui.warn if b.open else ui.ok)(name, f"resting {b.seconds_left}s: {b.reason}" if b.open else f"ok, last request {b.last_request_ago_s}s ago")
        for name, pace in (await rt.breakers.paces()).items():
            ui.warn(f"{name} paced", f"searches {pace.gap_s:.0f}s apart (at least {pace.learned_s:.0f}s for now), up "
                                     f"from {pace.floor_s:.0f}s after "
                                     f"{engines.strikes(pace.strikes)} ({pace.streak} searches since); last: "
                                     f"{pace.reason}")
        c = await rt.cache.stats()
        ui.info("cache", f"{c['files']} entries, {c['bytes'] / 1e6:.1f} MB")
        ui.info("tor", await rt.onion.status())
        return OK
    finally:
        if args.command != "serve":
            await rt.close()


def _top_error(text):
    """the error a tool's json reply carries at its top level, or ""."""
    try:
        reply = json.loads(text)
    except ValueError:
        return ""
    return (reply.get("error") or "") if isinstance(reply, dict) else ""


def run(argv=None):
    # numpy's openblas reserves buffers for a thread per cpu as it loads: private memory 8 -> 499 MB with 16 cpus,
    # 8 -> 17 MB with one thread (measured 2026-12-08), and weltsuche's numpy work is ocr's small arrays. with 10 to
    # 16 servers alive a machine ran out of commit (2026-12-03). set before anything imports numpy; workers inherit it
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    args = _parser().parse_args(argv)
    _utf8_streams()
    data_dir = Path(args.data) if args.data else boot.DEFAULT_DATA
    first_start = not (data_dir / "config.py").exists()
    try:
        config, config_path, unknown = settings.load(data_dir, dict(args.set))
    except (settings.ConfigError, OSError) as e:
        sys.stderr.write(f"weltsuche: {e}\n")
        return CONFIG
    # a command's stdout is its reply; its log lines on stderr landed in the
    # same output for a model that ran it in a shell, which took them for
    # part of the reply (weak-model trial 2026-10-30). the server keeps
    # stderr (its client shows the startup lines), --debug brings it back
    listener = _setup_logging(config, args.debug, data_dir, to_stderr=args.command == "serve" or args.debug)
    if first_start:
        log.info("settings: first start, created %s with every setting commented out; the defaults work as they are",
                 config_path)
    if unknown:
        log.warning("settings: %s sets keys weltsuche does not know: %s", config_path, ", ".join(unknown))
    # the recognizers that download on first use are kept with the rest of the data
    ocr.use_folder(data_dir / "ocr")
    try:
        if args.command == "check":
            return check(config, config_path, unknown, data_dir)
        try:
            proc.contain(config.MEMORY_CAP_MB)
            log.info("memory: %s", proc.describe())
        except OSError as e:
            log.warning("memory: no cap of %d mb on this process (%s); c code that runs away can take the "
                        "machine's memory", config.MEMORY_CAP_MB, e)
        return asyncio.run(_command(args, config, data_dir))
    except KeyboardInterrupt:
        return OK
    finally:
        listener.stop()
