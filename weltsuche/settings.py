"""configuration and where things live.

config.example.py (committed, inside the package) holds every key with
its default and a comment. changed values go in config.py inside the data
directory, which first start creates as a copy of the example with every
setting commented out: a key that is not set there keeps the example's
current default, so an update that adds or changes a default needs no edit.
nothing is read from environment variables.

the data directory holds config.py, state.db, cache/, cookies/ and the log.
as a claude code plugin it is ${CLAUDE_PLUGIN_DATA}, which survives plugin
updates (plugin.json passes it with --data); run from a checkout it defaults to
data/ in the checkout.
"""

import ast
import importlib.util
import math
import os
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

from curl_cffi.requests import BrowserType
from curl_cffi.requests.impersonate import resolve_latest_browser_type

from . import engines, fetch, local_searxng, search, tor

PACKAGE = Path(__file__).resolve().parent
# inside the package so that an installed wheel carries it too
EXAMPLE = PACKAGE / "config.example.py"


class ConfigError(Exception):
    """config.py cannot be loaded; the message names the file and the fault."""


def _keys(path):
    """the upper-case names a config file defines."""
    spec = importlib.util.spec_from_file_location(f"weltsuche_config_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ConfigError(f"{path}: not a python file")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as e:  # any fault in a user's config file is reported as one clear error
        raise ConfigError(f"{path} does not load: {type(e).__name__}: {e}") from e
    return {k: v for k, v in vars(module).items() if k.isupper()}


def _seed(path):
    """config.py as the example with every setting commented out, so that
    every key and its comment are in front of the user and none of them is
    set. a plain copy set every key, and an install then never saw a changed
    default (korean searches never got naver, 2026-10-03)."""
    source = EXAMPLE.read_text(encoding="utf-8")
    lines = source.splitlines(keepends=True)
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) and t.id.isupper() for t in node.targets):
            for i in range(node.lineno - 1, node.end_lineno or node.lineno):
                lines[i] = "# " + lines[i]
    # temp file, then replace: two sessions starting at once, or a kill
    # mid-write, must not leave a cut config.py that fails every later start
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".config-", suffix=".py")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("".join(lines))
    os.replace(tmp, path)


def _fits(value, template):
    """whether `value` has the shape of the example's default `template`:
    the same kind of value, a dict whose values fit its first value, a list
    whose items fit its first item, a tuple of the same length."""
    if isinstance(template, bool) or isinstance(value, bool):
        return isinstance(value, bool) and isinstance(template, bool)
    if isinstance(template, (int, float)):
        return isinstance(value, (int, float))
    if isinstance(template, tuple):
        return isinstance(value, (tuple, list)) and len(value) == len(template) and all(map(_fits, value, template))
    if isinstance(template, list):
        return isinstance(value, (list, tuple)) and (not template or all(_fits(v, template[0]) for v in value))
    if isinstance(template, dict):
        sample = next(iter(template.values()), None)
        return isinstance(value, dict) and all(isinstance(k, str) and (sample is None or _fits(v, sample))
                                               for k, v in value.items())
    return isinstance(value, type(template))


def _faults(own, defaults):
    """(key, fault) for every value of config.py that would fail far from
    its cause: a string where a number belongs failed every search with a
    TypeError (found in review 2026-10-03)."""
    for key, value in own.items():
        if key in defaults and not _fits(value, defaults[key]):
            yield key, f"has the wrong shape; the default is {defaults[key]!r}"
    tables = [("ENGINES_BY_LANG", own.get("ENGINES_BY_LANG")), ("DISCUSSION_ENGINES", own.get("DISCUSSION_ENGINES"))]
    if isinstance(own.get("ENGINE_SETS"), dict):
        tables += [(f"ENGINE_SETS[{name!r}]", table) for name, table in own["ENGINE_SETS"].items()]
    for key, table in tables:
        if isinstance(table, dict) and "*" not in table:
            yield key, 'needs a "*" entry, the fallback for every other language'


def load(data_dir, overrides=None):
    """(config, path of the user's config.py, keys in it that the example
    does not know). creates the data directory and config.py when missing.
    `overrides` ({key: value}, the command line's --set) go over config.py."""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "config.py"
    if not path.exists():
        # app.run logs that it was created once its log is up: logged here,
        # the line went to logging's last-resort handler, which drops INFO (2026-11-24)
        _seed(path)
    defaults, own = _keys(EXAMPLE), _keys(path)
    overrides = overrides or {}
    strange = sorted(overrides.keys() - defaults.keys())
    if strange:
        raise ConfigError(f"--set: {', '.join(strange)} is no setting")
    faults = [f"{key} {fault}" for key, fault in _faults({**own, **overrides}, defaults)]
    config = SimpleNamespace(**{**defaults, **own, **overrides})
    if not faults:
        faults = config_faults(config)
    if faults:
        raise ConfigError(f"{path}: " + "; ".join(faults))
    # the caller reports them: logged here, before app.run sets up its log,
    # the line skipped weltsuche.log and went to a cli command's stderr (2026-11-25)
    unknown = sorted(own.keys() - defaults.keys())
    return config, path, unknown


