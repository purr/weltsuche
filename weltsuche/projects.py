"""find software projects: what exists for an idea ("tiling window manager
windows"), or the alternatives to a project (`like`: a repository url, a
package page, "owner/repo" or a bare name).

one call asks many places at once and merges what they name into one ranked
list of repositories, each with its stars, last push, language, license and
topics, and with why it is on the list (the query or list that named it):

  github         the repository search api, by stars and by recent pushes;
                 for `like`, the project's own topics as topic: qualifiers
                 and "<name> alternative". signed in with the github cli's
                 login when there is one (engines/github.py): 30 searches a
                 minute instead of 10
  gitlab, codeberg, gitee   weltsuche's "code" engine set (search.py), gitee
                 for chinese
  npm, crates    the registries' search apis, which name each package's
                 repository in the same answer (the engines' hits do not
                 carry it, and one detail request per package would cost
                 a request each)
  pypi           its search page is a javascript challenge (fastly's
                 "client challenge", 2026-11-24), so packages are found
                 through the web engines with site:pypi.org when it walls;
                 pypi's json api then names summary, repository, license and
                 last upload
  awesome lists  github search for "awesome <words>", the readme read raw
                 from raw.githubusercontent.com, its entries matched to the
                 query by their text and section. for `like`,
                 awesome.ecosyste.ms names the lists that hold the project,
                 and the project's own section in each is read: its curated
                 neighbours (it refuses browser fingerprints with http 402
                 and answers a client that names itself)
  show hn        hacker news "show hn" posts through algolia
  alternativeto  the project's page (its json-ld item list of alternatives)
                 or the site's search page (its result cards)
  reddit         threads found through the web engines with site:reddit.com,
                 read with fetch: the repositories they link, and which
                 projects of the list they name

the merge is by canonical repository url (github.com/owner/repo, case
folded): a package, a show hn post or a list entry that names its
repository joins it, and an entry with only a name or a homepage joins the
one repository of that name or homepage. names that nothing else tied to
a repository (alternativeto, show hn) are looked up with a github name
search, six names ORed in one.
repositories that came without numbers are then read in batches: signed in
through github's graphql api, anonymous through one search of up to 40
repo: qualifiers (measured 2026-11-24: 40 qualifiers, 853 characters, one
answer with all that exist). the rank is relevance (the query's words in
name, description and topics) x log(stars) x recency x how many sources
agree.

checked 2026-11-24 and not used: libraries.io (every request needs an api
key: http 401), ecosyste.ms' repository topics (no repository for
tiling-window-manager), a github list search with OR between the query's
words ("awesome in:name tiling OR windows OR manager" matched 151,889
repositories; between names, as the name lookup uses it, OR works).

never raises: every source that failed is in `notes` with its reason, every
cap says what it cut, and only a reply that every source answered is cached.
"""

import asyncio
import html as htmllib
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import quote, unquote, urlsplit

from curl_cffi.requests.exceptions import RequestException, TooManyRedirects
from pydantic import BaseModel, Field
from selectolax.parser import HTMLParser

from . import fetch as fetch_mod
from . import jsonshape
from . import links as links_mod
from . import net
from . import search as search_mod
from .engines import github
from .engines.common import NeedsLogin, ParseError, QueryError, query_tokens
from .models import FetchRequest
from .text import CONTROL_CHARS, INVISIBLE_CHARS

log = logging.getLogger("weltsuche.projects")

SESSION = "projects"
# part of every cache key (the reply's and each source's); raise it when a
# cached shape changes. 2: the sources' answers carry their totals, readmes
# their cut (2026-11-24)
DOC_VERSION = 2

# seconds between two requests to one api host, from its published limits;
# a host not named here is spaced like any web page (ENGINE_GAP_S, jitter)
GAPS = {
    "api.github.com": 1.0,             # graphql and the core api (searches go through engines/github.py)
    "raw.githubusercontent.com": 1.0,  # a cdn, no published per-request limit
    "hn.algolia.com": 1.0,             # 10,000 requests an hour
    "pypi.org": 1.0,
    "registry.npmjs.org": 1.0,
    "crates.io": 1.0,                  # crates.io's crawler policy: one request a second
    "awesome.ecosyste.ms": 1.0,
    "gitlab.com": 1.0, "codeberg.org": 1.0, "gitee.com": 1.0,
}
# ecosyste.ms refuses browsers (http 402 "direct browser navigation is
# blocked") and answers a plain client (measured 2026-11-24); crates.io is
# the other way round, so it keeps the session's browser fingerprint
PLAIN_CLIENT_HEADERS = {"User-Agent": "curl/8.11.1"}

# caps, each named in `notes` when it cuts
GITHUB_PER_QUERY = 30
GITHUB_RECENT = 15
GITHUB_THIN = 10            # fewer hits than this: the query is asked once more without its first word
AWESOME_LISTS = 2           # lists read per call
AWESOME_MIN_STARS = 50      # a list below this is someone's notes, not a curated list
AWESOME_ENTRIES = 40        # entries taken from one list
OWN_FLOOR = 0.25            # an entry's own words must hold this share of the query
SECTION_WHOLE = 60          # a section this small is taken whole as the neighbours of `like`
ECO_LISTS = 3               # lists that hold `like`, read for its neighbours
PACKAGES_PER_REGISTRY = 15
PYPI_DETAILS = 6            # pypi packages whose json is read for summary and repository
ENRICH_MAX = 40             # repositories read for stars, push date and license
ENRICH_BATCH = 40           # repositories per graphql request or repo: search
ENRICH_REST = {True: 10, False: 4}   # renamed repositories looked up one by one (anonymous: 60 an hour)
ENRICH_OTHER = 6            # gitlab, codeberg and gitee repositories read through their apis
RESOLVE_NAMES = 12          # names (alternativeto, show hn) looked up as github repositories
RESOLVE_PER_QUERY = 6       # github allows five ORs in one search
# the share of the entry's and the query's words a repository of that name
# must hold to be the one meant. any one word was enough: "image" made
# ecceman/affinity (network diagram symbols) inkscape's alternative
# affinity designer (2026-11-24); a real one holds a quarter or more
RESOLVE_MIN = 0.1
REDDIT_THREADS = 2
REDDIT_LINKS = 15           # repositories taken from one thread
REDDIT_CHARS = 60000
MAX_RESULTS = 100
WHY_MAX = 5
LINKS_MAX = 6
TOPICS_MAX = 12
KEYWORDS_MAX = 24
LISTS_MAX = 20

# what the caller may hand in, each cut named in `notes` (attack review
# 2026-11-24: a 100 kb query made every relevance check walk 15,000 words
# per project on the event loop, and ten languages queued a minute of github
# searches that outlived the call)
QUERY_MAX_CHARS = 200       # github refuses a search longer than 256 characters
LIKE_MAX_CHARS = 2000
LANGS_MAX = 4               # wordings besides the query's own; each is a github search, 6 s apart anonymous
KINDS_MAX = 40

# what one answer may cost. a readme is asked for with a Range header
# (raw.githubusercontent.com answers 206, 2026-11-24); a long line is cut
# before the regexes see it; a parse stops at its time budget. a regex that
# backtracks holds the gil, so in a thread it still froze every tool call:
# one heading line of 2,000 spaces took more than 20 s (2026-11-24)
API_MAX_BYTES = 32_000_000  # pypi's json for boto3 is 3.3 mb, every release listed (2026-11-24)
JSON_THREAD_BYTES = 1_000_000
README_MAX_BYTES = 2_000_000
LINE_MAX = 4000
LIST_ENTRIES_MAX = 20000
PARSE_BUDGET_S = 8.0
ECO_LISTS_PARSED = 12       # lists of awesome.ecosyste.ms's answer searched for the seed, most starred first
NAME_MAX = 120
URL_MAX = 1000

# time bounds: the whole call, the sources together, the lookups after them,
# one page read. the phases share TOTAL_DEADLINE_S: a seed read to its end
# leaves the sources less, and the lookups keep AFTER_MIN_S
TOTAL_DEADLINE_S = 115
SOURCES_DEADLINE_S = 75
SEED_DEADLINE_S = 30
AFTER_DEADLINE_S = 35
AFTER_MIN_S = 15
FINISH_S = 5                # merge, rank and store, after the lookups
READ_S = 40
CANCEL_GRACE_S = 3          # how long a cut job's cleanup is waited for

# every source by name, and the groups `kinds` takes
SOURCES = ("github", "gitlab", "codeberg", "gitee", "npm", "crates", "pypi", "awesome", "showhn", "alternativeto",
           "reddit")
KINDS = {
    "repos": ("github", "gitlab", "codeberg", "gitee"),
    "code": ("github", "gitlab", "codeberg", "gitee"),
    "packages": ("npm", "crates", "pypi"),
    "lists": ("awesome",),
    "discussions": ("showhn", "reddit"),
    "forums": ("showhn", "reddit"),
    "alternatives": ("alternativeto",),
}
_ALIASES = {"hn": "showhn", "show_hn": "showhn", "show hn": "showhn", "hackernews": "showhn", "awesome lists": "awesome",
            "awesome_lists": "awesome", "awesome-lists": "awesome", "alternativeto.net": "alternativeto", "pip": "pypi",
            "cargo": "crates", "crates.io": "crates", "github.com": "github", "gitlab.com": "gitlab"}

# sources whose naming is a person's judgement that the project belongs
# (a curated list, a list of alternatives, a project's own readme)
CURATED = {"awesome list", "alternativeto", "readme"}

# words that carry no meaning a project's description would repeat: filler,
# and what every project is ("tool", "open source")
STOP = frozenset("""a an and are as at be by for from has have in into is it its of on or that the this to with without
    your you our we via using use used uses based written made simple simply fast faster modern lightweight small tiny
    powerful easy new another open source opensource free best good better great top awesome alternative alternatives
    similar like project projects tool tools app apps application applications software program programs way also more
    most other own one which what who how when where why all any some very just only can will may each every inspired
    support supports supported written thing things""".split())
# chinese filler, compared as the bigrams query_tokens cuts chinese into
STOP_CJK = frozenset(("开源", "工具", "软件", "免费", "推荐", "项目", "一个", "一款", "基于", "支持", "好用"))

# topics that name a language or say nothing of what a project does: they
# count half when `like` is matched, platforms count whole
GENERIC_TOPICS = frozenset("""rust python python3 go golang javascript typescript java kotlin swift c cpp c-plus-plus
    csharp dotnet ruby php lua haskell zig nim elixir scala dart shell bash powershell hacktoberfest open-source
    opensource free-software cli gui tui app application tool tools library framework awesome awesome-list hacktoberfest2022
    hacktoberfest2023 hacktoberfest2024 hacktoberfest2025 good-first-issue""".split())
PLATFORM_TOPICS = frozenset("windows windows-10 windows-11 win32 macos osx mac linux android ios web browser wayland x11 "
                            "freebsd self-hosted selfhosted".split())
# a platform is a name, matched exactly: "windows" is not "window", which
# every window manager says (with the plural's half credit, i3 and niri came
# out as windows programs, 2026-11-24). the other spellings of each count
PLATFORM_WORDS = {"windows": ("windows", "win32", "win10", "win11"), "macos": ("macos", "osx", "mac"),
                  "osx": ("macos", "osx", "mac"), "linux": ("linux",), "android": ("android",), "ios": ("ios", "iphone", "ipad"),
                  "wayland": ("wayland",), "x11": ("x11", "xorg"), "freebsd": ("freebsd",)}
# words an awesome list is often named after: the platform or ecosystem of
# a query. "awesome <one of these>" is asked when the whole query finds no list
LIST_WORDS = frozenset("""windows linux macos android ios web python rust go golang javascript typescript node nodejs
    react vue svelte java kotlin swift dotnet csharp php ruby elixir haskell lua zig mcp llm ai selfhosted self-hosted
    docker kubernetes terminal cli shell vim neovim emacs vscode firefox chrome browser game games security privacy
    rss music video audio ebook ebooks markdown wayland""".split())
# list words too broad to name a query's subject: "multilingual web search
# mcp server" asked "awesome web" and read awesome-web-security (2026-11-24)
BROAD_LIST_WORDS = frozenset("web ai cli terminal shell game games security privacy video audio music browser".split())

# a readme section that names the project's peers. not "acknowledgements":
# it thanks people and the libraries the project is built on, which came
# out as its alternatives (2026-11-24)
_PEER_SECTION = re.compile(r"(?i)alternativ|similar|related|see also|comparison|compared|inspir|prior art|other projects|"
                           r"competitors|projects like|other tools")

# for `like`: what a person said is an alternative to the seed (its
# alternativeto page, its own readme's alternatives) is relevant at least
# this much, whatever words it shares with the seed's topics. jest's topics
# are its branding (painless, immersive, expectation, facebook, delightful),
# which only its copies share: vitest, which alternativeto lists, matched one
# word in six and ranked below 30 (2026-11-24)
PEER_FLOOR = 0.5
# for `like`: a topic search asks for repositories with this many stars.
# a seed's own branding topic is copied by spam: all nine repositories of
# topic:painless-javascript-testing but jest had 0 stars, and three of them
# ranked first (2026-11-24)
TOPIC_MIN_STARS = 5
# a description this long that a hit shares word for word with the seed
# makes it a copy of the seed (eight copies of jest came up as alternatives)
COPY_MIN_CHARS = 12
# list sections that list no projects
_JUNK_SECTION = re.compile(r"(?i)^(table of )?contents$|contribut|licen[cs]e|backers|sponsors|footnotes|credits|"
                           r"^support$|code of conduct|^index$")


# -- models ---------------------------------------------------------------------

class Project(BaseModel):
    """one project. `url` is its repository when one is known (github,
    gitlab, codeberg, gitee, ...), else its own page; `updated` its last push
    or release (yyyy-mm-dd); `links` other pages about it (its package, a
    show hn thread, its alternativeto page); `sources` the places that named
    it and `why` how each found it; `score` what the rank is made of
    (relevance, stars, recency, agreement)."""
    name: str
    url: str
    description: str = ""
    stars: int | None = None
    forks: int | None = None
    updated: str = ""
    language: str = ""
    license: str = ""
    topics: list[str] = Field(default_factory=list)
    homepage: str = ""
    archived: bool = False
    links: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    why: list[str] = Field(default_factory=list)
    score: float = 0.0


class ProjectsReply(BaseModel):
    """`projects` best first. `seed` is the project `like` named, as read;
    `keywords` the words relevance was judged by (from the query, and from
    the seed's topics and description); `total` how many projects were found
    before max_results cut; `lists` the awesome lists read; `queries_run`
    every search and list asked, with what it returned; `notes` every source
    that failed and why, and what each cap cut; `error` why there is no list
    at all."""
    query: str = ""
    like: str = ""
    seed: Project | None = None
    keywords: list[str] = Field(default_factory=list)
    total: int = 0
    projects: list[Project] = Field(default_factory=list)
    lists: list[str] = Field(default_factory=list)
    queries_run: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    error: str = ""
    cached: bool = False


@dataclass
class Cand:
    """one source's mention of a project, before the merge. `facts`: stars,
    push date and license were read from the code host itself; `vouch` how
    directly the source says the project belongs (a search hit 1, a curated
    list or a list of alternatives more); `names` other names it may go by,
    for the merge with a repository of that name; `peer`: a person named it
    as an alternative to the seed (see PEER_FLOOR)."""
    name: str
    url: str
    source: str
    why: str
    description: str = ""
    stars: int | None = None
    forks: int | None = None
    updated: str = ""
    language: str = ""
    license: str = ""
    topics: list = field(default_factory=list)
    homepage: str = ""
    archived: bool = False
    links: list = field(default_factory=list)
    names: list = field(default_factory=list)
    rank: int = 0
    vouch: float = 1.0
    facts: bool = False
    peer: bool = False


@dataclass
class Merged:
    """the merge of every mention of one project."""
    key: str
    name: str
    url: str
    description: str = ""
    stars: int | None = None
    forks: int | None = None
    updated: str = ""
    language: str = ""
    license: str = ""
    topics: list = field(default_factory=list)
    homepage: str = ""
    archived: bool = False
    links: list = field(default_factory=list)
    names: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    why: list = field(default_factory=list)
    rank: int = 0
    vouch: float = 1.0
    facts: bool = False
    peer: bool = False
    score: float = 0.0


class _Answer(Exception):
    """an api answered, but not with what was asked: a 404, no json, json of
    another shape. the message is the reason shown."""


# -- urls -----------------------------------------------------------------------

# hosts whose repositories live at host/owner/repo
_FORGES = {"github.com", "codeberg.org", "gitee.com", "bitbucket.org", "gitea.com", "gitcode.com", "notabug.org",
           "git.sr.ht"}
# gitlab instances: a project path of any depth, its pages after /-/
_GITLABS = {"gitlab.com", "framagit.org", "salsa.debian.org", "gitlab.gnome.org", "invent.kde.org",
            "gitlab.freedesktop.org"}
# first path segments that are github's own pages, not an owner
_NOT_OWNERS = {"about", "account", "apps", "blog", "codespaces", "collections", "contact", "customer-stories",
               "dashboard", "enterprise", "events", "explore", "features", "github", "issues", "join", "login",
               "marketplace", "new", "notifications", "organizations", "orgs", "premium-support", "pricing", "pulls",
               "readme", "resources", "search", "security", "settings", "signup", "site", "solutions", "sponsors",
               "stars", "team", "topics", "trending", "users", "watching", "home", "showcases", "copilot",
               "advisories", "sessions", "logout", "password_reset"}
_GITLAB_NOT_OWNERS = {"explore", "users", "groups", "help", "dashboard", "search", "projects", "admin", "-"}
_SEGMENT = re.compile(r"^[A-Za-z0-9_.~-]+$")


