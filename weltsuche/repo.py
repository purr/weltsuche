"""`repo`: search inside a project without a login. one repository at one
ref (github, gitlab and its self-hosted kin, codeberg and other gitea or
forgejo hosts, gitee, sourcehut, bitbucket, gists, any host that serves git
over https), a plain .tar.gz / .zip url, or a published package (npm, pypi,
crates.io): its overview, tree, files by glob, one file with line numbers,
and grep with context.

how a repository is read (measured 2026-11-24):
- git's own protocol first: version 2 over https, the requests
  `git clone --depth 1` makes. ls-refs names the default branch and the
  commit of every branch and tag; one shallow fetch brings that commit's
  files as a pack. every forge serves this without a login and without an
  api budget, since every git client depends on it, while their archive
  downloads are walled: codeberg answers "please log in to download
  archives" (http 403), gitee's archive api wants a login (401), sourcehut
  puts archives behind a bot check (go-away, http 418). github's api allows
  60 anonymous requests an hour for the whole machine (14 were left when
  this was measured, other tools had spent the rest); git traffic is not
  counted against it. one shallow fetch of codeberg's forgejo: 14.5 mb,
  9,682 objects, 4 s.
- the pack is read here (objects, deltas, trees) into one zip of the file
  contents, each named by its git blob id, and an index of the paths.
  nothing from a repository is ever written under its own name: a path is a
  key, not a file system path, so `../` and absolute names lead nowhere, and
  a checkout's windows troubles (aux.c and con.h, names that differ only in
  case, `:` in a name, paths past 260 characters, the virus scanner opening
  90,000 small files one by one) never arise. links and submodules are
  listed, never followed.
- the host's archive (github's codeload tarball, gitlab's, bitbucket's)
  when the git route fails; a plain archive url and a package are read the
  same way.
- a big repository is not downloaded whole. the pack's header names its
  object count before any file arrives: past BIG_OBJECTS (torvalds/linux:
  103,033) or past MAX_DOWNLOAD_BYTES the fetch stops, and a tree-only
  fetch lists every path and blob id instead (3.1 mb and under a second for
  linux). an action then fetches by blob id only the files it needs: the
  readme, one file, a folder to grep. grep over the whole of such a
  repository goes to grep.app (github only), which indexes github's default
  branches.

every failure comes back in `error` with its reason; what was cut or left
out is said in `notes`. a stored copy answers for a day (REUSE_S) without
asking the host; after that the host is asked whether the ref moved.

what bounds the work (an attack pass, 2026-11-24): the whole call answers
within REPO_DEADLINE_S, and every download takes what is left of it. grep
runs in a child python process that is killed at its deadline: python's
re holds the gil, and (a+)+$ over 26 characters stopped the whole server
for 7 s from a worker thread. every pack, tar and zip is read through caps
on what it may inflate to and how many objects or members it may hold, so
a crafted one (a delta that copies 64 kb a thousand times, zeros declared
as ten bytes, a 200 mb pax header) is named and stopped instead of filling
memory. the regexes the overview runs over repository text are linear, and
globs are matched a name at a time, so no text can make them backtrack.
"""

import asyncio
import bz2
import codecs
import contextvars
import difflib
import fnmatch
import gzip
import hashlib
import inspect
import io
import json
import logging
import lzma
import mmap
import os
import re
import secrets
import stat
import subprocess
import sys
import tarfile
import threading
import time
import tomllib
import weakref
import zipfile
import zlib
from collections import Counter, OrderedDict, deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urljoin, urlsplit

try:
    from compression import zstd as _zstd  # python 3.14; a .tar.zst needs it
except ImportError:
    _zstd = None

from curl_cffi.requests.exceptions import RequestException
from pydantic import BaseModel, Field
from selectolax.parser import HTMLParser

from . import formats, net, pdftext, state
from . import proc as proc_mod
from .engines import github as github_engine
from .text import decode_html

log = logging.getLogger("weltsuche.repo")

SESSION = "repo"
STORE_VERSION = 1
ACTIONS = ("overview", "tree", "files", "read", "grep")

# a stored copy answers this long without a request to the host; after it
# the host is asked whether the ref moved (one small request), and an
# unmoved copy is kept
REUSE_S = 86400
# a stored copy unused this long is deleted at the next download, and all of
# them together are kept under DISK_BUDGET_BYTES, least recently used first
KEEP_S = 7 * 86400
DISK_BUDGET_BYTES = 4_000_000_000
PRUNE_EVERY_S = 3600

# what one download may bring: the compressed archive or pack, the unpacked
# contents kept, the files listed, one file's size (a bigger one is listed
# and fetched on its own when read)
MAX_DOWNLOAD_BYTES = 300_000_000
MAX_STORE_BYTES = 1_200_000_000
MAX_FILES = 200_000
MAX_BLOB_BYTES = 32_000_000
# git's partial fetch leaves bigger files out at the source (datasets,
# videos, firmware); sqlite's amalgamation (9 mb) is about the largest
# source file there is
GIT_BLOB_LIMIT = 16_000_000
# more objects than this in the first pack's header: a big repository,
# listed first and fetched file by file (linux: 103,033 on 2026-11-24;
# gitee's mindspore, 31,692 objects and 84 mb, is read whole)
BIG_OBJECTS = 80_000
# objects one pack may hold, from any host and for any fetch: the reader
# keeps about 520 bytes for each, and a 300 mb pack of tiny objects holds
# 23 million of them, 12 gb (2026-11-24). a shallow pack is one commit, its
# trees and its files; more than this is more than any listing keeps
MAX_PACK_OBJECTS = 500_000
MAX_LISTING_BYTES = 64_000_000
# files one action on a big repository may fetch by blob id
ON_DEMAND_MAX_FILES = 3000
WANTS_PER_FETCH = 1000

# objects of a pack are kept in memory up to this size (MAX_BLOB_BYTES); a
# bigger one is inflated only to find its end. a file fetched on its own by
# blob id may be bigger (a 34 mb pdf was read so on 2026-11-24)
MAX_OBJECT_BYTES = MAX_BLOB_BYTES
MAX_FETCH_BLOB_BYTES = 64_000_000
# what one pack may inflate to in all (its deltas re-read included): a
# real pack inflates to a few times its size, a crafted one (zeros, or a
# delta that copies one 64 kb block a million times) to hundreds of
# gigabytes; a 655-byte pack took 197 mb before its size check (2026-11-24)
INFLATE_RATIO = 24
INFLATE_MIN_BUDGET = 2_000_000_000
# what a tar may unpack to, and the most its headers (pax, gnu long names)
# may take between two members: a 1.9 mb .tar.gz with a 200 mb pax header
# held 400 mb, a 19 mb one with a 2 gb member took 20 s to skip (2026-11-24)
MAX_UNPACKED_BYTES = 3_000_000_000
TAR_HEADER_MAX_BYTES = 4_000_000
# a listing's limits: a path longer than this cannot be checked out on
# linux (PATH_MAX 4096) and no real project has one; a folder deeper than
# MAX_TREE_DEPTH is left out; MAX_TREE_VISITS counts folders too, so a tree
# of folders only (git-bomb's shape) ends; MAX_LISTING_CHARS bounds the
# index and the work of every listing (each said in a note)
MAX_PATH_CHARS = 2048
MAX_TREE_DEPTH = 64
MAX_TREE_VISITS = 2 * MAX_FILES
MAX_LISTING_CHARS = 64_000_000

# git hosts get a short gap: a git client sends its requests back to back
GIT_GAP_S = 1.0
API_GAP_S = 1.0
GREPAPP_GAP_S = 3.0
# the whole call answers within REPO_DEADLINE_S: nothing may run past about
# two minutes (the call looks hung, and the session's other calls wait). a
# download takes what is left (_left); a full fetch that runs out of time on
# a host that can leave files out is listed by a tree-only fetch instead,
# which keeps LISTING_RESERVE_S for itself (2026-11-24; it was 300 s, with
# 240 s for one download)
REPO_DEADLINE_S = 110
DOWNLOAD_DEADLINE_S = 75
LISTING_RESERVE_S = 30
GREP_DEADLINE_S = 60
# grep runs in a child process, stopped this long after its own deadline
# when a regex holds it inside one file
GREP_KILL_GRACE_S = 2
# how long a cancelled download waits for its reader thread to stop
WORKER_STOP_WAIT_S = 5
PDF_DEADLINE_S = 40
REFS_TTL_S = 600
FACTS_TTL_S = 86400
# github's rate limit window is an hour: a reset further ahead is a clock
# that is off, and must not rest the bucket for decades (2026-11-24: 32 years)
API_REST_MAX_S = 3600
# an error page is kept only as far as a reply shows it
ERROR_BODY_BYTES = 64_000
# a move into the store is retried this long: on windows a virus scanner
# opens a new file at once, and os.replace fails while it reads
REPLACE_RETRY_S = 3.0

GREP_DEFAULT, GREP_MAX = 50, 500
TREE_DEFAULT, TREE_MAX = 200, 2000
FILES_DEFAULT, FILES_MAX = 300, 5000
MAX_PER_FILE = 10
LINE_CLIP = 300
CONTEXT_CLIP = 200
# a pattern longer than this is refused (it is compiled on the event loop)
MAX_PATTERN_CHARS = 10_000
# longer arguments are refused: a 5 mb url came back as a 5 mb error, and a
# 5 mb ref went out in a request (2026-11-24); browsers stop near 8,000
MAX_URL_CHARS = 8000
MAX_REF_CHARS = 1000
# globs a brace expansion may make: "{a,b}" twenty times is a million
MAX_GLOBS = 256
# repository texts the overview parses: a manifest bigger than this is
# named, not read; of a readme only the start is looked at
MANIFEST_MAX_BYTES = 512_000
README_SCAN_CHARS = 64_000
# the characters of matches or listing entries one reply carries: claude
# code moves a tool reply past 50,000 characters into a file unless the
# tool declares more (see fetch.FETCH_MANY_REPLY_MAX_CHARS)
REPLY_BUDGET_CHARS = 40_000
README_CHARS = 3000
# one read's slice at most: a reply stays inline under a declared 64,000
READ_MAX_CHARS = 60_000

# vendored and generated folders: left out of the language count and of
# the nested manifests (a vendored package.json is not the project's)
_VENDORED = {"node_modules", "vendor", "third_party", "thirdparty", "3rdparty", "external", "extern", "deps",
             "dist", "build", "target", ".venv", "venv", "site-packages", "bower_components", "Pods"}

# kinds a big repository's grep does not fetch: their contents are unknown
# until fetched, and these are never text
_BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".icns", ".webp", ".avif", ".tif", ".tiff", ".psd", ".pdf",
    ".zip", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".7z", ".rar", ".jar", ".war", ".class", ".so", ".dll",
    ".dylib", ".exe", ".bin", ".o", ".a", ".lib", ".obj", ".pyc", ".whl", ".woff", ".woff2", ".ttf", ".otf",
    ".eot", ".mp3", ".mp4", ".m4a", ".wav", ".flac", ".ogg", ".webm", ".mov", ".avi", ".mkv", ".sqlite", ".db",
    ".npy", ".npz", ".pt", ".pth", ".onnx", ".h5", ".pkl", ".parquet", ".iso", ".img", ".dmg", ".deb", ".rpm",
    ".apk", ".msi", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".blend", ".fbx", ".glb", ".wasm", ".jks",
}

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


# -- models ---------------------------------------------------------------------

class RepoEntry(BaseModel):
    """one path of a listing. `size` in bytes; none for a file of a big
    repository whose contents were not fetched. a folder ("dir", its path
    ends in /) carries how many files are under it and their size; a link
    its target; a submodule the commit of the other repository."""
    path: str
    kind: str = "file"  # file, binary, dir, link, submodule, not-kept
    size: int | None = None
    files: int | None = None
    target: str = ""


class RepoMatch(BaseModel):
    """one matching line with the lines around it (long lines clipped)."""
    path: str
    line: int
    text: str
    before: list[str] = Field(default_factory=list)
    after: list[str] = Field(default_factory=list)


class RepoFile(BaseModel):
    """one file: `text` is a slice of it with line numbers (a pdf's text,
    extracted); `next_line` or `next_offset` continue it."""
    path: str
    kind: str = "text"  # text, pdf, binary, link, submodule
    size: int = 0
    lines_total: int = 0
    start_line: int = 0
    end_line: int = 0
    text: str = ""
    truncated: bool = False
    next_line: int | None = None
    next_offset: int | None = None
    raw_url: str = ""


class Manifest(BaseModel):
    """a package or build manifest, read: what the project calls itself and
    what it depends on."""
    path: str
    kind: str
    name: str = ""
    version: str = ""
    description: str = ""
    license: str = ""
    dependencies: list[str] = Field(default_factory=list)
    dependencies_total: int = 0
    scripts: list[str] = Field(default_factory=list)
    extra: dict[str, str] = Field(default_factory=dict)


class Commit(BaseModel):
    sha: str
    date: str = ""
    author: str = ""
    subject: str = ""


class Overview(BaseModel):
    """a repository at a glance. `languages` in percent of the bytes of
    code (of the files, when sizes are unknown); `facts` from the host
    (stars, topics, ...) or the registry."""
    description: str = ""
    facts: list[str] = Field(default_factory=list)
    license: str = ""
    languages: dict[str, float] = Field(default_factory=dict)
    files: int = 0
    size: int | None = None
    last_commit: Commit | None = None
    readme: str = ""
    readme_excerpt: str = ""
    top_level_tree: list[RepoEntry] = Field(default_factory=list)
    manifests: list[Manifest] = Field(default_factory=list)
    also: list[str] = Field(default_factory=list)
    submodules: list[str] = Field(default_factory=list)


class RepoReply(BaseModel):
    """`repo` names what was read, `ref` and `sha` the state of it, `via`
    how it was obtained. per action: `overview`; `tree` (tree and files;
    `total` entries in scope); `file` (read); `matches` (grep: `total`
    matching lines in `matched_files` of `searched` files). `blob_url` is
    the host's page of a path and line, to cite. `notes` say what was cut
    or left out and why, `error` why there is no answer."""
    repo: str = ""
    url: str = ""
    ref: str = ""
    sha: str = ""
    action: str = ""
    via: str = ""
    cached: bool = False
    overview: Overview | None = None
    tree: list[RepoEntry] = Field(default_factory=list)
    file: RepoFile | None = None
    matches: list[RepoMatch] = Field(default_factory=list)
    total: int = 0
    searched: int = 0
    matched_files: int = 0
    blob_url: str = ""
    notes: list[str] = Field(default_factory=list)
    error: str = ""


class _Failed(Exception):
    """a named failure: the message is the reply's error."""


class GitError(Exception):
    """a git server answered, but not with what was asked: an ERR line, a
    status other than 200, a stream that is not git's."""


class PackError(Exception):
    """a pack or archive that cannot be read: cut off, corrupt, of a format
    this reader does not know, or its reading was stopped."""


class _TooBig(Exception):
    """a download passed its cap: `cap` bytes, or with `objects` (the count
    a pack's header announced) `cap` objects. the transfer was stopped."""

    def __init__(self, size, cap, objects=None):
        self.size, self.cap, self.objects = size, cap, objects
        super().__init__(f"{objects:,} objects in the pack, more than {cap:,}; stopped before any file came"
                         if objects is not None else
                         f"more than {cap / 1e6:.0f} mb; stopped after {size / 1e6:.1f} mb")


class _TooBroad(Exception):
    """more files to fetch by blob id than one action may."""

    def __init__(self, n):
        super().__init__(n)
        self.n = n


class _Slow(TimeoutError):
    """a download that did not finish within its `seconds`, `size` bytes in.
    a TimeoutError, so every caller that catches one still does."""

    def __init__(self, seconds, size):
        super().__init__(f"the download did not finish within {seconds:.0f} s ({size / 1e6:.1f} mb had arrived)")
        self.seconds, self.size = seconds, size


class _TooLarge(Exception):
    """a pack object too big to keep (or a delta whose base was): read
    past, left out."""


# when the current repo() call must have answered (time.monotonic()). every
# download, grep and pdf inside it takes what is left (_left); worker
# threads see it too, asyncio.to_thread copies the context
_ENDS = contextvars.ContextVar("weltsuche_repo_ends", default=None)


def _left(reserve=0.0):
    """seconds left of the current call, less `reserve`, at least 1 (a step
    that starts gets a moment); REPO_DEADLINE_S outside a call (the parts
    called on their own, as the tests do)."""
    ends = _ENDS.get()
    if ends is None:
        return float(REPO_DEADLINE_S)
    return max(1.0, ends - time.monotonic() - reserve)


# -- sources ----------------------------------------------------------------------

_ARCHIVE_EXT = (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".tbz", ".tar.zst", ".tzst", ".tar",
                ".zip", ".crate", ".whl", ".jar", ".nupkg", ".vsix", ".egg")
_GITLAB_HOSTS = {"gitlab.com", "salsa.debian.org", "invent.kde.org", "framagit.org", "code.videolan.org",
                 "source.puri.sm", "git.drupalcode.org", "dev.gajim.org", "foss.heptapod.net"}
_GITEA_HOSTS = {"codeberg.org", "gitea.com", "code.forgejo.org", "next.forgejo.org", "git.disroot.org",
                "codefloe.com", "git.gay", "try.gitea.io"}
_PREFIX_HOSTS = {"github": "github.com", "gitlab": "gitlab.com", "codeberg": "codeberg.org", "gitee": "gitee.com",
                 "bitbucket": "bitbucket.org", "sourcehut": "git.sr.ht", "srht": "git.sr.ht"}
_PACKAGE_KINDS = {"npm": "npm", "pypi": "pypi", "pip": "pypi", "crates": "crates", "crate": "crates",
                  "cargo": "crates"}
_PACKAGES = ("npm", "pypi", "crates")
_NAME = re.compile(r"[A-Za-z0-9_.~-]+")
# where forges serve files that are no part of a commit: release assets
# (github, gitea, gitee), bitbucket's downloads, gitlab's uploads and packages
_ASSET_PATH = re.compile(r"/(?:releases/download|-/releases/[^/]+/downloads|downloads|uploads|-/project/\d+/uploads"
                         r"|-/package_files)/", re.I)
_PACKAGE_NAME = re.compile(r"(@[a-z0-9][\w.-]*/)?[A-Za-z0-9][\w.-]*")
_HEX40 = re.compile(r"[0-9a-f]{40}")


