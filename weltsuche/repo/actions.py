"""the actions on a stored copy, grep aside: the tree and files listings, the
overview (languages, license, readme, manifests) and read."""

import codecs
import difflib
import re
import threading
import tomllib
from collections import Counter, OrderedDict

from .. import fetch, jsonshape, pdftext
from ..text import decode_html
from .facts import _s
from .globs import _clean_path, matcher
from .limits import MANIFEST_MAX_BYTES, README_CHARS, README_SCAN_CHARS, REPLY_BUDGET_CHARS, deadline
from .models import Commit, Manifest, Overview, RepoEntry, RepoFile
from .source import raw_file
from .store import _ext, _is_binary

# vendored and generated folders: left out of the language count and of
# the nested manifests (a vendored package.json is not the project's)
_VENDORED = {"node_modules", "vendor", "third_party", "thirdparty", "3rdparty", "external", "extern", "deps",
             "dist", "build", "target", ".venv", "venv", "site-packages", "bower_components", "Pods"}

_LANG = {
    ".py": "Python", ".pyi": "Python", ".pyx": "Cython", ".js": "JavaScript", ".mjs": "JavaScript",
    ".cjs": "JavaScript", ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript",
    ".go": "Go", ".rs": "Rust", ".c": "C", ".h": "C", ".cc": "C++", ".cpp": "C++", ".cxx": "C++", ".hpp": "C++",
    ".hh": "C++", ".hxx": "C++", ".ino": "C++", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin",
    ".scala": "Scala", ".swift": "Swift", ".m": "Objective-C", ".mm": "Objective-C++", ".cs": "C#", ".fs": "F#",
    ".vb": "Visual Basic", ".rb": "Ruby", ".php": "PHP", ".pl": "Perl", ".pm": "Perl", ".lua": "Lua", ".r": "R",
    ".jl": "Julia", ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir", ".erl": "Erlang", ".hs": "Haskell",
    ".ml": "OCaml", ".clj": "Clojure", ".elm": "Elm", ".zig": "Zig", ".nim": "Nim", ".sv": "SystemVerilog",
    ".vhd": "VHDL", ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".fish": "Shell", ".ps1": "PowerShell",
    ".psm1": "PowerShell", ".bat": "Batchfile", ".cmd": "Batchfile", ".html": "HTML", ".htm": "HTML",
    ".css": "CSS", ".scss": "SCSS", ".sass": "Sass", ".less": "Less", ".vue": "Vue", ".svelte": "Svelte",
    ".astro": "Astro", ".sql": "SQL", ".asm": "Assembly", ".s": "Assembly", ".cmake": "CMake", ".mk": "Makefile",
    ".nix": "Nix", ".tf": "HCL", ".hcl": "HCL", ".proto": "Protocol Buffers", ".graphql": "GraphQL",
    ".sol": "Solidity", ".cu": "CUDA", ".f90": "Fortran", ".f": "Fortran", ".pas": "Pascal", ".d": "D",
    ".cr": "Crystal", ".groovy": "Groovy", ".gd": "GDScript", ".vim": "Vim Script", ".el": "Emacs Lisp",
    ".lisp": "Common Lisp", ".scm": "Scheme", ".rkt": "Racket", ".tex": "TeX", ".ipynb": "Jupyter Notebook",
    ".coffee": "CoffeeScript", ".hx": "Haxe", ".wat": "WebAssembly", ".mojo": "Mojo", ".v": "V",
}
_LANG_NAMES = {"makefile": "Makefile", "dockerfile": "Dockerfile", "cmakelists.txt": "CMake", "rakefile": "Ruby",
               "gemfile": "Ruby", "kconfig": "Kconfig", "justfile": "Just"}


_KIND_WORD = {"f": "file", "b": "binary", "o": "not-kept", "l": "link", "s": "submodule"}


def _entry_model(store, e):
    size = store.size_of(e)
    return RepoEntry(path=e.path, kind=_KIND_WORD.get(store.kind_of(e), "file"),
                     size=size if size >= 0 else None, target=e.target if e.kind != "s" else e.oid)


def _within(entries, limit, budget):
    """the first entries up to `limit` whose paths fit `budget` characters
    (a listing entry costs its path and about 60 characters of fields), and
    whether the budget cut them."""
    out, used = [], 0
    for e in entries[:limit]:
        used += len(e.path) + 60
        if used > budget:
            return out, True
        out.append(e)
    return out, False


