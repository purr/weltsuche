"""json read from a server and fitted to a reply: parsed past anti-hijacking
prefixes and jsonp, lone surrogates scrubbed, a json_path picked out, and a
value too big for its reply trimmed with every cut marked by the json_path
that reads on. http_request and fetch share it."""

import json
import re
from array import array
from functools import partial
from itertools import accumulate, takewhile
from operator import lt

# read() refuses json nested deeper than this. json's own reader recurses on
# the c stack and stops where the stack ends: 100,000 levels raised
# RecursionError on windows (about 16,900 fit, measured) and parsed on linux,
# where the refusal callers relied on never came (ci on linux, 2026-12-01).
# python 3.13's reader stops at its recursion limit (1,000 frames, less what
# the caller holds), so the bound sits below it: the same answer on 3.13 and
# 3.14, windows and linux (ci on python 3.13, 2026-12-01)
JSON_READ_MAX_DEPTH = 900
# the json shown stops at this depth, the cut marked with its json_path.
# pydantic does not serialize a reply nested past about 99 levels (measured
# 2026-11-24): the whole answer was lost to "Circular reference detected",
# and a reddit thread nests some five levels per reply
JSON_MAX_DEPTH = 40
# a json_path hint longer than this is left out of a cut's marker
PATH_HINT_CHARS = 300
MAX_JSON_PATH = 2000
# how much of a key or a caller's text an error message echoes
NAME_CHARS = 100
ECHO_CHARS = 200

# anti-hijacking prefixes some apis put before their json (google's )]}',
# facebook's for (;;);), and a jsonp callback around it
XSSI = re.compile(r"\s*(?:\)\]\}'?,?|for\s*\(\s*;\s*;\s*\)\s*;|while\s*\(\s*1\s*\)\s*;|&&&START&&&)")
_JSONP = re.compile(r"\s*(?:/\*\*/\s*)?[A-Za-z_$][\w$.]*\s*\((.*)\)\s*;?\s*$", re.S)
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
# json_path: a.b[0], a[2:5], a[*].b, a["odd key"]
_STEP = re.compile(r"""
    \[\*\] | \.?\*(?=[.\[]|$)
  | \[\s*(?P<index>-?\d+)\s*\]
  | \[\s*(?P<start>-?\d*)\s*:\s*(?P<stop>-?\d*)\s*\]
  | \[\s*(?P<q>["'])(?P<quoted>(?:\\.|(?!(?P=q)).)*)(?P=q)\s*\]
  | \.?(?P<key>[^.\[\]\s"']+)
""", re.X)
# json trimming, from light to hard: (list items, string characters, object
# keys) kept at each step; the first that fits max_chars is the answer
_LEVELS = ((200, 4000, 400), (60, 1000, 150), (25, 400, 80), (12, 200, 40), (6, 120, 25), (3, 80, 15),
           (2, 50, 10), (1, 30, 6))
_UNCUT = 10 ** 12

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")
_SURROGATE_ESCAPE = re.compile(r"\\u[dD][89a-fA-F][0-9a-fA-F]{2}")

_NOT_QUOTE_OR_BRACKET = bytes(b for b in range(256) if b not in b'"[]{}')
_BRACKET_STEP = bytes.maketrans(b"[{]}", b"\x01\x01\xff\xff")  # read as signed bytes: +1, -1
_DECODER = json.JSONDecoder()


class PathError(ValueError):
    """json_path is unreadable, or names nothing in this value; the message
    says what is there."""


class TooDeep(ValueError):
    """json nested deeper than JSON_READ_MAX_DEPTH, refused before parsing."""