@dataclass
class Source:
    """what the caller named. `tail`: the segments after tree/blob/src, a
    ref and a path whose border only the list of refs can tell (a branch
    may have a slash in its name); `file` a path the url names outright."""
    kind: str  # github gitlab gitea gitee sourcehut bitbucket git archive npm pypi crates
    domain: str = ""
    path: str = ""
    archive_url: str = ""
    version: str = ""
    ref: str = ""
    tail: tuple = ()
    file: str = ""
    line: int | None = None
    # what the url names inside the repository: "file", "dir", or "path"
    # (a forge's src/ page, which may be either); "" for none
    points_at: str = ""
    # a self-hosted forge may serve plain http (http://host:3000/o/r); every
    # url of it was made https and failed (2026-11-25). known forges: https
    scheme: str = "https"

    @property
    def origin(self):
        return f"{self.scheme}://{self.domain}"

    @property
    def label(self):
        if self.kind in _PACKAGES:
            return f"{self.kind}:{self.path}"
        if self.kind == "archive":
            return self.archive_url
        # an http copy is no stand-in for the https one: its own stored copy
        return f"{self.domain}/{self.path}" if self.scheme == "https" else f"{self.origin}/{self.path}"

    @property
    def web(self):
        if self.kind == "npm":
            return f"https://www.npmjs.com/package/{self.path}"
        if self.kind == "pypi":
            return f"https://pypi.org/project/{self.path}/"
        if self.kind == "crates":
            return f"https://crates.io/crates/{self.path}"
        if self.kind == "archive":
            return self.archive_url
        return f"{self.origin}/{self.path}"

    @property
    def name(self):
        return self.path.rstrip("/").rsplit("/", 1)[-1]

    def git_bases(self):
        """smart-http bases to try, the usual spelling first: sourcehut
        answers only without .git (http 404 with it, 2026-11-24)."""
        if self.kind in _PACKAGES or self.kind == "archive":
            return []
        base = f"{self.origin}/{self.path}"
        return [base] if self.kind == "sourcehut" else [base + ".git", base]


def _segments(path):
    return [unquote(s) for s in path.split("/") if s]


def _strip_archive_ext(name):
    for ext in sorted(_ARCHIVE_EXT, key=len, reverse=True):
        if name.lower().endswith(ext):
            return name[: -len(ext)]
    return name


def _package(kind, spec):
    """npm:name@1.2.3, npm:@scope/name, pypi:name==1.0, crates:name@0.4."""
    spec = spec.strip().strip("/")
    if kind == "npm":
        scoped = spec.startswith("@")
        name, _, version = (spec[1:] if scoped else spec).partition("@")
        name = "@" + name if scoped else name
    elif kind == "pypi":
        name, _, version = re.sub(r"==|@", "\0", spec, count=1).partition("\0")
    else:
        name, _, version = spec.partition("@")
    name, version = name.strip(), version.strip()
    if not _PACKAGE_NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a {kind} package name")
    domain = {"npm": "registry.npmjs.org", "pypi": "pypi.org", "crates": "crates.io"}[kind]
    return Source(kind, domain=domain, path=name if kind == "npm" else name.lower(), version=version)


def parse_source(text):
    """the Source a url (or owner/repo, github:owner/repo, git@host:owner/
    repo, npm:name, pypi:name, crates:name) names; ValueError with the
    reason when it names none."""
    s = (text or "").strip()
    if not s:
        raise ValueError("no repository given: a url like https://github.com/owner/repo, or owner/repo for github")
    m = re.match(r"(?i)^(npm|pypi|pip|crates?|cargo):(.+)$", s)
    if m:
        return _package(_PACKAGE_KINDS[m[1].lower()], m[2])
    m = re.match(r"(?i)^(github|gitlab|codeberg|gitee|bitbucket|sourcehut|srht):(?!//)(.+)$", s)
    if m:
        s = f"https://{_PREFIX_HOSTS[m[1].lower()]}/{m[2].strip().strip('/')}"
    # an ssh or git-daemon url: the repository is the same over https, its
    # port is not (ssh://git@host:2222/o/r read 2222 as the owner, 2026-11-24)
    m = re.match(r"^(?:ssh|git)://(?:[^@/]+@)?([^:/]+)(?::\d*)?/(.+)$", s)
    if m:
        s = f"https://{m[1]}/{m[2]}"
    m = re.match(r"^git@([^:/]+)[:/](.+)$", s)
    if m:
        s = f"https://{m[1]}/{m[2]}"
    if "://" not in s:
        first = s.split("/")[0]
        if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?", s) and "." not in first:
            s = "https://github.com/" + s.strip("/")
        elif "." in first:
            s = "https://" + s
        else:
            raise ValueError(f"{s!r} is no url and no owner/repo")
    parts = urlsplit(s)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"{s}: only http(s) urls name a repository")
    full = (parts.hostname or "").lower()
    host = full.removeprefix("www.")
    if not host:
        raise ValueError(f"{s}: no host")
    try:
        port = parts.port
    except ValueError:
        raise ValueError(f"{s}: the port is not a number from 0 to 65535") from None
    # a self-hosted forge often listens on a port of its own (gitea's 3000)
    # and on a www. name; both are part of where it is. they were dropped,
    # and the requests went to another place (2026-11-24). known forges
    # keep their plain names
    named = f"[{full}]" if ":" in full else full
    netloc = named if port in (None, 443 if parts.scheme == "https" else 80) else f"{named}:{port}"
    segs = _segments(parts.path)
    m = re.match(r"L(\d+)", parts.fragment or "")
    line = int(m.group(1)) if m else None

    if host in ("npmjs.com", "npmjs.org") and segs[:1] == ["package"] and len(segs) > 1:
        scoped = segs[1].startswith("@")
        name = "/".join(segs[1:3]) if scoped else segs[1]
        rest = segs[3:] if scoped else segs[2:]
        return _package("npm", name + (f"@{rest[1]}" if rest[:1] == ["v"] and len(rest) > 1 else ""))
    if host == "pypi.org" and segs[:1] == ["project"] and len(segs) > 1:
        return _package("pypi", segs[1] + (f"=={segs[2]}" if len(segs) > 2 else ""))
    if host == "crates.io" and segs[:1] == ["crates"] and len(segs) > 1:
        return _package("crates", segs[1] + (f"@{segs[2]}" if len(segs) > 2 and segs[2][:1].isdigit() else ""))
    if host == "codeload.github.com" and len(segs) >= 4:
        return Source("github", "github.com", f"{segs[0]}/{segs[1].removesuffix('.git')}", ref="/".join(segs[3:]))
    if host == "raw.githubusercontent.com" and len(segs) >= 3:
        tail = segs[2:]
        if tail[:2] in (["refs", "heads"], ["refs", "tags"]) and len(tail) > 3:
            return Source("github", "github.com", f"{segs[0]}/{segs[1]}", ref=tail[2], file="/".join(tail[3:]),
                          line=line, points_at="file")
        return Source("github", "github.com", f"{segs[0]}/{segs[1]}", tail=tuple(tail), line=line, points_at="file")
    if host == "api.github.com" and segs[:1] == ["repos"] and len(segs) >= 3:
        return Source("github", "github.com", f"{segs[1]}/{segs[2]}")
    if host == "gist.github.com" and segs:
        return Source("git", "gist.github.com", segs[-1] if len(segs) <= 2 else segs[1])
    # a release asset, a download or an upload on a forge is that file, not
    # the repository: github's releases/download/<tag>/<file>.tar.zst was
    # read as the default branch, and the reply showed something else than
    # what was asked for (2026-11-24)
    if parts.path.lower().endswith(_ARCHIVE_EXT) and _ASSET_PATH.search(parts.path):
        return Source("archive", netloc, archive_url=s.split("#")[0])
    if host == "github.com":
        return _forge("github", host, segs, line, ("tree", "blob", "raw", "blame", "edit", "commits"))
    if host == "gitee.com":
        return _forge("gitee", host, segs, line, ("tree", "blob", "raw", "blame", "commits"))
    if host == "bitbucket.org":
        return _forge("bitbucket", host, segs, line, ("src", "raw", "commits"))
    if host == "git.sr.ht":
        return _sourcehut(host, segs, line)
    if host in _GITLAB_HOSTS and port is None:
        return _gitlab(host, parts.path, line)
    if host.startswith("gitlab.") or "/-/" in parts.path + "/":
        return _at(_gitlab(netloc, parts.path, line), parts.scheme)
    forge_archive = len(segs) >= 4 and segs[2] == "archive" and host in _GITEA_HOSTS
    if parts.path.lower().endswith(_ARCHIVE_EXT) and not forge_archive:
        return Source("archive", netloc, archive_url=s.split("#")[0])
    if host in _GITEA_HOSTS and port is None:
        return _gitea(host, segs, line)
    if host in _GITEA_HOSTS or (len(segs) >= 5 and segs[2] in ("src", "raw") and segs[3] in ("branch", "tag", "commit")):
        return _at(_gitea(netloc, segs, line), parts.scheme)
    # an unknown host: a forge-shaped url names owner/repo, anything else is
    # taken as the repository's own path
    if len(segs) >= 3 and segs[2] in ("tree", "blob", "raw", "commit"):
        return _at(_forge("git", netloc, segs, line, ("tree", "blob", "raw")), parts.scheme)
    if not segs:
        raise ValueError(f"{s}: no repository path")
    return Source("git", netloc, "/".join(segs).removesuffix(".git"), scheme=parts.scheme)


def _at(src, scheme):
    """`src` served over `scheme`: a host that is no known forge is asked
    the way the url names it."""
    src.scheme = scheme
    return src


def _forge(kind, host, segs, line, kinds):
    """github-shaped urls: owner/repo, then tree|blob|raw/<ref>/<path>,
    commit/<sha>, releases/tag/<tag>, archive/<ref>.tar.gz, get/<ref>.*."""
    if len(segs) < 2:
        raise ValueError(f"a {host} url names owner/repo")
    owner, name = segs[0], segs[1].removesuffix(".git")
    if not (_NAME.fullmatch(owner) and _NAME.fullmatch(name)):
        raise ValueError(f"{owner}/{name} is not a repository name")
    src = Source(kind, host, f"{owner}/{name}", line=line)
    rest = segs[2:]
    if not rest:
        return src
    k = rest[0]
    if k in kinds and len(rest) > 1:
        src.tail = tuple(rest[1:])
        src.points_at = {"blob": "file", "raw": "file", "blame": "file", "edit": "file", "tree": "dir",
                         "src": "path"}.get(k, "")
    elif k in ("commit", "commits") and len(rest) > 1:
        src.ref = rest[1]
    elif k == "releases" and rest[1:2] == ["tag"] and len(rest) > 2:
        src.ref = "/".join(rest[2:])
    elif k in ("archive", "get") and len(rest) > 1:
        src.ref = _strip_archive_ext("/".join(rest[1:])).removeprefix("refs/heads/").removeprefix("refs/tags/")
    return src


def _gitlab(host, path, line):
    project, sep, after = path.strip("/").partition("/-/")
    project = project.removesuffix(".git")
    if not project:
        raise ValueError(f"{host}: no project path")
    src = Source("gitlab", host, project, line=line)
    rest = _segments(after) if sep else []
    if rest:
        k = rest[0]
        if k in ("tree", "blob", "raw", "blame", "commits") and len(rest) > 1:
            src.tail = tuple(rest[1:])
            src.points_at = "dir" if k == "tree" else "" if k == "commits" else "file"
        elif k in ("commit", "tags", "archive") and len(rest) > 1:
            src.ref = rest[1]
    return src


def _gitea(host, segs, line):
    """gitea and forgejo: owner/repo/src/branch|tag|commit/<ref>/<path>."""
    if len(segs) < 2:
        raise ValueError(f"a {host} url names owner/repo")
    src = Source("gitea", host, f"{segs[0]}/{segs[1].removesuffix('.git')}", line=line)
    rest = segs[2:]
    if not rest:
        return src
    k = rest[0]
    if k in ("src", "raw", "media", "blame") and len(rest) > 2 and rest[1] in ("branch", "tag", "commit"):
        if rest[1] == "commit":
            src.ref, src.file = rest[2], "/".join(rest[3:])
        else:
            src.tail = tuple(rest[2:])
        src.points_at = "path" if k == "src" else "file"
    elif k in ("src", "raw") and len(rest) > 1:
        src.tail, src.points_at = tuple(rest[1:]), "path" if k == "src" else "file"
    elif k == "commit" and len(rest) > 1:
        src.ref = rest[1]
    elif k == "releases" and rest[1:2] == ["tag"] and len(rest) > 2:
        src.ref = rest[2]
    elif k == "archive" and len(rest) > 1:
        src.ref = _strip_archive_ext("/".join(rest[1:]))
    return src


def _sourcehut(host, segs, line):
    """~user/repo/tree/<ref>/item/<path>, ~user/repo/blob/<ref>/<path>."""
    if len(segs) < 2 or not segs[0].startswith("~"):
        raise ValueError("a sourcehut url names ~user/repo")
    src = Source("sourcehut", host, f"{segs[0]}/{segs[1]}", line=line)
    rest = segs[2:]
    if rest[:1] == ["tree"] and len(rest) > 1:
        if "item" in rest[2:]:
            i = rest.index("item", 2)
            src.ref, src.file, src.points_at = "/".join(rest[1:i]), "/".join(rest[i + 1:]), "path"
        else:
            src.ref, src.points_at = "/".join(rest[1:]), "dir"
    elif rest[:1] == ["blob"] and len(rest) > 2:
        src.tail, src.points_at = tuple(rest[1:]), "file"
    elif rest[:1] in (["commit"], ["log"]) and len(rest) > 1:
        src.ref = "/".join(rest[1:])
    return src


def web_file(src, sha, path, line=None):
    """the host's page of a file at a commit, to cite; "" for a host
    without one. braces stay unquoted, so the reply's template reads
    {path} and {line}."""
    p = quote(path, safe="/{}")
    anchor = f"#L{line}" if line else ""
    if src.kind in ("github", "gitee"):
        return f"{src.origin}/{src.path}/blob/{sha}/{p}{anchor}"
    if src.kind == "gitlab":
        return f"{src.origin}/{src.path}/-/blob/{sha}/{p}{anchor}"
    if src.kind == "gitea":
        return f"{src.origin}/{src.path}/src/commit/{sha}/{p}{anchor}"
    if src.kind == "sourcehut":
        return f"{src.origin}/{src.path}/tree/{sha}/item/{p}{anchor}"
    if src.kind == "bitbucket":
        return f"{src.origin}/{src.path}/src/{sha}/{p}" + (f"#lines-{line}" if line else "")
    return ""


def raw_file(src, sha, path):
    """a url that serves the file itself (fetch reads it, pdfs included)."""
    p = quote(path)
    if src.kind == "github":
        return f"https://raw.githubusercontent.com/{src.path}/{sha}/{p}"
    if src.kind == "gitlab":
        return f"{src.origin}/{src.path}/-/raw/{sha}/{p}"
    if src.kind == "gitea":
        return f"{src.origin}/{src.path}/raw/commit/{sha}/{p}"
    if src.kind == "gitee":
        return f"https://gitee.com/{src.path}/raw/{sha}/{p}"
    if src.kind == "sourcehut":
        return f"{src.origin}/{src.path}/blob/{sha}/{p}"
    if src.kind == "bitbucket":
        return f"https://bitbucket.org/{src.path}/raw/{sha}/{p}"
    return ""


def archive_urls(src, ref, sha):
    """the host's archive of a commit (or ref), for when the git route fails."""
    at = sha or ref or "HEAD"
    if src.kind == "github":
        return [f"https://codeload.github.com/{src.path}/tar.gz/{at}"]
    if src.kind == "gitlab":
        return [f"{src.origin}/{src.path}/-/archive/{at}/{src.name}-{at.replace('/', '-')}.tar.gz"]
    if src.kind == "gitea":
        return [f"{src.origin}/{src.path}/archive/{at}.tar.gz"]
    if src.kind == "bitbucket":
        return [f"https://bitbucket.org/{src.path}/get/{at}.tar.gz"]
    if src.kind == "sourcehut":
        return [f"{src.origin}/{src.path}/archive/{ref or at}.tar.gz"]
    if src.kind == "gitee":
        return [f"https://gitee.com/{src.path}/repository/archive/{ref or at}.zip"]
    return []


# -- network ------------------------------------------------------------------------

@dataclass
class _Resp:
    status: int
    headers: dict
    body: bytes
    url: str


async def _slot(rt, bucket, gap):
    """wait for `bucket`'s next request slot, shared by every weltsuche
    process through the breakers file, and refuse while its breaker is open
    (the rule of net.Http's own spacing)."""
    wait = await rt.breakers.reserve(bucket, gap)
    if wait > 0:
        await asyncio.sleep(wait)
    is_open, reason, left = await rt.breakers.status(bucket)
    if is_open:
        raise net.Resting(f"resting {left}s: {reason}")


class _FileSink:
    """bytes to a file, written in a worker thread a few megabytes at a time."""

    def __init__(self, path):
        self.path = Path(path)
        self.fh = open(self.path, "wb")  # noqa: SIM115 - closed by close(), which every caller reaches in a finally
        self.buf = bytearray()
        self.size = 0

    async def write(self, data):
        self.buf += data
        self.size += len(data)
        if len(self.buf) >= 4 << 20:
            await self._flush()

    async def _flush(self):
        if self.buf:
            data = bytes(self.buf)
            self.buf.clear()
            await asyncio.to_thread(self.fh.write, data)

    async def close(self):
        try:
            await self._flush()
        finally:
            await asyncio.to_thread(self.fh.close)


async def _send(rt, method, url, *, headers=None, data=None, cap=8_000_000, sink=None, bucket=None,
                gap=None, spaced=True, deadline_s=None):
    """one request through the repo session, guarded as net.Http.navigate
    guards a page load: every hop goes through net.Http._hop (vetted before
    it goes out, curl pinned to the addresses that passed, the address it
    connected to checked again before any body is read), redirects followed
    here (an authorization header never follows to another scheme, host or
    port).
    the body streams: into memory up to `cap`, or for a 2xx answer into
    `sink`, so an archive or pack of up to MAX_DOWNLOAD_BYTES never sits in
    memory whole (Http.request would hold it all, navigate cuts it at
    TIMEOUT_S); an error page is kept only to ERROR_BODY_BYTES. _TooBig past
    the cap, _Slow past `deadline_s` (DOWNLOAD_DEADLINE_S, never more than
    what is left of the call), UnsafeUrl for a hop off the public web or a
    host name no request can carry, curl_cffi's DNSError for a host that
    does not resolve (nothing is sent to it), _TooManyRedirects past
    net.MAX_REDIRECTS. `gap` spaces `bucket` (one per host by default,
    GIT_GAP_S apart)."""
    gap = GIT_GAP_S if gap is None else gap
    deadline_s = min(DOWNLOAD_DEADLINE_S if deadline_s is None else deadline_s, _left(1))
    s = rt.http.session(SESSION)
    sent = {**rt.http.headers("en", document=False), **(headers or {})}
    origin = None
    for _ in range(net.MAX_REDIRECTS + 1):
        url = net.ascii_host(url)
        # a login goes only where it was meant to: the same scheme, host and
        # port (a redirect to http:// on the same host would carry it in clear)
        here = net._origin_key(url)
        host = urlsplit(url).hostname or ""
        origin = origin or here
        if here != origin:
            sent = {k: v for k, v in sent.items() if k.lower() not in ("authorization", "cookie")}
        if spaced:
            await _slot(rt, bucket or f"repo:{host}", gap)
            spaced = False  # the hops of one request go out at once, as a browser follows them
        started = time.monotonic()
        # stream=True: curl_cffi then sets a connect timeout and a low-speed
        # limit (1 byte/s for TIMEOUT_S) instead of a total one, so a long
        # download is bounded by `deadline_s` here, not cut at TIMEOUT_S
        resp = await rt.http._hop(s, method, url, headers=sent, data=data, stream=True, timeout=rt.config.TIMEOUT_S)
        try:
            location = resp.headers.get("location")
            if resp.status_code in net.REDIRECTS and location:
                if resp.status_code == 303 or (resp.status_code in (301, 302) and method == "POST"):
                    method, data = "GET", None
                url = urljoin(url, location)
                continue
            try:
                body = await _body(resp, cap, sink, deadline_s)
            except (_TooBig, TimeoutError) as e:
                log.info("repo: %s %s -> %d stopped after %.1fs: %s", method, url[:120], resp.status_code,
                         time.monotonic() - started, _why(e))
                raise
            log.info("repo: %s %s -> %d in %.1fs (%d bytes)", method, url[:120], resp.status_code,
                     time.monotonic() - started, sink.size if sink is not None else len(body))
            return _Resp(resp.status_code, dict(resp.headers), body, url)
        finally:
            if resp.quit_now is not None:
                resp.quit_now.set()
            try:
                async with asyncio.timeout(5):
                    await resp.aclose()
            except TimeoutError:
                log.warning("repo: %s did not close within 5s; curl drops it at its low-speed limit", url[:120])
    raise _TooManyRedirects(f"more than {net.MAX_REDIRECTS} redirects, last to {url[:300]}")