POSITIVE = ("TIMEOUT_S", "ENGINE_GAP_S", "CACHE_TTL_S", "BREAKER_NETWORK_S", "BREAKER_RATE_LIMIT_S", "BREAKER_BLOCK_S",
            "FETCH_MAX_CHARS", "FETCH_MAX_BYTES", "FETCH_DEADLINE_S", "FETCH_MANY_DEADLINE_S", "SEARCH_ENGINE_DEADLINE_S",
            "TOLL_WAIT_MAX_S", "WARM_UP_EVERY_S", "MEMORY_CAP_MB", "CACHE_MAX_MB", "PAGES_IN_FLIGHT", "PDF_MAX_BYTES",
            "ONION_SEARCH_DEADLINE_S", "CRAWL_DEADLINE_S", "FILES_DEADLINE_S", "MAPS_DEADLINE_S", "PACING_MAX_GAP_S",
            "SUGGEST_ALPHABET_DEADLINE_S", "SUGGEST_ENGINE_DEADLINE_S", "REPO_DEADLINE_S", "REPO_DOWNLOAD_DEADLINE_S",
            "REPO_GREP_DEADLINE_S", "REPO_PDF_DEADLINE_S", "CALL_DEADLINE_S", "BREAKER_MAX_REST_S")
SAFE_SEARCH = ("off", "moderate", "strict")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _profile(name):
    return isinstance(name, str) and resolve_latest_browser_type(name) in {b.value for b in BrowserType}