def tree_listing(store, base, glob, limit, budget=None):
    """(entries, total in scope, cut by the reply budget): with a glob every
    matching path under `base`; else `base`'s folders and files breadth
    first (whole upper levels before deeper ones), folders with their file
    counts and sizes. (None, 0, False) when `base` is no folder."""
    base = _clean_path(base)
    budget = REPLY_BUDGET_CHARS if budget is None else budget
    if glob:
        ok = matcher(base, glob)
        hits = [e for e in store.entries if ok(e.path)]
        entries, cut = _within([_entry_model(store, e) for e in hits[:limit]], limit, budget)
        return entries, len(hits), cut
    children, agg = store.dirs()
    if base not in children:
        return None, 0, False
    under = [d for d in children if d != base and (not base or d.startswith(base + "/"))]
    total = agg.get(base, (0, 0, 0))[0] + len(under)
    out, queue = [], [base]
    while queue and len(out) < limit:
        subdirs, files = children.get(queue.pop(0), ([], []))
        for sd in subdirs:
            n, size, unknown = agg.get(sd, (0, 0, 0))
            out.append(RepoEntry(path=sd + "/", kind="dir", files=n, size=None if unknown else size))
            queue.append(sd)
        out += [_entry_model(store, e) for e in sorted(files, key=lambda x: x.path)]
    entries, cut = _within(out, limit, budget)
    return entries, total, cut


def _lang_of(path):
    name = path.rsplit("/", 1)[-1].lower()
    return _LANG_NAMES.get(name) or _LANG.get(_ext(path))


def languages(store, files):
    """({language: percent}, by file count): by bytes of code, or by number
    of files when some sizes are unknown (a big repository's listing);
    vendored folders and minified files left out."""
    code = [(e, lang) for e in files
            if (lang := _lang_of(e.path)) and not any(p in _VENDORED for p in e.path.split("/")[:-1])
            and not e.path.endswith((".min.js", ".min.css"))]
    by_count = any(store.size_of(e) < 0 for e, _ in code)
    weights = Counter()
    for e, lang in code:
        weights[lang] += 1 if by_count else store.size_of(e)
    total = sum(weights.values())
    if not total:
        return {}, by_count
    top = weights.most_common(10)
    out = {k: round(100 * v / total, 1) for k, v in top}
    rest = total - sum(v for _, v in top)
    if rest:
        out["other"] = round(100 * rest / total, 1)  # the languages past the first ten, together
    return out, by_count


_LICENSES = (
    ("AGPL-3.0", ("gnu affero general public license",)),
    ("LGPL-3.0", ("gnu lesser general public license", "version 3")),
    ("LGPL-2.1", ("gnu lesser general public license", "version 2.1")),
    ("GPL-3.0", ("gnu general public license", "version 3")),
    ("GPL-2.0", ("gnu general public license", "version 2")),
    ("Apache-2.0", ("apache license", "version 2.0")),
    ("MPL-2.0", ("mozilla public license", "2.0")),
    ("EUPL-1.2", ("european union public licence",)),
    ("BSL-1.0", ("boost software license",)),
    ("Unlicense", ("this is free and unencumbered software released into the public domain",)),
    ("CC0-1.0", ("cc0 1.0",)),
    ("ISC", ("permission to use, copy, modify, and/or distribute this software for any purpose",)),
    ("MIT", ("permission is hereby granted, free of charge",)),
    ("BSD-3-Clause", ("redistribution and use in source and binary forms", "neither the name")),
    ("BSD-2-Clause", ("redistribution and use in source and binary forms",)),
    ("Zlib", ("this software is provided 'as-is'", "altered source versions must be plainly marked")),
)
# greedy over one class, with nothing after it: the lazy group beside \s*
# that this replaces backtracked on a line of spaces
_SPDX = re.compile(r"SPDX-License-Identifier:[ \t]*([A-Za-z0-9.+() -]*)")


def identify_license(text):
    """the license a license file states: its spdx line, or the license
    whose telltale phrases it carries; "" for neither."""
    m = _SPDX.search(text[:4000])
    found = m.group(1).strip() if m else ""
    if found.endswith("--"):  # an html comment's end, <!-- SPDX…: MIT -->
        found = found[:-2].rstrip()
    if found:
        return found
    low = " ".join(text[:6000].lower().split())
    return next((spdx for spdx, phrases in _LICENSES if all(p in low for p in phrases)), "")