def repo_url(url):
    """the canonical https url of the repository `url` points into
    (https://github.com/owner/repo for a file, an issue, a release or a raw
    file of it), or None for a url that is no repository page."""
    try:
        parts = urlsplit(_s(url).strip())
        _ = parts.port  # raises ValueError for a port that is no number
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().removeprefix("www.")
    segs = [unquote(s) for s in parts.path.split("/") if s]
    if host == "raw.githubusercontent.com":
        host = "github.com"
    if host in _FORGES:
        if len(segs) < 2:
            return None
        owner, repo = segs[0], segs[1].removesuffix(".git")
        if host == "github.com" and owner.lower() in _NOT_OWNERS:
            return None
        if not (_SEGMENT.match(owner) and _SEGMENT.match(repo)) or repo in (".", "..") or owner in (".", ".."):
            return None
        return f"https://{host}/{owner}/{repo}"
    if host in _GITLABS:
        if "-" in segs:
            segs = segs[:segs.index("-")]
        if len(segs) < 2 or segs[0].lower() in _GITLAB_NOT_OWNERS or not all(_SEGMENT.match(s) for s in segs):
            return None
        segs[-1] = segs[-1].removesuffix(".git")
        return f"https://{host}/" + "/".join(segs)
    if host == "sourceforge.net" and len(segs) >= 2 and segs[0] == "projects" and _SEGMENT.match(segs[1]):
        return f"https://sourceforge.net/projects/{segs[1]}"
    return None


def git_url(value):
    """the repository a package registry names, in any of the spellings the
    registries carry (git+https://, git://, git@host:, github:owner/repo,
    owner/repo), or None. package.json may give it as {"type", "url"}."""
    if isinstance(value, dict):
        value = value.get("url")
    u = _s(value).strip()
    if not u:
        return None
    u = re.sub(r"^git\+", "", u)
    m = re.match(r"^git@([\w.-]+):(.+)$", u)
    if m:
        u = f"https://{m[1]}/{m[2]}"
    u = re.sub(r"^(?:git|ssh|git\+ssh)://(?:git@)?", "https://", u)
    m = re.match(r"^(github|gitlab|bitbucket):(.+)$", u)
    if m:
        u = f"https://{m[1]}.{'org' if m[1] == 'bitbucket' else 'com'}/{m[2]}"
    if re.match(r"^[\w.-]+/[\w.-]+$", u):
        u = "https://github.com/" + u
    return repo_url(u)


def _key(url):
    """what two mentions of one project share: the repository, case folded,
    or the page's normalized url."""
    repo = repo_url(url)
    return repo.lower() if repo else search_mod.normalize_url(url or "")


def _host(url):
    try:
        return (urlsplit(_s(url)).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""  # "http://[::1" and the like: no host to name


def _origin(url):
    """(scheme, host, port) of a url, the default port filled in."""
    parts = urlsplit(url)
    return parts.scheme.lower(), (parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80)


def _repo_path(repo):
    """owner/repo of a canonical repository url."""
    return urlsplit(repo).path.strip("/")


def _repo_name(url):
    repo = repo_url(url)
    return repo.rstrip("/").rsplit("/", 1)[-1] if repo else ""


def _norm(name):
    """a name as the merge compares it: lower case, letters and digits only
    ("FancyWM" and "fancywm", "Komorebi" and "komorebi")."""
    return re.sub(r"[\W_]+", "", (name or "").lower())


def _clip(text, n=300):
    text = " ".join(htmllib.unescape(_s(text)).split())
    return text if len(text) <= n else text[: n - 1] + "…"


# -- values from outside: the caller, the apis, the pages ------------------------
#
# every field an answer gives is coerced to its type where it is read (attack
# review 2026-11-24): a star count sent as "12" or -5 raised in the rank and
# lost the whole reply, a json-ld name sent as a list failed the reply model,
# and a lone surrogate (json allows "\ud800", utf-8 cannot hold it) made the
# reply impossible to serialize and every cache write raise

_SURROGATES = re.compile("[\ud800-\udfff]")


def _s(x):
    """text as text: a string as it is, a number as its digits, anything
    else (null, a list, an object, a bool) as "". lone surrogates become
    U+FFFD and control characters other than whitespace go."""
    if isinstance(x, bool) or x is None:
        return ""
    if isinstance(x, (int, float)):
        x = str(x)
    if not isinstance(x, str):
        return ""
    if _SURROGATES.search(x):
        x = _SURROGATES.sub("\N{REPLACEMENT CHARACTER}", x)
    return CONTROL_CHARS.sub("", x) if CONTROL_CHARS.search(x) else x


def _asked(x):
    """text the caller asks with (a query, a name, a wording): like _s, but a
    lone surrogate becomes a space, not U+FFFD, which github searched for
    as a word and found nothing (2026-11-24), and invisible characters
    (zero-width spaces, direction marks) become spaces too; the zero-width
    (non-)joiners stay, as a persian word is spelled with them."""
    return _s(INVISIBLE_CHARS.sub(" ", _SURROGATES.sub(" ", x)) if isinstance(x, str) else x)


def _n(x):
    """a count (stars, forks) as a non-negative int, else None."""
    if isinstance(x, bool):
        return None
    if isinstance(x, int):
        return x if x >= 0 else None
    if isinstance(x, float):
        return int(x) if math.isfinite(x) and x >= 0 else None
    if isinstance(x, str) and 0 < len(x.strip()) <= 18 and x.strip().isdecimal():
        return int(x.strip())
    return None


def _obj(x):
    return x if isinstance(x, dict) else {}


def _seq(x):
    return x if isinstance(x, list) else []


def _strs(x, cap, n=60):
    """the strings of a list (topics, keywords), each at most `n` long."""
    return [s[:n] for s in (_s(v).strip() for v in _seq(x)) if s][:cap]


def _day(x):
    """yyyy-mm-dd of an iso date or time, "" for anything else."""
    s = _s(x)[:10]
    return s if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) else ""


def _url(x):
    """an http(s) url of at most URL_MAX characters, else ""."""
    s = _s(x).strip()
    return s if len(s) <= URL_MAX and re.match(r"(?i)https?://[^\s/]", s) else ""


def _home(x):
    """a homepage as its owner wrote it ("example.org" without a scheme is
    common), at most URL_MAX characters, else "". shown, never requested."""
    s = _s(x).strip()
    return s if len(s) <= URL_MAX and " " not in s else ""


def _scrub(obj):
    """`obj` (json-shaped: dicts, lists, strings, numbers) with every string
    safe to write as utf-8: what goes into the cache and into the reply."""
    if isinstance(obj, str):
        return _s(obj)
    if isinstance(obj, dict):
        return {_s(k) if isinstance(k, str) else k: _scrub(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_scrub(v) for v in obj]
    return obj


# -- words and relevance ---------------------------------------------------------

def _latin(text):
    return bool(re.search(r"[A-Za-z]", text or "")) and not re.search(r"[぀-ヿ㐀-鿿가-힯]", text or "")


def script_lang(text):
    """the language a query's script points to: ja for kana, ko for hangul,
    zh for han characters, ru for cyrillic, else en."""
    if re.search(r"[぀-ヿ]", text or ""):
        return "ja"
    if re.search(r"[가-힯]", text or ""):
        return "ko"
    if re.search(r"[㐀-鿿]", text or ""):
        return "zh"
    if re.search(r"[Ѐ-ӿ]", text or ""):
        return "ru"
    return "en"


_QUALIFIER = re.compile(r"(?<!\S)-?(?:language|topic|topics|stars|pushed|created|updated|user|org|license|in|is|"
                        r"archived|fork|forks|size|followers|mirror|template|repo|good-first-issues|help-wanted-issues)"
                        r":\S+")


def split_qualifiers(text):
    """(the words, github's qualifiers): `language:rust stars:>100` go to
    github only, every other source gets the words."""
    quals = _QUALIFIER.findall(text or "")
    return " ".join(_QUALIFIER.sub(" ", text or "").split()), quals


def core_text(text):
    """the query without filler terms, for sources that need every term
    (github, hacker news, alternativeto): "电子书阅读器 开源" found 13 small
    repositories on github, since few descriptions say "open source"
    (2026-11-24). a word of no letter or digit (an emoji, a dash) goes too:
    "🦀 terminal emulator gpu" found 1 repository on github. the query
    itself when nothing else is left."""
    kept = [w for w in (text or "").split() if w.lower() not in STOP and w not in STOP_CJK and any(c.isalnum() for c in w)]
    return " ".join(kept) or " ".join((text or "").split())


def ordered_words(text, drop=()):
    """the meaningful words of a text in their order, each once: no filler,
    no bare numbers, nothing in `drop` (a project's own name)."""
    out = []
    for w in re.findall(r"\w+", (text or "").lower()):
        w = w.strip("_")
        if not w or w.isdigit() or w in STOP or w in drop or w in out:
            continue
        if w.isascii() and len(w) < 3 and not any(c.isdigit() for c in w):
            continue
        out.append(w)
    return out


def _alnum(text):
    """words of letters and digits together ("i3wm", "x11", "k8s"):
    query_tokens cuts them at the digit into pieces too short to keep."""
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(w) >= 3 and not w.isdigit() and not w.isalpha()}


def _tokens(text):
    """query_tokens without filler, and the letter-digit words: the words
    relevance looks for."""
    return {t for t in query_tokens(text or "") | _alnum(text) if t not in STOP and t not in STOP_CJK}


def _split_camel(name):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name or "")


def words_of(name, description, topics, extra=""):
    """the words a project is matched by: its name (camelCase split too),
    description, topics (and their parts) and anything `extra`."""
    name, topics = _s(name), [t for t in (topics or []) if isinstance(t, str)]
    text = " ".join([name, _split_camel(name).replace("/", " "), _s(description), " ".join(topics),
                     " ".join(t.replace("-", " ") for t in topics), _s(extra)])
    return query_tokens(text) | _alnum(text)


def _match(token, words):
    """how well `words` cover one token: 1 the word itself, 0.5 its plural or
    singular ("windows" and "window" are other things often enough), 0.4 a
    shared stem of five letters ("manager", "management"), else 0. a tuple
    of tokens is a group of alternatives: its best member counts."""
    if isinstance(token, tuple):
        return max((_match(t, words) for t in token), default=0.0)
    if token in PLATFORM_WORDS:
        return 1.0 if any(w in words for w in PLATFORM_WORDS[token]) else 0.0
    if token in words:
        return 1.0
    if not token.isascii():
        # a chinese run is one "word" to query_tokens: "电子书阅读器" sits
        # inside "一款开源的电子书阅读器" without being equal to it
        return 1.0 if any(token in w for w in words if not w.isascii()) else 0.0
    if (token.endswith("s") and token[:-1] in words) or token + "s" in words:
        return 0.5
    if len(token) >= 5:
        stem = token[:5]
        if any(len(w) >= 5 and w.startswith(stem) for w in words):
            return 0.4
    return 0.0


def relevance(weights, words):
    """the weighted share of the query's tokens a project mentions (0 to 1).
    None when the query is written in chinese, japanese or korean and the
    project in none of them: its words cannot be compared, and the search
    that found it is all there is to go by."""
    if not weights:
        return 1.0
    tokens = [t for key in weights for t in (key if isinstance(key, tuple) else (key,))]
    if all(not t.isascii() for t in tokens) and not any(not w.isascii() for w in words):
        return None
    total = sum(weights.values())
    return sum(w * _match(t, words) for t, w in weights.items()) / total if total else 1.0


def _profiles(profiles):
    return [profiles] if isinstance(profiles, dict) else list(profiles)


def fit(profiles, words):
    """the relevance under the wording of the query that fits best (one
    weights dict per language searched): an english description is judged
    by the english wording, a chinese one by the chinese. with only the
    chinese wording, readest (26,651 stars, "ebook reader") ranked 20th for
    "电子书阅读器" with langs={"en": ...} (2026-11-24). None when no
    wording can be compared."""
    known = [r for r in (relevance(p, words) for p in _profiles(profiles)) if r is not None]
    return max(known) if known else None


def union(profiles):
    """every wording's tokens in one weights dict, the higher weight kept."""
    out = {}
    for p in _profiles(profiles):
        for k, w in p.items():
            out[k] = max(out.get(k, 0.0), w)
    return out


def recency(updated, today=None):
    """1 for a project pushed or released within a year, less the older."""
    try:
        day = date.fromisoformat(_s(updated)[:10])
    except ValueError:
        return 0.8
    days = ((today or date.today()) - day).days
    return 1.0 if days <= 365 else 0.85 if days <= 730 else 0.65 if days <= 1460 else 0.45


def score(m, profiles, today=None):
    """relevance cubed x log(stars) x recency x agreement between sources x
    the strongest vouch. cubed, not squared: for "tiling window manager
    windows", yabai (macos, 29,861 stars, "window" for "windows") ranked
    above fancywm (1,257 stars, every word) when squared (2026-11-24). a
    named alternative of the seed counts PEER_FLOOR at least."""
    rel = fit(profiles, words_of(m.name, m.description, m.topics))
    r = 0.5 if rel is None else rel
    if getattr(m, "peer", False):
        r = max(r, PEER_FLOOR)
    stars = _n(m.stars)
    pop = 1.0 + math.log10(1 + stars) if stars is not None else 2.2  # unknown: as about 15 stars
    rec = recency(m.updated, today) * (0.6 if m.archived else 1.0)
    agree = min(2.0, 1.0 + 0.25 * (len(m.sources) - 1))
    curated = 1.15 if CURATED & set(m.sources) else 1.0
    return (0.05 + r) ** 3 * pop * rec * agree * curated * m.vouch


# -- sources: requests ----------------------------------------------------------------

class _Run:
    """one find_projects call: the runtime, what was asked (`ran`), what went
    wrong or was cut (`notes`), the mentions found so far (`found`, appended
    as they come, so a source cut by the deadline keeps what it had).
    `failed` keeps the reply out of the cache."""

    def __init__(self, rt):
        self.rt = rt
        self.ran = []
        self.notes = []
        self.found = []
        self.lists = []
        self.threads = []
        self.failed = False
        # the github token the run's calls are sent with, "" anonymous; its cache scope names it
        self.login = ""

    @property
    def signed_in(self):
        # read from the login, so the key's scope and the calls' login cannot disagree
        return bool(self.login)

    @property
    def public_rt(self):
        # links and redirects from public sources must not use the GitHub login.
        return search_mod.with_limits(self.rt, GITHUB_AUTH="none")

    def note(self, line):
        if line and line not in self.notes:
            self.notes.append(line)

    def fail(self, what, e):
        self.failed = True
        self.note(f"{what}: {_reason(e)}")
        _log_bug(what, e)


def _log_bug(what, e):
    """the traceback of a failure _reason names a weltsuche bug, which its
    words point to in the log."""
    if not isinstance(e, (net.RateLimited, net.Blocked, net.Rejected, net.Resting, net.UnsafeUrl, RequestException,
                          NeedsLogin, QueryError, ParseError, _Answer, TimeoutError)):
        log.warning("projects: %s failed", what, exc_info=e)


def _reason(e):
    """one line saying why a request failed and whether a retry can help."""
    if isinstance(e, net.Unavailable):
        return f"server error, worth a retry later: {e}"
    if isinstance(e, net.RateLimited):
        wait = f", retry in {e.retry_after}s" if e.retry_after is not None else ", retry later"
        return f"rate limited{wait}: {e}"
    if isinstance(e, net.Resting):
        return f"not asked, {e}"
    if isinstance(e, net.Blocked):
        return f"blocked: {e}"
    if isinstance(e, (net.Rejected, QueryError)):
        return f"refused the request: {e}"
    if isinstance(e, net.UnsafeUrl):
        return f"refused: {e}"
    if isinstance(e, (NeedsLogin, _Answer)):
        return str(e)
    if isinstance(e, RequestException):
        return f"network error, worth a retry later: {net.describe(e)}"
    if isinstance(e, TimeoutError):
        return f"timed out: {e}" if str(e) else "timed out"
    if isinstance(e, ParseError):
        return f"unreadable answer: {e}"
    return net.bug(e)


async def _http(run, url, *, params=None, headers=None, method="GET", json_body=None, document=False, check=False):
    """one request through the projects session, spaced per host (GAPS). the
    answer as it is unless `check` (then a wall raises, after the other
    browser profiles).

    net.Http follows the redirects: it vets and pins every hop and checks
    the address curl connected to (UnsafeUrl when one leads off the public
    web, or its Location cannot be read), and a login header goes only
    where it was meant for: another scheme, host or port drops it (the host
    alone was compared here once, which kept it on a redirect to http:// of
    the same host, 2026-11-24)."""
    try:
        host = _origin(url)[1].removeprefix("www.")
    except ValueError as e:
        raise net.UnsafeUrl(f"{_clip(url, 200)}: not a readable address ({e})") from None
    try:
        return await run.rt.http.request(
            SESSION, method, url, lang="en", document=document, params=params, json_body=json_body, check=check,
            extra_headers=headers or None, bucket=f"{SESSION}:{host}", gap=GAPS.get(host))
    except TooManyRedirects as e:
        # a redirect loop is the address's answer, not a network fault worth a retry (_reason)
        raise net.Rejected(str(e)) from None


def _gh_check(resp, login):
    """github's refusals of the core and graphql apis: a spent limit says
    when it resets, a 403 without one is a secondary limit (a minute)."""
    status = resp.status_code
    if status in (403, 429):
        retry = resp.headers.get("retry-after") or ""
        reset = resp.headers.get("x-ratelimit-reset") or ""
        if retry.isdigit() or resp.headers.get("x-ratelimit-remaining") == "0":
            wait = int(retry) if retry.isdigit() else max(1, int(reset) - int(time.time())) if reset.isdigit() else None
            who = "signed in" if login else "anonymous: 60 an hour; `gh auth login` raises it to 5,000"
            raise net.RateLimited(f"github api limit reached ({who})", wait)
        raise net.RateLimited("github refused (http 403): a secondary rate limit", 60)
    if status == 401:
        github.reject(login)
        raise net.Blocked("github rejected the gh login (http 401); run gh auth refresh")