class _TooManyRedirects(GitError):
    """a redirect loop: a failure of the request, counted with _NET_ERRORS
    (as a GitError only the git route caught it, and an archive url that
    redirected forever was reported as a weltsuche bug, 2026-11-24)."""


async def _body(resp, cap, sink, deadline_s):
    ok = 200 <= resp.status_code < 300
    length = resp.headers.get("content-length") or ""
    if ok and length.isdigit() and int(length) > cap:
        raise _TooBig(int(length), cap)
    # an error page is read only as far as a reply shows it: a pack fetch
    # answered with http 500 and 300 mb held all of it (2026-11-24)
    keep = cap if ok else min(cap, ERROR_BODY_BYTES)
    chunks, size = [], 0
    try:
        async with asyncio.timeout(deadline_s):
            async for chunk in resp.aiter_content():
                size += len(chunk)
                if not ok and size > keep:
                    chunks.append(chunk[:max(0, keep - (size - len(chunk)))])
                    break
                if size > cap:
                    raise _TooBig(size, cap)
                if sink is not None and ok:
                    await sink.write(chunk)
                else:
                    chunks.append(chunk)
    except TimeoutError:
        raise _Slow(deadline_s, size) from None
    return b"".join(chunks)


def _why(e):
    """one line for a failed request or read."""
    if isinstance(e, RequestException):
        return f"network error: {net.describe(e)}"
    if isinstance(e, _Slow):
        return str(e)
    if isinstance(e, TimeoutError):
        return "ran out of time"
    if isinstance(e, net.UnsafeUrl):
        return f"refused: {e}"
    if isinstance(e, (GitError, PackError, _Failed, net.Resting, _TooBig)):
        return str(e)
    return f"{type(e).__name__}: {e}"


# what a request through _send can fail with, besides a status it answers
_NET_ERRORS = (RequestException, TimeoutError, net.UnsafeUrl, net.Resting, _TooBig, _TooManyRedirects)


async def _json_get(rt, url, *, headers=None, bucket=None, gap=None, what="api"):
    """a json api answer; _Failed naming the status and what the api said."""
    r = await _send(rt, "GET", url, headers={"Accept": "application/json", **(headers or {})}, cap=8_000_000,
                    bucket=bucket, gap=API_GAP_S if gap is None else gap)
    if r.status != 200:
        try:
            said = str((json.loads(r.body) or {}).get("message") or "")[:160]
        except (ValueError, AttributeError):
            said = ""  # an html error page: the status says enough
        raise _Failed(f"{what}: http {r.status}" + (f" ({said})" if said else ""))
    try:
        return json.loads(r.body)
    except ValueError as e:
        raise _Failed(f"{what}: http 200 but not json ({e})") from None


# -- git: pkt-lines, refs, fetch ------------------------------------------------------

FLUSH, DELIM = b"0000", b"0001"
_GIT_POST = {"Git-Protocol": "version=2", "Content-Type": "application/x-git-upload-pack-request",
             "Accept": "application/x-git-upload-pack-result"}


def pkt(data):
    """one pkt-line: four hex digits of length (their own included), then
    the payload."""
    data = data.encode() if isinstance(data, str) else data
    return f"{len(data) + 4:04x}".encode() + data


def pkt_lines(buf):
    """(length, payload) of each pkt-line of a whole response; lengths 0, 1
    and 2 are flush, delim and response-end."""
    out, i = [], 0
    while i + 4 <= len(buf):
        try:
            n = int(buf[i:i + 4], 16)
        except ValueError:
            raise GitError(f"not a git answer (byte {i}: {bytes(buf[i:i + 12])!r})") from None
        if n < 4:
            out.append((n, b""))
            i += 4
            continue
        out.append((n, bytes(buf[i + 4:i + n])))
        i += n
    return out


@dataclass
class Refs:
    """what a git server says about a repository: its default branch, the
    commit of each branch and tag (annotated tags peeled), whether it can
    leave blobs out of a fetch (`filter`, which a big repository needs) and
    fetch one commit without its history (`shallow`)."""
    base: str
    v2: bool
    head: str = ""
    head_sha: str = ""
    branches: dict = field(default_factory=dict)
    tags: dict = field(default_factory=dict)
    filter: bool = False
    shallow: bool = True
    # refs whose object id was not 40 hex digits: left out
    skipped: int = 0


def parse_ls_refs(refs, lines):
    """fill `refs` from ls-refs lines: <oid> <name>[ symref-target:<t>]
    [ peeled:<oid>]. an id that is not 40 hex digits is left out (and
    counted): it would go into the fetch request and into urls."""
    for n, payload in lines:
        if n < 4:
            continue
        if payload.startswith(b"ERR "):
            raise GitError(f"{refs.base}: {payload[4:].decode('utf-8', 'replace').strip()}")
        parts = payload.decode("utf-8", "replace").rstrip("\n").split(" ")
        if len(parts) < 2:
            continue
        oid, name, attrs = parts[0], parts[1], parts[2:]
        if not _HEX40.fullmatch(oid) and not (name == "HEAD" and oid == "unborn"):
            refs.skipped += 1
            continue
        peeled = next((a.split(":", 1)[1] for a in attrs if a.startswith("peeled:")), "")
        peeled = peeled if _HEX40.fullmatch(peeled) else ""
        target = next((a.split(":", 1)[1] for a in attrs if a.startswith("symref-target:")), "")
        if name == "HEAD":
            refs.head_sha = oid if _HEX40.fullmatch(oid) else ""
            refs.head = target.removeprefix("refs/heads/")
        elif name.startswith("refs/heads/"):
            refs.branches[name[11:]] = oid
        elif name.startswith("refs/tags/"):
            refs.tags[name[10:]] = peeled or oid
    if not refs.head_sha and refs.head:
        refs.head_sha = refs.branches.get(refs.head, "")
    return refs


def parse_v0(base, lines):
    """Refs out of a protocol v0 advertisement (a server without v2)."""
    refs = Refs(base=base, v2=False)
    first = True
    for n, payload in lines:
        if n < 4 or payload.startswith(b"# service="):
            continue
        line, _, caps = payload.rstrip(b"\n").partition(b"\0")
        if first:
            first = False
            words = caps.decode("utf-8", "replace").split()
            refs.filter, refs.shallow = "filter" in words, "shallow" in words
            for w in words:
                if w.startswith("symref=HEAD:"):
                    refs.head = w.split(":", 1)[1].removeprefix("refs/heads/")
        oid, _, name = line.decode("utf-8", "replace").partition(" ")
        if not _HEX40.fullmatch(oid):
            refs.skipped += 1
            continue
        if name == "HEAD":
            refs.head_sha = oid
        elif name.startswith("refs/heads/"):
            refs.branches[name[11:]] = oid
        elif name.startswith("refs/tags/"):
            tag = name[10:]
            if tag.endswith("^{}"):
                refs.tags[tag[:-3]] = oid  # the commit an annotated tag points at
            else:
                refs.tags.setdefault(tag, oid)
    if not refs.head_sha and refs.head:
        refs.head_sha = refs.branches.get(refs.head, "")
    return refs


async def ls_refs(rt, src):
    """the Refs of a repository from the first smart-http base that answers
    as a git server; GitError naming every try otherwise."""
    tried = []
    for base in src.git_bases():
        try:
            r = await _send(rt, "GET", f"{base}/info/refs?service=git-upload-pack", cap=16_000_000,
                            headers={"Git-Protocol": "version=2", "Accept": "*/*"})
        except _NET_ERRORS as e:
            tried.append(f"{base}: {_why(e)}")
            if isinstance(e, (RequestException, TimeoutError, net.UnsafeUrl)):
                # the host itself did not answer (or may not be asked): the
                # other spelling is on the same host, and would wait as long
                break
            continue
        ctype = (r.headers.get("content-type") or "").lower()
        if r.status in (401, 403, 404):
            tried.append(f"{base}: http {r.status} (no such repository, or a private one)")
            continue
        if r.status != 200 or "git-upload-pack" not in ctype:
            tried.append(f"{base}: http {r.status} {ctype or 'without a content type'}, not a git server's answer")
            continue
        lines = pkt_lines(r.body)
        if not any(p.rstrip(b"\n") == b"version 2" for _, p in lines):
            return parse_v0(base, lines)
        caps = {}
        for n, payload in lines:
            if n >= 4:
                key, _, value = payload.decode("utf-8", "replace").rstrip("\n").partition("=")
                caps[key] = value
        if caps.get("object-format", "sha1") != "sha1":
            raise GitError(f"{base}: a {caps['object-format']} repository; this reader knows sha-1 git only")
        fetch_caps = caps.get("fetch", "").split()
        body = (pkt("command=ls-refs\n") + DELIM + pkt("peel\n") + pkt("symrefs\n") + pkt("ref-prefix HEAD\n")
                + pkt("ref-prefix refs/heads/\n") + pkt("ref-prefix refs/tags/\n") + FLUSH)
        try:
            r = await _send(rt, "POST", f"{base}/git-upload-pack", data=body, cap=32_000_000, spaced=False,
                            headers=_GIT_POST)
        except _NET_ERRORS as e:
            raise GitError(f"{base}: ls-refs: {_why(e)}") from None
        if r.status != 200:
            raise GitError(f"{base}: ls-refs answered http {r.status}")
        refs = Refs(base=base, v2=True, filter="filter" in fetch_caps, shallow="shallow" in fetch_caps)
        return parse_ls_refs(refs, pkt_lines(r.body))
    raise GitError("no git server answered: " + "; ".join(tried))


def _ref_name(ref):
    """a ref as a branch or tag name: refs/heads/main is main."""
    return ref.strip().removeprefix("refs/heads/").removeprefix("refs/tags/")


def resolve_ref(refs, src, ref):
    """(ref name, commit, kind, path the url names) of what was asked: the
    `ref` argument, the url's ref, its tree/blob segments split at the
    longest branch or tag name they start with, or the default branch."""
    names = {**{k: ("tag", v) for k, v in refs.tags.items()}, **{k: ("branch", v) for k, v in refs.branches.items()}}
    tail_ref, path = "", src.file
    if src.tail:
        for i in range(len(src.tail), 0, -1):
            cand = "/".join(src.tail[:i])
            if cand in names:
                tail_ref, path = cand, "/".join(src.tail[i:])
                break
        else:
            tail_ref, path = src.tail[0], "/".join(src.tail[1:])
    # a `ref` argument wins over the url's, and the url's path still counts
    asked = (ref or src.ref or tail_ref).strip()
    if not asked or asked == "HEAD":
        if not refs.head_sha:
            raise _Failed(f"{src.label}: the repository is empty (no default branch to read)")
        return refs.head or "HEAD", refs.head_sha, "default branch", path
    name = _ref_name(asked)
    if name in names:
        kind, sha = names[name]
        return name, sha, "default branch" if name == refs.head else kind, path
    low = name.lower()
    if _HEX40.fullmatch(low):
        return low, low, "commit", path
    if re.fullmatch(r"[0-9a-f]{7,39}", low):
        tips = {sha for _, sha in names.values()} | ({refs.head_sha} if refs.head_sha else set())
        hit = [sha for sha in tips if sha.startswith(low)]
        if len(hit) == 1:
            return low, hit[0], "commit", path
        raise _Failed(f"{name} looks like a short commit id; git fetches a commit by its full 40-character id "
                      f"(the host's page of the commit shows it)")
    close = difflib.get_close_matches(name, list(names), n=5, cutoff=0.5)
    some = ", ".join(close or sorted(refs.branches)[:8])
    raise _Failed(f"{src.label} has no branch or tag {name!r}"
                  + (f"; {'close names' if close else 'branches'}: {some}" if some else ""))


class _PackSink:
    """a git fetch answer, demultiplexed while it streams: section lines
    (shallow-info, acknowledgments) are read, the pack's side band 1 goes
    to `out`, band 2 (progress) is dropped, band 3 is the server's error.
    the pack header names the object count first; past `max_objects` the
    transfer stops (_TooBig) before any file arrives."""

    def __init__(self, out, v2, max_objects=None):
        self.out, self.v2, self.max_objects = out, v2, max_objects
        self.buf = bytearray()
        self.in_pack = False
        self.head = bytearray()
        self.objects = None
        self.size = 0
        # the last lines before the pack, for an error that names them: a
        # server that sends millions of lines first must not fill memory
        self.lines = deque(maxlen=16)

    async def write(self, data):
        self.size += len(data)
        self.buf += data
        i, buf = 0, self.buf
        while len(buf) - i >= 4:
            try:
                n = int(buf[i:i + 4], 16)
            except ValueError:
                raise GitError(f"the fetch answer is not git's ({bytes(buf[i:i + 16])!r})") from None
            if n < 4:
                i += 4
                continue
            if len(buf) - i < n:
                break
            await self._line(bytes(buf[i + 4:i + n]))
            i += n
        del buf[:i]

    async def _line(self, payload):
        if not self.in_pack:
            text = payload.rstrip(b"\n")
            self.lines.append(text[:200])
            if text.startswith(b"ERR "):
                raise GitError(f"the git server refused: {text[4:].decode('utf-8', 'replace')}")
            # v2 names the section; v0 sends the pack after its NAK or ACK
            if text == b"packfile" or (not self.v2 and (text == b"NAK" or text.startswith(b"ACK "))):
                self.in_pack = True
            return
        band, data = payload[:1], payload[1:]
        if band == b"\x01":
            if self.objects is None:
                self.head += data[:12 - len(self.head)]
                if len(self.head) >= 12:
                    if bytes(self.head[:4]) != b"PACK":
                        raise GitError(f"the fetch answer carries no pack ({bytes(self.head)!r})")
                    self.objects = int.from_bytes(self.head[8:12], "big")
                    if self.max_objects is not None and self.objects > self.max_objects:
                        raise _TooBig(self.size, self.max_objects, self.objects)
            await self.out.write(data)
        elif band == b"\x03":
            raise GitError(f"the git server failed: {data.decode('utf-8', 'replace').strip()}")


async def fetch_pack(rt, refs, wants, dest, *, deepen, filter_spec=None, cap=None, max_objects=None, deadline_s=None):
    """the objects `wants` names as a pack file at `dest`: a commit with
    deepen=True (one commit and its files, as `git clone --depth 1`), blob
    ids without. (pack bytes, object count). progress is asked for on
    purpose: a server that takes long to compute a big pack sends progress
    meanwhile, which keeps curl's low-speed limit from cutting the wait.
    GitError, _TooBig, TimeoutError or RequestException otherwise; `dest`
    may then hold a partial file, which the caller deletes."""
    if refs.v2:
        args = ["ofs-delta"] + (["deepen 1"] if deepen else []) + \
               ([f"filter {filter_spec}"] if filter_spec else []) + [f"want {w}" for w in wants] + ["done"]
        body = pkt("command=fetch\n") + DELIM + b"".join(pkt(a + "\n") for a in args) + FLUSH
        headers = _GIT_POST
    else:
        caps = "side-band-64k ofs-delta" + (" shallow" if deepen else "") + (" filter" if filter_spec else "")
        lines = [f"want {wants[0]} {caps}\n"] + [f"want {w}\n" for w in wants[1:]]
        lines += (["deepen 1\n"] if deepen else []) + ([f"filter {filter_spec}\n"] if filter_spec else [])
        body = b"".join(pkt(x) for x in lines) + FLUSH + pkt("done\n")
        headers = {k: v for k, v in _GIT_POST.items() if k != "Git-Protocol"}
    out = _FileSink(dest)
    sink = _PackSink(out, refs.v2, MAX_PACK_OBJECTS if max_objects is None else min(max_objects, MAX_PACK_OBJECTS))
    try:
        r = await _send(rt, "POST", f"{refs.base}/git-upload-pack", data=body, sink=sink, headers=headers,
                        cap=MAX_DOWNLOAD_BYTES if cap is None else cap, deadline_s=deadline_s)
    finally:
        await out.close()
    if r.status != 200:
        said = " ".join(r.body[:300].decode("utf-8", "replace").split())
        raise GitError(f"fetch answered http {r.status}" + (f": {said}" if said else ""))
    if not sink.in_pack or sink.objects is None:
        raise GitError("the fetch answer ended without a pack ("
                       + "; ".join(x.decode("utf-8", "replace") for x in list(sink.lines)[-4:]) + ")")
    return out.size, sink.objects


# -- reading a pack -----------------------------------------------------------------------

_COMMIT, _TREE, _BLOB, _TAG, _OFS_DELTA, _REF_DELTA = 1, 2, 3, 4, 6, 7
_TYPE_NAME = {_COMMIT: b"commit", _TREE: b"tree", _BLOB: b"blob", _TAG: b"tag"}


def git_id(kind, data):
    """the git object id of `data` as an object of `kind` (1 commit, 2
    tree, 3 blob, 4 tag)."""
    h = hashlib.sha1(_TYPE_NAME[kind] + b" " + str(len(data)).encode() + b"\0")
    h.update(data)
    return h.hexdigest()


def apply_delta(base, delta, limit=None):
    """git's delta format: source and target size, then copy (from the base)
    and insert (literal) instructions. the result never grows past the size
    the delta announced (one copy instruction byte copies 64 kb, so a delta
    could otherwise make gigabytes before its size was checked), and a
    target past `limit` is _TooLarge before anything is made."""
    pos, n = 0, len(delta)

    def varint():
        nonlocal pos
        value = shift = 0
        while True:
            c = delta[pos]
            pos += 1
            value |= (c & 0x7F) << shift
            shift += 7
            if not c & 0x80:
                return value

    try:
        src_size, dst_size = varint(), varint()
        if src_size != len(base):
            raise PackError(f"a delta for a {src_size}-byte base was given {len(base)} bytes")
        if limit is not None and dst_size > limit:
            raise _TooLarge(f"a delta makes {dst_size:,} bytes")
        out = bytearray()
        while pos < n:
            op = delta[pos]
            pos += 1
            if op & 0x80:
                offset = size = 0
                for i in range(4):
                    if op & (1 << i):
                        offset |= delta[pos] << (8 * i)
                        pos += 1
                for i in range(3):
                    if op & (0x10 << i):
                        size |= delta[pos] << (8 * i)
                        pos += 1
                size = size or 0x10000
                if offset + size > len(base):
                    raise PackError("a delta copies past the end of its base")
                if len(out) + size > dst_size:
                    raise PackError(f"a delta writes past the {dst_size:,} bytes it announced")
                out += base[offset:offset + size]
            elif op:
                if len(out) + op > dst_size:
                    raise PackError(f"a delta writes past the {dst_size:,} bytes it announced")
                out += delta[pos:pos + op]
                pos += op
            else:
                raise PackError("a delta holds the reserved instruction 0")
    except IndexError:
        raise PackError("a delta is cut off") from None
    if len(out) != dst_size:
        raise PackError(f"a delta made {len(out)} bytes, not the {dst_size} it announced")
    return bytes(out)