_BADGE = re.compile(r"^\s*(?:\[?!\[[^\]]*\]\([^)]*\)\]?(?:\([^)]*\))?\s*)+$")
# restructuredtext badges: an image directive and its indented options
# (six's readme opened with four of them, 2026-11-24)
_RST_IMAGE = re.compile(r"^\.\. (?:\|[^|\n]+\| )?image:: .*\n(?:[ \t]+:[\w-]+:.*\n)*", re.M)
# html that readmes wrap their heads in; generics in code (Vec<T>) are left
_HTML_TAG = re.compile(r"</?(?:p|div|img|a|br|hr|h[1-6]|picture|source|span|center|b|i|em|strong|sup|sub"
                       r"|details|summary|table|thead|tbody|tr|td|th|ul|ol|li|kbd|video|figure|figcaption|meta|link)"
                       r"\b[^>]{0,600}>", re.I)


def _drop_between(text, start, end):
    """text without its start…end spans, found with str.find; an unclosed
    one stays. the regexes this replaces (<!--.*?-->, <parent>.*?</parent>)
    were quadratic on text full of unclosed starts (2026-11-24: a readme of
    "<!--" took a second per 16 kb, and they run in a thread that holds the
    gil, so the whole server waited)."""
    out, i = [], 0
    while True:
        j = text.find(start, i)
        k = text.find(end, j + len(start)) if j >= 0 else -1
        if k < 0:
            out.append(text[i:])
            return "".join(out)
        out.append(text[i:j])
        i = k + len(end)


def readme_excerpt(text, limit=README_CHARS):
    """the start of a readme without its badge rows and html wrappers; only
    its first README_SCAN_CHARS are looked at."""
    text = _drop_between(text[:README_SCAN_CHARS], "<!--", "-->")
    lines = [ln.rstrip() for ln in _HTML_TAG.sub("", _RST_IMAGE.sub("", text)).splitlines() if not _BADGE.match(ln)]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out[:limit] + (" …" if len(out) > limit else "")


def _first_paragraph(text):
    for block in re.split(r"\n\s*\n", text):
        b = " ".join(block.split())
        if len(b) > 40 and not b.startswith(("#", "|", "```", "-", "*", "=", ">")):
            return b[:400]
    return ""


def _dep_name(spec):
    return re.split(r"[\s<>=!~;\[(@]", spec.strip(), maxsplit=1)[0] if isinstance(spec, str) else str(spec)


def _json_manifest(path, kind, d, deps=None):
    names = list(deps or {})
    return Manifest(path=path, kind=kind, name=str(d.get("name") or ""), version=str(d.get("version") or ""),
                    description=str(d.get("description") or "")[:300], dependencies=names[:40],
                    dependencies_total=len(names))