def config_faults(config):
    """one line for every value the tools cannot run with. load() refuses
    them, and so does a Runtime built on a config from elsewhere: a value out
    of range failed every tool call far from its cause while `check` said
    Ready (found in review 2026-10-30)."""
    faults = [f"{key} must be > 0" for key in POSITIVE if getattr(config, key) <= 0]
    from .corpus import source_faults
    faults.extend(source_faults(config))
    # proc.contain takes whole mb only: 4096.0 passed the shape check and
    # then stopped every command with a ValueError traceback (2026-11-25)
    if isinstance(config.MEMORY_CAP_MB, float):
        faults.append("MEMORY_CAP_MB must be a whole number of mb")
    if config.SITE_GAP_S < 0:
        faults.append("SITE_GAP_S must be >= 0")
    if config.SEARCH_QUEUE_GRACE_S < 0:
        faults.append("SEARCH_QUEUE_GRACE_S must be >= 0")
    if not math.isfinite(config.SEARCH_FAST_GRACE_S) or config.SEARCH_FAST_GRACE_S < 0:
        faults.append("SEARCH_FAST_GRACE_S must be finite and >= 0")
    if type(config.LOCAL_SEARXNG_PORT) is not int or not 0 <= config.LOCAL_SEARXNG_PORT <= 65535:
        faults.append("LOCAL_SEARXNG_PORT must be 0 (off) or a port from 1 to 65535")
    for table in ("ENGINE_SETS", "SITE_ENGINES"):
        for name in getattr(config, table):
            if name.strip().lower() in ("local", "docs", local_searxng.NAME):
                faults.append(f"{table}[{name!r}] uses a reserved search name. rename it in config.py")
    if not isinstance(config.DECOY_STRIKES, int) or config.DECOY_STRIKES < 1:
        faults.append("DECOY_STRIKES must be a whole number >= 1")
    for name, gap in config.ENGINE_GAPS.items():
        if name not in engines.MODULES:
            faults.append(f"ENGINE_GAPS: {name!r} is not a web engine")
        elif gap < 0:
            faults.append(f"ENGINE_GAPS[{name!r}] must be >= 0")
    bad = [n for names in config.DISCUSSION_ENGINES.values() for n in names if n not in engines.MODULES]
    if bad:
        faults.append(f"DISCUSSION_ENGINES: {', '.join(map(repr, dict.fromkeys(bad)))} not an engine")
    # a misspelt engine kept the budget of 1 every unnamed engine gets, unsaid
    for name, budget in config.FILES_ENGINE_BUDGET.items():
        if name not in engines.MODULES:
            faults.append(f"FILES_ENGINE_BUDGET: {name!r} is not a web engine")
        elif budget < 0:
            faults.append(f"FILES_ENGINE_BUDGET[{name!r}] must be >= 0")
    bad = [p for p in [config.IMPERSONATE, *config.IMPERSONATE_FALLBACKS] if not _profile(p)]
    if bad:
        faults.append(f"IMPERSONATE / IMPERSONATE_FALLBACKS: {', '.join(map(repr, bad))} not a browser profile curl_cffi knows")
    bad = [r for r in config.FETCH_RESCUE if r not in fetch.RESCUES]
    if bad:
        faults.append(f"FETCH_RESCUE: {', '.join(map(repr, bad))} not one of {', '.join(fetch.RESCUES)}")
    bad = [s for s in config.SEARCH_ESCALATION if s not in search.ESCALATION]
    if bad:
        faults.append(f"SEARCH_ESCALATION: {', '.join(map(repr, bad))} not one of {', '.join(search.ESCALATION)}")
    # a step named twice ran twice: the deep set asked again, the same page rendered again (review 2026-11-27)
    twice = [s for s in dict.fromkeys(config.SEARCH_ESCALATION) if config.SEARCH_ESCALATION.count(s) > 1]
    if twice:
        faults.append(f"SEARCH_ESCALATION: {', '.join(map(repr, twice))} named more than once; each step runs once")
    # an entry storage_state compares whole: a relative one or a number named no file it could match
    bad = [f for f in config.LOGIN_FILES if not (isinstance(f, str) and os.path.isabs(os.path.expanduser(f)))]
    if bad:
        faults.append(f"LOGIN_FILES: {', '.join(map(repr, bad))} not a full path of a file")
    if not isinstance(config.SEARXNG_MAX_INSTANCES, int) or config.SEARXNG_MAX_INSTANCES < 1:
        faults.append("SEARXNG_MAX_INSTANCES must be a whole number >= 1")
    # a count of searches: 2.5 would ease after the third, unsaid
    for key in ("PACING_EASE_AFTER", "PACING_SETTLE_AFTER"):
        if not isinstance(getattr(config, key), int) or getattr(config, key) < 1:
            faults.append(f"{key} must be a whole number >= 1")
    # aria2c refuses more than 16 connections to one server and stops at the start
    if not isinstance(config.DOWNLOAD_CONNECTIONS, int) or not 1 <= config.DOWNLOAD_CONNECTIONS <= 16:
        faults.append("DOWNLOAD_CONNECTIONS must be a whole number from 1 to 16")
    # aria2c takes whole numbers for these (--bt-stop-timeout=600.5 is refused)
    for key in ("DOWNLOAD_MAX_MB", "DOWNLOAD_KEEP_FREE_MB", "DOWNLOAD_UPLOAD_KBPS", "DOWNLOAD_STALL_S"):
        if not isinstance(getattr(config, key), int) or getattr(config, key) < 0:
            faults.append(f"{key} must be a whole number >= 0")
    if not isinstance(config.DISK_KEEP_FREE_MB, int) or config.DISK_KEEP_FREE_MB < 0:
        faults.append("DISK_KEEP_FREE_MB must be a whole number >= 0")
    if config.DOWNLOAD_SEED_RATIO < 0:
        faults.append("DOWNLOAD_SEED_RATIO must be 0 or more")
    if not all(isinstance(a, str) and a for a in config.ARIA2_COMMAND):
        faults.append("ARIA2_COMMAND takes a list of strings, the program first")
    for key in ("BROWSE_SESSIONS", "BROWSE_TABS", "BROWSE_SNAPSHOT_CHARS"):
        if not isinstance(getattr(config, key), int) or getattr(config, key) < 1:
            faults.append(f"{key} must be a whole number >= 1")
    for key in ("BROWSE_IDLE_S", "BROWSE_ACTION_S", "BROWSE_NAV_S"):
        if getattr(config, key) <= 0:
            faults.append(f"{key} must be more than 0")
    if tor.setup_fault(config.TOR):
        faults.append(tor.setup_fault(config.TOR))
    if config.SAFE_SEARCH not in SAFE_SEARCH:
        faults.append(f"SAFE_SEARCH is {config.SAFE_SEARCH!r}; it takes {', '.join(SAFE_SEARCH)}")
    # "verbose" stopped the start with a traceback in logging.basicConfig (review 2026-11-25)
    if str(config.LOG_LEVEL).upper() not in LOG_LEVELS:
        faults.append(f"LOG_LEVEL is {config.LOG_LEVEL!r}; it takes {', '.join(LOG_LEVELS)}")
    # "" searched https://.wikipedia.org, "english" searched as "eng" (review 2026-11-25)
    if not re.fullmatch(r"[a-z]{2,3}", config.DEFAULT_LANG):
        faults.append(f"DEFAULT_LANG is {config.DEFAULT_LANG!r}; it takes a lowercase language code like \"en\" or \"de\"")
    return faults