class PackReader:
    """the objects of a git pack (version 2 or 3), deltas applied. `scan`
    reads every object once, in pack order, and hands each to a callback
    with its id; a delta's base comes from a cache of recent objects or is
    read again. ids are computed here (sha-1 of the object), so a pack
    needs no .idx file."""

    CACHE_BYTES = 96 << 20
    # git itself refuses deltas deeper than 4095
    MAX_CHAIN = 5000

    def __init__(self, buf, *, max_object=None, stop=None, budget=None):
        self.buf = buf
        if len(buf) < 32 or bytes(buf[:4]) != b"PACK":
            raise PackError("not a git pack (no PACK header)")
        version = int.from_bytes(buf[4:8], "big")
        if version not in (2, 3):
            raise PackError(f"pack version {version}; this reader knows 2 and 3")
        self.count = int.from_bytes(buf[8:12], "big")
        if self.count > MAX_PACK_OBJECTS:
            raise PackError(f"the pack holds {self.count:,} objects, more than the {MAX_PACK_OBJECTS:,} read here")
        self.at = {}       # offset -> (type, base, data offset, size)
        self.ids = {}      # object id -> offset
        self.cache = OrderedDict()
        self.cached = 0
        self.end = 12
        # objects bigger than this are inflated only to find their end, and
        # left out with every delta made from them (`dropped`, offsets)
        self.max_object = MAX_OBJECT_BYTES if max_object is None else max_object
        self.dropped = set()
        self.stop = stop
        # every byte inflated or made by a delta counts: past the budget the
        # scan stops, named, instead of inflating a bomb for minutes
        self.budget = max(INFLATE_MIN_BUDGET, INFLATE_RATIO * len(buf)) if budget is None else budget
        self.work = 0

    def _check(self, produced=0):
        self.work += produced
        if self.work > self.budget:
            raise PackError(f"the pack inflates to more than {self.budget / 1e9:.1f} gb, past what a pack of "
                            f"{len(self.buf) / 1e6:.1f} mb holds (a decompression bomb?); stopped")
        if self.stop is not None and self.stop.is_set():
            raise PackError("stopped")

    def _header(self, pos):
        buf, start = self.buf, pos
        c = buf[pos]
        pos += 1
        kind, size, shift = (c >> 4) & 7, c & 0x0F, 4
        while c & 0x80:
            c = buf[pos]
            pos += 1
            size |= (c & 0x7F) << shift
            shift += 7
        base = None
        if kind == _OFS_DELTA:
            c = buf[pos]
            pos += 1
            back = c & 0x7F
            while c & 0x80:
                c = buf[pos]
                pos += 1
                back = ((back + 1) << 7) | (c & 0x7F)
            base = start - back
            if not 12 <= base < start:
                raise PackError(f"the delta at byte {start} points outside the pack")
        elif kind == _REF_DELTA:
            base = bytes(buf[pos:pos + 20]).hex()
            pos += 20
        elif kind not in _TYPE_NAME:
            raise PackError(f"object type {kind} at byte {start}")
        return kind, base, pos, size

    def _inflate(self, pos, size, keep=True):
        """(data, end) of the zlib stream at `pos`, which must inflate to
        exactly `size` bytes. never more than `size` is made (zeros
        declared as 10 bytes inflated whole before, 150 mb held for a
        145 kb object, 2026-11-24), and output comes a few megabytes at a
        time; with keep=False it is only counted (data None)."""
        d = zlib.decompressobj()
        step = size + 64 if size < (1 << 20) else (1 << 20)
        parts, start, got, pending = [], pos, 0, b""
        try:
            while True:
                if not pending:
                    pending = self.buf[pos:pos + step]
                    if not pending:
                        raise PackError(f"the object at byte {start} is cut off")
                    pos += len(pending)
                    step = max(step, 1 << 16)
                before = len(pending)
                # max_length 0 means unlimited to zlib: always ask for one more
                data = d.decompress(pending, min(size - got, 4 << 20) + 1)
                pending = d.unconsumed_tail
                got += len(data)
                if got > size:
                    raise PackError(f"the object at byte {start} inflates past the {size:,} bytes it declares")
                self._check(len(data))
                if keep:
                    parts.append(data)
                if d.eof:
                    pos -= len(d.unused_data)
                    break
                if not data and len(pending) == before:
                    raise PackError(f"the object at byte {start} does not inflate")
        except zlib.error as e:
            raise PackError(f"the object at byte {start} does not inflate ({e})") from None
        if got != size:
            raise PackError(f"the object at byte {start} inflates to {got} bytes, not {size}")
        return (b"".join(parts) if keep else None), pos

    def _remember(self, offset, item):
        if offset in self.cache:
            return
        self.cache[offset] = item
        self.cached += len(item[1])
        while self.cached > self.CACHE_BYTES and len(self.cache) > 1:
            _, (_, old) = self.cache.popitem(last=False)
            self.cached -= len(old)

    def content(self, offset):
        """(type, data) of the object at `offset`, its delta chain applied."""
        chain, cur = [], offset
        while True:
            hit = self.cache.get(cur)
            if hit is not None:
                self.cache.move_to_end(cur)
                break
            if cur in self.dropped:
                raise _TooLarge(f"its base at byte {cur} was too big to keep")
            item = self.at.get(cur)
            if item is None:
                # an offset delta that points into the middle of an object
                # (a KeyError, reported as a weltsuche bug, before 2026-11-24)
                raise PackError(f"a delta names byte {cur} as its base, where no object starts")
            kind, base, data_at, size = item
            if kind in (_OFS_DELTA, _REF_DELTA):
                chain.append(cur)
                if len(chain) > self.MAX_CHAIN:
                    raise PackError(f"a delta chain longer than {self.MAX_CHAIN:,} (a loop in the pack)")
                cur = base if kind == _OFS_DELTA else self.ids.get(base)
                if cur is None:
                    raise PackError(f"the delta base {base} is not in the pack (a thin pack)")
                continue
            hit = (kind, self._inflate(data_at, size)[0])
            self._remember(cur, hit)
            break
        kind, data = hit
        for off in reversed(chain):
            _, _, data_at, size = self.at[off]
            data = apply_delta(data, self._inflate(data_at, size)[0], self.max_object)
            self._check(len(data))
            self._remember(off, (kind, data))
        return kind, data

    def scan(self, on_object, stop=None):
        """call on_object(id, type, data) for every object; returns how many.
        an object past max_object is left out (`dropped`), and so is every
        delta made from it."""
        if stop is not None:
            self.stop = stop
        pos, pending, seen = 12, [], 0
        try:
            for i in range(self.count):
                if i % 64 == 0:
                    self._check()
                start = pos
                kind, base, data_at, size = self._header(pos)
                self.at[start] = (kind, base, data_at, size)
                big = kind in _TYPE_NAME and size > self.max_object
                raw, pos = self._inflate(data_at, size, keep=not big)
                if big:
                    self.dropped.add(start)
                    continue
                if kind == _REF_DELTA and base not in self.ids:
                    pending.append((start, raw))
                    continue
                if kind in (_OFS_DELTA, _REF_DELTA):
                    try:
                        bkind, bdata = self.content(base if kind == _OFS_DELTA else self.ids[base])
                        raw = apply_delta(bdata, raw, self.max_object)
                    except _TooLarge:
                        self.dropped.add(start)
                        continue
                    kind = bkind
                    self._check(len(raw))
                self._found(start, kind, raw, on_object)
                seen += 1
        except (IndexError, ValueError, OverflowError) as e:
            raise PackError(f"the pack is cut off or malformed ({type(e).__name__})") from None
        except MemoryError:
            raise PackError("the pack needs more memory than there is to read") from None
        self.end = pos
        # ref deltas whose base came after them in the pack
        while pending:
            left = []
            for start, raw in pending:
                self._check()
                base = self.at[start][1]
                if base not in self.ids:
                    left.append((start, raw))
                    continue
                try:
                    bkind, bdata = self.content(self.ids[base])
                    made = apply_delta(bdata, raw, self.max_object)
                except _TooLarge:
                    self.dropped.add(start)
                    continue
                self._check(len(made))
                self._found(start, bkind, made, on_object)
                seen += 1
            if len(left) == len(pending):
                if self.dropped:
                    # their bases may be the objects too big to keep, whose
                    # ids are never computed: left out with them
                    self.dropped.update(start for start, _ in left)
                    break
                raise PackError(f"{len(left)} deltas name bases that are not in the pack (a thin pack)")
            pending = left
        return seen

    def _found(self, start, kind, data, on_object):
        oid = git_id(kind, data)
        self.ids[oid] = start
        self._remember(start, (kind, data))
        on_object(oid, kind, data)

    def verify(self):
        """the pack's trailing sha-1, over everything before it."""
        self._check()
        want = bytes(self.buf[self.end:self.end + 20])
        with memoryview(self.buf) as view:
            part = view[:self.end]
            try:
                got = hashlib.sha1(part).digest()
            finally:
                part.release()  # an mmap cannot close while a view of it lives
        if want != got:
            raise PackError("the pack's checksum does not match (a corrupt or cut-off download)")


def tree_entries(data):
    """(mode, name, id) of each entry of a tree object."""
    out, i, n = [], 0, len(data)
    try:
        while i < n:
            sp = data.index(b" ", i)
            nul = data.index(b"\0", sp)
            if nul + 21 > n:
                raise ValueError
            out.append((data[i:sp], data[sp + 1:nul], data[nul + 1:nul + 21].hex()))
            i = nul + 21
    except ValueError:
        raise PackError("a tree object is malformed") from None
    return out


def _who(raw):
    """(name, iso date) of an author or committer line, "Name <mail>
    1700000000 +0000", read from the right without a regex: a crafted line
    of " <" repeated made the old pattern quadratic, and a timestamp past
    the year 9999 raised OverflowError out of the pack reading (2026-11-24)."""
    raw = raw.strip()
    try:
        rest, stamp, tz = raw.rsplit(b" ", 2)
        if not (stamp.isdigit() and len(tz) == 5 and tz[:1] in b"+-" and tz[1:].isdigit() and rest.endswith(b">")):
            raise ValueError
        name = rest.rsplit(b" <", 1)[0] if b" <" in rest else b""
        offset = timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5])) * (-1 if tz[:1] == b"-" else 1)
        return (name[:200].decode("utf-8", "replace"),
                datetime.fromtimestamp(int(stamp), timezone(offset)).isoformat())
    except (ValueError, OverflowError, OSError):
        return raw[:80].decode("utf-8", "replace"), ""


def parse_commit(oid, data):
    """(tree id, Commit) of a commit object."""
    head, _, message = data.partition(b"\n\n")
    tree, author, date = "", "", ""
    for line in head.split(b"\n"):
        if line.startswith(b"tree "):
            tree = line[5:].decode("ascii", "replace")
        elif line.startswith(b"author "):
            author, date = _who(line[7:])
    subject = message.decode("utf-8", "replace").strip().split("\n", 1)[0][:200]
    return tree, Commit(sha=oid, date=date, author=author, subject=subject)


def walk_tree(trees, root, notes):
    """[path, size, id, kind, target] of every file under the tree `root`,
    sorted by path: kind "f" a file (its size and text/binary kind are set
    from the store later), "l" a link (its blob is the target), "s" a
    submodule (a commit of another repository)."""
    out, stack = [], [(root, "", 0)]
    bad = deep = long_ = latin = visits = chars = 0
    missing = []
    while stack:
        oid, prefix, depth = stack.pop()
        data = trees.get(oid)
        if data is None:
            missing.append(prefix or "/")
            continue
        for mode, raw_name, child in tree_entries(data):
            try:
                name = raw_name.decode("utf-8")
            except UnicodeDecodeError:
                # a name in another encoding (latin-1 from an old import),
                # read byte for byte: "replace" made b"\xe9.txt" and
                # b"\xe8.txt" one path, and one of the files vanished
                name = raw_name.decode("latin-1")
                latin += 1
            if name in ("", ".", "..") or "/" in name:
                bad += 1
                continue
            path = prefix + name
            if len(path) > MAX_PATH_CHARS:
                long_ += 1
                continue
            visits += 1
            # git once wrote folders as 040000 (git fsck: zeroPaddedFilemode)
            if mode in (b"40000", b"040000"):
                if depth < MAX_TREE_DEPTH:
                    stack.append((child, path + "/", depth + 1))
                else:
                    deep += 1
            else:
                out.append([path, -1, child, "s" if mode == b"160000" else "l" if mode == b"120000" else "f", ""])
                chars += len(path)
        if len(out) > MAX_FILES or visits > MAX_TREE_VISITS or chars > MAX_LISTING_CHARS:
            # folders count too: a tree of folders only (git-bomb's shape,
            # ten of them on each of ten levels) never reached the file cap
            notes.append(f"more than {min(len(out), MAX_FILES):,} files, {visits:,} entries or "
                         f"{MAX_LISTING_CHARS // 1_000_000} million characters of paths; the listing stops there")
            break
    if missing:
        notes.append(f"{len(missing):,} folders are missing from the pack: " + ", ".join(missing[:5])
                     + (" …" if len(missing) > 5 else ""))
    if bad:
        notes.append(f"{bad} tree entries with impossible names were left out")
    if deep:
        notes.append(f"{deep:,} folders deeper than {MAX_TREE_DEPTH} levels were left out")
    if long_:
        notes.append(f"{long_:,} paths longer than {MAX_PATH_CHARS:,} characters were left out")
    if latin:
        notes.append(f"{latin:,} names are not utf-8; shown as latin-1")
    out.sort(key=lambda e: e[0])
    return out


# -- the store ------------------------------------------------------------------------------

def _is_binary(data):
    return b"\0" in data[:8192]