def parse_manifest(path, data):
    """a Manifest from a manifest file's bytes; None for a kind it does not
    read. a broken file raises (json, toml): the overview names it."""
    name = path.rsplit("/", 1)[-1].lower()
    text = data.decode("utf-8", "replace")
    if name == "package.json":
        d = jsonshape.read(text)
        m = _json_manifest(path, "npm", d, {**(d.get("dependencies") or {}), **(d.get("peerDependencies") or {})})
        lic = d.get("license")
        m.license = lic if isinstance(lic, str) else str((lic or {}).get("type", "")) if isinstance(lic, dict) else ""
        m.scripts = list(d.get("scripts") or {})[:20]
        dev = list(d.get("devDependencies") or {})
        if dev:
            m.extra["dev dependencies"] = ", ".join(dev[:20]) + (f" (+{len(dev) - 20})" if len(dev) > 20 else "")
        ws = d.get("workspaces")
        ws = ws if isinstance(ws, list) else (ws or {}).get("packages", []) if isinstance(ws, dict) else []
        if ws:
            m.extra["workspaces"] = ", ".join(map(str, ws[:10]))
        if d.get("bin"):
            m.extra["bin"] = ", ".join(d["bin"]) if isinstance(d["bin"], dict) else str(d["bin"])
        for k in ("main", "module", "type"):
            if isinstance(d.get(k), str):
                m.extra[k] = d[k]
        return m
    if name == "pyproject.toml":
        d = tomllib.loads(text)
        p = d.get("project") or {}
        poetry = (d.get("tool") or {}).get("poetry") or {}
        deps = [_dep_name(x) for x in p.get("dependencies") or []] or \
               [k for k in (poetry.get("dependencies") or {}) if k.lower() != "python"]
        version = p.get("version") or poetry.get("version") or ("dynamic" if "version" in (p.get("dynamic") or []) else "")
        lic = p.get("license")
        lic = lic if isinstance(lic, str) else str(lic.get("text", "")) if isinstance(lic, dict) else ""
        m = Manifest(path=path, kind="python", name=str(p.get("name") or poetry.get("name") or ""), version=str(version),
                     description=str(p.get("description") or poetry.get("description") or "")[:300],
                     license=lic[:80], dependencies=deps[:40], dependencies_total=len(deps),
                     scripts=list(p.get("scripts") or poetry.get("scripts") or {})[:20])
        if p.get("requires-python"):
            m.extra["requires-python"] = str(p["requires-python"])
        backend = (d.get("build-system") or {}).get("build-backend")
        if backend:
            m.extra["build-backend"] = str(backend)
        if p.get("optional-dependencies"):
            m.extra["extras"] = ", ".join(list(p["optional-dependencies"])[:10])
        return m
    if name == "cargo.toml":
        d = tomllib.loads(text)
        p = d.get("package") or {}
        deps = list(d.get("dependencies") or {})
        version = p.get("version")
        m = Manifest(path=path, kind="cargo", name=str(p.get("name") or ""),
                     version=version if isinstance(version, str) else "workspace" if version else "",
                     description=p["description"][:300] if isinstance(p.get("description"), str) else "",
                     license=p["license"] if isinstance(p.get("license"), str) else "",
                     dependencies=deps[:40], dependencies_total=len(deps))
        if isinstance(p.get("edition"), str):
            m.extra["edition"] = p["edition"]
        members = (d.get("workspace") or {}).get("members") or []
        if members:
            m.extra["workspace members"] = ", ".join(map(str, members[:15])) + (f" (+{len(members) - 15})" if len(members) > 15 else "")
        return m
    if name == "go.mod":
        module = re.search(r"^module[ \t]+(\S+)", text, re.M)
        go = re.search(r"^go[ \t]+(\S+)", text, re.M)
        # line by line, one class for the name: the pattern over the whole
        # file split the name at every dot, quadratic on one long line
        # (2026-11-24)
        req = []
        for ln in text.splitlines():
            found = re.match(r"[ \t]*(?:require[ \t]+)?([\w.\-/~+]+)[ \t]+v[\w.\-+]+", ln[:1000])
            if found and "." in found.group(1) and (not module or found.group(1) != module.group(1)):
                req.append(found.group(1))
        return Manifest(path=path, kind="go", name=module.group(1) if module else "", dependencies=req[:40],
                        dependencies_total=len(req), extra={"go": go.group(1)} if go else {})
    if name == "composer.json":
        d = jsonshape.read(text)
        return _json_manifest(path, "composer", d, d.get("require"))
    if name in ("deno.json", "server.json", "plugin.json", "manifest.json"):
        d = jsonshape.read(text)
        kind = {"deno.json": "deno", "server.json": "mcp server", "plugin.json": "claude code plugin"}.get(
            name, "browser extension" if "manifest_version" in d else "manifest")
        m = _json_manifest(path, kind, d)
        if name == "server.json" and isinstance(d.get("packages"), list):
            m.extra["packages"] = ", ".join(
                f"{p.get('registryType') or p.get('registry_name') or '?'}:{p.get('identifier') or p.get('name') or '?'}"
                for p in d["packages"][:5] if isinstance(p, dict))
        return m
    if name == "pom.xml":
        # no lazy group beside \s*: <artifactId> and 4,000 spaces took 90 s
        # (cubic), and <parent>.*?</parent> was quadratic (2026-11-24)
        body = _drop_between(text, "<parent>", "</parent>")

        def tag(t):
            found = re.search(rf"<{t}>([^<]*)</{t}>", body)
            return found.group(1).strip() if found else ""
        deps = [d.strip() for d in re.findall(r"<artifactId>([^<]*)</artifactId>", body.split("<dependencies>", 1)[1])
                if d.strip()] if "<dependencies>" in body else []
        return Manifest(path=path, kind="maven", name=tag("artifactId"), version=tag("version"),
                        description=tag("description")[:300], dependencies=deps[:40], dependencies_total=len(deps))
    if name in ("pubspec.yaml", "chart.yaml"):
        def key(k):
            found = re.search(rf"^{k}:[ \t]*['\"]?([^'\"\n]+)", text, re.M)
            return found.group(1).strip() if found else ""
        return Manifest(path=path, kind="dart" if name == "pubspec.yaml" else "helm chart", name=key("name"),
                        version=key("version"), description=key("description")[:300])
    if name == "cmakelists.txt":
        found = re.search(r"project\s*\(\s*([\w.-]+)(?:[^)]*?VERSION\s+([\w.]+))?", text, re.I)
        return Manifest(path=path, kind="cmake", name=found.group(1) if found else "",
                        version=(found.group(2) or "") if found else "")
    if name.startswith("requirements") and name.endswith(".txt"):
        deps = [_dep_name(ln) for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "-"))]
        return Manifest(path=path, kind="python requirements", dependencies=deps[:40], dependencies_total=len(deps))
    return None