async def _api(run, url, *, params=None, headers=None, method="GET", json_body=None, gh=False, max_bytes=API_MAX_BYTES):
    """the json of one api request. a 404 is _Answer("not found"), other
    refusals raise as net.classify judges them by status; an answer over
    `max_bytes` is refused unread, and a big one is decoded in a thread (the
    loop serves every other tool call meanwhile)."""
    resp = await _http(run, url, params=params, headers=headers, method=method, json_body=json_body)
    if gh:
        try:
            _gh_check(resp, run.login)
        except net.RateLimited as e:
            # rested until github's reset: every later request of this and
            # the other weltsuche processes answers "resting" at once
            # instead of spending a request to learn the same
            cfg = run.rt.config
            seconds = min(e.retry_after if e.retry_after is not None else cfg.BREAKER_RATE_LIMIT_S, cfg.BREAKER_BLOCK_S)
            await run.rt.breakers.open(f"{SESSION}:{_host(url)}", seconds, str(e))
            raise
    if resp.status_code == 404:
        raise _Answer(f"not found (http 404 from {_host(str(resp.url))})")
    net.classify(resp, markers=False)
    body = resp.content or b""
    if len(body) > max_bytes:
        raise _Answer(f"answered {len(body):,} bytes, more than the {max_bytes:,} read of one answer; not read")
    try:
        if len(body) > JSON_THREAD_BYTES:
            return await asyncio.to_thread(_json_of, body)
        return _json_of(body)
    except ValueError:
        raise _Answer(f"answered http {resp.status_code} without json "
                      f"({resp.headers.get('content-type') or 'no content type'})") from None


def _json_of(body):
    """an answer's json: its bytes decoded as json.loads decodes them, then
    jsonshape.loads (json nested too deep for python's reader is a
    ValueError there)."""
    return jsonshape.loads(body.decode(json.detect_encoding(body), "surrogatepass"))


def _ck(*parts):
    """a cache key: the module's version, then the parts as json, so no two
    different asks can spell the same key (a query that holds "|" could
    before)."""
    return f"projects|v{DOC_VERSION}|" + _s(json.dumps(parts, ensure_ascii=False, default=str))


def _github_key(run, *parts):
    """the cache key of a github answer, under the scope of the login it was
    asked with (run.login), merged replies too: signed-in answers may
    hold private repositories. older entries did not tell the two apart."""
    # cached again by the login sent: never cached at all, find_projects repeated its api calls.
    # by which login, not whether one: an account switch served the previous account's private repos
    return _ck(*parts, github.cache_scope(run.login))


async def _gh_headers(run):
    with github.pinned(run.login):
        return await github.headers(run.rt.config)


async def _cached(run, key, make, *, fits=None, keep=None):
    """make() once a day: its answer is kept (a failure is not, nor an answer
    `keep` refuses: a partial one). a kept answer that `fits` refuses
    (another version's shape, written by an older process sharing the data
    folder) is asked again. the answer is scrubbed first (see _scrub), and a
    cache that cannot store it costs a repeat request, never the answer."""
    hit = await _cache_get(run, key, fits)
    if hit is not None:
        return hit, True
    value = _scrub(await make())
    if keep is None or keep(value):
        await _cache_put(run, key, value)
    return value, False


async def _cache_get(run, key, fits=None):
    """the cached value under `key` within CACHE_TTL_S, or None: also for a
    cache that cannot be read and for a value `fits` refuses."""
    try:
        hit = await run.rt.cache.get(_s(key), run.rt.config.CACHE_TTL_S)
    except Exception as e:  # noqa: BLE001 - an unreadable cache is a miss
        log.warning("projects: cache read of %s failed: %s", _s(key)[:120], e)
        return None
    return hit if hit is not None and (fits is None or fits(hit)) else None


async def _cache_put(run, key, value):
    try:
        await run.rt.cache.put(_s(key), _scrub(value))
    except Exception as e:  # noqa: BLE001 - a cache that cannot store costs a repeat request, never the answer
        log.warning("projects: cache write of %s failed: %s", _s(key)[:120], e)


def _has(*names):
    """a `fits` for _cached: an object with these keys."""
    return lambda v: isinstance(v, dict) and all(n in v for n in names)


# -- github ---------------------------------------------------------------------------

def gh_facts(it):
    """the fields of a github repository (search api or rest) this module
    keeps, each of its type whatever the answer held."""
    it = _obj(it)
    lic = _s(_obj(it.get("license")).get("spdx_id"))[:40]
    return {"name": _s(it.get("full_name"))[:200], "url": _url(it.get("html_url")), "description": _clip(it.get("description")),
            "public": it.get("visibility") == "public" and it.get("private") is False,
            "stars": _n(it.get("stargazers_count")), "forks": _n(it.get("forks_count")),
            "updated": _day(it.get("pushed_at")) or _day(it.get("updated_at")), "language": _s(it.get("language"))[:40],
            "license": "other" if lic == "NOASSERTION" else lic, "topics": _strs(it.get("topics"), 20),
            "homepage": _home(it.get("homepage")), "archived": it.get("archived") is True,
            "fork": it.get("fork") is True, "branch": _s(it.get("default_branch"))[:250]}


def gql_facts(node):
    """the same fields from a graphql Repository node."""
    node = _obj(node)
    lic = _s(_obj(node.get("licenseInfo")).get("spdxId"))[:40]
    topics = [_obj(_obj(n).get("topic")).get("name") for n in _seq(_obj(node.get("repositoryTopics")).get("nodes"))]
    return {"name": _s(node.get("nameWithOwner"))[:200], "url": _url(node.get("url")), "description": _clip(node.get("description")),
            "public": node.get("visibility") == "PUBLIC" and node.get("isPrivate") is False,
            "stars": _n(node.get("stargazerCount")), "forks": _n(node.get("forkCount")), "updated": _day(node.get("pushedAt")),
            "language": _s(_obj(node.get("primaryLanguage")).get("name"))[:40], "license": "other" if lic == "NOASSERTION" else lic,
            "topics": _strs(topics, 20), "homepage": _home(node.get("homepageUrl")), "archived": node.get("isArchived") is True,
            "fork": node.get("isFork") is True, "branch": ""}


def _from_facts(f, source, why, rank=0, vouch=1.0):
    """a mention from gh_facts (or the same shape), coerced like every
    mention: the lookups fold these into the merge directly."""
    f = _obj(f)
    return _sane(Cand(name=f.get("name"), url=f.get("url"), source=source, why=why, description=f.get("description"),
                      stars=f.get("stars"), forks=f.get("forks"), updated=f.get("updated"), language=f.get("language"),
                      license=f.get("license"), topics=f.get("topics"), homepage=f.get("homepage"),
                      archived=f.get("archived"), rank=rank, vouch=vouch, facts=True))


async def gh_search(run, q, sort=None, n=GITHUB_PER_QUERY):
    """(repositories as gh_facts, total, cached) of one github repository
    search. a spent limit rests the github engine with it: the same limit
    holds for both. an answer github marks incomplete (its search ran out of
    time) is used and named in `notes`, not kept."""
    async def make():
        params = {"q": q, "per_page": n}
        if sort:
            params.update(sort=sort, order="desc")
        try:
            with github.pinned(run.login):
                data = await github.api(run.rt.http, "github", "/search/repositories", params,
                                        anonymous=not run.signed_in)
        except net.RateLimited as e:
            cfg = run.rt.config
            seconds = min(e.retry_after if e.retry_after is not None else cfg.BREAKER_RATE_LIMIT_S, cfg.BREAKER_BLOCK_S)
            await run.rt.breakers.open("github", seconds, str(e))
            raise
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise _Answer("github answered the search without a list of repositories")
        items = [f for f in (gh_facts(it) for it in data["items"] if isinstance(it, dict)) if f["name"] and f["url"]]
        return {"items": items, "total": _n(data.get("total_count")) or len(items),
                "incomplete": data.get("incomplete_results") is True}
    value, cached = await _cached(run, _github_key(run, "gh", q, sort, n), make, fits=_has("items", "total"),
                                  keep=lambda v: not v["incomplete"])
    if value.get("incomplete"):
        run.failed = True
        run.note(f'github search "{_clip(q, 120)}": github marked its answer incomplete (its search timed out); '
                 f"used, not kept, worth a retry")
    return value["items"], value["total"], cached


def _ran_gh(run, q, sort, items, total, cached):
    run.ran.append(f'github q="{q}"' + (f" sort={sort}" if sort else "") + f": {len(items)} of {total:,}"
                   + (" (cached)" if cached else ""))


async def _src_github(run, q, sort, n, why, vouch, relax=False, *, direct=False):
    """one github search; with `relax`, a thin answer is asked once more
    without the query's first word."""
    try:
        items, total, cached = await gh_search(run, q, sort, n)
    except Exception as e:  # noqa: BLE001 - one search failing must not lose the others
        run.fail(f'github search "{q}"', e)
        return
    _ran_gh(run, q, sort, items, total, cached)
    for i, f in enumerate(items):
        if not direct and f.get("public") is not True:
            continue
        run.found.append(_from_facts(f, "github", f"{why} (#{i + 1} of {total:,})", i, vouch))
    loose = looser(q)
    if relax and total < GITHUB_THIN and loose:
        loose = " ".join([loose, *split_qualifiers(q)[1]])
        run.note(f'github: "{q}" found {total}; asked again as "{loose}"')
        await _src_github(run, loose, sort, n, f'github search "{loose}" (the query without its first word) by stars',
                          vouch * 0.85, direct=direct)


async def gh_readme(run, path, branch=""):
    """(text, what was cut or "") of a github repository's readme, raw, from
    raw.githubusercontent.com (not counted against the api's limits):
    README.md, then readme.md and the other spellings. README_MAX_BYTES at
    most, asked for with a Range header so a bigger file is not downloaded
    (github takes files up to 100 mb)."""
    async def make():
        last = None
        # a branch may hold "#" or "%" (git allows both): quoted, or the rest
        # of the url became a fragment
        base = f"https://raw.githubusercontent.com/{quote(path, safe='/')}/{quote(branch or 'HEAD', safe='/')}"
        for name in ("README.md", "readme.md", "Readme.md", "README.markdown", "README.rst"):
            resp = await _http(run, f"{base}/{name}", headers={"Range": f"bytes=0-{README_MAX_BYTES - 1}"})
            if resp.status_code in (200, 206) and (resp.content or b"").strip():
                return {"name": name, **_readme_text(resp)}
            if resp.status_code not in (404, 416):  # 416: an empty file has no first byte to send
                net.classify(resp, markers=False)
            last = resp.status_code
        raise _Answer(f"no readme found at raw.githubusercontent.com (http {last})")
    value, _ = await _cached(run, _ck("readme", path.lower(), branch), make, fits=_has("text", "cut"))
    return value["text"], value["cut"]


def _readme_text(resp):
    """{"text", "cut"} of a readme answer: README_MAX_BYTES at most (a
    server that ignores Range sends it whole), cut at a line's end."""
    body = resp.content or b""
    total = len(body)
    m = re.match(r"bytes \d+-\d+/(\d+)", resp.headers.get("content-range") or "")
    if m:
        total = int(m[1])
    cut = ""
    if total > README_MAX_BYTES or len(body) > README_MAX_BYTES:
        body = body[:README_MAX_BYTES]
        body = body[: body.rfind(b"\n") + 1] or body
        cut = f"the readme is {total:,} bytes; the first {len(body):,} were read (README_MAX_BYTES)"
    return {"text": body.decode("utf-8", errors="replace"), "cut": cut}


async def gh_repo(run, path):
    """gh_facts of one repository: a repo: search first (it does not spend
    the core api's 60 anonymous requests an hour), the rest api when that
    finds nothing (a renamed or moved repository, which it follows)."""
    async def make():
        try:
            items, _, _ = await gh_search(run, f"repo:{path}", None, 5)
        except QueryError:
            # github answers a repo: it cannot search with 422 "validation
            # failed": renamed, moved or gone. like=facebook/jest (now
            # jestjs/jest) failed whole on it (2026-11-24); the rest api
            # follows the rename
            items = []
        for f in items:
            if f["name"].lower() == path.lower():
                return f
        headers = await _gh_headers(run)
        data = await _api(run, f"https://api.github.com/repos/{quote(path, safe='/')}", headers=headers, gh=True)
        f = gh_facts(data)
        if not f["name"] or not f["url"]:
            raise _Answer(f"github has no repository {path}")
        return f
    value, _ = await _cached(run, _ghrepo_key(run, path), make, fits=_has("name", "url", "topics"))
    return value


def _ghrepo_key(run, path):
    """the cache key of one repository's facts, shared by gh_repo and _enrich."""
    return _github_key(run, "ghrepo", path.lower())


# -- other code hosts ----------------------------------------------------------------------

# a digit first: "★," (a description may hold " · ★, · ") raised on int("")
# and lost every gitlab and codeberg hit of the search (2026-11-24)
_STAR_FACT = re.compile(r"^★\s?(\d[\d,]{0,15})$")
_DATE_FACT = re.compile(r"^(?:active|updated|pushed)\s+(\d{4}-\d{2}-\d{2})$")
_LANG_FACT = re.compile(r"^[A-Za-z][\w+#.-]{0,23}$")


def snippet_facts(snippet):
    """the facts the code engines put in a hit's snippet ("desc · ★12 · Rust
    · topics: a, b · active 2026-01-01"): description, stars, date, topics,
    language."""
    out = {"description": "", "stars": None, "updated": "", "topics": [], "language": ""}
    for i, fact in enumerate(p.strip() for p in (snippet or "").split(" · ")):
        if not fact:
            continue
        if m := _STAR_FACT.match(fact):
            out["stars"] = int(m[1].replace(",", ""))
        elif m := _DATE_FACT.match(fact):
            out["updated"] = m[1]
        elif fact.startswith("topics: "):
            out["topics"] = [t.strip() for t in fact[8:].split(",") if t.strip()]
        elif i == 0:
            out["description"] = fact
        elif not out["language"] and _LANG_FACT.match(fact):
            out["language"] = fact
    return out


async def _src_code(run, text, lang, names):
    """repositories on gitlab, codeberg and gitee through weltsuche's own
    engines (the "code" set without github, which is asked directly)."""
    reply = await search_mod.search(run.rt, text, lang, None, names, 30)
    run.ran.append(f'search {"+".join(names)} [{lang}] "{text}": {reply.summary}')
    for s in reply.engines:
        if not s.ok:
            run.failed = True
            run.note(f"{s.engine} [{lang}]: {s.note}")
    skipped = 0
    for i, hit in enumerate(reply.results):
        repo = repo_url(hit.url)
        if not repo:
            skipped += 1
            continue
        source = hit.engines[0] if hit.engines else names[0]
        f = snippet_facts(hit.snippet)
        title = hit.title.split(":", 1)[0].strip() if source == "gitee" else hit.title
        run.found.append(Cand(
            name=_repo_path(repo), url=repo, source=source, why=f'{source} search "{text}" (#{i + 1})', rank=i,
            description=_clip(f["description"] or (hit.snippet if source == "gitee" else "")), stars=f["stars"],
            updated=f["updated"], topics=f["topics"], language=f["language"], names=[title],
            facts=f["stars"] is not None))
    if skipped:
        run.note(f'{"+".join(names)} [{lang}]: {skipped} {"hit was" if skipped == 1 else "hits were"} no repository page '
                 f'(an explore or user page), left out')


async def _other_repo(run, repo):
    """facts of a gitlab, codeberg or gitee repository through its own api
    (no login), in the shape of gh_facts."""
    host, path = _host(repo), _repo_path(repo)
    if host == "gitlab.com":
        p = _obj(await _api(run, f"https://gitlab.com/api/v4/projects/{quote(path, safe='')}"))
        return {"name": _s(p.get("path_with_namespace"))[:200] or path, "url": _url(p.get("web_url")) or repo,
                "description": _clip(p.get("description")), "stars": _n(p.get("star_count")), "forks": _n(p.get("forks_count")),
                "updated": _day(p.get("last_activity_at")), "language": "", "license": "",
                "topics": _strs(p.get("topics") or p.get("tag_list"), 20), "homepage": "",
                "archived": p.get("archived") is True, "fork": bool(p.get("forked_from_project")), "branch": ""}
    if host == "codeberg.org":
        p = _obj(await _api(run, f"https://codeberg.org/api/v1/repos/{quote(path, safe='/')}"))
        return {"name": _s(p.get("full_name"))[:200] or path, "url": _url(p.get("html_url")) or repo,
                "description": _clip(p.get("description")), "stars": _n(p.get("stars_count")), "forks": _n(p.get("forks_count")),
                "updated": _day(p.get("updated_at")), "language": _s(p.get("language"))[:40], "license": "",
                "topics": _strs(p.get("topics"), 20), "homepage": _home(p.get("website")),
                "archived": p.get("archived") is True, "fork": p.get("fork") is True, "branch": _s(p.get("default_branch"))[:250]}
    if host == "gitee.com":
        p = _obj(await _api(run, f"https://gitee.com/api/v5/repos/{quote(path, safe='/')}"))
        return {"name": _s(p.get("full_name"))[:200] or path, "url": _url(p.get("html_url")) or repo,
                "description": _clip(p.get("description")), "stars": _n(p.get("stargazers_count")),
                "forks": _n(p.get("forks_count")), "updated": _day(p.get("pushed_at")) or _day(p.get("updated_at")),
                "language": _s(p.get("language"))[:40], "license": _s(p.get("license"))[:40], "topics": [],
                "homepage": _home(p.get("homepage")), "archived": False, "fork": p.get("fork") is True,
                "branch": _s(p.get("default_branch"))[:250]}
    raise _Answer(f"no api for {host}")


# -- packages -------------------------------------------------------------------------------

async def _src_npm(run, text):
    """npm's registry search: each package with its repository."""
    async def make():
        data = _obj(await _api(run, "https://registry.npmjs.org/-/v1/search",
                               params={"text": text, "size": PACKAGES_PER_REGISTRY}))
        if not isinstance(data.get("objects"), list):
            raise _Answer("npm answered the search without a list of packages")
        out = []
        for o in data["objects"]:
            p = _obj(_obj(o).get("package"))
            links = _obj(p.get("links"))
            name = _s(p.get("name"))[:214]  # npm's own limit for a name
            if not name:
                continue
            out.append({"name": name, "page": _url(links.get("npm")) or f"https://www.npmjs.com/package/{quote(name, safe='@/')}",
                        "repo": git_url(links.get("repository")) or "", "homepage": _home(links.get("homepage")),
                        "description": _clip(p.get("description")), "updated": _day(p.get("date")),
                        "keywords": _strs(p.get("keywords"), 12)})
        return {"packages": out, "total": _n(data.get("total")) or len(out)}
    value, cached = await _cached(run, _ck("npm", text), make, fits=_has("packages", "total"))
    packages = value["packages"]
    run.ran.append(f'npm search "{text}": {len(packages)} of {value["total"]:,} packages' + (" (cached)" if cached else ""))
    for i, p in enumerate(packages):
        _package_cand(run, "npm", p, f'npm search "{text}" (#{i + 1})', i)