class _Writer:
    """file contents into a zip, each once, named by its git blob id; a
    binary one carries the member comment "b"."""

    def __init__(self, path):
        self.path = Path(path)
        self.zip = zipfile.ZipFile(self.path, "w", allowZip64=True)
        self.ids = {}
        self.bytes = 0

    def put(self, oid, data):
        if oid in self.ids:
            return
        binary = _is_binary(data)
        info = zipfile.ZipInfo(oid, date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.comment = b"b" if binary else b""
        self.zip.writestr(info, data, compresslevel=1)
        self.ids[oid] = (len(data), binary)
        self.bytes += len(data)

    def close(self):
        self.zip.close()


def build_from_pack(pack_path, commit, zip_path, listing_only, stop=None):
    """(index fields, notes) of a fetched pack: its blobs into `zip_path`
    (none when `listing_only`), the commit's tree walked into entries."""
    notes, trees, commits, tags = [], {}, {}, {}
    writer = None if listing_only else _Writer(zip_path)
    try:
        with open(pack_path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            reader = PackReader(buf, stop=stop)

            def on_object(oid, kind, data):
                if kind == _BLOB:
                    # past either cap a file is listed as not kept; read
                    # fetches it on its own
                    if writer is not None and len(data) <= MAX_BLOB_BYTES and writer.bytes + len(data) <= MAX_STORE_BYTES:
                        writer.put(oid, data)
                elif kind == _TREE:
                    trees[oid] = data
                elif kind == _COMMIT:
                    commits[oid] = data
                else:
                    tags[oid] = data

            reader.scan(on_object, stop)
            reader.verify()
            if reader.dropped:
                notes.append(f"{len(reader.dropped):,} objects in the pack were over {MAX_OBJECT_BYTES // 1_000_000} mb: "
                             f"read past, not kept (files among them are listed as not-kept)")
            reader = None  # it holds the mmap, which closes with this block
    finally:
        if writer is not None:
            writer.close()
    oid = commit
    for _ in range(4):  # an annotated tag points at its commit
        m = re.search(rb"^object ([0-9a-f]{40})", tags.get(oid, b""), re.M)
        if not m:
            break
        oid = m.group(1).decode()
    if oid not in commits:
        if len(commits) != 1:
            raise PackError(f"the commit {commit} is not in the pack ({len(commits)} commits are)")
        oid = next(iter(commits))
        notes.append(f"the pack holds commit {oid[:12]}, not the {commit[:12]} asked for; it is what is shown")
    root, info = parse_commit(oid, commits[oid])
    entries = walk_tree(trees, root, notes)
    ids = writer.ids if writer is not None else {}
    links = []
    for e in entries:
        have = ids.get(e[2])
        if e[3] == "f":
            if have is None:
                e[3] = "o"
            else:
                e[1], e[3] = have[0], "b" if have[1] else "f"
        elif e[3] == "l" and have is not None:
            e[1] = have[0]
            links.append(e)
    if links:
        with zipfile.ZipFile(zip_path) as z:
            for e in links:
                e[4] = z.read(e[2])[:4096].decode("utf-8", "replace")
    return {"commit": info.model_dump(), "sha": oid, "files": entries,
            "kept_bytes": writer.bytes if writer is not None else 0}, notes


def build_blob_zip(pack_path, zip_path, stop=None, max_object=None):
    """the blobs of a pack (fetched by id for a big repository) into a zip;
    ({id: (size, binary)}, how many were too big to keep: over
    MAX_FETCH_BLOB_BYTES, a file read on its own may be bigger than a
    pack's)."""
    writer = _Writer(zip_path)
    try:
        with open(pack_path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            reader = PackReader(buf, stop=stop,
                                max_object=MAX_FETCH_BLOB_BYTES if max_object is None else max_object)
            reader.scan(lambda oid, kind, data: writer.put(oid, data) if kind == _BLOB else None, stop)
            reader.verify()
            dropped = len(reader.dropped)
            reader = None  # it holds the mmap, which closes with this block
    finally:
        writer.close()
    return dict(writer.ids), dropped


def _text_name(name):
    """(a tar member's name as text, whether it was not utf-8). tarfile
    decodes bytes that are not utf-8 as lone surrogates, which no json can
    hold: the index write of a tarball with latin-1 names failed with an
    internal UnicodeEncodeError (2026-11-24). such a folder or file name is
    read as latin-1, byte for byte, as the tree walk reads one."""
    try:
        name.encode("utf-8")
        return name, False
    except UnicodeEncodeError:
        parts = []
        for seg in name.encode("utf-8", "surrogateescape").split(b"/"):
            try:
                parts.append(seg.decode("utf-8"))
            except UnicodeDecodeError:
                parts.append(seg.decode("latin-1"))
        return "/".join(parts), True


def member_path(name):
    """an archive member's name as a repository path; None for one that
    climbs out of the archive ("..") or names nothing."""
    if "\0" in name:
        return None
    parts = []
    for p in name.replace("\\", "/").split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            return None
        parts.append(p)
    return "/".join(parts) or None


def _strip_top(entries):
    """drop the one folder every member sits in (github's repo-<sha>/, npm's
    package/, an sdist's name-version/)."""
    tops = {e[0].split("/", 1)[0] for e in entries}
    if len(tops) != 1 or any("/" not in e[0] for e in entries):
        return ""
    top = tops.pop()
    for e in entries:
        e[0] = e[0][len(top) + 1:]
    return top


def build_from_archive(archive_path, zip_path, stop=None):
    """(index fields, notes) of a downloaded .tar.* or .zip: regular files
    into the zip, links listed with their targets (never followed); devices,
    fifos, names that climb out (..) and encrypted members skipped and
    counted. nothing is extracted to the disk under its own name."""
    notes, skipped, entries, meta = [], Counter(), [], {}
    kind = _sniff(archive_path)
    # a tar is known by its first bytes before a zip is looked for at its
    # end: a .tar holding a zip test fixture near its end was read as that
    # zip, and its own files were gone (2026-11-24)
    is_zip = kind == "zip" or (not kind and zipfile.is_zipfile(archive_path))
    writer = _Writer(zip_path)
    try:
        if is_zip:
            try:
                _zip_members(archive_path, writer, entries, skipped, stop)
            except _ZIP_ERRORS as e:
                raise PackError(f"not a readable zip archive ({type(e).__name__}: {e})") from None
        else:
            try:
                _tar_members(archive_path, kind, writer, entries, skipped, meta, notes, stop)
            except _TAR_ERRORS as e:
                raise PackError(f"not a readable tar or zip archive ({type(e).__name__}: {e})") from None
    finally:
        writer.close()
    # members that name one path (a/./b and a/b, a\b, a name given twice)
    # were listed twice; the last wins, as an unpacker writes it
    unique = list({e[0]: e for e in entries}.values())
    if len(unique) < len(entries):
        skipped["earlier members whose path a later member repeats"] += len(entries) - len(unique)
        entries = unique
    top = _strip_top(entries)
    notes += [f"{n:,} {reason} skipped" for reason, n in skipped.items()]
    comment = meta.get("comment", "")
    sha = comment if _HEX40.fullmatch(comment) else ""
    commit = Commit(sha=sha, date=meta.get("date", "")).model_dump() if sha else None
    entries.sort(key=lambda e: e[0])
    return {"commit": commit, "sha": sha, "files": entries, "kept_bytes": writer.bytes, "top": top}, notes


def _amount(n):
    """a byte count to read: 3.0 gb, 64 mb, 512 kb."""
    return f"{n / 1e9:.1f} gb" if n >= 1e9 else f"{n / 1e6:.0f} mb" if n >= 1e6 else f"{n / 1e3:.0f} kb"


def _sniff(path):
    """what an archive is, by its first bytes: gz, bz2, xz, zst, zip, tar,
    or "" (an old tar without the ustar mark, or a zip behind a stub)."""
    with open(path, "rb") as fh:
        head = fh.read(512)
    for magic, kind in ((b"\x1f\x8b", "gz"), (b"BZh", "bz2"), (b"\xfd7zXZ\x00", "xz"), (b"\x28\xb5\x2f\xfd", "zst"),
                        (b"PK\x03\x04", "zip"), (b"PK\x05\x06", "zip")):
        if head.startswith(magic):
            return kind
    return "tar" if head[257:262] == b"ustar" else ""


class _Unpacked:
    """a tar's decompressed stream, read through two caps: MAX_UNPACKED_BYTES
    in all, and TAR_HEADER_MAX_BYTES of tar's own headers between two
    members (a pax header of 200 mb is a bomb, not a header; tarfile reads
    one whole). allow(n) opens the window for a member's n bytes. PackError
    past either cap, or once `stop` is set."""

    def __init__(self, fh, stop):
        self.fh, self.stop = fh, stop
        self.total = 0
        self.window = TAR_HEADER_MAX_BYTES

    def allow(self, n):
        self.window = n + TAR_HEADER_MAX_BYTES

    def read(self, n=-1):
        data = self.fh.read(1 << 20 if n is None or n < 0 else min(n, 4 << 20))
        self.total += len(data)
        self.window -= len(data)
        if self.total > MAX_UNPACKED_BYTES:
            raise PackError(f"the archive unpacks to more than {_amount(MAX_UNPACKED_BYTES)} (a bomb?); stopped")
        if self.window < 0:
            raise PackError(f"a tar header of more than {_amount(TAR_HEADER_MAX_BYTES)} (a bomb, not a header); stopped")
        if self.stop is not None and self.stop.is_set():
            raise PackError("stopped")
        return data


def _decompressed(path, kind):
    if kind == "gz":
        return gzip.open(path, "rb")
    if kind == "bz2":
        return bz2.open(path, "rb")
    if kind == "xz":
        return lzma.open(path, "rb")
    if kind == "zst":
        if _zstd is None:
            raise PackError("a .tar.zst needs python 3.14 (compression.zstd) to be read")
        return _zstd.open(path, "rb")
    return open(path, "rb")  # noqa: SIM115 - closed with the tar below


def _tar_members(path, kind, writer, entries, skipped, meta, notes, stop):
    """the members of a tar, read once in order from a stream this module
    decompresses itself, so the caps of _Unpacked hold for every byte
    tarfile asks for (its own "r|*" read anything it was given)."""
    chars = not_utf8 = 0
    with _decompressed(path, kind) as raw:
        capped = _Unpacked(raw, stop)
        with tarfile.open(fileobj=capped, mode="r|") as tar:
            for i, m in enumerate(tar):
                if i % 64 == 0 and stop is not None and stop.is_set():
                    raise PackError("stopped")
                size = max(0, m.size) if m.isreg() else 0
                if capped.total + size > MAX_UNPACKED_BYTES:
                    # stopped before the member is skipped: skipping means
                    # inflating it, and a 2 gb member of zeros took 20 s
                    notes.append(f"the archive unpacks to more than {_amount(MAX_UNPACKED_BYTES)}; members from "
                                 f"{m.name[:200]} on were not read")
                    break
                capped.allow(size + 511)
                text, latin = _text_name(m.name)
                not_utf8 += latin
                name = member_path(text)
                if name is None:
                    skipped["members with names outside the archive (..)"] += 1
                    continue
                if len(name) > MAX_PATH_CHARS:
                    skipped[f"members with paths longer than {MAX_PATH_CHARS:,} characters"] += 1
                    continue
                if m.isreg():
                    if m.size > MAX_BLOB_BYTES or writer.bytes + m.size > MAX_STORE_BYTES:
                        entries.append([name, m.size, "", "o", ""])
                    else:
                        data = tar.extractfile(m).read()
                        oid = git_id(_BLOB, data)
                        writer.put(oid, data)
                        entries.append([name, len(data), oid, "b" if _is_binary(data) else "f", ""])
                        if not meta.get("date") and m.mtime:
                            # git archive stamps every member with the commit's time
                            try:
                                meta["date"] = datetime.fromtimestamp(m.mtime, timezone.utc).isoformat()
                            except (ValueError, OverflowError, OSError):
                                pass  # a time past the year 9999 is no date to show
                elif m.issym() or m.islnk():
                    target = _text_name(m.linkname[:4096])[0]
                    entries.append([name, len(target), "", "l", target])
                elif not m.isdir():
                    skipped["devices, fifos and other special members"] += 1
                    continue
                else:
                    continue
                chars += len(name)
                if len(entries) >= MAX_FILES or chars > MAX_LISTING_CHARS:
                    skipped[f"members past the first {len(entries):,} (or {MAX_LISTING_CHARS // 1_000_000} million "
                            f"characters of paths)"] += 1
                    break
            # git archive writes the commit id into the pax global header
            meta["comment"] = str(tar.pax_headers.get("comment", "")).strip()
    if not_utf8:
        notes.append(f"{not_utf8:,} member names are not utf-8; shown as latin-1")


_ZIP_ERRORS = (zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error, EOFError, OSError, ValueError)
_TAR_ERRORS = (tarfile.TarError, EOFError, zlib.error, OSError, lzma.LZMAError, ValueError) + \
    ((_zstd.ZstdError,) if _zstd is not None else ())
# zipfile reads the whole central directory into memory and makes an object
# of every member before the first is read: a 300 mb zip of members that all
# point at one tiny file would hold millions of them
MAX_ZIP_DIRECTORY_BYTES = 64_000_000


def _zip_members(path, writer, entries, skipped, stop):
    with open(path, "rb") as fh:
        directory = formats.zip_directory_size(fh)
    if directory is not None and directory > MAX_ZIP_DIRECTORY_BYTES:
        raise PackError(f"the zip's directory is {directory / 1e6:.0f} mb (millions of members), more than the "
                        f"{MAX_ZIP_DIRECTORY_BYTES // 1_000_000} mb read here")
    chars = 0
    with zipfile.ZipFile(path) as z:
        for i, info in enumerate(z.infolist()):
            if stop is not None and i % 16 == 0 and stop.is_set():
                raise PackError("stopped")
            if info.is_dir():
                continue
            name = member_path(info.filename)
            if name is None:
                skipped["members with names outside the archive (..)"] += 1
                continue
            if len(name) > MAX_PATH_CHARS:
                skipped[f"members with paths longer than {MAX_PATH_CHARS:,} characters"] += 1
                continue
            chars += len(name)
            if chars > MAX_LISTING_CHARS:
                skipped[f"members past {MAX_LISTING_CHARS // 1_000_000} million characters of paths"] += 1
                break
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                try:
                    target = z.read(info)[:4096].decode("utf-8", "replace")
                except _ZIP_ERRORS:
                    target = ""  # the target is only shown; the link is listed either way
                entries.append([name, len(target), "", "l", target])
                continue
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                skipped["devices, fifos and other special members"] += 1
                continue
            if info.flag_bits & 0x1:
                skipped["encrypted members"] += 1
                continue
            if info.file_size > MAX_BLOB_BYTES or writer.bytes + info.file_size > MAX_STORE_BYTES:
                entries.append([name, info.file_size, "", "o", ""])
                continue
            try:
                with z.open(info) as fh:
                    # bounded: a member's header may lie about its size
                    data = fh.read(MAX_BLOB_BYTES + 1)
            except _ZIP_ERRORS as e:
                skipped[f"unreadable members ({type(e).__name__})"] += 1
                continue
            if len(data) > MAX_BLOB_BYTES:
                entries.append([name, len(data), "", "o", ""])
                continue
            oid = git_id(_BLOB, data)
            writer.put(oid, data)
            entries.append([name, len(data), oid, "b" if _is_binary(data) else "f", ""])
            if len(entries) >= MAX_FILES:
                skipped[f"members past the first {MAX_FILES:,}"] += 1
                break


@dataclass(frozen=True)
class _Entry:
    path: str
    size: int
    oid: str
    kind: str  # f text, b binary, o not kept, l link, s submodule
    target: str = ""


class _Store:
    """a stored copy: its index (parsed once per change of the file) and the
    zips that hold the contents (the main one, and for a big repository the
    blobs fetched since)."""

    def __init__(self, folder, index, extra):
        self.folder = Path(folder)
        self.meta = {k: v for k, v in index.items() if k != "files"}
        self.entries = [_Entry(*e) for e in index["files"]]
        self.by_path = {e.path: e for e in self.entries}
        self.extra = extra  # id -> (zip name, size, binary) of blobs fetched later
        self._dirs = None

    @property
    def listing_only(self):
        return bool(self.meta.get("listing_only"))

    def has(self, oid):
        return bool(oid) and oid in self.extra

    def size_of(self, e):
        if e.size >= 0:
            return e.size
        got = self.extra.get(e.oid)
        return got[1] if got else -1

    def kind_of(self, e):
        """an entry's kind, the blobs fetched since counted in."""
        if e.kind == "o" and e.oid in self.extra:
            return "b" if self.extra[e.oid][2] else "f"
        return e.kind

    def open(self):
        return _Reader(self)

    def dirs(self):
        """({folder: (subfolders, file entries)}, {folder: (files, bytes,
        files of unknown size)}), made once per store."""
        if self._dirs is None:
            # each folder of a path is a slice of it, found by its slashes:
            # joining the parts again for every level was quadratic in the
            # depth (2026-11-24)
            children = {"": (set(), [])}
            count, size, unknown = Counter(), Counter(), Counter()
            for e in self.entries:
                path, n = e.path, self.size_of(e)
                parent, cut, folders = "", path.find("/"), [""]
                while cut >= 0:
                    d = path[:cut]
                    if d not in children:
                        children[d] = (set(), [])
                        children[parent][0].add(d)
                    folders.append(d)
                    parent, cut = d, path.find("/", cut + 1)
                children[parent][1].append(e)
                for d in folders:
                    count[d] += 1
                    if n >= 0:
                        size[d] += n
                    else:
                        unknown[d] += 1
            self._dirs = ({d: (sorted(sub), files) for d, (sub, files) in children.items()},
                          {d: (count[d], size[d], unknown[d]) for d in count})
        return self._dirs


class _Reader:
    """the store's zips, opened for one action in its worker thread."""

    def __init__(self, store):
        self.store = store
        self.zips = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for z in self.zips.values():
            z.close()
        self.zips.clear()

    def blob(self, oid):
        """the bytes of a blob; None when no zip holds it."""
        if not oid:
            return None
        names = [n for n in (self.store.meta.get("store"), (self.store.extra.get(oid) or ("",))[0]) if n]
        for name in names:
            z = self.zips.get(name)
            if z is None:
                try:
                    z = self.zips[name] = zipfile.ZipFile(self.store.folder / name)
                except FileNotFoundError:
                    # a download with fresh=true replaced this copy meanwhile:
                    # the file reads as missing, and the reply says so
                    continue
            try:
                return z.read(oid)
            except KeyError:
                continue
        return None


_STORES = OrderedDict()
_STORES_LOCK = threading.Lock()


def _ext(path):
    return PurePosixPath(path).suffix.lower()


def _slug(key):
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", key.split("|", 1)[-1])[:72].strip("._")
    return f"{base}-{hashlib.sha1(key.encode()).hexdigest()[:10]}"


def load_store(folder):
    """the _Store of a folder; None when it has no readable index of this
    version (an older version is discarded and downloaded again). cached
    per process while the index and the fetched-blob zips stay as they are."""
    folder = Path(folder)
    index_path = folder / "index.json"
    try:
        mtime = index_path.stat().st_mtime_ns
        extras = sorted(folder.glob("blobs-*.zip"))
        sig = (mtime, tuple((p.name, p.stat().st_size) for p in extras))
    except OSError:
        return None  # no index yet, or a zip pruned while it was listed: as no stored copy
    with _STORES_LOCK:
        hit = _STORES.get(str(folder))
        if hit is not None and hit[0] == sig:
            _STORES.move_to_end(str(folder))
            return hit[1]
    try:
        index = state.read_json(index_path, STORE_VERSION)
    except state.StateUnavailable as e:
        log.warning("repo: %s unreadable (%s); downloading again", index_path, e)
        return None
    if index is None or not isinstance(index.get("files"), list):
        return None
    if index.get("store") and not (folder / index["store"]).exists():
        log.warning("repo: %s names %s, which is gone; downloading again", index_path, index["store"])
        return None
    extra = {}
    for p in extras:
        try:
            with zipfile.ZipFile(p) as z:
                for info in z.infolist():
                    extra[info.filename] = (p.name, info.file_size, info.comment == b"b")
        except (zipfile.BadZipFile, OSError) as e:
            # a zip still being written by another process, or a broken one:
            # its blobs are fetched again when needed
            log.info("repo: skipping %s (%s)", p.name, e)
    store = _Store(folder, index, extra)
    with _STORES_LOCK:
        _STORES[str(folder)] = (sig, store)
        while len(_STORES) > 6:
            _STORES.popitem(last=False)
    return store


def publish(folder, fields, notes, zip_tmp, meta):
    """move the new zip into place and write the index; the zips of the copy
    it replaces are deleted unless another process holds one open."""
    folder = Path(folder)
    name = ""
    index = {"version": STORE_VERSION, **meta, **fields, "store": "", "created": time.time(),
             "notes": [*meta.get("notes", []), *notes]}
    try:
        if zip_tmp is not None:
            name = f"files-{int(time.time())}-{secrets.token_hex(3)}.zip"
            _replace(zip_tmp, folder / name)
        index["store"] = name
        state.write_json_atomic(folder / "index.json", index)
    except OSError as e:
        raise _Failed(f"the stored copy could not be written ({type(e).__name__}: {e}); call again") from None
    _checked(folder)
    for old in [*folder.glob("files-*.zip"), *folder.glob("blobs-*.zip")]:
        if old.name != name:
            try:
                old.unlink()
            except OSError:
                pass  # another process reads it right now; prune removes it once it is free
    with _STORES_LOCK:
        _STORES.pop(str(folder), None)
    return load_store(folder)


def _checked(folder):
    """note that the host confirmed this copy just now (its age restarts)."""
    try:
        (Path(folder) / "checked").touch()
    except OSError as e:
        log.info("repo: could not mark %s as checked (%s); it is checked again sooner", folder, e)


def _age(store):
    """seconds since the copy was downloaded or the host last confirmed it."""
    try:
        checked = (store.folder / "checked").stat().st_mtime
    except OSError:
        checked = 0.0
    return time.time() - max(float(store.meta.get("created") or 0), checked)


def _replace(src, dst):
    """os.replace, retried for REPLACE_RETRY_S: on windows a virus scanner
    or the search indexer opens a file the moment it is written, and the
    move fails with a sharing violation until it lets go (an internal error
    before 2026-11-24)."""
    ends, delay = time.monotonic() + REPLACE_RETRY_S, 0.02
    while True:
        try:
            return os.replace(src, dst)
        except PermissionError:
            if time.monotonic() > ends:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.25)


def _used(folder):
    """mark a stored copy as used: prune deletes the least recently used. a
    file of its own: touching index.json changed the signature load_store
    keys its cache on, so every reuse parsed the index again (2026-11-24)."""
    try:
        (Path(folder) / "used").touch()
    except OSError:
        pass  # only the pruning order suffers


def _last_use(d, files):
    stamps = [p.stat().st_mtime for p in (d / "index.json", d / "used") if p.exists()]
    return max(stamps) if stamps else max((p.stat().st_mtime for p in files), default=0)


_LAST_PRUNE = [0.0]

# what prune may delete: folders named as _slug names them, and in them the
# files this module writes (the index, its marks, the zips, temp files of a
# download and of an atomic json write)
_STORE_DIR = re.compile(r"[A-Za-z0-9._-]*-[0-9a-f]{10}")
_STORE_FILE = re.compile(r"index\.json|checked|used|(?:files|blobs)-\d+-[0-9a-f]{6}\.zip|\.[0-9a-f]{12}\.[a-z]+\.tmp"
                         r"|\.tmp-[^/\\]*\.json")


def _own_folder(root, d):
    """whether `d` is a stored copy this module made: a real folder right
    under `root` (no link or junction that leads elsewhere) with a name of
    _slug's. a junction planted in repos/ made prune empty the folder it
    pointed to (2026-11-24)."""
    try:
        if d.is_symlink() or (hasattr(d, "is_junction") and d.is_junction()) or not d.is_dir():
            return False
        return bool(_STORE_DIR.fullmatch(d.name)) and d.resolve().parent == root.resolve()
    except OSError:
        return False


def _own_files(d):
    """the files of a stored copy that this module wrote: regular files (no
    links) with the names it gives them."""
    return [p for p in d.iterdir() if _STORE_FILE.fullmatch(p.name) and p.is_file() and not p.is_symlink()]


def prune(root, now=None):
    """delete stored copies unused for KEEP_S, then the least recently used
    until all fit DISK_BUDGET_BYTES, and the leftovers of killed downloads.
    only what this module made is deleted (_own_folder, _own_files); a
    folder that holds anything else keeps it, and stays. returns how many
    folders went."""
    now = now or time.time()
    root = Path(root)
    if not root.exists():
        return 0
    folders = []
    for d in root.iterdir():
        if not _own_folder(root, d):
            continue
        try:
            busy = False
            for tmp in [p for p in _own_files(d) if p.name.endswith(".tmp")]:
                if now - tmp.stat().st_mtime > 3600:
                    tmp.unlink()
                else:
                    busy = True  # a download into this folder is running
            if busy:
                continue
            files = _own_files(d)
            size = sum(p.stat().st_size for p in files)
            used = _last_use(d, files)
        except OSError:
            continue  # being written by another process right now
        folders.append((used, size, d))
    folders.sort()
    total, gone = sum(f[1] for f in folders), 0
    for used, size, d in folders:
        if now - used <= KEEP_S and total <= DISK_BUDGET_BYTES:
            continue
        try:
            for p in _own_files(d):
                p.unlink()
            d.rmdir()
            total -= size
            gone += 1
        except OSError as e:
            log.info("repo: could not prune %s (%s)", d.name, e)
    return gone


# -- globs ------------------------------------------------------------------------------------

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


# -- actions ----------------------------------------------------------------------------------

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
        d = json.loads(text)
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
        d = json.loads(text)
        return _json_manifest(path, "composer", d, d.get("require"))
    if name in ("deno.json", "server.json", "plugin.json", "manifest.json"):
        d = json.loads(text)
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


def _s(value):
    """a text field of an answer from the network: a string, or "" for
    anything else (a description that is a list made the Overview model
    raise, 2026-11-24)."""
    return value if isinstance(value, str) else ""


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
        except Exception as err:  # noqa: BLE001 - a broken manifest (json nested 100,000 deep raised RecursionError) is named, never the end of the overview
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
    as `deadline_s` lasts (PDF_DEADLINE_S, or what is left of the call)."""
    deadline_s = min(PDF_DEADLINE_S, _left(3)) if deadline_s is None else deadline_s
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
        if not text:
            return None, notes, f"{path}: the pdf has no text layer (a scan?)" + (f"; the raw file: {raw}" if raw else "")
        notes += [n for n in (note,) if n]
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


def compile_pattern(pattern, case_sensitive, literal):
    """(regex, note): a pattern that is no valid regex is searched as plain
    text, and the note says so. it is compiled here to know that; it runs
    in a child process (grep_isolated), since a regex that backtracks holds
    the gil of whatever thread runs it."""
    flags = re.MULTILINE | (0 if case_sensitive else re.IGNORECASE)
    if literal:
        return re.compile(re.escape(pattern), flags), ""
    try:
        return re.compile(pattern, flags), ""
    except (re.error, RecursionError, OverflowError) as e:
        # re raises RecursionError for 3,000 nested groups and OverflowError
        # for a{4294967296}, not re.error: both were internal errors
        return re.compile(re.escape(pattern), flags), (f"the pattern is no valid regex ({type(e).__name__}: "
                                                       f"{str(e)[:120]}); searched as plain text")


def _clip(text, m=None, width=LINE_CLIP):
    text = text.rstrip("\r")
    if len(text) <= width:
        return text
    if m is None:
        return text[:width] + " …"
    start = max(0, m.start() - width // 3)
    return ("… " if start else "") + text[start:start + width] + (" …" if start + width < len(text) else "")


@dataclass
class GrepResult:
    matches: list
    total: int = 0
    searched: int = 0
    matched_files: int = 0
    binary: int = 0
    not_kept: int = 0
    capped_files: int = 0
    stopped: str = ""
    chars: int = 0
    over_budget: bool = False
    # files the whole text matched while no single line did (a pattern
    # with \n, or \s across a line break): counted, not shown
    cross_line: int = 0
    note: str = ""


def _grep_worker(job, read, emit):
    """the grep itself, with the standard library only: a child process runs
    it (grep_isolated), so that a regex which backtracks holds the gil of
    that process and not the server's. it ran in a thread before, and
    (a+)+$ over one line of 26 characters stopped the event loop, every tool
    call and every deadline of the session for 7 s (2026-11-24).
    grep_store runs it here (tests, and the fallback without a child).
    job: pattern, flags, files ([path, oid, [zip indexes]]), context, limit,
    per_file, budget, deadline_s, clip, clip_context. read(oid, zips) ->
    bytes or None. emit() gets ["at", index, searched] before each file,
    ["file", path, matching lines, hits] for a file with matching lines
    (a hit: [line, text, before, after]), ["done", totals] at the end. the
    lines are found one at a time, never split into a list (a file of 32
    million newlines would be gigabytes so); "\r\n" counts as one break."""
    import re as re_
    import time as time_
    from collections import deque as deque_

    rx = re_.compile(job["pattern"], job["flags"])
    ends = time_.monotonic() + job["deadline_s"]
    context, limit, per_file, budget = job["context"], job["limit"], job["per_file"], job["budget"]
    clip, clip_context = job["clip"], job["clip_context"]

    def cut(text, m=None, width=clip):
        if len(text) <= width:
            return text
        if m is None:
            return text[:width] + " …"
        start = max(0, m.start() - width // 3)
        return ("… " if start else "") + text[start:start + width] + (" …" if start + width < len(text) else "")

    t = {"searched": 0, "not_kept": 0, "cross": 0, "chars": 0, "over": False, "stopped": ""}
    shown = 0
    for i, (path, oid, zips) in enumerate(job["files"]):
        if time_.monotonic() > ends:
            t["stopped"] = path
            break
        emit(["at", i, t["searched"]])
        data = read(oid, zips)
        if data is None:
            t["not_kept"] += 1
            continue
        if data[:3] == b"\xef\xbb\xbf":
            text = data[3:].decode("utf-8", "replace")
        elif data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = data.decode("utf-16", "replace")
        else:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                # as read decodes (_decode_text), short of its charset guess:
                # read as utf-8 with replacement, a latin-1 file never matched
                # a word with an umlaut (2026-11-25)
                text = data.decode("cp1252", "replace")
        if "\r" in text:
            text = text.replace("\r\n", "\n")
        t["searched"] += 1
        if not rx.search(text):
            continue
        here, hits, waiting = 0, [], []
        before = deque_(maxlen=context)
        pos, n, number = 0, len(text), 0
        while pos < n:
            nl = text.find("\n", pos)
            nl = n if nl < 0 else nl
            ln = text[pos:nl]
            pos, number = nl + 1, number + 1
            if waiting:
                for h in waiting:
                    h[3].append(cut(ln, width=clip_context))
                waiting = [h for h in waiting if len(h[3]) < context]
            m = rx.search(ln)
            if m:
                here += 1
                if shown < limit and here <= per_file and not t["over"]:
                    hit = [number, cut(ln, m), [cut(x, width=clip_context) for x in before], []]
                    hits.append(hit)
                    shown += 1
                    if context:
                        waiting.append(hit)
            before.append(ln[:clip_context + 1])
        if not here:
            t["cross"] += 1
            continue
        kept = []
        for hit in hits:
            cost = len(path) + len(hit[1]) + sum(len(x) + 4 for x in hit[2] + hit[3]) + 40
            if t["over"] or t["chars"] + cost > budget:
                t["over"] = True
                shown -= 1
                continue
            t["chars"] += cost
            kept.append(hit)
        emit(["file", path, here, kept])
    emit(["done", t])


def _grep_child(job):
    """the child process's side of a grep: the store's zips opened by path,
    the events written to stdout as json lines."""
    import json as json_
    import sys as sys_
    import zipfile as zipfile_

    zips, opened = job["zips"], {}

    def read(oid, where):
        for k in where:
            z = opened.get(k)
            if z is None:
                try:
                    z = zipfile_.ZipFile(zips[k])
                except Exception:  # noqa: BLE001 - a zip replaced by fresh=true meanwhile: its files read as not kept
                    z = False
                opened[k] = z
            if z is False:
                continue
            try:
                return z.read(oid)
            except Exception:  # noqa: BLE001 - not in this zip, or a broken member: the next zip, else not kept
                continue
        return None

    def emit(event):
        sys_.stdout.write(json_.dumps(event) + "\n")
        sys_.stdout.flush()  # each line at once: a kill keeps what was found

    _grep_worker(job, read, emit)


# the child is a bare python (-I: no site packages, no environment, no
# script folder on the path); it gets the two functions above as source
_GREP_BOOT = ("import json,sys;d=json.loads(sys.stdin.buffer.read());g={'__name__':'weltsuche_repo_grep'};"
              "exec(d['src'],g);g['_grep_child'](d['job'])")
_GREP_SOURCE = []


def _grep_source():
    if not _GREP_SOURCE:
        _GREP_SOURCE.append(inspect.getsource(_grep_worker) + "\n\n" + inspect.getsource(_grep_child))
    return _GREP_SOURCE[0]


def _grep_plan(store, rx, scope, context, limit, deadline_s, budget):
    """(GrepResult with the binary and not-kept files counted, the worker's
    job, the zips it reads by index)."""
    res, zips, index, files = GrepResult(matches=[]), [], {}, []

    def zip_of(name):
        if name not in index:
            index[name] = len(zips)
            zips.append(str(store.folder / name))
        return index[name]

    main = store.meta.get("store")
    for e in store.entries:
        if not scope(e.path):
            continue
        kind = store.kind_of(e)
        if kind == "b":
            res.binary += 1
        elif kind == "o":
            res.not_kept += 1
        elif kind == "f":
            extra = store.extra.get(e.oid)
            files.append([e.path, e.oid, ([zip_of(main)] if main else []) + ([zip_of(extra[0])] if extra else [])])
    job = {"pattern": rx.pattern, "flags": int(rx.flags), "files": files, "context": context, "limit": limit,
           "per_file": MAX_PER_FILE, "budget": budget, "deadline_s": deadline_s, "clip": LINE_CLIP,
           "clip_context": CONTEXT_CLIP}
    return res, job, zips


class _GrepCollector:
    """the worker's events into a GrepResult; what a stopped worker found
    is kept."""

    def __init__(self, res, job):
        self.res, self.files, self.deadline_s = res, job["files"], job["deadline_s"]
        self.at, self.searched_before, self.done = -1, 0, False

    def __call__(self, event):
        kind, r = event[0], self.res
        if kind == "at":
            self.at, self.searched_before = event[1], event[2]
        elif kind == "file":
            _, path, count, hits = event
            r.total += count
            r.matched_files += 1
            r.capped_files += count > MAX_PER_FILE
            r.matches += [RepoMatch(path=path, line=h[0], text=h[1], before=h[2], after=h[3]) for h in hits]
        elif kind == "done":
            t = event[1]
            r.searched, r.not_kept = t["searched"], r.not_kept + t["not_kept"]
            r.cross_line, r.chars, r.over_budget = t["cross"], t["chars"], t["over"]
            if t["stopped"]:
                r.stopped = (f"stopped after {self.deadline_s:.0f} s at {t['stopped']} with {t['searched']:,} files "
                             f"searched; narrow with path or glob")
            self.done = True

    def stopped(self, seconds):
        """the worker was stopped from outside: inside one file, for longer
        than its own deadline."""
        r = self.res
        r.searched = self.searched_before
        where = self.files[self.at][0] if 0 <= self.at < len(self.files) else "the first file"
        r.stopped = (f"the pattern ran past {seconds:.0f} s in or after {where} and was stopped, with "
                     f"{r.searched:,} files searched: a regex that backtracks (nested repeats like (a+)+ or "
                     f"(\\w+\\s?)+$) can take hours on one line; simplify it, or use literal=true")


def grep_store(store, reader, rx, scope, context, limit, deadline_s=None, budget=None):
    """every line of every text file in scope that `rx` matches: the first
    `limit` with context (at most MAX_PER_FILE per file, within `budget`
    characters), all counted. patterns match within one line. this runs the
    worker in the calling thread; grep_isolated runs it in a child process,
    which a pattern that backtracks cannot hold up."""
    budget = REPLY_BUDGET_CHARS if budget is None else budget
    deadline_s = GREP_DEADLINE_S if deadline_s is None else deadline_s
    res, job, _ = _grep_plan(store, rx, scope, context, limit, deadline_s, budget)
    collect = _GrepCollector(res, job)
    _grep_worker(job, lambda oid, where: reader.blob(oid), collect)
    return res


def _grep_here(store, rx, scope, context, limit, deadline_s, budget):
    with store.open() as reader:
        return grep_store(store, reader, rx, scope, context, limit, deadline_s, budget)


async def grep_isolated(store, rx, scope, context, limit, deadline_s=None, budget=None):
    """grep_store in a child python process, killed GREP_KILL_GRACE_S after
    its deadline: a regex that backtracks costs its own call and process,
    never the server's event loop. what it found before a kill is kept and
    the stop is named. without a child process (no interpreter to start)
    the grep runs in a thread, and a note says so."""
    deadline_s = min(GREP_DEADLINE_S, _left(3)) if deadline_s is None else deadline_s
    budget = REPLY_BUDGET_CHARS if budget is None else budget
    res, job, zips = await asyncio.to_thread(_grep_plan, store, rx, scope, context, limit, deadline_s, budget)
    if not job["files"]:
        return res
    try:
        if not sys.executable:
            raise OSError("sys.executable is empty")
        # the worker's source is read from this file (a build without .py
        # files has none: then the grep runs here, and says so)
        payload = json.dumps({"src": _grep_source(), "job": {**job, "zips": zips}}).encode()
        try:
            # tied to the server's life like every child of weltsuche: an
            # orphan on a backtracking pattern would run on for hours
            tie = proc_mod.child_options()
        except OSError as e:
            # untied it still ends: at its own deadline between files, or by
            # the kill below while the server runs
            log.warning("repo: the grep worker is not tied to the server's life (%s)", e)
            tie = {}
        proc = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", _GREP_BOOT,
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, limit=16 << 20,
                                                    # no console window when the server runs without one
                                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **tie)
    except (OSError, NotImplementedError, ValueError, TypeError) as e:
        log.warning("repo: no child process for grep (%s); grepping in a thread", e)
        res = await asyncio.to_thread(_grep_here, store, rx, scope, context, limit, deadline_s, budget)
        res.note = (f"grep ran inside the server (no child process: {type(e).__name__}: {e}); a pattern that "
                    f"backtracks would hold every other call up")
        return res
    collect, err = _GrepCollector(res, job), bytearray()

    async def drain_stderr():
        while chunk := await proc.stderr.read(65536):
            err.extend(chunk[:max(0, 65536 - len(err))])

    drain = asyncio.create_task(drain_stderr())
    try:
        async with asyncio.timeout(deadline_s + GREP_KILL_GRACE_S):
            proc.stdin.write(payload)
            await proc.stdin.drain()
            proc.stdin.close()
            while line := await proc.stdout.readline():
                try:
                    collect(json.loads(line))
                except (ValueError, TypeError, IndexError, KeyError) as e:
                    log.warning("repo: grep worker line unreadable (%s): %r", e, line[:200])
                    break
            await proc.wait()
    except TimeoutError:
        collect.stopped(deadline_s + GREP_KILL_GRACE_S)
    except (BrokenPipeError, ConnectionResetError) as e:
        log.warning("repo: grep worker closed its pipe (%s)", e)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass  # it ended by itself in the meantime
            try:
                async with asyncio.timeout(5):
                    await proc.wait()
            except TimeoutError:
                log.warning("repo: the grep worker (pid %s) did not end within 5 s of being killed", proc.pid)
        # its last words (a traceback) arrive before the pipe closes
        _, pending = await asyncio.wait({drain}, timeout=2)
        for task in pending:
            task.cancel()
    if not collect.done and not res.stopped:
        last = (err.decode("utf-8", "replace").strip().splitlines() or ["no message"])[-1][:300]
        res.stopped = f"grep's worker process failed (exit {proc.returncode}): {last}"
    return res


# -- facts from the host or registry -----------------------------------------------------------

def _n(value):
    return f"{value:,}" if isinstance(value, int) else str(value)


def _github_facts(d):
    facts = [f"★{_n(d.get('stargazers_count', 0))}", f"{_n(d.get('forks_count', 0))} forks"]
    if d.get("topics"):
        facts.append("topics: " + ", ".join(d["topics"][:10]))
    if d.get("homepage"):
        facts.append(f"homepage {d['homepage']}")
    if d.get("archived"):
        facts.append("archived")
    if d.get("fork") and (d.get("parent") or {}).get("full_name"):
        facts.append(f"fork of {d['parent']['full_name']}")
    if d.get("pushed_at"):
        facts.append(f"pushed {d['pushed_at'][:10]}")
    facts.append(f"{_n(d.get('open_issues_count', 0))} open issues and pull requests")
    lic = (d.get("license") or {}).get("spdx_id") or ""
    return {"description": d.get("description") or "", "facts": facts,
            "license": lic if lic != "NOASSERTION" else ""}


async def _github_api(rt, src):
    """github's repository facts: one api request, signed in with the github
    cli's login when there is one (engines/github.py); a spent limit rests
    the bucket until github's reset instead of asking again."""
    headers = await github_engine.headers(rt.config)
    signed = "Authorization" in headers
    r = await _send(rt, "GET", f"https://api.github.com/repos/{src.path}", headers=headers, cap=4_000_000,
                    bucket="repo:api.github.com", gap=github_engine.GAP_S["github"][0 if signed else 1])
    if r.status in (403, 429):
        reset, retry = r.headers.get("x-ratelimit-reset") or "", r.headers.get("retry-after") or ""
        if r.headers.get("x-ratelimit-remaining") == "0" or retry.isdigit() or r.status == 429:
            wait = int(retry) if retry.isdigit() else max(60, int(reset) - int(time.time())) if reset.isdigit() else 600
            wait = min(wait, API_REST_MAX_S)
            why = f"github's api limit ({'signed in' if signed else '60 anonymous requests an hour for this machine'}) is spent"
            await rt.breakers.open("repo:api.github.com", wait, why)
            raise _Failed(f"{why}; it resets in {max(1, wait // 60)} min (`gh auth login` raises it to 5,000 an hour)")
    if r.status == 404:
        raise _Failed("github api: no such repository, or a private one")
    if r.status != 200:
        raise _Failed(f"github api: http {r.status}")
    return _github_facts(json.loads(r.body))


async def host_facts(rt, src):
    """{description, license, facts} from the host's api, cached for a day;
    {"error": why} when the api refused."""
    if src.kind not in ("github", "gitlab", "gitea", "gitee", "bitbucket"):
        return {}
    key = f"repo-facts|v1|{src.kind}|{src.domain}|{src.path}"
    hit = await rt.cache.get(key, FACTS_TTL_S)
    if hit is not None:
        return hit
    try:
        if src.kind == "github":
            out = await _github_api(rt, src)
        elif src.kind == "gitlab":
            d = await _json_get(rt, f"{src.origin}/api/v4/projects/{quote(src.path, safe='')}?license=true",
                                what=f"{src.domain} api")
            facts = [f"★{_n(d.get('star_count', 0))}", f"{_n(d.get('forks_count', 0))} forks"]
            facts += [f"topics: {', '.join(d['topics'][:10])}"] if d.get("topics") else []
            facts += [f"active {d['last_activity_at'][:10]}"] if d.get("last_activity_at") else []
            facts += ["archived"] if d.get("archived") else []
            parent = (d.get("forked_from_project") or {}).get("path_with_namespace")
            facts += [f"fork of {parent}"] if parent else []
            lic = d.get("license") or {}
            out = {"description": d.get("description") or "", "facts": facts,
                   "license": lic.get("nickname") or lic.get("name") or ""}
        elif src.kind == "gitea":
            d = await _json_get(rt, f"{src.origin}/api/v1/repos/{src.path}", what=f"{src.domain} api")
            facts = [f"★{_n(d.get('stars_count', 0))}", f"{_n(d.get('forks_count', 0))} forks"]
            facts += [f"topics: {', '.join(d['topics'][:10])}"] if d.get("topics") else []
            facts += [f"website {d['website']}"] if d.get("website") else []
            facts += [f"updated {d['updated_at'][:10]}"] if d.get("updated_at") else []
            facts += ["archived"] if d.get("archived") else []
            facts += [f"mirror of {d['original_url']}"] if d.get("mirror") and d.get("original_url") else []
            out = {"description": d.get("description") or "", "facts": facts, "license": ""}
        elif src.kind == "gitee":
            d = await _json_get(rt, f"https://gitee.com/api/v5/repos/{src.path}", what="gitee api")
            facts = [f"★{_n(d.get('stargazers_count', 0))}", f"{_n(d.get('forks_count', 0))} forks"]
            facts += [f"homepage {d['homepage']}"] if d.get("homepage") else []
            facts += [f"pushed {d['pushed_at'][:10]}"] if d.get("pushed_at") else []
            out = {"description": d.get("description") or "", "facts": facts, "license": d.get("license") or ""}
        else:
            d = await _json_get(rt, f"https://api.bitbucket.org/2.0/repositories/{src.path}", what="bitbucket api")
            facts = [f for f in (f"language {d['language']}" if d.get("language") else "",
                                 f"updated {d['updated_on'][:10]}" if d.get("updated_on") else "",
                                 f"website {d['website']}" if d.get("website") else "") if f]
            out = {"description": d.get("description") or "", "facts": facts, "license": ""}
    except (_Failed, *_NET_ERRORS) as e:
        return {"error": f"the host's facts (stars, topics) are missing: {_why(e)}"}
    except Exception as e:  # noqa: BLE001 - an answer of another shape costs the facts, never the overview
        # a json list, a number where a date was, html with status 200: each
        # was an internal error that lost the whole overview (2026-11-24)
        log.warning("repo: %s facts unreadable: %s: %s", src.label, type(e).__name__, e)
        return {"error": f"the host's facts (stars, topics) are missing: its api answered in a shape this "
                         f"reader does not know ({type(e).__name__}: {str(e)[:120]})"}
    out = {"description": _s(out.get("description")), "facts": [str(f) for f in out.get("facts", [])],
           "license": _s(out.get("license"))}
    await rt.cache.put(key, out)
    return out


async def resolve_package(rt, src, version):
    """(archive url, version, facts) of a published package, from its
    registry's json api."""
    version = (version or src.version or "").strip()
    if version and not re.fullmatch(r"[\w.+~^<>=*| -]{1,100}", version):
        raise _Failed(f"{version[:80]!r} is not a version")
    if src.kind == "npm":
        d = await _json_get(rt, f"https://registry.npmjs.org/{src.path.replace('/', '%2F')}/"
                                f"{quote(version, safe='') if version else 'latest'}", what="npm registry")
        repo_ = d.get("repository")
        repo_ = repo_.get("url", "") if isinstance(repo_, dict) else repo_ or ""
        facts = [f for f in (f"repository {repo_}" if repo_ else "", f"homepage {d['homepage']}" if d.get("homepage") else "") if f]
        lic = d.get("license") if isinstance(d.get("license"), str) else ""
        return ((d.get("dist") or {}).get("tarball") or "", str(d.get("version") or version),
                {"description": d.get("description") or "", "facts": facts, "license": lic})
    if src.kind == "pypi":
        d = await _json_get(rt, f"https://pypi.org/pypi/{src.path}/{quote(version, safe='') + '/' if version else ''}json",
                            what="pypi")
        info, files = d.get("info") or {}, d.get("urls") or []
        sdist = [f for f in files if f.get("packagetype") == "sdist"]
        wheels = sorted((f for f in files if f.get("packagetype") == "bdist_wheel"),
                        key=lambda f: ("none-any" not in (f.get("filename") or ""), f.get("filename") or ""))
        pick = (sdist or wheels or [{}])[0]
        facts = [f"{k} {v}" for k, v in list((info.get("project_urls") or {}).items())[:4]]
        facts += [f"requires python {info['requires_python']}"] if info.get("requires_python") else []
        facts += [f"no source distribution; this is the wheel {pick.get('filename')}"] \
            if pick.get("packagetype") == "bdist_wheel" else []
        return pick.get("url") or "", str(info.get("version") or version), {
            "description": info.get("summary") or "", "facts": facts,
            "license": (info.get("license_expression") or info.get("license") or "")[:80]}
    d = await _json_get(rt, f"https://crates.io/api/v1/crates/{src.path}", what="crates.io")
    crate = d.get("crate") or {}
    version = version or crate.get("max_stable_version") or crate.get("default_version") or crate.get("max_version") or ""
    facts = [f for f in (f"repository {crate['repository']}" if crate.get("repository") else "",
                         f"{_n(crate.get('downloads') or 0)} downloads") if f]
    version = str(version)
    url = f"https://static.crates.io/crates/{src.path}/{src.path}-{quote(version, safe='+')}.crate" if version else ""
    return url, version, {"description": crate.get("description") or "", "facts": facts, "license": ""}


# -- getting a stored copy ---------------------------------------------------------------------------

@dataclass
class _Got:
    store: _Store
    ref: str
    ref_kind: str
    url_path: str
    via: str
    cached: bool
    notes: list
    facts: dict = field(default_factory=dict)


def _root(rt):
    return Path(rt.data_dir) / "repos"


def _ago(seconds):
    seconds = int(seconds)
    return f"{seconds // 3600} h" if seconds >= 3600 else f"{seconds // 60} min" if seconds >= 60 else f"{seconds} s"


def _tmp(folder, suffix):
    return Path(folder) / f".{secrets.token_hex(6)}{suffix}.tmp"


def _unlink(*paths):
    for p in paths:
        try:
            Path(p).unlink()
        except FileNotFoundError:
            pass  # never made, or already moved into place
        except OSError as e:
            log.warning("repo: could not delete %s (%s); prune removes it later", p, e)


async def _in_thread(stop, fn, *args):
    """asyncio.to_thread for a step that holds the temp files its caller's
    finally deletes. a cancel (the call's deadline) sets `stop` and waits,
    shielded, up to WORKER_STOP_WAIT_S for the thread to let go of them:
    windows deletes no file a thread still has open or mapped, so a cut
    download left its pack and zip behind, and prune took the folder for
    busy (2026-11-25)."""
    task = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.wait({task}, timeout=WORKER_STOP_WAIT_S)
        # the outcome is no one's now; retrieved so asyncio logs no error
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        raise


async def _load(folder):
    return await asyncio.to_thread(load_store, folder)


def _reused(store, folder, why):
    _used(folder)
    return f"stored copy ({store.meta.get('via', '?')}); {why}"


async def _maybe_prune(rt):
    if time.time() - _LAST_PRUNE[0] < PRUNE_EVERY_S:
        return
    _LAST_PRUNE[0] = time.time()
    gone = await asyncio.to_thread(prune, _root(rt))
    if gone:
        log.info("repo: pruned %d stored copies", gone)


async def _refs(rt, src, fresh):
    key = f"repo-refs|v1|{src.label}"
    hit = None if fresh else await rt.cache.get(key, REFS_TTL_S)
    if hit is not None:
        return Refs(**hit)
    refs = await ls_refs(rt, src)
    await rt.cache.put(key, asdict(refs))
    return refs


def _folder(rt, src, ref):
    return _root(rt) / _slug(f"git|{src.label}|{ref}")


# event loop -> {folder: lock}; keyed by the loop itself, weakly: an id()
# of a loop that ended can come back for a new one, whose waits would then
# meet a lock bound to the dead loop (RuntimeError)
_LOCKS = weakref.WeakKeyDictionary()


def _lock(folder):
    """one download into `folder` at a time in this process: a model sends
    an overview and a grep of a new repository together, and the second
    must wait for the first download and reuse it, not download again and
    delete the zip the first is reading. per event loop: a lock belongs to
    the loop it first waited on."""
    locks = _LOCKS.setdefault(asyncio.get_running_loop(), {})
    key = str(folder)
    if key not in locks:
        locks[key] = asyncio.Lock()
    return locks[key]


async def get_store(rt, src, ref, fresh):
    """the stored copy of what `src` and `ref` name: reused while younger
    than REUSE_S, kept when the host says the ref has not moved, otherwise
    downloaded. _Failed naming every route that was tried."""
    notes = []
    if src.kind in _PACKAGES:
        return await _get_package(rt, src, ref, fresh, notes)
    if src.kind == "archive":
        key = f"archive|{src.archive_url}"
        folder = _root(rt) / _slug(key)
        async with _lock(folder):
            store = None if fresh else await _load(folder)
            if store is not None and _age(store) < REUSE_S:
                return _Got(store, "", "archive", "", _reused(store, folder, f"{_ago(_age(store))} old"), True, notes)
            store = await _download_archive(rt, src, folder, key, [src.archive_url], {"ref": "", "ref_kind": "archive"},
                                            notes)
        return _Got(store, "", "archive", "", store.meta.get("via", ""), False, notes)
    # spelled as resolve_ref stores it: refs/heads/x missed the stored copy
    # of x, and every call asked the host again
    asked = _ref_name(ref or src.ref or "")
    if not src.tail and not fresh:
        folder = _folder(rt, src, asked or "HEAD")
        store = await _load(folder)
        if store is not None and _age(store) < REUSE_S:
            return _Got(store, store.meta.get("ref", asked), store.meta.get("ref_kind", ""), src.file,
                        _reused(store, folder, f"{_ago(_age(store))} old, fresh=true downloads it again"), True, notes)
    try:
        refs = await _refs(rt, src, fresh)
    except (GitError, *_NET_ERRORS) as e:
        return await _archive_instead(rt, src, asked, fresh, notes, f"git: {_why(e)}")
    if refs.skipped:
        notes.append(f"{refs.skipped:,} refs the server named with ids that are not 40 hex digits were left out")
    name, sha, kind, url_path = resolve_ref(refs, src, ref)
    # the default branch is stored under HEAD however it was asked for, so
    # an overview and a file link of the same branch share one copy
    folder = _folder(rt, src, "HEAD" if kind == "default branch" else name)
    async with _lock(folder):
        store = await _load(folder)
        if store is not None and store.meta.get("sha") == sha and not fresh:
            await asyncio.to_thread(_checked, folder)
            return _Got(store, name, kind, url_path, _reused(store, folder, f"{name} has not moved since"), True, notes)
        if store is not None and store.meta.get("sha") != sha:
            notes.append(f"{name} moved from {str(store.meta.get('sha'))[:12]} to {sha[:12]} since the stored copy; "
                         f"downloaded again")
        store = await _download_git(rt, src, refs, name, sha, kind, folder, notes)
    return _Got(store, name, kind, url_path, store.meta.get("via", ""), False, notes)


async def _archive_instead(rt, src, asked, fresh, notes, why):
    """the host's archive when its git server could not be asked; a stored
    copy younger than REUSE_S answers instead (whether the ref moved cannot
    be asked)."""
    urls = archive_urls(src, asked, "")
    if not urls:
        raise _Failed(f"{src.label}: {why}")
    folder = _folder(rt, src, asked or "HEAD")
    async with _lock(folder):
        store = None if fresh else await _load(folder)
        if store is not None and _age(store) < REUSE_S:
            notes.append(f"{why}; the stored copy answers")
            return _Got(store, store.meta.get("ref", asked), store.meta.get("ref_kind", ""), src.file,
                        _reused(store, folder, f"{_ago(_age(store))} old"), True, notes)
        notes.append(f"{why}; read the host's archive instead")
        store = await _download_archive(rt, src, folder, f"git|{src.label}|{asked or 'HEAD'}", urls,
                                        {"ref": asked or "HEAD", "ref_kind": "archive"}, notes)
    return _Got(store, asked or "HEAD", "archive", src.file, store.meta.get("via", ""), False, notes)


async def _download_git(rt, src, refs, name, sha, kind, folder, notes):
    """one shallow fetch into a stored copy; a big repository as a listing
    (a tree-only fetch) whose files come by blob id when an action needs
    them; the host's archive when the git route fails."""
    await _maybe_prune(rt)
    folder.mkdir(parents=True, exist_ok=True)
    pack, zip_tmp, stop = _tmp(folder, ".pack"), _tmp(folder, ".zip"), threading.Event()
    meta = {"key": f"git|{src.label}|{name}", "label": src.label, "kind": src.kind, "ref": name, "ref_kind": kind,
            "sha": sha, "git": {"base": refs.base, "v2": refs.v2, "filter": refs.filter}, "notes": []}
    started = time.monotonic()
    try:
        try:
            # a host that can leave files out keeps time for a listing: a full
            # fetch that is too slow becomes a tree-only one, not a failure
            size, objects = await fetch_pack(rt, refs, [sha], pack, deepen=refs.shallow,
                                             filter_spec=f"blob:limit={GIT_BLOB_LIMIT}" if refs.filter else None,
                                             max_objects=BIG_OBJECTS if refs.filter else None,
                                             deadline_s=min(DOWNLOAD_DEADLINE_S,
                                                            _left(LISTING_RESERVE_S if refs.filter else 10)))
            fields, more = await _in_thread(stop, build_from_pack, pack, sha, zip_tmp, False, stop)
            omitted = sum(1 for e in fields["files"] if e[3] == "o")
            if omitted:
                more.append(f"{omitted} files over {GIT_BLOB_LIMIT // 1_000_000} mb (or past the store's caps) were not "
                            f"downloaded (kind not-kept); read fetches one on its own")
            via = (f"git: shallow fetch of {sha[:12]} from {refs.base} ({objects:,} objects, {size / 1e6:.1f} mb, "
                   f"{time.monotonic() - started:.0f} s)")
            return await _in_thread(stop, publish, folder, fields, more, zip_tmp, {**meta, "via": via})
        except (_TooBig, _Slow) as e:
            if not refs.filter:
                if isinstance(e, _Slow):
                    raise  # the archive is tried below, with the time that is left
                raise _Failed(f"{src.label} is too big to download here ({e}), and its git server cannot leave "
                              f"files out of a fetch; read single files with fetch (raw urls) or search it with the "
                              f"code search engines") from None
            notes.append((f"a big repository ({e})" if isinstance(e, _TooBig) else f"the full download was too slow ({e})")
                         + ": listed by a tree-only fetch; files are fetched by blob id when an action needs them")
            _unlink(pack, zip_tmp)
            try:
                size, objects = await fetch_pack(rt, refs, [sha], pack, deepen=refs.shallow, filter_spec="blob:none",
                                                 cap=MAX_LISTING_BYTES, deadline_s=min(DOWNLOAD_DEADLINE_S, _left(8)))
            except _TooBig as again:
                raise _Failed(f"{src.label} is too big even to list: the tree-only fetch passed "
                              f"{MAX_LISTING_BYTES / 1e6:.0f} mb ({again})") from None
            fields, more = await _in_thread(stop, build_from_pack, pack, sha, zip_tmp, True, stop)
            via = (f"git: tree-only fetch of {sha[:12]} from {refs.base} ({objects:,} objects, {size / 1e6:.1f} mb); "
                   f"files are fetched by blob id when an action needs them")
            return await asyncio.to_thread(publish, folder, fields, more, None,
                                           {**meta, "via": via, "listing_only": True})
    except (GitError, PackError, TimeoutError, net.UnsafeUrl, net.Resting, OSError) as e:
        # OSError: curl's errors are OSErrors, and so is a full disk (it was
        # an internal error)
        _unlink(pack, zip_tmp)
        urls = archive_urls(src, name, sha)
        if not urls:
            raise _Failed(f"{src.label}: the git fetch failed: {_why(e)}") from None
        notes.append(f"the git fetch failed ({_why(e)}); read the host's archive instead")
        return await _download_archive(rt, src, folder, meta["key"], urls,
                                       {"ref": name, "ref_kind": kind, "sha_hint": sha}, notes)
    finally:
        stop.set()  # a reader thread past a timeout stops at its next check
        _unlink(pack, zip_tmp)


async def _download_archive(rt, src, folder, key, urls, extra, notes):
    """an archive (tar.* or zip) into a stored copy; every url that failed
    is named when none works."""
    await _maybe_prune(rt)
    folder.mkdir(parents=True, exist_ok=True)
    tried = []
    for url in urls:
        tmp, zip_tmp, stop = _tmp(folder, ".archive"), _tmp(folder, ".zip"), threading.Event()
        try:
            out = _FileSink(tmp)
        except OSError as e:
            raise _Failed(f"{src.label}: the download could not be stored ({type(e).__name__}: {e})") from None
        started = time.monotonic()
        try:
            try:
                r = await _send(rt, "GET", url, cap=MAX_DOWNLOAD_BYTES, sink=out, deadline_s=_left(8),
                                headers={"Accept": "application/octet-stream,application/gzip,application/zip,*/*"})
            finally:
                await out.close()
            ctype = (r.headers.get("content-type") or "").lower()
            if r.status != 200:
                said = " ".join(r.body[:300].decode("utf-8", "replace").split())
                tried.append(f"{url}: http {r.status}" + (f" ({said[:160]})" if said and "html" not in ctype else ""))
                continue
            if "text/html" in ctype:
                tried.append(f"{url}: an html page instead of an archive (a login or bot wall)")
                continue
            fields, more = await _in_thread(stop, build_from_archive, tmp, zip_tmp, stop)
            fields["sha"] = fields.get("sha") or extra.get("sha_hint", "")
            if fields["commit"] is None and fields["sha"]:
                fields["commit"] = Commit(sha=fields["sha"]).model_dump()
            meta = {"key": key, "label": src.label, "kind": src.kind, "git": None, "notes": [],
                    **{k: v for k, v in extra.items() if k != "sha_hint"},
                    "via": f"archive {url} ({out.size / 1e6:.1f} mb, {time.monotonic() - started:.0f} s)"}
            return await _in_thread(stop, publish, folder, fields, more, zip_tmp, meta)
        except (*_NET_ERRORS, PackError, OSError) as e:
            tried.append(f"{url}: {_why(e)}")
        finally:
            stop.set()
            _unlink(tmp, zip_tmp)
    raise _Failed(f"{src.label}: no archive could be read: " + "; ".join(tried) + "".join(f"; {n}" for n in notes))


async def _get_package(rt, src, ref, fresh, notes):
    want = (ref or src.version or "").strip()
    key = f"{src.kind}|{src.path}|{want or 'latest'}"
    folder = _root(rt) / _slug(key)
    async with _lock(folder):
        store = None if fresh else await _load(folder)
        if store is not None and _age(store) < REUSE_S:
            return _Got(store, store.meta.get("ref", want), "version", "", _reused(store, folder, f"{_ago(_age(store))} old"),
                        True, notes, facts=store.meta.get("facts") or {})
        try:
            url, version, facts = await resolve_package(rt, src, want)
        except (_Failed, *_NET_ERRORS) as e:
            raise _Failed(f"{src.label}: the registry could not be asked: {_why(e)}") from None
        except Exception as e:  # noqa: BLE001 - an answer of another shape is named, not an internal error
            raise _Failed(f"{src.label}: the registry answered in a shape this reader does not know "
                          f"({type(e).__name__}: {str(e)[:120]})") from None
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            raise _Failed(f"{src.label}" + (f" {want}" if want else "") + ": the registry names no file to download"
                          + (f" (it named {str(url)[:80]!r})" if url else ""))
        version = str(version)
        facts = {"description": _s(facts.get("description")), "facts": [str(f) for f in facts.get("facts", [])],
                 "license": _s(facts.get("license"))}
        store = await _download_archive(rt, src, folder, key, [url],
                                        {"ref": version, "ref_kind": "version", "facts": facts}, notes)
    return _Got(store, version, "version", "", store.meta.get("via", ""), False, notes, facts=facts)


async def fill(rt, store, entries, notes, max_files=None):
    """fetch by blob id the files of `entries` the store does not hold (a
    big repository's, or one too big for the first fetch); returns the
    store with them. _TooBroad past `max_files` (ON_DEMAND_MAX_FILES)."""
    max_files = ON_DEMAND_MAX_FILES if max_files is None else max_files
    if not any(e.kind == "o" and e.oid and not store.has(e.oid) for e in entries):
        return store
    async with _lock(store.folder):
        # a parallel call may have fetched some of them meanwhile
        store = await _load(store.folder) or store
        need = list(dict.fromkeys(e.oid for e in entries if e.kind == "o" and e.oid and not store.has(e.oid)))
        if not need:
            return store
        git = store.meta.get("git") or {}
        if not git:
            notes.append(f"{len(need)} files were not kept from the archive (each over "
                         f"{MAX_BLOB_BYTES // 1_000_000} mb, or past the store's caps)")
            return store
        if not git.get("filter"):
            notes.append(f"{len(need)} files are not in the stored copy, and this host's git server cannot send single files")
            return store
        if len(need) > max_files:
            raise _TooBroad(len(need))
        refs, fetched = Refs(base=git["base"], v2=bool(git.get("v2"))), 0
        for i in range(0, len(need), WANTS_PER_FETCH):
            batch = need[i:i + WANTS_PER_FETCH]
            pack, zip_tmp, stop = _tmp(store.folder, ".pack"), _tmp(store.folder, ".zip"), threading.Event()
            try:
                size, _ = await fetch_pack(rt, refs, batch, pack, deepen=False, cap=MAX_DOWNLOAD_BYTES - fetched,
                                           deadline_s=min(DOWNLOAD_DEADLINE_S, _left(5)))
                fetched += size
                _, dropped = await _in_thread(stop, build_blob_zip, pack, zip_tmp, stop)
                if dropped:
                    notes.append(f"{dropped} files over {MAX_FETCH_BLOB_BYTES // 1_000_000} mb are too big to read "
                                 f"here; their raw urls serve them")
                await _in_thread(stop, _replace, zip_tmp,
                                       store.folder / f"blobs-{int(time.time())}-{secrets.token_hex(3)}.zip")
            except _TooBig as e:
                notes.append(f"the files to fetch passed {MAX_DOWNLOAD_BYTES / 1e6:.0f} mb ({e}); the rest were not fetched")
                break
            except (GitError, PackError, RequestException, TimeoutError, net.UnsafeUrl, net.Resting, OSError) as e:
                notes.append(f"fetching {len(batch)} files by blob id failed: {_why(e)}")
                break
            finally:
                stop.set()  # a reader thread past a deadline stops at its next check
                _unlink(pack, zip_tmp)
        return await _load(store.folder) or store


def _grepapp_page(d, scope, matches, limit, context):
    """the matches of one grep.app answer into `matches`; (its files, the
    count of files that match, the matching lines its snippets mark in
    scope). a snippet is a table of numbered lines with
    the matches marked, and its unmarked neighbours are the context. an
    answer of another shape raises (the caller names it): a json list there
    was an internal error (2026-11-24)."""
    files, total, marks = d["hits"]["hits"] or [], int(d["hits"].get("total") or 0), 0
    for h in files:
        path = str(h.get("path") or "")
        if not scope(path):
            continue
        rows = []
        for tr in HTMLParser(str((h.get("content") or {}).get("snippet") or "")).css("tr"):
            pre, number = tr.css_first("pre"), tr.attributes.get("data-line") or ""
            if pre is not None and number.isdigit():
                rows.append((int(number), pre.text(separator=""), tr.css_first("mark") is not None))
        marks += sum(1 for _, _, marked in rows if marked)
        for i, (n, text, marked) in enumerate(rows):
            if marked and len(matches) < limit:
                matches.append(RepoMatch(
                    path=path, line=n, text=_clip(text),
                    before=[_clip(t, width=CONTEXT_CLIP) for m, t, _ in rows[max(0, i - context):i] if n - context <= m < n],
                    after=[_clip(t, width=CONTEXT_CLIP) for m, t, _ in rows[i + 1:i + 1 + context] if n < m <= n + context]))
    return files, total, marks


async def grepapp(rt, src, pattern, case_sensitive, literal, prefix, scope, limit, context):
    """(matches, matching lines in the files read, files matching, notes)
    from grep.app's index of a github
    repository's default branch: the way to grep a repository too big to
    fetch whole. a page holds ten files; three pages are read."""
    params = {"q": pattern, "f.repo": src.path, **({} if literal else {"regexp": "true"}),
              **({"case": "true"} if case_sensitive else {}), **({"f.path": prefix.rstrip("/") + "/"} if prefix else {})}
    matches, total, seen, lines = [], 0, 0, 0
    notes = ["searched grep.app's index of the default branch (it may lag the repository by days)"]
    for page in (1, 2, 3):
        query = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in {**params, "page": page}.items())
        try:
            d = await _json_get(rt, f"https://grep.app/api/search?{query}", bucket="repo:grep.app", gap=GREPAPP_GAP_S,
                                what="grep.app")
        except (_Failed, *_NET_ERRORS) as e:
            notes.append(f"grep.app page {page}: {_why(e)}")
            break
        try:
            files, total, marks = _grepapp_page(d, scope, matches, limit, context)
        except Exception as e:  # noqa: BLE001 - an answer of another shape is a note, not an internal error
            notes.append(f"grep.app page {page} answered in a shape this reader does not know "
                         f"({type(e).__name__}: {str(e)[:120]})")
            break
        seen, lines = seen + len(files), lines + marks
        if len(files) < 10 or len(matches) >= limit:
            break
    notes.append(f"grep.app: {total:,} files match, {seen} of them read (ten per page), with {lines:,} matching lines")
    return matches, lines, total, notes


# -- the tool ---------------------------------------------------------------------------------

def _bounded(value, default, low, high):
    try:
        return max(low, min(int(value if value is not None else default), high))
    except (TypeError, ValueError, OverflowError):
        return default


def _arg(name, value):
    """a text argument as given, or None; a number becomes its digits.
    anything else is _Failed: a url given as a list raised AttributeError
    out of repo(), which must never raise (2026-11-24)."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    raise _Failed(f"{name} must be text, not {type(value).__name__}")


async def repo(rt, url, action=None, path=None, pattern=None, ref=None, glob=None, max_results=None, context=2,
               offset=0, max_chars=None, line=None, case_sensitive=False, literal=False, fresh=False):
    """one action inside a repository, archive or package, as a RepoReply.
    `action`: overview (the default, or read when the url names a file and
    tree when it names a folder), tree, files (by glob), read (`path`, from
    `line` or character `offset`, up to `max_chars`), grep (`pattern`, a
    regex or with `literal` plain text, case-insensitive unless
    `case_sensitive`; `path` and `glob` narrow it, `context` lines around
    each match). `ref` a branch, tag or full commit id (a package's
    version); `fresh` downloads again. the call answers within
    REPO_DEADLINE_S. never raises: every failure comes back in `error`,
    named."""
    reply = RepoReply(action=action if isinstance(action, str) else "")
    try:
        url, action, path, pattern, ref = (_arg("url", url), _arg("action", action), _arg("path", path),
                                           _arg("pattern", pattern), _arg("ref", ref))
        if glob is not None and not isinstance(glob, (str, list, tuple)):
            raise _Failed(f"glob must be text or a list of globs, not {type(glob).__name__}")
        for name, value, cap in (("url", url, MAX_URL_CHARS), ("ref", ref, MAX_REF_CHARS), ("path", path, MAX_PATH_CHARS)):
            if value is not None and len(value) > cap:
                raise _Failed(f"{name} is {len(value):,} characters long, more than the {cap:,} a {name} can be")
        try:
            src = parse_source(url)
        except ValueError as e:
            return reply.model_copy(update={"error": f"not a repository: {e}"})
        # a url that names a path, without an action: read a file, list a
        # folder (decided once the listing says which it is)
        action = (action or "").strip().lower() or ("auto" if src.points_at else "overview")
        reply = reply.model_copy(update={"action": action, "repo": src.label, "url": src.web})
        if action not in ACTIONS and action != "auto":
            return reply.model_copy(update={"error": f"unknown action {action!r}: one of {', '.join(ACTIONS)}"})
        if action == "grep" and not (pattern or "").strip():
            return reply.model_copy(update={"error": "grep needs a pattern"})
        if action == "grep" and len(pattern) > MAX_PATTERN_CHARS:
            return reply.model_copy(update={"error": f"the pattern is longer than {MAX_PATTERN_CHARS:,} characters"})
        split_globs(glob)  # a glob that expands to too many patterns is named before anything is fetched
    except _Failed as e:
        return reply.model_copy(update={"error": str(e)})
    except Exception as e:  # the reply names the failure; the log keeps the traceback
        log.exception("repo: arguments %r", url)
        return reply.model_copy(update={"error": f"internal {type(e).__name__}: {e} (a weltsuche bug; the traceback "
                                                 f"is in weltsuche.log in the data folder)"})
    token = _ENDS.set(time.monotonic() + REPO_DEADLINE_S)
    try:
        async with asyncio.timeout(REPO_DEADLINE_S):
            return await _run(rt, src, reply, action, path, pattern, ref, glob, max_results, context, offset,
                              max_chars, line, case_sensitive, literal, fresh)
    except _Failed as e:
        return reply.model_copy(update={"error": str(e)})
    except TimeoutError:
        return reply.model_copy(update={"error": (
            f"not finished within {REPO_DEADLINE_S} s: a download or the search was slow. what finished is kept "
            f"(a stored copy or listing, files fetched so far) and the next call goes on from it; a download cut "
            f"short starts over. narrow with path or glob, or call again")})
    except Exception as e:  # the reply names the failure; the log keeps the traceback
        log.exception("repo: %s %s", action, url)
        return reply.model_copy(update={"error": f"internal {type(e).__name__}: {e} (a weltsuche bug; the traceback "
                                                 f"is in weltsuche.log in the data folder)"})
    finally:
        _ENDS.reset(token)


def _in_reader(store, fn, *args):
    with store.open() as reader:
        return fn(store, reader, *args)


async def _run(rt, src, reply, action, path, pattern, ref, glob, max_results, context, offset, max_chars, line,
               case_sensitive, literal, fresh):
    got = await get_store(rt, src, ref, fresh)
    store, notes = got.store, [*got.notes, *(n for n in got.store.meta.get("notes", []) if n)]
    sha = store.meta.get("sha", "")
    path = _clean_path(path if path is not None else got.url_path)
    line = _bounded(line, 0, 0, 10 ** 9) or src.line
    offset = _bounded(offset, 0, 0, 10 ** 12)
    if action == "auto":
        # a file link to a path the ref lacks is read, whose error names the
        # missing file and close names; as a listing it said "no folder"
        action = "read" if path in store.by_path or (path and src.points_at == "file") else "tree"
    reply = reply.model_copy(update={"ref": got.ref, "sha": sha, "via": got.via, "cached": got.cached, "action": action,
                                     "blob_url": web_file(src, sha, "{path}", "{line}") if sha else ""})
    if store.listing_only:
        notes.append("a big repository: the listing is complete; file sizes are unknown until a file is fetched")

    if action == "overview":
        facts = got.facts or await host_facts(rt, src)
        if facts.get("error"):
            notes.append(facts["error"])
        if store.listing_only:
            needs = overview_needs(store)  # a readme, a license, at most 12 manifests: never too broad
            store = await fill(rt, store, needs, notes, max_files=len(needs))
        ov = await asyncio.to_thread(_in_reader, store, build_overview, facts, notes)
        return reply.model_copy(update={"overview": ov, "total": ov.files, "notes": notes})

    if action in ("tree", "files"):
        default, high = (TREE_DEFAULT, TREE_MAX) if action == "tree" else (FILES_DEFAULT, FILES_MAX)
        limit = _bounded(max_results, default, 1, high)
        entries, total, cut = await asyncio.to_thread(tree_listing, store, path,
                                                      glob or ("**" if action == "files" else None), limit)
        if entries is None:
            what = (f"{path} is a file, not a folder (action read shows it)" if path in store.by_path
                    else f"no {'file or folder' if src.points_at == 'path' else 'folder'} {path!r} at this ref")
            return reply.model_copy(update={"error": what, "notes": notes})
        if not total:
            notes.append(f"no path under {path or '/'} matches {glob or '**'} ({len(store.entries):,} paths at this ref)")
        if total > len(entries):
            notes.append(f"{total:,} entries in scope, the first {len(entries):,} shown"
                         + ("" if glob or action == "files" else " (breadth first: whole upper levels before deeper ones)")
                         + (f", as many as fit the reply ({REPLY_BUDGET_CHARS:,} characters)" if cut else "")
                         + "; narrow with path or glob" + ("" if cut else ", or raise max_results"))
        return reply.model_copy(update={"tree": entries, "total": total, "notes": notes})

    if action == "read":
        if not path:
            return reply.model_copy(update={"error": "read needs a path (tree or files lists them)", "notes": notes})
        e = store.by_path.get(path)
        if e is not None and e.kind == "o" and not store.has(e.oid):
            store = await fill(rt, store, [e], notes, max_files=1)
        asked = _bounded(max_chars, rt.config.FETCH_MAX_CHARS, 200, 10 ** 9)
        max_chars = min(asked, READ_MAX_CHARS)
        if asked > max_chars:
            notes.append(f"max_chars is at most {READ_MAX_CHARS:,} per read (one reply); line= pages on")
        out, more, err = await asyncio.to_thread(_in_reader, store, read_file, src, sha, path, line, offset, max_chars)
        notes += more
        if err == "dir":
            entries, total, _ = await asyncio.to_thread(tree_listing, store, path, None, TREE_DEFAULT)
            notes.append(f"{path} is a folder: its listing instead (read takes a file)"
                         + (f"; {total:,} entries, the first {len(entries)} shown" if total > len(entries or []) else ""))
            return reply.model_copy(update={"action": "tree", "tree": entries or [], "total": total, "notes": notes})
        if err:
            return reply.model_copy(update={"error": err, "notes": notes})
        if out.truncated:
            notes.append(f"lines {out.start_line}-{out.end_line} of {out.lines_total}; "
                         + (f"line={out.next_line}" if out.next_line > out.end_line else f"offset={out.next_offset}")
                         + " reads on")
        return reply.model_copy(update={"file": out, "notes": notes})

    limit = _bounded(max_results, GREP_DEFAULT, 1, GREP_MAX)
    context = _bounded(context, 2, 0, 10)
    rx, note = compile_pattern(pattern, case_sensitive, literal)
    notes += [note] if note else []
    scope = matcher(path, glob)
    if store.listing_only:
        # in a thread: a big repository has a hundred thousand paths to test
        wanted = await asyncio.to_thread(lambda: [e for e in store.entries if e.kind == "o" and scope(e.path)
                                                  and _ext(e.path) not in _BINARY_EXT])
        try:
            store = await fill(rt, store, wanted, notes)
        except _TooBroad as e:
            if src.kind != "github":
                return reply.model_copy(update={"notes": notes, "error": (
                    f"{e.n:,} files in scope, more than the {ON_DEMAND_MAX_FILES:,} one grep of a big repository "
                    f"fetches; narrow with path (a folder) or glob")})
            notes.append(f"{e.n:,} files in scope, more than the {ON_DEMAND_MAX_FILES:,} one grep of a big repository "
                         f"fetches: searched through grep.app instead (path or glob narrows it to a local grep)")
            # total counts matching lines, as a local grep's does; grep.app
            # counts files, which went into total too (2026-11-25)
            matches, lines, files, more = await grepapp(rt, src, pattern, case_sensitive, literal or bool(note), path,
                                                        matcher(None, glob), limit, context)
            return reply.model_copy(update={"matches": matches, "total": lines, "matched_files": files,
                                            "notes": notes + more, "via": f"{got.via}; grep through grep.app"})
    res = await grep_isolated(store, rx, scope, context, limit)
    return reply.model_copy(update={"matches": res.matches, "total": res.total, "searched": res.searched,
                                    "matched_files": res.matched_files,
                                    "notes": notes + grep_notes(res, path, glob, pattern, case_sensitive)})


def grep_notes(res, path, glob, pattern, case_sensitive):
    """what a GrepResult's reply says beside its matches: what was skipped,
    cut or stopped, and why nothing was found."""
    notes = [res.note] if res.note else []
    notes += [f"{res.binary:,} binary files skipped"] if res.binary else []
    notes += [f"{res.not_kept:,} files in scope were not searched: not in the stored copy (over "
              f"{GIT_BLOB_LIMIT // 1_000_000} mb, or not fetched)"] if res.not_kept else []
    notes += [f"{res.capped_files} files have more than {MAX_PER_FILE} matching lines; the first {MAX_PER_FILE} "
              f"of each are shown"] if res.capped_files else []
    notes += [f"{res.total:,} matching lines, the first {len(res.matches)} shown"
              + (f" (as many as fit the reply, {REPLY_BUDGET_CHARS:,} characters; less context fits more)"
                 if res.over_budget else "")
              + "; narrow with path or glob" + ("" if res.over_budget else ", or raise max_results")] \
        if res.total > len(res.matches) else []
    notes += [res.stopped] if res.stopped else []
    notes += [f"{res.cross_line:,} files match only across a line break (the pattern has \\n, or \\s meets one); "
              f"grep shows matches within one line"] if res.cross_line else []
    if not res.searched:
        # a grep stopped in its first file searched none, and that says so
        # above: "no text file in scope" was false (live, 2026-11-24)
        if not res.stopped:
            notes.append("no text file in scope" + (f" (path {path!r}, glob {glob!r})" if path or glob else ""))
    elif not res.total:
        notes.append(f"no line matches {pattern!r} in the {res.searched:,} text files searched"
                     + ("" if case_sensitive else " (case-insensitive)"))
    return notes