_MANIFESTS = ("package.json", "pyproject.toml", "cargo.toml", "go.mod", "composer.json", "deno.json", "pom.xml",
              "pubspec.yaml", "cmakelists.txt", "server.json", "chart.yaml")
_ALSO = {"dockerfile": "Dockerfile", "docker-compose.yml": "docker compose", "compose.yaml": "docker compose",
         "makefile": "Makefile", "meson.build": "meson", "build.gradle": "gradle", "build.gradle.kts": "gradle",
         "setup.py": "setup.py", "setup.cfg": "setup.cfg", "gemfile": "Gemfile (ruby)", "flake.nix": "nix flake",
         "package.swift": "swift package", "mix.exs": "mix (elixir)", ".gitlab-ci.yml": "gitlab ci",
         "smithery.yaml": "smithery (mcp)", ".mcp.json": "mcp config", "tsconfig.json": "tsconfig",
         "justfile": "justfile", "tox.ini": "tox", "noxfile.py": "nox", "uv.lock": "uv.lock",
         "poetry.lock": "poetry.lock", "package-lock.json": "package-lock.json", "pnpm-lock.yaml": "pnpm",
         "yarn.lock": "yarn", "cargo.lock": "Cargo.lock", "go.sum": "go.sum", ".pre-commit-config.yaml": "pre-commit"}


def pick_readme(store):
    root = [e for e in store.entries if "/" not in e.path and e.path.lower().startswith("readme")]
    if not root:
        root = [e for e in store.entries if e.path.lower().startswith(("docs/readme", ".github/readme"))]
    pref = (".md", ".markdown", ".rst", ".txt", ".org", ".adoc", "")
    root.sort(key=lambda e: (pref.index(_ext(e.path)) if _ext(e.path) in pref else 9, len(e.path), e.path))
    return root[0] if root else None


def _license_files(store):
    return [e for e in store.entries if "/" not in e.path and re.match(r"(?i)(un)?licen[cs]e|copying", e.path)][:2]


MAX_MANIFESTS = 12
MAX_SUBMODULES = 30


def _manifest_files(store, limit=MAX_MANIFESTS):
    """root manifests, and those of packages up to two folders deep (a
    monorepo's): the first `limit` (None: all), roots first."""
    out = []
    for e in store.entries:
        parts = e.path.split("/")
        low = parts[-1].lower()
        if parts == [".claude-plugin", "plugin.json"]:
            out.append(e)
        elif len(parts) <= 3 and not any(p in _VENDORED or p.startswith(".") for p in parts[:-1]) and (
                low in _MANIFESTS or (len(parts) == 1 and (low == "manifest.json"
                                                           or (low.startswith("requirements") and low.endswith(".txt"))))):
            out.append(e)
    out.sort(key=lambda e: (e.path.count("/"), e.path))
    return out if limit is None else out[:limit]


def overview_needs(store):
    """the entries an overview reads: readme, license, manifests, .gitmodules."""
    want = [e for e in (pick_readme(store), store.by_path.get(".gitmodules")) if e is not None]
    return want + _license_files(store)[:1] + _manifest_files(store)