async def _src_crates(run, text):
    """crates.io's search: each crate with its repository."""
    async def make():
        data = _obj(await _api(run, "https://crates.io/api/v1/crates", params={"q": text, "per_page": PACKAGES_PER_REGISTRY}))
        if not isinstance(data.get("crates"), list):
            raise _Answer("crates.io answered the search without a list of crates")
        out = []
        for c in data["crates"]:
            c = _obj(c)
            name = _s(c.get("name"))[:64]  # crates.io's own limit for a name
            if not name:
                continue
            out.append({"name": name, "page": f"https://crates.io/crates/{quote(name)}", "repo": git_url(c.get("repository")) or "",
                        "homepage": _home(c.get("homepage")), "description": _clip(c.get("description")),
                        "updated": _day(c.get("updated_at")), "keywords": _strs(c.get("keywords"), 12)})
        return {"packages": out, "total": _n(_obj(data.get("meta")).get("total")) or len(out)}
    value, cached = await _cached(run, _ck("crates", text), make, fits=_has("packages", "total"))
    crates = value["packages"]
    run.ran.append(f'crates.io search "{text}": {len(crates)} of {value["total"]:,} crates' + (" (cached)" if cached else ""))
    for i, p in enumerate(crates):
        _package_cand(run, "crates", p, f'crates.io search "{text}" (#{i + 1})', i)


def _package_cand(run, registry, p, why, rank):
    """a package as a mention of its repository (the package page in
    `links`), or of the package page itself when it names none."""
    if not p.get("name"):
        return
    repo = p.get("repo") or ""
    # the last release stands in for the last push until the repository is
    # read (the code host's facts replace it in the merge)
    run.found.append(Cand(
        name=_repo_path(repo) if repo else p["name"], url=repo or p["page"], source=registry, why=why, rank=rank,
        vouch=0.9, description=p.get("description") or "", updated=p.get("updated") or "",
        license=p.get("license") or "", homepage=p.get("homepage") or "", topics=list(p.get("keywords") or []),
        links=[p["page"]], names=[p["name"]]))


_PYPI_PROJECT = re.compile(r"^https?://pypi\.org/project/([A-Za-z0-9._-]+)/?")


def pypi_results(html):
    """package names of a pypi search page, or None when the page is no
    results page (a wall, a challenge)."""
    tree = HTMLParser(html)
    snippets = tree.css("a.package-snippet")
    if not snippets:
        return [] if "there were no results" in html.lower() else None
    out = []
    for a in snippets:
        name = a.css_first(".package-snippet__name")
        text = name.text(strip=True) if name is not None else ""
        if _PYPI_NAME.fullmatch(text):
            out.append(text)
    return out


# what pypi allows in a name (pep 508); anything else is no package
_PYPI_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")


async def _pypi_names(run, text):
    """(package names, how they were found): pypi's own search, or the web
    engines' index of pypi.org when that is walled."""
    async def make():
        why = ""
        try:
            resp = await _http(run, "https://pypi.org/search/", params={"q": text}, document=True, check=True)
            names = pypi_results(resp.text) if resp.status_code == 200 else None
            if names is not None:
                return {"names": names[:PACKAGES_PER_REGISTRY], "how": "pypi search", "note": ""}
            low = resp.text[:5000].lower()
            why = ("a javascript challenge (fastly's client challenge)" if "client challenge" in low or "_fs-ch-" in low
                   else f"http {resp.status_code} without a result list")
        except (net.Blocked, net.RateLimited, net.Rejected, net.Resting, RequestException) as e:
            why = _reason(e)
        reply = await search_mod.search(run.rt, text, "en", None, None, 15, sites=["pypi.org"])
        names = list(dict.fromkeys(m[1] for h in reply.results if (m := _PYPI_PROJECT.match(h.url))))
        failed = [s.engine for s in reply.engines if not s.ok]
        if not names and failed:
            raise _Answer(f"pypi's search answered with {why}, and the web engines with site:pypi.org did not answer: {reply.summary}")
        return {"names": names[:PACKAGES_PER_REGISTRY], "how": "web engines with site:pypi.org",
                "note": f"pypi: its own search answered with {why}; the packages come from the web engines' index of "
                        f"pypi.org ({reply.summary[:200]})"}
    value, cached = await _cached(run, _ck("pypi", text), make, fits=_has("names", "how", "note"))
    run.note(value["note"])
    run.ran.append(f'pypi "{text}" ({value["how"]}): {len(value["names"])} packages' + (" (cached)" if cached else ""))
    return value["names"], value["how"]


def pypi_facts(data):
    """what a pypi json answer says of a package: summary, repository,
    homepage, license, the date of its last upload."""
    data = _obj(data)
    info = _obj(data.get("info"))
    urls = {_s(k): _s(u) for k, u in _obj(info.get("project_urls")).items()}
    order = sorted(urls.items(), key=lambda kv: next((i for i, w in enumerate(
        ("source", "code", "repository", "github", "gitlab", "homepage", "home")) if w in kv[0].lower()), 9))
    repo = next((r for r in (repo_url(u) for _, u in order) if r), None) or repo_url(info.get("home_page"))
    lic = _s(info.get("license_expression")).strip()
    if not lic:
        raw = _s(info.get("license")).strip()
        lic = raw if raw and len(raw) <= 40 and "\n" not in raw else ""
    if not lic:
        lic = next((c.rsplit("::", 1)[-1].strip() for c in map(_s, _seq(info.get("classifiers"))) if c.startswith("License ::")), "")
    uploads = [d for d in (_day(_obj(u).get("upload_time")) for u in _seq(data.get("urls"))) if d]
    homepage = _home(next((u for k, u in urls.items() if "home" in k.lower()), info.get("home_page")))
    return {"name": _s(info.get("name"))[:200], "description": _clip(info.get("summary")), "repo": repo or "",
            "homepage": homepage if not repo_url(homepage) else "", "license": _clip(lic, 80),
            "updated": max(uploads) if uploads else "",
            "keywords": [k[:60] for k in re.split(r"[,\s]+", _s(info.get("keywords"))) if k][:12]}


async def pypi_facts_of(run, name):
    """pypi_facts of one package, through pypi's json api."""
    return pypi_facts(await _api(run, f"https://pypi.org/pypi/{quote(name)}/json"))


async def _src_pypi(run, text):
    try:
        names, how = await _pypi_names(run, text)
    except Exception as e:  # noqa: BLE001 - pypi failing must not lose the other sources
        run.fail(f'pypi "{text}"', e)
        return

    async def one(i, name):
        page = f"https://pypi.org/project/{name}/"
        try:
            # the facts are cached, not the answer: one package's json lists
            # every release it ever had
            p, _ = await _cached(run, _ck("pypi-facts", name.lower()), lambda: pypi_facts_of(run, name),
                                 fits=_has("name", "repo", "description"))
        except Exception as e:  # noqa: BLE001 - recorded; a package without details is still a package
            run.fail(f"pypi {name}", e)
            p = {"name": name, "description": "", "repo": "", "homepage": "", "license": "", "updated": "", "keywords": []}
        p = {**p, "page": page, "name": p.get("name") or name}
        _package_cand(run, "pypi", p, f'pypi "{text}" via {how} (#{i + 1})', i)

    await asyncio.gather(*(one(i, n) for i, n in enumerate(names[:PYPI_DETAILS])))
    for i, name in enumerate(names[PYPI_DETAILS:], PYPI_DETAILS):
        page = f"https://pypi.org/project/{name}/"
        _package_cand(run, "pypi", {"name": name, "page": page}, f'pypi "{text}" via {how} (#{i + 1})', i)
    if len(names) > PYPI_DETAILS:
        run.note(f"pypi: the first {PYPI_DETAILS} of {len(names)} packages were read for summary and repository (PYPI_DETAILS)")


# -- show hn ----------------------------------------------------------------------------------

_SHOW_HN = re.compile(r"^\s*show\s+hn\s*[:：-]\s*", re.I)
_TITLE_SEP = re.compile(r"\s+[–—-]\s+|:\s+|,\s+|\s+\|\s+")


def show_hn_name(title):
    """(name, description) of a show hn title: "Show HN: Komorebi – A tiling
    window manager" is ("Komorebi", "A tiling window manager"); a title that
    is only a description gives ("", title)."""
    rest = _SHOW_HN.sub("", title or "").strip()
    parts = _TITLE_SEP.split(rest, maxsplit=1)
    if len(parts) == 2 and 0 < len(parts[0]) <= 40 and len(parts[0].split()) <= 4:
        return parts[0].strip(), parts[1].strip()
    return "", rest


async def _src_showhn(run, text, loose=True):
    async def make():
        data = _obj(await _api(run, "https://hn.algolia.com/api/v1/search",
                               params={"query": text, "tags": "show_hn", "hitsPerPage": 30}))
        if not isinstance(data.get("hits"), list):
            raise _Answer("hn algolia answered without a list of posts")
        hits = [{"title": _s(h.get("title"))[:300], "url": _url(h.get("url")), "id": _s(h.get("objectID"))[:20],
                 "points": _n(h.get("points")) or 0, "date": _day(h.get("created_at"))}
                for h in data["hits"] if isinstance(h, dict)]
        return {"hits": [h for h in hits if h["title"] and h["id"].isdigit()], "total": _n(data.get("nbHits")) or len(hits)}
    value, cached = await _cached(run, _ck("showhn", text), make, fits=_has("hits", "total"))
    hits = value["hits"]
    run.ran.append(f'show hn "{text}": {len(hits)} of {value["total"]:,} posts' + (" (cached)" if cached else ""))
    if not hits and loose and looser(text):
        await _src_showhn(run, looser(text), loose=False)
        return
    for i, h in enumerate(hits):
        name, desc = show_hn_name(h["title"])
        thread = f"https://news.ycombinator.com/item?id={h['id']}"
        repo = repo_url(h["url"])
        target = repo or h["url"] or thread
        run.found.append(Cand(
            name=_repo_path(repo) if repo else (name or desc[:60]), url=target, source="show hn",
            why=f'show hn "{_clip(h["title"], 120)}" ({h["points"]} points, {h["date"]})', rank=i, vouch=0.95,
            description=_clip(desc), links=[thread], names=[name] if name else []))


# -- awesome lists ------------------------------------------------------------------------------