def _check_depth(text, start=0):
    """TooDeep when the json value at `start` opens more than
    JSON_READ_MAX_DEPTH brackets at once (brackets in strings not counted)."""
    if text.count("[", start) + text.count("{", start) <= JSON_READ_MAX_DEPTH:
        return
    # bytes operations only: a regex over the strings took 1.3 s on a 15 mb
    # answer json.loads reads in 0.5 s, these 0.5 s (measured 2026-12-01).
    # escape pairs go first (a run of backslashes pairs from the left, as
    # replace does), then all but quotes and brackets, then the pieces
    # between quotes that are strings (an unclosed one runs to the end)
    raw = text[start:].encode("utf-8", "surrogatepass").replace(b"\\\\", b"").replace(b'\\"', b"")
    outside = b"".join(raw.translate(None, _NOT_QUOTE_OR_BRACKET).split(b'"')[::2])
    steps = array("b", outside.translate(_BRACKET_STEP))
    if max(takewhile(partial(lt, 0), accumulate(steps)), default=0) > JSON_READ_MAX_DEPTH:
        raise TooDeep(f"nested deeper than python's json reader goes (more than {JSON_READ_MAX_DEPTH:,} levels)")


def read(text, **kw):
    """json.loads for text or bytes from outside: json nested deeper than
    JSON_READ_MAX_DEPTH is a TooDeep (a ValueError), on every platform."""
    if isinstance(text, (bytes, bytearray)):
        text = text.decode(json.detect_encoding(text), "surrogatepass")  # as json.loads decodes bytes
    _check_depth(text)
    try:
        return json.loads(text, **kw)
    except RecursionError as e:
        # a caller deep in its own stack leaves python 3.13's reader less than the bound
        raise TooDeep(f"nested deeper than python's json reader goes ({e})") from e


def raw_read(text, start, decoder=None):
    """(value, end) of the json value at `start` in `text`, as raw_decode
    gives them; TooDeep as read() raises it."""
    _check_depth(text, start)
    try:
        return (decoder or _DECODER).raw_decode(text, start)
    except RecursionError as e:
        raise TooDeep(f"nested deeper than python's json reader goes ({e})") from e


def clip(value, n=ECHO_CHARS):
    """`value` as text of at most n characters, the cut said: an argument
    echoed in an error, a name or a url a server sent."""
    text = str(value)
    return text if len(text) <= n else f"{text[:n]}…(+{len(text) - n:,} chars)"


def scrub(value):
    """`value` with every lone surrogate in its strings and keys as U+FFFD,
    in place where it can be. json.loads keeps "\\ud800" as a lone
    surrogate, which utf-8 cannot write: pydantic refused the whole reply
    (2026-11-24), and json from javascript that cut an emoji's pair in half
    carries them. iterative, as the structures can be deep."""
    if isinstance(value, str):
        return _LONE_SURROGATE.sub("\ufffd", value)
    root = [value]
    stack = [(root, 0)]
    while stack:
        parent, key = stack.pop()
        v = parent[key]
        if isinstance(v, str):
            if _LONE_SURROGATE.search(v):
                parent[key] = _LONE_SURROGATE.sub("\ufffd", v)
        elif isinstance(v, list):
            stack.extend((v, i) for i in range(len(v)))
        elif isinstance(v, dict):
            if any(isinstance(k, str) and _LONE_SURROGATE.search(k) for k in v):
                fixed = {(_LONE_SURROGATE.sub("\ufffd", k) if isinstance(k, str) else k): x for k, x in v.items()}
                v.clear()
                v.update(fixed)
            stack.extend((v, k) for k in list(v))
    return root[0]


def loads(text):
    value = read(text)  # TooDeep: 100,000 nested brackets are shown as text (2026-11-24)
    # only an escape, or a text decoded with "surrogatepass" (projects), holds
    # a surrogate: a text without one needs no walk. the raw kind was kept
    # (tests/test_fuzz.py, 2026-11-25)
    return scrub(value) if _SURROGATE_ESCAPE.search(text) or _LONE_SURROGATE.search(text) else value


def parse_json(raw, jsonp=False):
    """(value, note) of a json text; ValueError when it is none. an
    anti-hijacking prefix is dropped, and with `jsonp` a callback around it."""
    text, note = raw.lstrip("\ufeff"), ""
    m = XSSI.match(text)
    if m:
        note = f"dropped the anti-hijacking prefix {text[:m.end()].strip()!r} in front of the json"
        text = text[m.end():]
    try:
        return loads(text), note
    except ValueError:
        wrapped = _JSONP.match(text) if jsonp else None
        if wrapped is None:
            raise
        return loads(wrapped.group(1)), "unwrapped a jsonp callback"