def build_overview(store, reader, facts, notes=None):
    """the Overview of a stored copy; `facts` are the host's or registry's.
    what it leaves out (the top level past what fits, manifests past 12,
    submodules past 30) is said in `notes` when a list is given."""
    notes = [] if notes is None else notes
    files = [e for e in store.entries if e.kind in ("f", "b", "o")]
    sizes = [store.size_of(e) for e in files]
    langs, by_count = languages(store, files)
    ov = Overview(files=len(files), size=sum(sizes) if all(s >= 0 for s in sizes) else None, languages=langs,
                  description=_s(facts.get("description")),
                  facts=[str(f) for f in facts.get("facts", []) if isinstance(f, (str, int, float))],
                  license=_s(facts.get("license")))
    if store.meta.get("commit"):
        ov.last_commit = Commit(**store.meta["commit"])
    readme = pick_readme(store)
    data = reader.blob(readme.oid) if readme else None
    if data is not None:
        text = _decode_text(data[:README_SCAN_CHARS * 4])
        ov.readme, ov.readme_excerpt = readme.path, readme_excerpt(text)
        ov.description = ov.description or _first_paragraph(readme_excerpt(text, 4000))
    for e in _license_files(store):
        data = reader.blob(e.oid)
        if data is not None and not ov.license:
            found = identify_license(_decode_text(data[:64_000]))
            ov.license = f"{found} ({e.path})" if found else f"see {e.path}"
    every = _manifest_files(store, None)
    if len(every) > MAX_MANIFESTS:
        notes.append(f"{len(every):,} manifests in the repository; the first {MAX_MANIFESTS} (roots first) are read")
    for e in every[:MAX_MANIFESTS]:
        data = reader.blob(e.oid)
        if data is None:
            continue
        if len(data) > MANIFEST_MAX_BYTES:
            ov.also.append(f"{e.path} (not read: {len(data):,} bytes, more than a manifest has)")
            continue
        try:
            m = parse_manifest(e.path, data)
        except Exception as err:  # noqa: BLE001 - a broken manifest (json nested 100,000 deep, a toml error) is named, never the end of the overview
            ov.also.append(f"{e.path} (unreadable: {type(err).__name__}: {str(err)[:80]})")
            continue
        if m is None:
            continue
        ov.manifests.append(m)
        if "/" not in e.path:
            ov.description = ov.description or m.description
            if m.license and not ov.license:
                ov.license = f"{m.license} ({e.path})"
    root_names = {e.path.lower(): e.path for e in store.entries if "/" not in e.path}
    ov.also += [f"{label} ({root_names[k]})" for k, label in _ALSO.items() if k in root_names]
    if any(e.path.startswith(".github/workflows/") for e in store.entries):
        ov.also.append("github actions (.github/workflows)")
    subs = [e for e in store.entries if e.kind == "s"]
    if subs:
        urls = {}
        gm = store.by_path.get(".gitmodules")
        data = reader.blob(gm.oid) if gm else None
        # [ \t]: with \s the line-start anchors ran across blank lines, and
        # a .gitmodules of newlines was quadratic (2026-11-24)
        for block in re.split(r"\[submodule", data[:2_000_000].decode("utf-8", "replace")) if data else []:
            p = re.search(r"^[ \t]*path[ \t]*=[ \t]*(.+)$", block, re.M)
            u = re.search(r"^[ \t]*url[ \t]*=[ \t]*(.+)$", block, re.M)
            if p and u:
                urls[p.group(1).strip()] = u.group(1).strip()
        ov.submodules = [f"{e.path} -> {urls.get(e.path, '?')} @ {e.oid[:12]}" for e in subs[:MAX_SUBMODULES]]
        if len(subs) > MAX_SUBMODULES:
            notes.append(f"{len(subs):,} submodules; the first {MAX_SUBMODULES} are named (tree lists them all)")
    top, _, _ = tree_listing(store, "", None, 120, budget=12_000)
    ov.top_level_tree = [t for t in (top or []) if "/" not in t.path.rstrip("/")]
    children, _ = store.dirs()
    at_top = len(children[""][0]) + len(children[""][1])
    if at_top > len(ov.top_level_tree):
        notes.append(f"{at_top:,} entries at the top level, the first {len(ov.top_level_tree)} shown in "
                     f"top_level_tree (tree lists them all)")
    if by_count:
        ov.facts.append("languages counted by files: a big repository's file sizes are unknown until fetched")
    return ov