# every pattern here runs on readmes anyone can write, and none may
# backtrack: a failed try has to stop at the next place another try starts.
# the heading's lazy text before "\s*#*\s*$" tried every split of a run of
# spaces (cubic: 2,000 spaces took more than 20 s), and "<[^>]+>",
# "!\[[^\]]*\]" and the html link's "(.*?)</a>" ran to the end of the line
# from every "<" or "![" (quadratic: 32,000 characters of "<a x" took 2 s);
# the classes below exclude the character a try starts with (2026-11-24)
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|[ \t]*)$")
_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+(.+)$")
_MDLINK = re.compile(r"(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(\s*<?([^\s<>()]*(?:\([^\s<>()]*\)[^\s<>()]*)*)>?"
                     r"(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
_REFLINK = re.compile(r"(!?)\[((?:[^\[\]]|\[[^\[\]]*\])+)\]\[([^\]]*)\]")
_REFDEF = re.compile(r"^\s{0,3}\[([^\]]+)\]:\s*<?(\S+?)>?(?:\s+.*)?$")
_HTMLLINK = re.compile(r"<a\s[^<>]*?href\s*=\s*[\"']([^\"'<>]+)[\"'][^<>]*>((?:[^<]|<(?!/a\s*>|a\s))*)</a\s*>", re.I)
_LEAD = re.compile(r"^[\s\-–—:|,.·•]+")
_TAG = re.compile(r"<[^<>]+>")
_IMAGE = re.compile(r"!\[[^\[\]]*\](?:\([^()]*\)|\[[^\[\]]*\])?")


def _heading_text(raw):
    """a heading's text without its closing #s, which commonmark counts only
    after a space ("## C#" is "C#", "## Tools ##" is "Tools")."""
    text = (raw or "").strip()
    bare = text.rstrip("#")
    if bare != text and (not bare or bare[-1] in " \t"):
        text = bare.rstrip()
    return text


def _md_text(s):
    """markdown to its plain words: images out, links to their text,
    emphasis and html tags gone."""
    # an image, also a bare reference one: awesome-windows marks open source with ![oss]
    s = _IMAGE.sub(" ", s or "")
    s = _MDLINK.sub(lambda m: "" if m.group(1) or m.group(2).lstrip().startswith("!") else m.group(2), s)
    s = _REFLINK.sub(lambda m: "" if m.group(1) or m.group(2).lstrip().startswith("!") else m.group(2), s)
    s = _TAG.sub(" ", s)
    s = re.sub(r"\*\*|__|\*|`|~~", "", s)
    return " ".join(htmllib.unescape(s).split())


def _line_links(body, refs):
    """(start, end, text, url, image) of every link in a line, in order;
    a link inside another one's text (a badge) is left to the outer one."""
    found = []
    for m in _MDLINK.finditer(body):
        found.append((m.start(), m.end(), m.group(2), m.group(3), bool(m.group(1))))
    for m in _REFLINK.finditer(body):
        url = refs.get((m.group(3) or m.group(2)).strip().lower())
        if url:
            found.append((m.start(), m.end(), m.group(2), url, bool(m.group(1))))
    for m in _HTMLLINK.finditer(body):
        found.append((m.start(), m.end(), _TAG.sub(" ", m.group(2)), m.group(1), False))
    found.sort()
    out, end = [], -1
    for item in found:
        if item[0] >= end:
            out.append(item)
            end = item[1]
    return out


@dataclass
class Entry:
    """one entry of an awesome list: its section ("Window Management", or
    "Applications > Audio"), name, link, repository and one-line description."""
    section: str
    name: str
    url: str
    repo: str
    description: str


def parse_list(markdown, notes=None):
    """the entries of an awesome list: every list item or table row that
    links somewhere on the web, with its section and description. the
    table of contents (links to #anchors) and sections such as contributing
    or license are left out. what it cut to stay cheap (lines longer than
    LINE_MAX, entries past LIST_ENTRIES_MAX, links longer than URL_MAX, the
    rest after PARSE_BUDGET_S) is appended to `notes` when given."""
    lines = _s(markdown).splitlines()
    if any(len(line) > LINE_MAX for line in lines):
        # said only of a line that may hold an entry: awesome-windows' one
        # long line is its contributors' avatars, html no entry is read from
        long_lines = sum(1 for line in lines if len(line) > LINE_MAX
                         and (_ITEM.match(line[:LINE_MAX]) or line.lstrip().startswith("|")))
        lines = [line[:LINE_MAX] for line in lines]
    else:
        long_lines = 0
    refs = {}
    for line in lines:
        m = _REFDEF.match(line)
        if m:
            refs[m.group(1).strip().lower()] = m.group(2)
    entries, heads, fenced, too_long = [], {}, False, 0
    stop = time.monotonic() + PARSE_BUDGET_S
    for i, line in enumerate(lines):
        if i % 512 == 0 and i and time.monotonic() > stop:
            _cut(notes, f"parsing stopped after {PARSE_BUDGET_S:.0f}s at line {i:,} of {len(lines):,} (PARSE_BUDGET_S)")
            break
        if len(entries) >= LIST_ENTRIES_MAX:
            _cut(notes, f"the first {LIST_ENTRIES_MAX:,} entries were read; lines {i + 1:,} to {len(lines):,} were not "
                        f"(LIST_ENTRIES_MAX)")
            break
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        h = _HEADING.match(line)
        if h:
            level = len(h.group(1))
            heads = {k: v for k, v in heads.items() if k < level}
            heads[level] = _clip(_md_text(_heading_text(h.group(2))), NAME_MAX)
            continue
        m = _ITEM.match(line)
        stripped = line.strip()
        if m:
            body = m.group(1)
        elif stripped.startswith("|") and stripped.count("|") >= 2 and not re.fullmatch(r"[|:\-\s]+", stripped):
            body = stripped
        else:
            continue
        levels = sorted(heads)
        section = " > ".join(heads[k] for k in levels if k >= 2) or " > ".join(heads[k] for k in levels)
        if section and _JUNK_SECTION.search(section.split(" > ")[0]):
            continue
        links = _line_links(body, refs)
        named = next((ln for ln in links if not ln[4] and not ln[2].lstrip().startswith("!") and _md_text(ln[2])), None)
        if named is None:
            continue
        url = named[3].strip()
        if not url.startswith(("http://", "https://")):
            continue
        if len(url) > URL_MAX:
            too_long += 1
            continue
        repo = next((r for r in (repo_url(ln[3]) for ln in links) if r), "")
        if body.startswith("|"):
            cells = [c.strip() for c in body.strip("|").split("|")]
            first = next((i for i, c in enumerate(cells) if named[2] in c), 0)
            description = next((_md_text(c) for c in cells[first + 1:] if _md_text(c)), "")
        else:
            description = _LEAD.sub("", _md_text(body[named[1]:]))
        entries.append(Entry(section=section, name=_clip(_md_text(named[2]).strip(" :"), NAME_MAX), url=url, repo=repo,
                             description=_clip(description, 240)))
    if long_lines:
        _cut(notes, f"{long_lines:,} {'entry' if long_lines == 1 else 'entries'} longer than {LINE_MAX:,} characters "
                    f"{'was' if long_lines == 1 else 'were'} read up to there (LINE_MAX)")
    if too_long:
        _cut(notes, f"{too_long:,} {'entry' if too_long == 1 else 'entries'} linking an address longer than {URL_MAX:,} "
                    f"characters left out (URL_MAX)")
    return entries


def _cut(notes, line):
    if notes is not None and line not in notes:
        notes.append(line)


def _is_list(f):
    """an awesome list, not a project that is named after awesome, the
    window manager: "awesome tiling window manager" found configurations of
    it named awesome-window-manager (2026-11-24). a list is tagged
    awesome-list, or named awesome-* and tagged awesome or described as a
    list."""
    name = f["name"].rsplit("/", 1)[-1].lower()
    topics = set(f.get("topics") or [])
    desc = (f.get("description") or "").lower()
    if topics & {"awesome-list", "awesome-lists"}:
        return True
    named = re.match(r"awesome[-_.]", name) or name.endswith(("-awesome", "_awesome"))
    # punkpeye/awesome-mcp-servers (98,000 stars) is "a collection of mcp
    # servers", tagged ai and mcp only (2026-11-24)
    return bool(named) and ("awesome" in topics or bool(re.search(r"curated|list of|awesome list|a list|collection|resources", desc)))


def awesome_queries(words):
    """the github searches for awesome lists about `words` (the query's
    meaningful words, in order): the first three of them, then the word
    that names a platform or ecosystem (LIST_WORDS; the last one, and a
    narrow one before a broad one), or else the longest."""
    words = [w for w in words if w != "awesome"]
    if not words:
        return []
    out = ["awesome " + " ".join(words[:3])]
    if len(words) > 1:
        named = [w for w in reversed(words) if w in LIST_WORDS]
        pick = next((w for w in named if w not in BROAD_LIST_WORDS), None) or (named[0] if named else max(words, key=len))
        if f"awesome {pick}" not in out:
            out.append(f"awesome {pick}")
    return out


def looser(text):
    """the query without its first word, for a source that found nothing
    for all of them (hacker news and alternativeto match every word), or ""
    for a query too short to loosen."""
    parts = split_qualifiers(text)[0].split()
    return " ".join(parts[1:]) if len(parts) >= 3 else ""


def _entry_cand(e, source, why, rank, vouch, peer=False):
    return Cand(name=_repo_path(e.repo) if e.repo else e.name, url=e.repo or e.url, source=source, why=why, rank=rank,
                vouch=vouch, description=e.description, homepage=e.url if e.repo and e.url != e.repo else "",
                links=[e.url] if e.repo and e.url != e.repo and not repo_url(e.url) else [], names=[e.name], peer=peer)


def list_matches(entries, profiles, context, floor=0.5):
    """(entry, its own relevance) of the entries that mention at least
    `floor` of the query counting the list's own name and description
    (`context`: an "awesome windows" list makes every entry a windows one),
    and OWN_FLOOR of it in their own name, description and section: a list
    whose description holds every word of the query made all its 72
    entries match (xtaran/ratpoison-desktop, 2026-11-24)."""
    out = []
    for e in entries:
        own = fit(profiles, words_of(e.name, e.description, [], e.section))
        if own is None:
            out.append((e, 0.5))
            continue
        if own < OWN_FLOOR:
            continue
        rel = fit(profiles, words_of(e.name, e.description, [], f"{e.section} {context}"))
        if rel is not None and rel >= floor:
            out.append((e, own))
    return out


async def _read_list(run, f, profiles):
    """one awesome list: its entries that match the query, best first,
    AWESOME_ENTRIES at most. returns how many matched."""
    try:
        text, cut = await gh_readme(run, f["name"], f.get("branch") or "")
    except Exception as e:  # noqa: BLE001 - one list failing must not lose the others
        run.fail(f"awesome list {f['name']}", e)
        return 0
    run.lists.append(f["url"] or f"https://github.com/{f['name']}")
    # a big list (awesome-rust: 68,000 characters, 2,000 entries) takes a
    # while to parse and match: in a thread, the other tool calls go on
    parsed = []
    entries = await asyncio.to_thread(parse_list, text, parsed)
    matched = await asyncio.to_thread(list_matches, entries, profiles,
                                      f"{f['name']} {f['description']} {' '.join(f['topics'])}")
    matched.sort(key=lambda er: -er[1])
    run.ran.append(f"awesome list {f['name']} (★{f['stars'] or 0:,}): {len(entries)} entries, {len(matched)} match the query")
    for line in [cut, *parsed]:
        if line:
            run.note(f"awesome list {f['name']}: {line}")
    if len(matched) > AWESOME_ENTRIES:
        run.note(f"awesome list {f['name']}: the {AWESOME_ENTRIES} best of {len(matched)} matching entries taken (AWESOME_ENTRIES)")
    for i, (e, _) in enumerate(matched[:AWESOME_ENTRIES]):
        run.found.append(_entry_cand(e, "awesome list", f"listed in {f['name']}" + (f" § {_clip(e.section, 160)}" if e.section else ""),
                                     i, 1.0))
    return len(matched)


async def _src_awesome(run, words, profiles):
    """awesome lists found by a github search, read raw; the next search
    when the lists it found hold nothing that matches."""
    tried, read = [], set()
    tokens = union(profiles)
    for q in awesome_queries(words):
        try:
            items, total, cached = await gh_search(run, q, "stars", 10)
        except Exception as e:  # noqa: BLE001 - recorded; the lists are one source of several
            run.fail(f'github search "{q}" (awesome lists)', e)
            return
        _ran_gh(run, q, "stars", items, total, cached)
        tried.append(q)

        # a list named after a word of the query is about it (awesome-windows);
        # one that only mentions a word in its description is not: "awesome
        # windows" read Awesome_APIs (13,224 stars, 0 matching entries) over
        # awesome-windows when the description counted the same (2026-11-24)
        def named(f):
            return sum(_match(t, query_tokens(f["name"].rsplit("/", 1)[-1].replace("-", " ").replace("_", " "))) for t in tokens)

        def mentioned(f):
            return sum(_match(t, words_of(f["name"], f["description"], f["topics"])) for t in tokens)
        good = [f for f in items if f.get("public") is True and _is_list(f)
                and (f["stars"] or 0) >= AWESOME_MIN_STARS and f["name"] not in read]
        lists = (sorted((f for f in good if named(f) > 0), key=lambda f: (-named(f), -(f["stars"] or 0)))
                 or sorted((f for f in good if mentioned(f) > 0), key=lambda f: (-mentioned(f), -(f["stars"] or 0))))
        if not lists:
            continue
        picked = lists[:AWESOME_LISTS]
        if len(lists) > AWESOME_LISTS:
            run.note(f'awesome lists: {len(lists)} found for "{q}", the {AWESOME_LISTS} best read ('
                     + ", ".join(f["name"] for f in lists[AWESOME_LISTS:AWESOME_LISTS + 4]) + " not read)")
        read.update(f["name"] for f in picked)
        if sum(await asyncio.gather(*(_read_list(run, f, profiles) for f in picked))):
            return
    run.note(f"awesome lists: none with {AWESOME_MIN_STARS}+ stars and a matching entry found "
             f"({'; '.join(tried) or 'no words to search for'})")


async def _src_lists_of(run, seed, profiles):
    """the awesome lists that hold the seed (awesome.ecosyste.ms), and the
    seed's neighbours in its own section of each. false when no list is
    known to hold it."""
    async def make():
        try:
            project = await _api(run, "https://awesome.ecosyste.ms/api/v1/projects/lookup", params={"url": seed.cand.url},
                                 headers=PLAIN_CLIENT_HEADERS)
        except _Answer as e:
            if "404" in str(e):
                return {"lists": [], "known": 0, "cut": []}  # no list holds it: an answer, cached as one
            raise
        pid = _obj(project).get("id")
        if isinstance(pid, bool) or not (isinstance(pid, int) or (isinstance(pid, str) and pid.isdigit() and len(pid) < 20)):
            return {"lists": [], "known": 0, "cut": []}
        lists = await _api(run, f"https://awesome.ecosyste.ms/api/v1/projects/{pid}/lists", headers=PLAIN_CLIENT_HEADERS)
        # the answer carries every list's whole readme (811 kb for glazewm's
        # nine lists, 2026-11-24): parsed in a thread, and only the seed's
        # sections are kept
        return await asyncio.to_thread(_lists_with_neighbours, _seq(lists), seed)
    value, cached = await _cached(run, _ck("ecolists", seed.key), make, fits=_has("lists", "known", "cut"),
                                  keep=lambda v: not v.get("partial"))
    lists = value["lists"]
    with_seed = [lst for lst in lists if lst["sections"]]
    run.ran.append(f"awesome.ecosyste.ms: {seed.cand.name} is in {value['known']} lists, its section found in {len(with_seed)}"
                   + (" (cached)" if cached else ""))
    for line in value["cut"]:
        run.note(f"awesome.ecosyste.ms: {line}")
    if value.get("partial"):
        run.failed = True
    if not lists:
        run.note(f"awesome lists: awesome.ecosyste.ms knows no list that holds {seed.cand.name}")
        return False
    with_seed.sort(key=lambda lst: -lst["stars"])
    if len(with_seed) > ECO_LISTS:
        run.note(f"awesome lists: {seed.cand.name} is in {len(with_seed)} lists; the {ECO_LISTS} most starred were read (ECO_LISTS)")
    for lst in with_seed[:ECO_LISTS]:
        run.lists.append(lst["url"])
        for section, entries in lst["sections"].items():
            items = [Entry(**{k: _s(_obj(e).get(k)) for k in ("section", "name", "url", "repo", "description")})
                     for e in _seq(entries)]
            if len(items) > SECTION_WHOLE:
                matched = await asyncio.to_thread(list_matches, items, profiles, section, 0.3)
                matched.sort(key=lambda er: -er[1])
                run.note(f"awesome list {lst['name']} § {_clip(section, 160)}: {len(items)} entries, too many to take whole; "
                         f"the {min(len(matched), AWESOME_ENTRIES)} that match {seed.cand.name}'s words taken")
                items = [e for e, _ in matched[:AWESOME_ENTRIES]]
            for i, e in enumerate(items):
                run.found.append(_entry_cand(e, "awesome list", f"next to {seed.short} in {lst['name']} § {_clip(section, 160)}",
                                             i, 1.2))
    return True


def _lists_with_neighbours(lists, seed):
    """{"lists", "known", "cut", "partial"} of awesome.ecosyste.ms's answer:
    each list with the seed's sections (see _neighbours) in place of its
    readme. the ECO_LISTS_PARSED most starred lists are parsed, each readme
    to README_MAX_BYTES, all of them within PARSE_BUDGET_S (a project in a
    hundred lists brings a hundred readmes); what was cut is in "cut", and a
    stop at the time budget makes the answer "partial" (not kept: the next
    try may be faster)."""
    good = []
    for lst in lists:
        lst = _obj(lst)
        repo = _obj(lst.get("repository"))
        readme = _s(lst.get("readme"))
        good.append({"name": _s(repo.get("full_name") or lst.get("name"))[:200], "url": _url(lst.get("url")),
                     "stars": _n(repo.get("stargazers_count")) or 0, "description": _clip(lst.get("description")),
                     "readme": readme})
    good = [g for g in good if g["name"] or g["url"]]
    good.sort(key=lambda g: -g["stars"])
    cut, partial, out = [], False, []
    if len(good) > ECO_LISTS_PARSED:
        cut.append(f"{seed.cand.name} is in {len(good)} lists; the {ECO_LISTS_PARSED} most starred were searched for it "
                   f"(ECO_LISTS_PARSED)")
    stop = time.monotonic() + PARSE_BUDGET_S
    for g in good[:ECO_LISTS_PARSED]:
        if time.monotonic() > stop:
            cut.append(f"parsing stopped after {PARSE_BUDGET_S:.0f}s, before {g['name']} (PARSE_BUDGET_S)")
            partial = True
            break
        readme = g.pop("readme")
        if len(readme) > README_MAX_BYTES:
            cut.append(f"{g['name']}: its readme is {len(readme):,} characters; the first {README_MAX_BYTES:,} were searched")
            readme = readme[:README_MAX_BYTES]
        notes = []
        g["sections"] = _neighbours(parse_list(readme, notes), seed)
        cut.extend(f"{g['name']}: {n}" for n in notes)
        partial = partial or any("PARSE_BUDGET_S" in n for n in notes)
        out.append(g)
    return {"lists": out, "known": len(good), "cut": cut, "partial": partial}


def _neighbours(entries, seed):
    """{section: entries other than the seed} of every section of a list
    that holds the seed, as dicts (they are cached)."""
    names = {_norm(seed.short), _norm(seed.cand.name)} - {""}
    sections = {e.section for e in entries if (e.repo and e.repo.lower() == seed.key) or _norm(e.name) in names}
    out = {}
    for section in sections:
        out[section] = [vars(e) for e in entries if e.section == section
                        and not ((e.repo and e.repo.lower() == seed.key) or _norm(e.name) in names)]
    return {s: es for s, es in out.items() if es}


# -- alternativeto ------------------------------------------------------------------------------

_ALT_SOFTWARE = re.compile(r"^https?://(?:www\.)?alternativeto\.net/software/([a-z0-9-]+)/?")


def alternativeto_items(html):
    """(name, slug, description) of every app an alternativeto page lists,
    in its order: a software page's json-ld ItemList (its alternatives),
    else the result cards of a search page (an "official partner" ad sits
    outside them)."""
    tree = HTMLParser(html)
    cards = {}
    for node in tree.css('[data-testid^="item-"]'):
        slug = (node.attributes.get("data-testid") or "")[5:]
        if not re.fullmatch(r"[a-z0-9-]{1,100}", slug) or slug in cards:
            continue
        a = node.css_first('a[title^="Learn more about"]')
        name = (a.attributes.get("title") or "")[len("Learn more about "):].strip() if a is not None else ""
        if not name:
            h = node.css_first("h2") or node.css_first("h3")
            name = h.text(strip=True) if h is not None else ""
        desc = next((" ".join(p.text().split()) for p in node.css("p") if len(p.text(strip=True)) > 20), "")
        cards[slug] = (_clip(name, NAME_MAX), _clip(desc))
    out = []
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = jsonshape.read(script.text())
        except ValueError:
            continue
        for d in data if isinstance(data, list) else [data]:
            if not isinstance(d, dict) or d.get("@type") != "ItemList":
                continue
            # any shape a page may hold: an element that is no object, a
            # name that is a list (a list name failed the reply, 2026-11-24)
            for el in _seq(d.get("itemListElement")):
                el = _obj(el)
                m = _ALT_SOFTWARE.match(_s(el.get("url")))
                if m:
                    name, desc = cards.get(m[1], ("", ""))
                    out.append((_clip(el.get("name"), NAME_MAX) or name, m[1], desc))
    if out:
        return out
    return [(name, slug, desc) for slug, (name, desc) in cards.items() if name]


_ALT_TITLE = re.compile(r"Alternatives:\s*Top\s*\d+\s*(.{1,80}?)\s*(?:&|&amp;|and)\s*Similar", re.I)


def alternativeto_about(html):
    """what an alternativeto software page says its own app is: the category
    in its title ("GlazeWM Alternatives: Top 12 Window Managers & Similar
    Apps") and its intro ("... Window Managers like GlazeWM ... A tiling
    window manager ..."), "" when the page has neither."""
    tree = HTMLParser(html)
    title = tree.css_first("title")
    m = _ALT_TITLE.search(title.text(strip=True)) if title is not None else None
    intro = tree.css_first('[data-testid="app-intro"]')
    text = " ".join(intro.text(separator=" ").split())[:800] if intro is not None else ""
    return _clip(" ".join(p for p in (m[1] if m else "", text) if p), 900)


# an alternativeto page whose own words share less than this with the seed's
# profile is about another app of that name (see _src_alternativeto)
ALT_ABOUT_MIN = 0.12


def alt_slug(name):
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


async def _alt_page(run, url):
    """an alternativeto page's html: directly, else through fetch's rescues
    (other profiles, the browser, the archives)."""
    try:
        resp = await _http(run, url, document=True, check=True)
        if resp.status_code == 200 and len(resp.text) > 2000:
            return resp.text, ""
        first = f"http {resp.status_code}"
    except (net.Blocked, net.RateLimited, net.Rejected, net.Resting, RequestException) as e:
        first = _reason(e)
        if isinstance(e, net.Rejected) and str(e).startswith("http 404 "):
            raise _Answer("no such page on alternativeto (http 404)") from None
    page = await _within(fetch_mod.fetch(run.public_rt, url, "en", 4_000_000, raw=True), READ_S, "reading it through fetch")
    if page.error:
        raise _Answer(f"direct: {first}; fetch: {page.error}" + (f" (tried {'; '.join(page.tried)[:300]})" if page.tried else ""))
    return page.text, f"read through fetch ({page.via or 'direct'}) after {first}"


async def _src_alternativeto(run, seed=None, text="", loose=True):
    """the alternatives alternativeto lists for the seed, or its search
    results for the query (once more without its first word when that
    finds nothing)."""
    if seed is not None:
        slug = alt_slug(seed.short)
        if not slug:
            run.note(f"alternativeto: {seed.short!r} spells no page name there; not asked")
            return
        url, label = f"https://alternativeto.net/software/{slug}/", f"alternativeto {slug}"
    else:
        url, label = f"https://alternativeto.net/browse/search/?q={quote(text)}", f'alternativeto search "{text}"'

    async def make():
        try:
            html, how = await _alt_page(run, url)
        except _Answer as e:
            if seed is None or "404" not in str(e):
                raise
            # no page under the name: the web engines' index of the site may
            # know the page under another slug, one that holds the name
            # (komorebi----). the first hit whatever its name read
            # alternativeto's page of http for like=httpx, and listed ipfs and
            # zeronet as its alternatives (2026-11-24)
            reply = await search_mod.search(run.rt, f"{seed.short} alternatives", "en", None, None, 8, sites=["alternativeto.net"])
            hits = [m for m in (_ALT_SOFTWARE.match(h.url) for h in reply.results) if m]
            want = _norm(seed.short)
            found = next((m for m in hits if want and want in _norm(m[1])), None)
            if found is None:
                seen = ", ".join(dict.fromkeys(m[1] for m in hits)) or "none"
                raise _Answer(f"alternativeto has no page {url}, and the web engines found none of that name (pages "
                              f"found: {seen[:200]}; {reply.summary[:160]})") from None
            # the page of that slug, built here: a hit's own url may carry
            # anything after it
            html, how = await _alt_page(run, f"https://alternativeto.net/software/{found[1]}/")
            how = f"found as {found[0]} by the web engines" + (f"; {how}" if how else "")
        # half a megabyte of next.js markup: parsed in a thread
        items = await asyncio.to_thread(alternativeto_items, html)
        if not items and "__next_f" not in html:
            # alternativeto's pages are next.js (self.__next_f, 2026-11-24): a
            # page without it and without a list is a wall or a new layout,
            # not "no alternatives", and is not kept as an answer
            raise _Answer("the page holds no list of apps and is not alternativeto's usual page (a wall or a new layout)")
        about = await asyncio.to_thread(alternativeto_about, html) if seed is not None else ""
        return {"items": items, "how": how, "about": about}
    value, cached = await _cached(run, _ck("alt", url), make, fits=lambda v: _has("items", "how", "about")(v) and all(
        isinstance(t, list) and len(t) == 3 for t in v["items"]))
    items = value["items"]
    run.ran.append(f"{label}: {len(items)} apps" + (f" ({value['how']})" if value["how"] else "") + (" (cached)" if cached else ""))
    if seed is not None and items and value["about"]:
        # a page of that name about another app (a namesake): its list is
        # no list of the seed's alternatives, and PEER_FLOOR would have
        # lifted every one of them
        fit_ = relevance(weights_of("", seed), words_of("", value["about"], []))
        if fit_ is not None and fit_ < ALT_ABOUT_MIN:
            run.note(f"alternativeto: its page {url} is about another app than {seed.cand.name} (it says: "
                     f"{_clip(value['about'], 140)}); its {len(items)} alternatives were not taken")
            return
    if not items and seed is None and loose and looser(text):
        await _src_alternativeto(run, text=looser(text), loose=False)
        return
    for i, (name, slug, desc) in enumerate(items):
        if seed is not None and (slug == alt_slug(seed.short) or _norm(name) == _norm(seed.short)):
            continue
        page = f"https://alternativeto.net/software/{slug}/about/"
        why = f"alternativeto: alternative #{i + 1} to {seed.short}" if seed is not None else f'alternativeto search "{text}" (#{i + 1})'
        run.found.append(Cand(name=name, url=page, source="alternativeto", why=why, rank=i,
                              vouch=1.2 if seed is not None else 1.0, description=_clip(desc), links=[page],
                              names=[name, slug.replace("-", " ").strip()], peer=seed is not None))


# -- reddit -------------------------------------------------------------------------------------

_REPO_LINK = re.compile(r"https?://(?:www\.)?(?:github\.com|gitlab\.com|codeberg\.org|gitee\.com)/[\w.-]+/[\w.-]+")


def repo_links(text):
    """(repository, times linked) of every repository a text links, in the
    order of first mention."""
    counts = {}
    for m in _REPO_LINK.finditer(text or ""):
        repo = repo_url(m.group(0).rstrip(".,)"))
        if repo:
            key = repo.lower()
            if key not in counts:
                counts[key] = [repo, 0]
            counts[key][1] += 1
    return [(repo, n) for repo, n in counts.values()]


async def _src_reddit(run, text):
    """reddit threads through the web engines with site:reddit.com, which
    rank the threads the web links to (the "reddit" engine, reddit's own
    search through redlib, puts recent posts first, 2026-11-29), and the
    repositories the best threads link."""
    reply = await search_mod.search(run.rt, text, "en", None, None, 10, sites=["reddit.com"])
    run.ran.append(f'reddit "{text}": {reply.summary}')
    failed = [s for s in reply.engines if not s.ok]
    if failed and not reply.results:
        run.failed = True
        run.note("reddit search: " + "; ".join(f"{s.engine}: {s.note}" for s in failed)[:600])
    # a thread on reddit itself: an engine that ignores site: answers with
    # any page whose path holds /comments/, and its links were taken as
    # what a reddit thread recommends (2026-11-24)
    threads = [h for h in reply.results if "/comments/" in h.url
               and (_host(h.url) == "reddit.com" or _host(h.url).endswith(".reddit.com"))]
    if len(threads) > REDDIT_THREADS:
        run.note(f"reddit: {len(threads)} threads found, the first {REDDIT_THREADS} read (REDDIT_THREADS)")
    threads = threads[:REDDIT_THREADS]
    if not threads:
        return
    requests = [FetchRequest(url=h.url, lang="en", max_chars=REDDIT_CHARS) for h in threads]
    pages = await _within(fetch_mod.fetch_many(run.public_rt, requests), READ_S + 20, "reading the threads")
    for hit, page in zip(threads, pages):
        if page.error:
            run.failed = True
            run.note(f"reddit thread {hit.url}: {page.error}")
            continue
        run.threads.append((hit.title, hit.url, page.text))
        links = repo_links(page.text)
        run.ran.append(f'reddit thread "{_clip(hit.title, 80)}": {len(links)} repositories linked')
        if len(links) > REDDIT_LINKS:
            run.note(f"reddit thread {hit.url}: the first {REDDIT_LINKS} of {len(links)} linked repositories taken")
        for i, (repo, n) in enumerate(links[:REDDIT_LINKS]):
            run.found.append(Cand(name=_repo_path(repo), url=repo, source="reddit", rank=i, vouch=0.8,
                                  why=f'linked in reddit thread "{_clip(hit.title, 100)}"' + (f" ({n} times)" if n > 1 else ""),
                                  links=[hit.url]))


# -- the seed (`like`) --------------------------------------------------------------------------

@dataclass
class Seed:
    """the project `like` names: as read (`cand`), its key, short name
    ("glazewm"), its topics and the words of its description."""
    cand: Cand
    key: str
    short: str
    topics: list
    words: list
    readme: str = ""
    public: bool = True


_PACKAGE_PAGES = (
    (re.compile(r"^https?://pypi\.org/project/([A-Za-z0-9._-]+)"), "pypi"),
    (re.compile(r"^https?://(?:www\.)?npmjs\.com/package/((?:@[\w.-]+/)?[\w.-]+)"), "npm"),
    (re.compile(r"^https?://crates\.io/crates/([\w-]+)"), "crates"),
)


async def _package_repo(run, registry, name):
    """(repository or "", description) a registry names for a package."""
    if registry == "pypi":
        p = pypi_facts(await _api(run, f"https://pypi.org/pypi/{quote(name)}/json"))
        return p["repo"], p["description"]
    if registry == "npm":
        p = _obj(await _api(run, f"https://registry.npmjs.org/{quote(name, safe='@')}/latest"))
        return git_url(p.get("repository")) or "", _clip(p.get("description"))
    crate = _obj(_obj(await _api(run, f"https://crates.io/api/v1/crates/{quote(name)}")).get("crate"))
    return git_url(crate.get("repository")) or "", _clip(crate.get("description"))


def _seed_of(f, readme=""):
    """a Seed from gh_facts (or the same shape from another host)."""
    cand = Cand(name=f["name"], url=f["url"], source="like", why="", description=f["description"], stars=f["stars"],
                forks=f["forks"], updated=f["updated"], language=f["language"], license=f["license"],
                topics=list(f["topics"]), homepage=f["homepage"], archived=f["archived"], facts=True)
    short = f["name"].rsplit("/", 1)[-1]
    owner = f["name"].split("/", 1)[0].lower() if "/" in f["name"] else ""
    drop = {short.lower(), owner, _norm(short)}
    return Seed(cand=cand, key=_key(f["url"]), short=short, topics=list(f["topics"]),
                words=ordered_words(f["description"], drop), readme=readme)


async def _seed_repo(run, repo, facts=None, *, direct=False):
    """the Seed of a repository; `facts` when a search already read them."""
    host, path = _host(repo), _repo_path(repo)
    if facts is not None or host == "github.com":
        f = facts or await gh_repo(run, path)
        if not direct and f.get("public") is not True:
            raise _Answer("GitHub did not confirm a public repository. give owner/repo to request it directly")
        run.ran.append(f"seed {f['name']}: ★{f['stars'] or 0:,}, topics {', '.join(f['topics']) or 'none'}")
        seed = _seed_of(f)
        if f.get("public") is not True:
            seed.public = False
            run.note("GitHub did not confirm that `like` is public. other sources get only explicit search terms.")
            return seed
        try:
            seed.readme, cut = await gh_readme(run, f["name"], f.get("branch") or "")
            if cut:
                run.note(f"the readme of {f['name']}: {cut}")
        except Exception as e:  # noqa: BLE001 - a seed without its readme still has its description and topics
            run.fail(f"the readme of {f['name']}", e)
        return seed
    if host in ("gitlab.com", "codeberg.org", "gitee.com"):
        f = await _other_repo(run, repo)
        run.ran.append(f"seed {f['name']} ({host}): ★{f['stars'] or 0:,}")
        return _seed_of(f)
    # a forge without an api here (bitbucket, sourcehut, sourceforge): its
    # name is all there is; alternativeto and the lists still know it by that
    return _seed_of({"name": path, "url": repo, "description": "", "stars": None, "forks": None, "updated": "",
                     "language": "", "license": "", "topics": [], "homepage": "", "archived": False})


async def _seed_name(run, name):
    """the repository a bare name means: the most starred github repository
    of exactly that name, else a package of that name and its repository."""
    clean = re.sub(r"[^\w.-]+", " ", name).strip()
    if not clean or len(clean) > 100:
        # github's names are at most 100 characters, the registries' shorter
        raise _Answer(f"{_clip(name, 80)!r} is no name to look up: give a repository url, owner/repo or a "
                      f"project's name of letters, digits, '.', '-' or '_'")
    items, total, cached = await gh_search(run, f"{clean} in:name", "stars", 10)
    _ran_gh(run, f"{clean} in:name", "stars", items, total, cached)
    want = _norm(clean)
    # public only: a private exact match was seeded, so _seed_repo refused it
    # and the registries below were never asked
    exact = [f for f in items if f.get("public") is True and _norm(f["name"].rsplit("/", 1)[-1]) == want]
    if exact:
        return await _seed_repo(run, exact[0]["url"], exact[0])
    for registry in ("pypi", "npm", "crates"):
        try:
            repo, _ = await _package_repo(run, registry, clean)
        except Exception as e:  # noqa: BLE001 - the next registry may know the name
            run.note(f"like={_clip(name, 80)!r}: {registry}: {_reason(e)}")
            _log_bug(f"like={name!r}: {registry}", e)
            if not isinstance(e, _Answer):
                # a registry that did not answer may have named another
                # project than the next one does: this reply is not kept
                run.failed = True
            continue
        if repo:
            run.note(f"like={name!r}: no github repository of that name; the {registry} package names {repo}")
            return await _seed_repo(run, repo)
    match = next((f for f in items if f.get("public") is True), None)
    if match:
        run.note(f"like={name!r}: no repository of exactly that name; taken the most starred public match, {match['name']}")
        return await _seed_repo(run, match["url"], match)
    # the private match is skipped above, which dropped the old hint that owner/repo reaches it (fix review
    # 2026-12-17); the reply goes to the same login only and never names the repository
    private = any(f.get("public") is not True and _norm(f["name"].rsplit("/", 1)[-1]) == want for f in items)
    raise _Answer(f"no repository or package named {name!r} found (github search \"{clean} in:name\", pypi, npm, crates)"
                  + ("; a non-public repository of that name is used only when given as owner/repo" if private else ""))


async def _seed_page(run, url):
    """a project known only by its homepage: the repository the page links,
    else its title and description."""
    page = await fetch_mod.fetch(run.public_rt, url, "en", 2_000_000, raw=True)
    if page.error:
        raise _Answer(f"its page could not be read: {page.error}")
    # extract gives (links, total, malformed): two names raised ValueError on every homepage (review 2026-12-01)
    found, _, _ = await asyncio.to_thread(links_mod.extract, page.text, page.via if page.via.startswith("http") else url)
    repo = next((r for r in (repo_url(link.url) for link in found) if r), None)
    if repo:
        run.note(f"like={url}: the page links the repository {repo}, read as the project")
        return await _seed_repo(run, repo)
    title = _clip(re.split(r"\s+[|–—-]\s+", page.title or "")[0].strip(), NAME_MAX)
    host = _host(url)
    host_word = host.split(".")[-2] if "." in host else host
    f = {"name": title or host_word, "url": url, "description": _clip(page.description), "stars": None, "forks": None,
         "updated": "", "language": "", "license": "", "topics": [], "homepage": url, "archived": False}
    seed = _seed_of(f)
    seed.short = title.split()[0] if title else host_word
    return seed


async def read_seed(run, like):
    """the Seed `like` names: a repository url, "owner/repo", a package
    page (pypi, npm, crates.io), a homepage, or a bare name."""
    like = like.strip()
    url = like if "://" in like else ""
    if not url and re.match(r"^[\w-]+(?:\.[\w-]+)+/", like):
        url = "https://" + like
    if not url and re.fullmatch(r"[\w.-]+/[\w.-]+", like):
        url = "https://github.com/" + like
    if not url:
        return await _seed_name(run, like)
    repo = repo_url(url)
    if repo:
        return await _seed_repo(run, repo, direct=True)
    for rx, registry in _PACKAGE_PAGES:
        m = rx.match(url)
        if m:
            repo, desc = await _package_repo(run, registry, m[1])
            if repo:
                return await _seed_repo(run, repo)
            return _seed_of({"name": m[1], "url": url, "description": desc, "stars": None, "forks": None, "updated": "",
                             "language": "", "license": "", "topics": [], "homepage": "", "archived": False})
    return await _seed_page(run, url)


async def _seed_readme_peers(run, seed):
    """the projects the seed's own readme names under a heading such as
    "alternatives", "similar projects" or "inspiration". parsed in a
    thread, like every readme: on the loop, one heading of 2,000 spaces in
    the readme of `like` froze every tool call of the session (2026-11-24)."""
    if not seed.readme:
        return
    notes = []
    parsed = await asyncio.to_thread(parse_list, seed.readme, notes)
    short = _norm(seed.short)
    entries = [e for e in parsed if _PEER_SECTION.search(e.section)
               and not ((e.repo and e.repo.lower() == seed.key) or (short and _norm(e.name) == short))]
    for line in notes:
        run.note(f"the readme of {seed.cand.name}: {line}")
    if entries:
        run.ran.append(f"the readme of {seed.cand.name}: {len(entries)} projects under "
                       + ", ".join(sorted({e.section for e in entries}))[:200])
    if len(entries) > AWESOME_ENTRIES:
        run.note(f"the readme of {seed.cand.name}: the first {AWESOME_ENTRIES} of {len(entries)} projects it names taken "
                 f"(AWESOME_ENTRIES)")
    for i, e in enumerate(entries[:AWESOME_ENTRIES]):
        run.found.append(_entry_cand(e, "readme", f"named in {seed.cand.name}'s readme § {_clip(e.section, 160)}", i, 1.3,
                                     peer=True))


# -- the plan --------------------------------------------------------------------------------

def pick_sources(kinds, notes=None):
    """(the sources `kinds` names, the sources it named one by one rather
    than as a group, the names it gave that mean nothing). None or empty:
    every source, none named. a `kinds` that is no list of names (a number,
    an object) also means every source, said in `notes`."""
    if not kinds:
        return set(SOURCES), set(), []
    if isinstance(kinds, str):
        given = [kinds]
    elif isinstance(kinds, (list, tuple, set, frozenset)):
        given = list(kinds)
    else:
        _cut(notes, f"kinds={_clip(repr(kinds), 60)} is no list of names; every source asked")
        return set(SOURCES), set(), []
    if len(given) > KINDS_MAX:
        _cut(notes, f"kinds: {len(given)} names given, the first {KINDS_MAX} read (KINDS_MAX)")
        given = given[:KINDS_MAX]
    picked, named, unknown = set(), set(), []
    for k in given:
        key = _s(k).strip().lower()
        name = _ALIASES.get(key, key)
        if name in KINDS:
            picked.update(KINDS[name])
        elif name in SOURCES:
            picked.add(name)
            named.add(name)
        else:
            unknown.append(_clip(_s(k), 40) or _clip(repr(k), 40))
    return picked, named, unknown


def texts_of(query, langs, notes=None):
    """(lang, text) of every search: the query in the language its script
    points to, then each of `langs`, given as codes (the same text) or as
    {code: the query written in that language}. a code is two or three
    letters (a tag such as zh-Hans is its first part); LANGS_MAX wordings
    besides the query's own; what was left out is said in `notes`."""
    out = []
    if query:
        out.append((script_lang(query), query))
    if isinstance(langs, dict):
        pairs = list(langs.items())
    elif isinstance(langs, str):
        pairs = [(langs, query)]
    elif isinstance(langs, (list, tuple)):
        pairs = [(k, query) for k in langs]
    elif isinstance(langs, (set, frozenset)):
        pairs = [(k, query) for k in sorted(langs, key=str)]  # sorted: the cache key must not follow a set's order
    else:
        if langs:
            _cut(notes, f"langs={_clip(repr(langs), 60)} is neither a list of language codes nor {{code: query}}; left out")
        pairs = []
    extra, bad, empty, long_ = [], [], [], 0
    for k, text in pairs:
        lang = _s(k).strip().lower().replace("_", "-").split("-")[0]
        text = " ".join(_asked(text).split())
        if not re.fullmatch(r"[a-z]{2,3}", lang):
            bad.append(_clip(_s(k), 20) or _clip(repr(k), 20))
            continue
        if not text:
            if isinstance(langs, dict):
                empty.append(lang)  # {code: no text}; a code without a query is the caller's query missing
            continue
        if len(text) > QUERY_MAX_CHARS:
            text, long_ = text[:QUERY_MAX_CHARS].rsplit(" ", 1)[0] or text[:QUERY_MAX_CHARS], long_ + 1
        if (lang, text) not in out and (lang, text) not in extra:
            extra.append((lang, text))
    if empty:
        _cut(notes, f"langs: {', '.join(empty[:8])} given without a wording, left out")
    if bad:
        _cut(notes, f"langs: {', '.join(bad[:8])} {'is' if len(bad) == 1 else 'are'} no language code (two or three "
                    f"letters, such as en, zh, fil), left out")
    if long_:
        _cut(notes, f"langs: {long_} wordings longer than {QUERY_MAX_CHARS} characters were cut there (QUERY_MAX_CHARS)")
    if len(extra) > LANGS_MAX:
        _cut(notes, f"langs: {len(extra)} wordings given, the first {LANGS_MAX} searched (LANGS_MAX: each is a github "
                    f"search, six seconds apart without a login); not searched: "
                    + ", ".join(lang for lang, _ in extra[LANGS_MAX:]))
    return out + extra[:LANGS_MAX]


def weights_of(query, seed):
    """{token or (alternatives, ...): weight} relevance is judged by. the
    query's words count 1 (1.2 next to a seed). a seed is a profile: the
    words of its most specific topic 1, its other topics and the words of
    its description 0.7, its language and generic topics 0.3, and its
    platforms one group, any of which counts whole: an alternative to a
    window manager for macos and windows runs on one of them, and as two
    words each it lost a sixth of its relevance (fancywm ranked 27th for
    like=glazewm, 2026-11-24)."""
    weights = {}

    def add(key, w):
        weights[key] = max(weights.get(key, 0.0), w)
    if seed is not None:
        drop = {_norm(seed.short)} | set(query_tokens(seed.short.replace("-", " ")))
        specific, platforms = _specific_topics(seed)
        group = {t for p in platforms for t in _tokens(p.replace("-", " ")) if not t.isdigit()}
        group |= {w for w in seed.words if w in PLATFORM_TOPICS}
        for i, topic in enumerate(specific):
            for t in _tokens(topic.replace("-", " ")) - drop - group:
                add(t, 1.0 if i == 0 else 0.7)
        for t in _tokens(" ".join(seed.words)) - drop - group:
            add(t, 0.7)
        for topic in seed.topics:
            if topic in GENERIC_TOPICS:
                for t in _tokens(topic.replace("-", " ")) - drop:
                    add(t, 0.3)
        if group:
            add(tuple(sorted(group)), 1.0)
    if query:
        for t in _tokens(split_qualifiers(query)[0]):
            add(t, 1.2 if seed is not None else 1.0)
    return weights


def keyword_label(key):
    """a weight's key as the reply's `keywords` show it: "macos|windows" for a group."""
    return "|".join(key) if isinstance(key, tuple) else key


def _specific_topics(seed):
    """the seed's topics that say what it does, most specific (most words)
    first, and its platform topics."""
    topics = [t for t in seed.topics if t not in GENERIC_TOPICS and t not in PLATFORM_TOPICS
              and _norm(t) != _norm(seed.short)]
    topics.sort(key=lambda t: (-t.count("-"), -len(t)))
    return topics, [t for t in seed.topics if t in PLATFORM_TOPICS]


# -- merge, lookups, rank -----------------------------------------------------------------------

def _sane(c):
    """a mention with every field of its type, whatever a source handed in
    (each source coerces its own answer too; this is the one place every
    mention passes, so a new source cannot bring the crash back)."""
    c.name, c.url, c.source, c.why = _clip(c.name, 200), _s(c.url).strip(), _s(c.source), _clip(c.why, 400)
    c.description, c.updated = _clip(c.description), _day(c.updated)
    c.language, c.license, c.homepage = _s(c.language)[:40], _clip(c.license, 80), _home(c.homepage)
    c.stars, c.forks = _n(c.stars), _n(c.forks)
    c.topics, c.names = _strs(c.topics, 20), _strs(c.names, 10, 200)
    c.links = [u for u in (_s(x).strip() for x in _seq(c.links)) if u and len(u) <= URL_MAX]
    c.archived, c.facts, c.peer = c.archived is True, c.facts is True, c.peer is True
    c.rank = c.rank if isinstance(c.rank, int) and not isinstance(c.rank, bool) else 0
    c.vouch = float(c.vouch) if isinstance(c.vouch, (int, float)) and math.isfinite(c.vouch) and c.vouch > 0 else 1.0
    return c


def merge(cands, notes=None):
    """{key: Merged}: every mention of one project in one entry. facts read
    from the code host win; otherwise the first value seen, the longest
    description. a mention without an address of at most URL_MAX
    characters is counted in `notes`."""
    merged, lost = {}, 0
    for c in cands:
        c = _sane(c)
        if not c.url or len(c.url) > URL_MAX:
            lost += 1
            continue
        k = _key(c.url)
        m = merged.get(k)
        if m is None:
            m = merged[k] = Merged(key=k, name=c.name, url=repo_url(c.url) or c.url, rank=c.rank, vouch=c.vouch)
        _absorb(m, c)
    if lost:
        _cut(notes, f"{lost} mentions came without an address (or one longer than {URL_MAX} characters) and were left out")
    return merged


def _absorb(m, c):
    """fold the mention (or merged entry) `c` into `m`."""
    sources = c.sources if isinstance(c, Merged) else [c.source]
    whys = c.why if isinstance(c, Merged) else [c.why]
    for s in sources:
        if s not in m.sources:
            m.sources.append(s)
    for w in whys:
        if w and w not in m.why:
            m.why.append(w)
    for link in c.links:
        if link and link not in m.links and link != m.url:
            m.links.append(link)
    for n in [c.name, *c.names]:
        if n and n not in m.names:
            m.names.append(n)
    m.rank = min(m.rank, c.rank)
    m.vouch = max(m.vouch, c.vouch)
    m.peer = m.peer or c.peer
    if c.facts and not m.facts:
        for name in ("name", "stars", "forks", "updated", "language", "license", "archived"):
            setattr(m, name, getattr(c, name))
        # the code host's spelling of the repository (its case), never a subpage
        m.url = repo_url(c.url) or c.url
        m.description = c.description or m.description
        m.topics = list(c.topics) or m.topics
        m.homepage = c.homepage or m.homepage
        m.facts = True
        return
    if not m.facts:
        if len(c.description or "") > len(m.description or ""):
            m.description = c.description
        for name in ("updated", "language", "license", "homepage"):
            if not getattr(m, name) and getattr(c, name):
                setattr(m, name, getattr(c, name))
        if not m.topics and c.topics:
            m.topics = list(c.topics)
        if m.stars is None and c.stars is not None:
            m.stars = c.stars
    elif not m.homepage and c.homepage:
        m.homepage = c.homepage


def merge_names(merged):
    """an entry without a repository (an alternativeto page, a homepage from
    a show hn post) joins the one repository whose name or homepage it has.
    returns how many joined."""
    repos = [m for m in merged.values() if repo_url(m.url)]
    by_name, by_home = {}, {}
    for m in repos:
        by_name.setdefault(_norm(_repo_name(m.url)), []).append(m)
        if m.homepage:
            by_home.setdefault(search_mod.normalize_url(m.homepage), []).append(m)
    joined = 0
    for key, m in list(merged.items()):
        if repo_url(m.url):
            continue
        targets = by_home.get(search_mod.normalize_url(m.url)) or []
        if len(targets) != 1:
            names = {_norm(n) for n in [m.name, *m.names] if len(_norm(n)) >= 3}
            targets = [t for n in names for t in by_name.get(n, [])]
            targets = list({id(t): t for t in targets}.values())
        if len(targets) == 1:
            target = targets[0]
            if m.url not in target.links:
                target.links.append(m.url)
            _absorb(target, m)
            del merged[key]
            joined += 1
    return joined


def rekey(merged):
    """the merge again after lookups changed urls (a renamed repository, a
    name that turned out to be one): entries with the same key become one."""
    out = {}
    for m in merged.values():
        k = _key(m.url)
        if k in out:
            _absorb(out[k], m)
        else:
            m.key = k
            out[k] = m
    return out


def search_term(m):
    """the one word a github name search asks for an entry known only by
    name ("komorebi" for alternativeto's "Komorebi Window Manager", whose
    page is komorebi----), or None when every name it has is several words."""
    # a leading "-" is github's NOT ("-sway OR ..." asked for every other
    # repository), a leading "." nothing a name starts with
    singles = [n.strip().lower().lstrip("-.") for n in [m.name, *m.names] if n and len(n.split()) == 1]
    singles = [n for n in singles if re.fullmatch(r"[\w.-]{2,40}", n)]
    return min(singles, key=len) if singles else None


async def _resolve(run, merged, profiles):
    """names without a repository (alternativeto, show hn) looked up with
    github name searches, six to a search (github takes five ORs): the most
    starred repository of exactly that name whose words share one with the
    entry's description or the query. a smart-contract language named sway
    (61,000 stars) is not the compositor (2026-11-24)."""
    pending = sorted((m for m in merged.values() if not repo_url(m.url)
                      and {"alternativeto", "show hn"} & set(m.sources)), key=lambda m: m.rank)
    wanted = [(m, term) for m in pending if (term := search_term(m))]
    if len(wanted) > RESOLVE_NAMES:
        run.note(f"names: {len(wanted)} entries without a repository; the first {RESOLVE_NAMES} were looked up "
                 f"on github (RESOLVE_NAMES), the rest keep their own page")
        wanted = wanted[:RESOLVE_NAMES]
    for i in range(0, len(wanted), RESOLVE_PER_QUERY):
        chunk = wanted[i:i + RESOLVE_PER_QUERY]
        q = " OR ".join(dict.fromkeys(term for _, term in chunk)) + " in:name"
        try:
            items, total, cached = await gh_search(run, q, "stars", 100)
        except Exception as e:  # noqa: BLE001 - recorded; the names keep their own pages
            run.fail(f'github name search "{q}"', e)
            return
        _ran_gh(run, q, "stars", items, total, cached)
        for m, term in chunk:
            # the name itself is no evidence: alternativeto's "Spearmint helps
            # developers create tests" let HIPS/Spearmint (bayesian
            # optimization) in on the word spearmint alone (2026-11-24)
            own = _tokens(re.sub(r"[-_.]", " ", term)) | {_norm(term)}
            context = {t: w for t, w in (union(profiles) | {t: 1.0 for t in _tokens(m.description)}).items()
                       if t not in own}
            for f in items:
                if f.get("public") is not True or _norm(f["name"].rsplit("/", 1)[-1]) != _norm(term):
                    continue
                rel = relevance(context, words_of(f["name"], f["description"], f["topics"]))
                if rel is not None and rel >= RESOLVE_MIN:
                    if m.url not in m.links:
                        m.links.append(m.url)
                    _absorb(m, _from_facts(f, m.sources[0], f'github name search: "{term}" is {f["name"]}', m.rank, m.vouch))
                    break


async def _enrich(run, merged, profiles):
    """stars, push date, license and topics of the repositories that came
    without them: github in batches (graphql signed in, else repo: searches),
    renamed ones one by one, a few gitlab, codeberg and gitee ones through
    their apis. the most relevant first."""
    need = [m for m in merged.values() if not m.facts and repo_url(m.url)]
    need.sort(key=lambda m: -score(m, profiles))
    gh = [m for m in need if _host(m.url) == "github.com"]
    other = [m for m in need if _host(m.url) in ("gitlab.com", "codeberg.org", "gitee.com")]
    if len(gh) > ENRICH_MAX:
        run.note(f"{len(gh)} github repositories came without stars; the {ENRICH_MAX} most relevant were looked up (ENRICH_MAX), "
                 f"the rest rank as if they had about 15")
        gh = gh[:ENRICH_MAX]
    facts = {}
    todo = []
    fits = _has("name", "url", "topics")
    for m in gh:
        hit = await _cache_get(run, _ghrepo_key(run, _repo_path(m.url)), fits)
        if hit is not None:
            facts[m.key] = hit
        else:
            todo.append(m)
    for i in range(0, len(todo), ENRICH_BATCH):
        chunk = todo[i:i + ENRICH_BATCH]
        try:
            found = await (_gh_graphql(run, chunk) if run.signed_in else _gh_batch(run, chunk))
        except Exception as e:  # noqa: BLE001 - the repositories keep what the sources said of them
            run.fail(f"github lookup of {len(chunk)} repositories", e)
            break
        for key, f in found.items():
            facts[key] = f
            await _cache_put(run, _ghrepo_key(run, key.removeprefix("https://github.com/")), f)
    missing = [m for m in todo if m.key not in facts]
    cap = ENRICH_REST[run.signed_in]
    if missing:
        if len(missing) > cap:
            run.note(f"github: {len(missing)} repositories were not in the batch answer (renamed, moved or gone); "
                     f"{cap} looked up one by one (ENRICH_REST), the rest keep what their sources said")
        headers = await _gh_headers(run)
        for m in missing[:cap]:
            try:
                data = await _api(run, f"https://api.github.com/repos/{quote(_repo_path(m.url), safe='/')}", headers=headers,
                                  gh=True)
                f = gh_facts(data)
                if not f["name"] or not f["url"]:
                    raise _Answer("github answered without the repository")
                facts[m.key] = f
                await _cache_put(run, _ghrepo_key(run, _repo_path(m.url)), f)
            except _Answer as e:
                run.note(f"github {_repo_path(m.url)}: {e}")
            except Exception as e:  # noqa: BLE001 - one repository failing must not lose the rest
                run.fail(f"github {_repo_path(m.url)}", e)
                break
    for m in gh:
        f = facts.get(m.key)
        if f and f.get("public") is True and f.get("url"):
            _absorb(m, _from_facts(f, m.sources[0], "", m.rank, m.vouch))
    if len(other) > ENRICH_OTHER:
        run.note(f"{len(other)} gitlab, codeberg or gitee repositories came without stars; {ENRICH_OTHER} looked up (ENRICH_OTHER)")

    async def one(m):
        try:
            f, _ = await _cached(run, _ck("repo", m.key), lambda: _other_repo(run, m.url), fits=_has("name", "url", "topics"))
            _absorb(m, _from_facts(f, m.sources[0], "", m.rank, m.vouch))
        except Exception as e:  # noqa: BLE001 - the repository keeps what its sources said
            run.fail(f"{_host(m.url)} {_repo_path(m.url)}", e)
    await asyncio.gather(*(one(m) for m in other[:ENRICH_OTHER]))


async def _gh_batch(run, chunk):
    """{key: gh_facts} of up to 40 github repositories in one search of
    repo: qualifiers."""
    q = " ".join(f"repo:{_repo_path(m.url)}" for m in chunk)
    try:
        items, total, cached = await gh_search(run, q, None, 100)
    except QueryError:
        # github answers 422 "validation failed" when none of the listed
        # repositories can be searched (renamed, moved, private or gone), and
        # with the ones that exist when one does (measured 2026-11-24)
        run.ran.append(f"github lookup of {len(chunk)} repositories (repo: search): none of them can be searched")
        return {}
    run.ran.append(f"github lookup of {len(chunk)} repositories (repo: search): {len(items)} found" + (" (cached)" if cached else ""))
    return {_key(f["url"]): f for f in items if f.get("url")}


_GQL_FIELDS = ("nameWithOwner url description visibility isPrivate stargazerCount forkCount pushedAt isArchived isFork homepageUrl "
               "primaryLanguage { name } licenseInfo { spdxId } repositoryTopics(first: 20) { nodes { topic { name } } }")


async def _gh_graphql(run, chunk):
    """{key: gh_facts} of up to 40 github repositories in one graphql request
    (signed in only). a repository that does not exist comes back null."""
    parts = []
    for i, m in enumerate(chunk):
        owner, name = _repo_path(m.url).split("/", 1)
        parts.append(f"r{i}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ ...f }}")
    q = "query { " + " ".join(parts) + " } fragment f on Repository { " + _GQL_FIELDS + " }"
    headers = await _gh_headers(run)
    data = await _api(run, "https://api.github.com/graphql", method="POST", json_body={"query": q}, headers=headers, gh=True)
    nodes = _obj(_obj(data).get("data"))
    out = {}
    for i, m in enumerate(chunk):
        node = nodes.get(f"r{i}")
        if isinstance(node, dict):
            # keyed by what was asked: a renamed repository answers under its new name
            out[m.key] = gql_facts(node)
    run.ran.append(f"github lookup of {len(chunk)} repositories (graphql): {len(out)} found")
    return out


_COMMON_NAMES = frozenset("""awesome river sway stack window windows manager tiling app tool core cli server client
    open free simple react vue node python rust go""".split())


def mentions(run, merged):
    """a project the reddit threads name (by its repository's name, a word
    of five letters or more that is not a common one) is marked as such."""
    if not run.threads:
        return
    for m in merged.values():
        name = _repo_name(m.url) or m.name
        if len(name) < 5 or name.lower() in _COMMON_NAMES:
            continue
        rx = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])", re.I)
        for title, url, text in run.threads:
            if "reddit" in m.sources and url in m.links:
                continue
            if rx.search(text):
                if "reddit" not in m.sources:
                    m.sources.append("reddit")
                m.why.append(f'named in reddit thread "{_clip(title, 100)}"')
                if url not in m.links:
                    m.links.append(url)
                break