def _int_or_none(text):
    return None if text in (None, "", "-") else int(text)


def parse_path(path):
    """json_path as steps: ("key", k), ("index", i), ("slice", a, b), ("all",)."""
    text = str(path).strip()
    if len(text) > MAX_JSON_PATH:
        raise PathError(f"json_path is {len(text):,} characters; at most {MAX_JSON_PATH:,}")
    text = text.removeprefix("$")
    steps, pos = [], 0
    while pos < len(text):
        m = _STEP.match(text, pos)
        if not m or m.end() == pos:
            raise PathError(f"json_path {clip(path)!r}: unreadable from character {pos} on (write data.items[0].name, "
                            f"items[2:5], items[*].id or [\"odd key\"])")
        if m.group("index") is not None:
            steps.append(("index", int(m.group("index"))))
        elif m.group("start") is not None:
            steps.append(("slice", _int_or_none(m.group("start")), _int_or_none(m.group("stop"))))
        elif m.group("q") is not None:
            steps.append(("key", re.sub(r"\\(.)", r"\1", m.group("quoted"))))
        elif m.group("key") is not None:
            steps.append(("key", m.group("key")))
        else:
            steps.append(("all",))
        pos = m.end()
    if not steps:
        raise PathError(f"json_path {clip(path)!r} names nothing")
    return steps


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def join(path, key):
    if isinstance(key, str) and _IDENT.fullmatch(key):
        return f"{path}.{key}" if path else key
    return f"{path}[{json.dumps(str(key), ensure_ascii=False)}]"


def what(value):
    if isinstance(value, list):
        return f"a list of {len(value)}"
    if isinstance(value, dict):
        return "an object"
    if value is None:
        return "null"
    return f"a {type(value).__name__}"


def pick(value, steps, at=""):
    """the part of `value` that `steps` names. [*] maps the rest over every
    item, an item without it giving null. PathError says what is there
    instead."""
    for n, step in enumerate(steps):
        where = at or "the root"
        if step[0] == "all":
            if isinstance(value, dict):
                items = list(value.values())
            elif isinstance(value, list):
                items = value
            else:
                raise PathError(f"{clip(where)} is {what(value)}; [*] wants a list or an object")
            out = []
            for item in items:
                try:
                    out.append(pick(item, steps[n + 1:], f"{at}[*]"))
                except PathError:
                    out.append(None)
            return out
        if step[0] == "slice":
            if not isinstance(value, list):
                raise PathError(f"{clip(where)} is {what(value)}; a slice wants a list")
            value = value[step[1]:step[2]]
            at += f"[{'' if step[1] is None else step[1]}:{'' if step[2] is None else step[2]}]"
            continue
        key = step[1]
        if step[0] == "index" or (isinstance(value, list) and re.fullmatch(r"-?\d+", str(key))):
            i = int(key)
            if isinstance(value, list):
                if not -len(value) <= i < len(value):
                    raise PathError(f"{clip(where)} has {len(value)} items, no [{i}]")
                value, at = value[i], f"{at}[{i}]"
                continue
            if not (isinstance(value, dict) and str(i) in value):
                raise PathError(f"{clip(where)} is {what(value)}, not a list; no [{i}]")
            key = str(i)
        if not isinstance(value, dict):
            raise PathError(f"{clip(where)} is {what(value)}, not an object; no key {clip(key, NAME_CHARS)!r}")
        if key not in value:
            keys = [clip(k, 60) for k in list(value)[:40]]
            raise PathError(f"{clip(where)} has no key {clip(key, NAME_CHARS)!r}; its keys: {', '.join(keys)}"
                            f"{' …' if len(value) > 40 else ''}")
        value, at = value[key], join(at, key)
    return value


def _hint(path):
    """a json_path for a cut's marker, or None when there is none to give."""
    return path if path is not None and len(path) <= PATH_HINT_CHARS else None