# extracted pdf text by blob id: paging through a long pdf with line= read
# it again on every call (a 543-page thesis took seconds each, 2026-11-24)
_PDF_TEXTS = OrderedDict()
_PDF_TEXTS_LOCK = threading.Lock()
PDF_CACHE_ENTRIES = 4


def _pdf_text_cached(oid, data, deadline_s=None):
    with _PDF_TEXTS_LOCK:
        hit = _PDF_TEXTS.get(oid)
        if hit is not None:
            _PDF_TEXTS.move_to_end(oid)
            return hit
    text, note, whole = _pdf_text(data, deadline_s)
    if whole:  # a text cut short by the clock is not kept: the next read may have more time
        with _PDF_TEXTS_LOCK:
            _PDF_TEXTS[oid] = (text, note)
            while len(_PDF_TEXTS) > PDF_CACHE_ENTRIES:
                _PDF_TEXTS.popitem(last=False)
    return text, note


def _pdf_text(data, deadline_s=None):
    """(text, note, whether every page was read): pdftext.pdf_text, as long
    as `deadline_s` lasts (REPO_PDF_DEADLINE_S, or what is left of the call)."""
    deadline_s = deadline("REPO_PDF_DEADLINE_S", 3) if deadline_s is None else deadline_s
    text, _title, notes, whole = pdftext.pdf_text(data, deadline_s)
    return text, "; ".join(notes), whole


_MAGIC = ((b"\x89PNG", "png image"), (b"\xff\xd8\xff", "jpeg image"), (b"GIF8", "gif image"),
          (b"PK\x03\x04", "zip archive (or docx, xlsx, jar)"), (b"\x1f\x8b", "gzip data"), (b"\x7fELF", "elf binary"),
          (b"MZ", "windows executable"), (b"SQLite format 3", "sqlite database"),
          (b"RIFF", "riff media (wav, webp, avi)"), (b"\x00asm", "webassembly"), (b"OggS", "ogg media"))


def _decode_text(data):
    """a repository file as text: a byte order mark, then utf-8 (nearly
    every file is), then decode_html's guess. a <meta charset> inside a
    file is not trusted first: a utf-8 file that mentioned <meta
    charset="utf-16"> was read as utf-16, one line of nonsense (2026-11-24)."""
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        if e.start >= len(data) - 3:  # a character cut at the end of a slice
            try:
                return data[:e.start].decode("utf-8")
            except UnicodeDecodeError:
                pass  # not utf-8 after all: the guess below decides
        return decode_html(data, "")


def _line_start(text, line):
    """the offset where 1-based `line` starts (or the last line's start),
    newlines counted a megabyte at a time in c."""
    pos, cur, n, step = 0, 1, len(text), 1 << 20
    while cur < line:
        end = min(n, pos + step)
        k = text.count("\n", pos, end)
        if cur + k < line and end < n:
            cur, pos = cur + k, end
            continue
        while cur < line:
            nl = text.find("\n", pos)
            if nl < 0 or nl + 1 >= n:
                return pos
            pos, cur = nl + 1, cur + 1
    return pos