def copies_of(seed, merged):
    """the entries that are copies of the seed, not alternatives to it: a
    description of COPY_MIN_CHARS or more the same as the seed's, word for
    word (forks republished under another name, mirrors: eight of jest's
    "Delightful JavaScript Testing." came up for like=jest, 2026-11-24)."""
    want = _norm(seed.cand.description)
    if len(want) < COPY_MIN_CHARS:
        return []
    return [m for m in merged.values() if _norm(m.description) == want]


def _drop_copies(run, merged, seed):
    """copies_of the seed out of `merged`, named in `notes`."""
    copies = copies_of(seed, merged) if seed is not None else []
    for m in copies:
        merged.pop(m.key, None)
    if copies:
        names = ", ".join(m.name for m in copies[:6]) + (f" and {len(copies) - 6} more" if len(copies) > 6 else "")
        run.note(f"{len(copies)} {'copy' if len(copies) == 1 else 'copies'} of {seed.cand.name} (its own description, "
                 f"word for word) left out: {names}")


def to_project(m):
    why = m.why[:WHY_MAX] + ([f"and {len(m.why) - WHY_MAX} more"] if len(m.why) > WHY_MAX else [])
    return Project(name=m.name, url=m.url, description=m.description, stars=m.stars, forks=m.forks, updated=m.updated,
                   language=m.language, license=m.license, topics=list(m.topics)[:TOPICS_MAX], homepage=m.homepage,
                   archived=m.archived, links=m.links[:LINKS_MAX], sources=list(m.sources), why=why, score=round(m.score, 3))


