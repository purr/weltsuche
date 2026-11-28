"""globs: brace expansion, the split of a glob argument, and the matcher of
paths in scope."""

import fnmatch
import re
from collections import deque

from .limits import MAX_GLOBS, MAX_PATTERN_CHARS
from .models import _Failed


def _expand_braces(pattern, cap=MAX_GLOBS):
    """the patterns a brace expression stands for (*.{ts,tsx} is two;
    nested braces expand from the inside), without recursion and _Failed
    past `cap`: "{a,b}" twenty times is a million patterns, and they were
    made on the event loop (2026-11-24: 18 pairs took 0.9 s, 1,200 braces
    raised RecursionError)."""
    out, todo = [], deque([pattern])
    while todo:
        p = todo.popleft()
        m = re.search(r"\{([^{}]*)\}", p)
        if m is None:
            out.append(p)
        else:
            todo.extend(p[:m.start()] + alt + p[m.end():] for alt in m.group(1).split(","))
        if len(out) + len(todo) > cap:
            raise _Failed(f"the glob {pattern[:80]!r} expands to more than {cap} patterns; write it with fewer braces")
    return out


def split_globs(glob):
    """the patterns of a glob argument: a list, or a string of several
    separated by commas (a comma inside braces belongs to the braces)."""
    if not glob:
        return []
    if isinstance(glob, (list, tuple)):
        items = [str(g) for g in glob]
    else:
        items, depth, cur = [], 0, []
        for ch in str(glob):
            if ch == "," and depth == 0:
                items.append("".join(cur))
                cur = []
                continue
            depth += ch == "{"
            depth -= ch == "}" and depth > 0
            cur.append(ch)
        items.append("".join(cur))
    if sum(len(x) for x in items) > MAX_PATTERN_CHARS:
        raise _Failed(f"the glob is longer than {MAX_PATTERN_CHARS:,} characters")
    out = []
    for item in items:
        item = item.strip()
        if item:
            neg = item.startswith("!")
            out.extend(("!" if neg else "") + p for p in _expand_braces(item[1:] if neg else item))
            if len(out) > MAX_GLOBS:
                raise _Failed(f"the globs expand to more than {MAX_GLOBS} patterns; write fewer")
    return out


class _Glob:
    """one glob, matched a name at a time: each name by fnmatch's
    translation (its stars are atomic, so *a*a*a*b cannot backtrack, and a
    broken class like [!] or [z-a] is no error), `**` as any number of
    folders by a small state machine. the regex this replaces put (?:.*/)?
    for every **, which backtracked polynomially: four of them took 9 s on a
    400-character path, and [!] raised (2026-11-24). a glob without a slash
    matches the name at any depth (as ripgrep and .gitignore read it), one
    ending in a slash everything under that folder; case-insensitive (a
    search for **/*.pdf should find Manual.PDF)."""

    def __init__(self, pattern):
        p = pattern.strip().replace("\\", "/")
        if p.endswith("/"):
            p += "**"
        parts = [s for s in p.split("/") if s]
        self.segs = []
        if not parts:
            return  # an empty glob matches nothing
        if "/" not in p:
            parts = ["**", *parts]
        if parts[-1] == "**":
            parts.append("*")  # src/** is what is under src, not src itself
        for s in parts:
            if s == "**":
                if not self.segs or self.segs[-1] is not None:
                    self.segs.append(None)
            else:
                self.segs.append(re.compile(fnmatch.translate(s), re.I | re.S).match)

    def _closure(self, states):
        out, todo = set(states), list(states)
        while todo:
            i = todo.pop()
            if i < len(self.segs) and self.segs[i] is None and i + 1 not in out:
                out.add(i + 1)
                todo.append(i + 1)
        return out

    def match(self, path):
        segs, names = self.segs, path.split("/")
        if not segs:
            return False
        if len(segs) == 2 and segs[0] is None:
            return bool(segs[1](names[-1]))  # the usual case: a name at any depth
        if None not in segs:
            return len(names) == len(segs) and all(m(n) for m, n in zip(segs, names))
        states = self._closure({0})
        for name in names:
            nxt = set()
            for i in states:
                if i < len(segs):
                    if segs[i] is None:
                        nxt.add(i)
                    elif segs[i](name):
                        nxt.add(i + 1)
            if not nxt:
                return False
            states = self._closure(nxt)
        return len(segs) in states


def matcher(path_prefix, glob):
    """a test for paths: under `path_prefix` (a folder, or one file) and
    matching any of the globs, relative to the prefix or to the root (a "!"
    glob excludes). _Failed for a glob that expands to too many."""
    prefix = _clean_path(path_prefix)
    globs = split_globs(glob)
    inc = [_Glob(g) for g in globs if not g.startswith("!")]
    exc = [_Glob(g[1:]) for g in globs if g.startswith("!")]

    def ok(path):
        if prefix and not (path == prefix or path.startswith(prefix + "/")):
            return False
        rel = path[len(prefix) + 1:] if prefix and path != prefix else path
        if inc and not any(g.match(path) or g.match(rel) for g in inc):
            return False
        return not any(g.match(path) or g.match(rel) for g in exc)

    return ok


def _clean_path(path):
    return (path or "").replace("\\", "/").strip().strip("/").removeprefix("./")