def slice_text(text, line, offset, max_chars):
    """(numbered slice, lines total, first line, last line, next line, next
    offset, note): from `line` (1-based), else from the line that holds
    character `offset`; whole lines up to max_chars. a line longer than
    that is cut: next_line is that line again and next_offset the first
    character not shown, and an offset inside such a line starts there.
    the text is never split into a list of its lines: a 5 mb file of
    newlines took 248 mb that way (2026-11-24)."""
    if not text:
        return "", 0, 0, 0, None, None, ""
    n = len(text)
    total = text.count("\n") + (0 if text.endswith("\n") else 1)
    width = len(str(total))
    if line:
        first = min(max(int(line), 1), total)
        pos = _line_start(text, first)
    else:
        off = min(max(0, int(offset or 0)), n - 1)
        pos = text.rfind("\n", 0, off) + 1
        first = text.count("\n", 0, pos) + 1
        end = text.find("\n", pos)
        end = n if end < 0 else end
        if width + 1 + end - pos - (text[end - 1:end] == "\r") > max_chars:
            # a line too long for one row is read on from the offset: from
            # its start, every offset gave its first part again, and the
            # reply said nothing was cut (2026-11-25)
            pos = off
    line_start = text.rfind("\n", 0, pos) + 1
    rows, size, j, note = [], 0, first, ""
    while j <= total and pos < n:
        end = text.find("\n", pos)
        end = n if end < 0 else end
        prefix = f"{j:>{width}}\t"
        piece = text[pos:min(end, pos + max_chars + 2)].rstrip("\r")
        if rows and size + len(prefix) + len(piece) + 1 > max_chars:
            break
        if not rows and len(prefix) + len(piece) > max_chars:
            keep = max(1, max_chars - len(prefix))
            at = pos - line_start
            note = (f"line {j} is {end - line_start:,} characters long; its characters {at + 1:,} to {at + keep:,} "
                    f"are shown, offset={pos + keep} reads on")
            return prefix + piece[:keep] + " …", total, first, j, j, pos + keep, note
        if not rows and pos > line_start:
            note = f"line {j} is shown from its character {pos - line_start + 1:,}"
        rows.append(prefix + piece)
        size += len(prefix) + len(piece) + 1
        pos, j = end + 1, j + 1
    more = j <= total and pos < n
    return "\n".join(rows), total, first, j - 1, j if more else None, pos if more else None, note


def read_file(store, reader, src, sha, path, line, offset, max_chars):
    """(RepoFile or None, notes, error); error "dir" for a folder."""
    path = _clean_path(path)
    notes = []
    e = store.by_path.get(path)
    if e is None:
        children, _ = store.dirs()
        if path in children:
            return None, notes, "dir"
        base = path.rsplit("/", 1)[-1].lower()
        same = [x.path for x in store.entries if x.path.rsplit("/", 1)[-1].lower() == base][:5]
        close = same or difflib.get_close_matches(path, [x.path for x in store.entries], n=5, cutoff=0.6)
        return None, notes, f"no file {path!r} at this ref" + (f"; did you mean: {', '.join(close)}" if close else "")
    raw = raw_file(src, sha, path) if sha else ""
    kind = store.kind_of(e)
    if kind == "s":
        notes.append(f"a submodule: commit {e.oid} of another repository (the overview names its url)")
        return RepoFile(path=path, kind="submodule"), notes, ""
    if kind == "l":
        target = e.target or (reader.blob(e.oid) or b"?").decode("utf-8", "replace")
        notes.append(f"a symbolic link to {target}; links are listed, not followed")
        return RepoFile(path=path, kind="link", text=target, size=len(target)), notes, ""
    data = reader.blob(e.oid)
    if data is None:
        size = store.size_of(e)
        return None, notes, (f"{path} is not in the stored copy" + (f" ({size:,} bytes)" if size > 0 else "")
                             + (f"; the raw file: {raw}" if raw else ""))
    if data[:5] == b"%PDF-":
        try:
            text, note = _pdf_text_cached(e.oid, data)
        except Exception as err:  # noqa: BLE001 - pypdf raises many kinds of errors for a broken file
            return None, notes, f"{path}: the pdf is unreadable ({type(err).__name__}: {err})" + (f"; the raw file: {raw}" if raw else "")
        notes += [n for n in (note,) if n]
        if not text:
            # in fetch's words, the pdf's notes saying why: pdftext reads a scan by ocr, and "no text layer (a
            # scan?)" said a scan stays unread (2026-11-28)
            return None, notes, f"{path}: {fetch.PDF_NO_TEXT}" + (f"; the raw file: {raw}" if raw else "")
        file_kind = "pdf"
    elif kind == "b" or _is_binary(data):
        what = next((label for magic, label in _MAGIC if data.startswith(magic)), "binary data")
        notes.append(f"a binary file ({what}, {len(data):,} bytes), not shown as text" + (f"; the raw file: {raw}" if raw else ""))
        return RepoFile(path=path, kind="binary", size=len(data), raw_url=raw), notes, ""
    else:
        text, file_kind = _decode_text(data), "text"
    body, total, first, last, nxt, nxt_off, cut = slice_text(text, line, offset, max_chars)
    notes += [n for n in (cut,) if n]
    return RepoFile(path=path, kind=file_kind, size=len(data), lines_total=total, start_line=first, end_line=last,
                    text=body, truncated=nxt is not None, next_line=nxt, next_offset=nxt_off, raw_url=raw), notes, ""