# -- the call ------------------------------------------------------------------------------------

def _reap(task):
    """take a cut task's end once it comes, so asyncio does not log it as an
    exception nobody retrieved."""
    if task.done() and not task.cancelled():
        task.exception()


async def _within(coro, seconds, what):
    """the answer of `coro`, or TimeoutError after `seconds`. a cut one is
    cancelled and waited for CANCEL_GRACE_S at most: asyncio.wait_for waits
    for the cancellation to finish, and a page read whose cleanup hangs
    (a browser closing) held the call past every deadline."""
    task = asyncio.ensure_future(coro)
    try:
        done, _ = await asyncio.wait({task}, timeout=max(0.0, seconds))
    except BaseException:
        task.cancel()  # the call itself was cancelled: so is this
        raise
    if task not in done:
        task.cancel()
        await asyncio.wait({task}, timeout=CANCEL_GRACE_S)
        task.add_done_callback(_reap)
        raise TimeoutError(f"{what}: no answer within {seconds:.0f}s")
    if task.cancelled():
        raise TimeoutError(f"{what}: cancelled")
    return task.result()


async def _bounded(run, jobs, deadline):
    """run (label, coroutine) jobs at once; the ones still running at the
    deadline are cancelled and named, what they found until then is kept.
    a cancelled call cancels its jobs too (before, they went on asking for
    as long as their own requests took), and a cut job's cleanup is waited
    for CANCEL_GRACE_S at most."""
    tasks = {asyncio.ensure_future(coro): label for label, coro in jobs}
    if not tasks:
        return
    try:
        _, pending = await asyncio.wait(tasks, timeout=max(0.0, deadline))
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
    if pending:
        await asyncio.wait(pending, timeout=CANCEL_GRACE_S)
    for t, label in tasks.items():
        if t in pending:
            t.add_done_callback(_reap)
            run.failed = True
            run.note(f"{label}: not finished within {deadline:.0f}s, cut; what it found until then is in the list "
                     f"(a second call answers the finished parts from the cache)")
        elif t.cancelled():
            run.fail(label, TimeoutError("cancelled"))
        elif t.exception() is not None:
            run.fail(label, t.exception())