def deeper_than(value, limit):
    """whether `value` holds a list or object `limit` levels down (the root
    is level 0). iterative: the structures it guards against are the ones
    too deep for recursion."""
    stack = [(value, 0)]
    while stack:
        v, depth = stack.pop()
        if isinstance(v, dict):
            children = v.values()
        elif isinstance(v, list):
            children = v
        else:
            continue
        if depth >= limit:
            return True
        stack.extend((c, depth + 1) for c in children)
    return False


def trim(value, items, chars, keys, path, depth=0):
    """a copy of `value` with lists cut to `items`, strings (and object
    keys) to `chars`, objects to `keys` and everything below JSON_MAX_DEPTH
    levels to a marker, every cut marked with what it left out (and the
    json_path that reads on, where there is one)."""
    if isinstance(value, str):
        return value if len(value) <= chars else f"{value[:chars]}…(+{len(value) - chars} chars)"
    if isinstance(value, (list, dict)) and depth >= JSON_MAX_DEPTH:
        hint = _hint(path)
        return f"…({what(value)}, nested deeper than {JSON_MAX_DEPTH} levels" + (
            f": json_path {hint} reads on)" if hint else ")")
    if isinstance(value, list):
        out = [trim(v, items, chars, keys, None if path is None else f"{path}[{i}]", depth + 1)
               for i, v in enumerate(value[:items])]
        if len(value) > items:
            hint = _hint(path)  # "" at the root: json_path [200:]
            out.append(f"…(+{len(value) - items} more items" + (f": json_path {hint}[{items}:])" if hint is not None
                                                                else ")"))
        return out
    if isinstance(value, dict):
        out = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= keys:
                rest = [clip(x, 60) for x in list(value)[keys:keys + 20]]
                more = len(value) - keys
                out["…"] = f"+{more} more keys: {', '.join(rest)}{' …' if more > 20 else ''}"
                break
            name = k if not isinstance(k, str) or len(k) <= chars else f"{k[:chars]}…(+{len(k) - chars} chars)"
            out[name] = trim(v, items, chars, keys, None if path is None else join(path, k), depth + 1)
        return out
    return value


def shape(value, max_chars, path):
    """(value fitted to max_chars and JSON_MAX_DEPTH, whether it was cut,
    note). `path` is where `value` sits, for the markers' json_path hints
    (None: no hint, under a [*]). None as the value when no trim fits (a
    structure nested past every level): the caller then pages the json as
    text."""
    deep = deeper_than(value, JSON_MAX_DEPTH)
    try:
        full = len(dumps(value))
    except (RecursionError, ValueError):
        full = None
    if not deep and full is not None and full <= max_chars:
        return value, False, ""
    whole = f"{full:,} characters in full" if full is not None else "too deep to write out whole"
    if deep:
        cut = trim(value, _UNCUT, _UNCUT, _UNCUT, path)
        if len(dumps(cut)) <= max_chars:
            return cut, True, (f"json nested deeper than {JSON_MAX_DEPTH} levels ({whole}): cut there, each cut "
                               f"marked; json_path reads on")
    deeper = f", below {JSON_MAX_DEPTH} levels" if deep else ""
    for items, chars, keys in _LEVELS:
        cut = trim(value, items, chars, keys, path)
        if len(dumps(cut)) <= max_chars:
            return cut, True, (f"json trimmed to fit max_chars ({whole}): lists cut to {items} items, strings to "
                               f"{chars} characters, objects to {keys} keys{deeper}, each cut marked; json_path "
                               f"picks a part")
    return None, True, f"the json ({whole}) does not fit max_chars even trimmed; paged as text"


def example(value):
    """a json_path that exists in `value`, into its biggest part, where the
    content of an answer usually is: a note that names a path a model can
    copy has to name a real one (2026-10-30 copy, weak-model trials)."""
    if isinstance(value, list):
        return "[0]" if value else ""
    if isinstance(value, dict) and value:
        containers = [(k, v) for k, v in value.items() if isinstance(v, (list, dict)) and v]
        # str() sizes a part without the json writer's failures (nan, deep nesting)
        key, part = max(containers, key=lambda kv: len(str(kv[1]))) if containers else next(iter(value.items()))
        step = join("", key)
        return f"{step}[0]" if isinstance(part, list) and part else step
    return ""