async def find_projects(rt, query, like=None, langs=None, kinds=None, max_results=30):
    """software projects for an idea (`query`) or like a given one (`like`:
    a repository url, owner/repo, a package page or a name), merged from
    every source and ranked. `langs`: more languages to search in, as codes
    (the same query) or {code: the query in that language}; zh adds gitee.
    `kinds`: the sources to ask, groups (repos, packages, lists,
    discussions, alternatives) or names (github, gitlab, codeberg, gitee,
    npm, crates, pypi, awesome, showhn, alternativeto, reddit); all by
    default. never raises: a failure comes back in `error` and `notes`.
    within TOTAL_DEADLINE_S, and every string of the reply is safe to
    serialize (see _scrub)."""
    try:
        reply = await _find(rt, query, like, langs, kinds, max_results)
    except Exception as e:  # the reply names the failure; the log keeps the traceback
        log.exception("projects: %r like %r", _clip(_s(query), 200), _clip(_s(like), 200))
        reply = ProjectsReply(query=_clip(_s(query), QUERY_MAX_CHARS), like=_clip(_s(like), 200), error=net.bug(e))
    return _scrubbed(reply)


def _scrubbed(reply):
    """the reply with every string safe to write as utf-8: with one lone
    surrogate anywhere (a query, an api's json), the reply could not be
    serialized and the server answered with an error instead (2026-11-24)."""
    try:
        return ProjectsReply.model_validate(_scrub(reply.model_dump()))
    except Exception as e:  # a bug, logged; the call still answers
        log.exception("projects: the reply does not fit its model")
        # _s: this reply is not scrubbed again, and the message may quote the lone surrogate that failed
        return ProjectsReply(query=_s(reply.query), like=_s(reply.like), error=_s(net.bug(e)))


def _inputs(query, like, max_results, notes):
    """(query, like, max_results) as the call uses them, each cut or
    replaced said in `notes`: a query of QUERY_MAX_CHARS at most, a like of
    LIKE_MAX_CHARS, max_results a whole number from 1 to MAX_RESULTS."""
    query = " ".join(_asked(query).split())
    if len(query) > QUERY_MAX_CHARS:
        cut = query[:QUERY_MAX_CHARS].rsplit(" ", 1)[0] or query[:QUERY_MAX_CHARS]
        notes.append(f"query: {len(query):,} characters, cut to its first {len(cut)} (QUERY_MAX_CHARS); a query works "
                     f"best as 2 to 5 keywords")
        query = cut
    like = _asked(like).strip()
    if len(like) > LIKE_MAX_CHARS:
        notes.append(f"like: {len(like):,} characters, more than the {LIKE_MAX_CHARS:,} read (LIKE_MAX_CHARS); left out")
        like = ""
    given = max_results
    try:
        if isinstance(given, bool):
            raise TypeError("a bool")
        max_results = 30 if given is None else int(given)
    except (TypeError, ValueError, OverflowError):
        notes.append(f"max_results={_clip(repr(given), 40)} is no whole number; 30 used")
        max_results = 30
    if not 1 <= max_results <= MAX_RESULTS:
        notes.append(f"max_results={max_results} is outside 1 to {MAX_RESULTS}; {max(1, min(max_results, MAX_RESULTS))} used")
        max_results = max(1, min(max_results, MAX_RESULTS))
    return query, like, max_results


async def _find(rt, query, like, langs, kinds, max_results):
    started = time.monotonic()
    # within config.py's CALL_DEADLINE_S too: 115 s ran past its 110 s, and the
    # server's cut could drop what the call had found (review 2026-11-30)
    total = min(TOTAL_DEADLINE_S, search_mod.call_work_s(rt.config))

    def left():
        return total - (time.monotonic() - started)

    notes = []
    query, like, max_results = _inputs(query, like, max_results, notes)
    reply = ProjectsReply(query=query, like=like, notes=notes)
    if not query and not like:
        return reply.model_copy(update={"error": "nothing to search: give `query` (what the project does) or `like` "
                                                 "(a repository url, owner/repo or name to find alternatives to)"})
    sources, named, unknown = pick_sources(kinds, notes)
    if unknown:
        notes.append(f"kinds: {', '.join(unknown[:10])} unknown, left out; known: {', '.join([*KINDS, *SOURCES])}")
    if not sources:
        return reply.model_copy(update={"notes": notes, "error": "no source left to ask (see notes)"})
    texts = texts_of(query, langs, notes)
    run = _Run(rt)
    run.notes.extend(notes)
    # before the key: the reply's cache scope is the login its github calls are sent with
    run.login = await github.token(rt.config)
    key = _github_key(run, "reply", query, like, texts, sorted(sources), sorted(named), max_results)
    hit = await _cache_get(run, key, lambda v: isinstance(v, dict))
    if hit is not None:
        try:
            return ProjectsReply.model_validate(hit).model_copy(update={"cached": True})
        except ValueError:
            pass  # a cache entry of an older shape: asked again

    if not run.signed_in and sources & {"github", "awesome", "alternativeto", "showhn"}:
        run.note("github: anonymous (no github cli login): 10 searches a minute and no graphql; `gh auth login` makes "
                 "it 30 and the lookups faster")

    # the phases share TOTAL_DEADLINE_S (the three bounds alone added up to
    # 140 s, the github cli's login check to 20 s more): the seed leaves the
    # sources 30 s at least, the sources leave the lookups AFTER_MIN_S
    seed = None
    if like:
        try:
            seed = await _within(read_seed(run, like), max(1.0, min(SEED_DEADLINE_S, left() - AFTER_MIN_S - FINISH_S - 30)),
                                 "reading the project `like` names")
        except Exception as e:  # noqa: BLE001 - recorded; the query alone may still be searched
            run.fail(f"like={_clip(like, 200)!r}", e)
        if seed is None and not query:
            return reply.model_copy(update={"queries_run": run.ran, "notes": run.notes,
                                            "error": f"the project `like` names could not be read: "
                                                     f"{run.notes[-1] if run.notes else 'no answer'}"})
    # one weights dict per wording of the query (see fit); for `like`
    # without a query, the seed's profile alone
    profiles = []
    for _, text in texts or [("", query)]:
        p = weights_of(text, seed)
        if p not in profiles:
            profiles.append(p)
    if not any(profiles):
        # like=https://example.com/ ranked 20 "alternatives" by stars alone
        # and said nothing of it (2026-11-24)
        run.note("relevance: neither the query nor the project `like` names gives words to judge by (no description, no "
                 "topics), so the list is ranked by stars, recency and how many sources agree; a query says what to look for")
    jobs, texts = _plan(run, seed, texts, sources, named, bool(kinds), profiles)
    await _bounded(run, jobs, max(1.0, min(SOURCES_DEADLINE_S, left() - AFTER_MIN_S - FINISH_S)))

    merged = merge(run.found, run.notes)
    if seed is not None:
        merged.pop(seed.key, None)
    _drop_copies(run, merged, seed)  # before the lookups: no request spent on a copy
    joined = merge_names(merged)
    await _bounded(run, [("names and lookups", _after(run, merged, profiles))],
                   max(1.0, min(AFTER_DEADLINE_S, left() - FINISH_S)))
    merged = rekey(merged)
    if seed is not None:
        merged.pop(seed.key, None)
    _drop_copies(run, merged, seed)  # and after them: a lookup may have brought the description
    merge_names(merged)
    # every name against up to REDDIT_CHARS of each thread: in a thread
    await asyncio.to_thread(mentions, run, merged)

    lists = [m for m in merged.values() if repo_url(m.url)
             and _is_list({"name": _repo_path(m.url), "topics": m.topics, "description": m.description})]
    for m in lists:
        if m.url not in run.lists:
            run.lists.append(m.url)
        merged.pop(m.key, None)
    if lists:
        run.note(f"{len(lists)} awesome {'list' if len(lists) == 1 else 'lists'} among the hits moved to `lists` (lists of "
                 f"projects, not projects)")
    today = date.today()
    for m in merged.values():
        m.score = score(m, profiles, today)
    ranked = sorted(merged.values(), key=lambda m: (-m.score, m.rank, m.name.lower()))
    if joined:
        run.note(f"{joined} {'entry' if joined == 1 else 'entries'} known only by name or homepage joined the repository "
                 f"of that name")
    if len(ranked) > max_results:
        run.note(f"{len(ranked)} projects found, the best {max_results} shown (max_results)")
    if len(run.lists) > LISTS_MAX:
        run.note(f"{len(run.lists)} awesome lists read or found, the first {LISTS_MAX} named in `lists`")
    shown = ranked[:max_results]
    more_links = sum(1 for m in shown if len(m.links) > LINKS_MAX)
    more_topics = sum(1 for m in shown if len(m.topics) > TOPICS_MAX)
    if more_links or more_topics:
        run.note(f"per project at most {LINKS_MAX} links and {TOPICS_MAX} topics are shown (LINKS_MAX, TOPICS_MAX); "
                 f"cut: the links of {more_links} and the topics of {more_topics} of the {len(shown)} shown")
    keywords = [keyword_label(k) for k, _ in sorted(union(profiles).items(), key=lambda kw: (-kw[1], keyword_label(kw[0])))]
    if len(keywords) > KEYWORDS_MAX:
        run.note(f"keywords: the {KEYWORDS_MAX} weighted most of {len(keywords)} shown (KEYWORDS_MAX); all of them count")
    projects = []
    for m in shown:
        try:
            projects.append(to_project(m))
        except ValueError as e:  # a bug: every field was coerced; the others are still shown
            log.exception("projects: %s does not fit the reply", m.url)
            run.note(f"{_clip(m.url, 200)}: left out, its fields do not fit the reply: {net.bug(e)}")
    out = reply.model_copy(update={
        "seed": to_project(_seed_merged(seed)) if seed is not None else None,
        "keywords": keywords[:KEYWORDS_MAX], "total": len(ranked), "projects": projects,
        "lists": run.lists[:LISTS_MAX], "queries_run": run.ran, "notes": run.notes,
        "error": "" if ranked else "no project found" + (", and some sources did not answer (see notes)" if run.failed else
                                                          "; try other words, fewer words, or `like` with a known project"),
    })
    if ranked and not run.failed:
        await _cache_put(run, key, out.model_dump())
    return out


def _plan(run, seed, texts, sources, named, explicit, profiles):
    """(the (label, coroutine) jobs of every source, the texts searched).
    github searches go one after another through the github engine's
    spacing (6 s anonymous), so the plan keeps them few: for `like` the most
    specific topic, that topic with each platform topic, "<name>
    alternative" and the seed's own words; for a query the query by stars,
    by recent pushes, and once more without its first word when thin."""
    jobs = []
    direct = bool(texts)
    if seed is not None:
        specific, platforms = _specific_topics(seed)
        if "github" in sources:
            if specific:
                t = specific[0]
                q = f"topic:{t} stars:>={TOPIC_MIN_STARS}"  # see TOPIC_MIN_STARS: a topic draws spam
                jobs.append((f"github {q}", _src_github(run, q, "stars", GITHUB_PER_QUERY,
                                                        f"github topic:{t} (a topic of {seed.short}) by stars", 1.0)))
                for p in platforms[:2]:
                    q = f"topic:{t} topic:{p} stars:>={TOPIC_MIN_STARS}"
                    jobs.append((f"github {q}", _src_github(run, q, "stars", GITHUB_PER_QUERY, f"github {q} by stars", 1.05)))
            jobs.append((f"github {seed.short} alternative", _src_github(
                run, f"{seed.short} alternative", None, 20, f'github search "{seed.short} alternative"', 1.1)))
        # the remaining sources share their queries and caches across GitHub logins.
        if not seed.public:
            seed = None
    if seed is not None:
        jobs.append(("the seed's readme", _seed_readme_peers(run, seed)))
        derived = " ".join(seed.words[:3])
        if not texts and derived:
            texts = [(script_lang(derived), derived)]
        if "alternativeto" in sources:
            jobs.append(("alternativeto", _src_alternativeto(run, seed=seed)))
        if "awesome" in sources:
            jobs.append(("awesome lists", _lists_for_seed(run, seed, profiles, specific)))
        if "reddit" in sources:
            jobs.append(("reddit", _src_reddit(run, f"{seed.short} alternative")))
    asked = set()
    for i, (lang, full) in enumerate(texts):
        text = core_text(full)
        words, _ = split_qualifiers(text)
        if "github" in sources and text not in asked:
            asked.add(text)
            jobs.append((f'github "{text}"', _src_github(run, text, "stars", GITHUB_PER_QUERY, f'github search "{text}" by stars',
                                                         1.0, relax=i == 0 and seed is None, direct=direct)))
            if i == 0 and seed is None:
                jobs.append((f'github "{text}" recent', _src_github(run, text, "updated", GITHUB_RECENT,
                                                                    f'github search "{text}" by recent pushes', 0.8, direct=direct)))
        # the "code" set without github, which is asked directly above;
        # gitee for a language whose set has it (zh), or when named in kinds
        code = [e for e in search_mod.pick_engines(run.rt.config, lang, ["code"]) if e != "github" and e in sources]
        if i == 0 and "gitee" in named and "gitee" not in code:
            code.append("gitee")
        # the code hosts' search reads the words, not the language: langs as
        # codes asked gitlab and codeberg the same words five times (2026-11-24)
        if code and words and (words, tuple(code)) not in asked:
            asked.add((words, tuple(code)))
            jobs.append((f"{'+'.join(code)} [{lang}]", _src_code(run, words, lang, code)))
    # reddit is searched through the web engines, which read a sentence; the
    # others get the query without its filler terms
    spoken = split_qualifiers(next((t for _, t in texts if _latin(t)), ""))[0]
    english = core_text(spoken)
    if not english:
        # the sources that read the words, of those asked for: "language:zig
        # stars:>500" with kinds=["repos"] was told npm and reddit went
        # unasked for want of latin script (2026-11-24)
        wanted = [n for n in ("npm", "crates", "pypi", "showhn") if n in sources]
        if seed is None:
            wanted += [n for n in ("awesome", "alternativeto", "reddit") if n in sources]
        if texts and wanted:
            names = ", ".join({"showhn": "show hn", "awesome": "awesome lists"}.get(n, n) for n in wanted)
            if any(_latin(t) for _, t in texts):
                run.note(f"the query holds github qualifiers only: {names} not asked; add words to search them too")
            else:
                run.note(f"the query has no latin-script words: {names} not asked; pass langs={{\"en\": \"the query in "
                         f"english\"}} to search them too")
        return jobs, texts
    # for `like`, the registry of the seed's own language only (a window
    # manager written in rust has its peers among crates, not npm packages),
    # unless kinds named the registries
    language = (seed.cand.language or "").lower() if seed is not None and not explicit else ""
    registries = {"npm": ("javascript", "typescript"), "crates": ("rust",), "pypi": ("python",)}
    for name, run_one in (("npm", _src_npm), ("crates", _src_crates), ("pypi", _src_pypi)):
        if name in sources and (seed is None or explicit or language in registries[name]):
            jobs.append((name, run_one(run, english)))
    if "showhn" in sources:
        jobs.append(("show hn", _src_showhn(run, english)))
    if seed is None:
        if "awesome" in sources:
            jobs.append(("awesome lists", _src_awesome(run, ordered_words(english), profiles)))
        if "alternativeto" in sources:
            jobs.append(("alternativeto", _src_alternativeto(run, text=english)))
        if "reddit" in sources:
            jobs.append(("reddit", _src_reddit(run, spoken)))
    return jobs, texts


async def _after(run, merged, profiles):
    """the lookups after the sources: names to repositories first, then the
    numbers of every repository still without them."""
    await _resolve(run, merged, profiles)
    await _enrich(run, merged, profiles)


async def _lists_for_seed(run, seed, profiles, specific):
    """the seed's neighbours in the awesome lists that hold it; when no list
    is known to hold it, awesome lists found by its topics."""
    try:
        if await _src_lists_of(run, seed, profiles):
            return
    except Exception as e:  # noqa: BLE001 - recorded; the github search for lists is the fallback
        run.fail("awesome.ecosyste.ms", e)
    words = ordered_words(" ".join(t.replace("-", " ") for t in specific[:1])) or seed.words[:3]
    await _src_awesome(run, words, profiles)


def _seed_merged(seed):
    c = seed.cand
    m = Merged(key=seed.key, name=c.name, url=c.url, description=c.description, stars=c.stars, forks=c.forks,
               updated=c.updated, language=c.language, license=c.license, topics=list(c.topics), homepage=c.homepage,
               archived=c.archived, facts=c.facts)
    return m
