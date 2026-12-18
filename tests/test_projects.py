"""offline checks of weltsuche/projects.py: url canonicalization, the parsers
(awesome lists, alternativeto, pypi, show hn, engine snippets), the merge,
the rank, and two whole find_projects runs against fake sources shaped like
the answers measured live on 2026-11-24. no network."""

import asyncio
import json
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from tests.helpers import PUBLIC_IP, MemCache, QuietBreakers, config
from weltsuche import net, state, text
from weltsuche import projects as pj
from weltsuche import sitesearch as ss
from weltsuche.models import EngineStatus, FetchReply, Hit, SearchReply, reply_json


def fake_rt():
    return SimpleNamespace(config=config(), cache=MemCache(), breakers=QuietBreakers(), http=None)


# the start of every cached reply's key (the sources' own keys share the version part)
REPLY_KEY = f'projects|v{pj.DOC_VERSION}|["reply"'


class Resp:
    def __init__(self, status=200, body="", url="https://example.org/", headers=None, data=None):
        self.status_code = status
        self.url = url
        self.headers = headers or {}
        self.text = json.dumps(data) if data is not None else body
        self.content = self.text.encode()
        self.quit_now = None

    def json(self):
        return json.loads(self.text)

    async def aiter_content(self):
        # net.Http streams every body (BODY_MAX_BYTES)
        if self.content:
            yield self.content

    async def aclose(self):
        return None


# -- urls ---------------------------------------------------------------------------

@pytest.mark.parametrize("url, want", [
    ("https://github.com/glzr-io/glazewm", "https://github.com/glzr-io/glazewm"),
    ("https://github.com/LGUG2Z/komorebi/releases/tag/v0.1.6", "https://github.com/LGUG2Z/komorebi"),
    ("https://www.github.com/a/b.git", "https://github.com/a/b"),
    ("https://raw.githubusercontent.com/a/b/HEAD/README.md", "https://github.com/a/b"),
    ("https://gitlab.com/group/sub/proj/-/tree/main", "https://gitlab.com/group/sub/proj"),
    ("https://codeberg.org/o/r/src/branch/main/x.py", "https://codeberg.org/o/r"),
    ("https://sourceforge.net/projects/foo/files/", "https://sourceforge.net/projects/foo"),
    ("https://github.com/topics/mcp", None),
    ("https://github.com/glzr-io", None),
    ("https://lgug2z.github.io/komorebi/", None),
    ("file:///etc/passwd", None),
    ("", None),
])
def test_repo_url(url, want):
    assert pj.repo_url(url) == want


@pytest.mark.parametrize("value, want", [
    ("git+https://github.com/a/b.git", "https://github.com/a/b"),
    ("git@github.com:a/b.git", "https://github.com/a/b"),
    ("git://github.com/a/b", "https://github.com/a/b"),
    ("github:a/b", "https://github.com/a/b"),
    ("a/b", "https://github.com/a/b"),
    ("https://github.com/a/b/tree/main/packages/c", "https://github.com/a/b"),
    ("", None),
])
def test_git_url(value, want):
    assert pj.git_url(value) == want


def test_key_folds_case_and_subpages():
    assert pj._key("https://github.com/LGUG2Z/Komorebi/issues/1") == pj._key("https://github.com/lgug2z/komorebi")
    assert pj._key("https://www.example.org/x/?utm_source=y") == pj._key("https://example.org/x")


# -- parsers ---------------------------------------------------------------------------

AWESOME = """# Awesome Windows

## Contents
- [Window Management](#window-management)

## Window Management

* [AltSnap](https://github.com/RamonUnch/AltSnap) - Window snapping with keyboard shortcuts. ![oss]
* [Komorebi](https://lgug2z.github.io/komorebi/) - Tiles windows dynamically. [![Open-Source Software][oss]](https://github.com/LGUG2Z/komorebi)
* **[GlazeWM](https://github.com/glzr-io/glazewm)** — Rust-based tiling window manager.
* [FancyWM](https://github.com/FancyWM/fancywm) - Dynamic tiling window manager.

### Bars
| Name | Description |
|---|---|
| [YASB](https://github.com/amnweb/yasb) | A status bar for windows |

## Terminal
- [Windows Terminal](https://github.com/microsoft/terminal): the new terminal.

```
- [not an entry](https://example.org/in-a-code-block)
```

## Contributing
- [Guide](https://example.org/guide) - how to help

[oss]: https://img.shields.io/badge/oss-yes-green
"""


def test_parse_list():
    entries = pj.parse_list(AWESOME)
    by = {e.name: e for e in entries}
    assert list(by) == ["AltSnap", "Komorebi", "GlazeWM", "FancyWM", "YASB", "Windows Terminal"]
    assert by["AltSnap"].description == "Window snapping with keyboard shortcuts."
    # the badge after the description names the repository; the homepage is the link
    assert by["Komorebi"].repo == "https://github.com/LGUG2Z/komorebi"
    assert by["Komorebi"].url == "https://lgug2z.github.io/komorebi/"
    assert by["Komorebi"].description == "Tiles windows dynamically."
    assert by["GlazeWM"].description == "Rust-based tiling window manager."
    assert by["YASB"].section == "Window Management > Bars" and by["YASB"].description == "A status bar for windows"
    assert by["Windows Terminal"].section == "Terminal" and by["Windows Terminal"].description == "the new terminal."


def test_list_matches_uses_section_and_list_context():
    weights = pj.weights_of("tiling window manager windows", None)
    entries = pj.parse_list(AWESOME)
    kept = {e.name for e, _ in pj.list_matches(entries, weights, "awesome-windows tools and apps for Windows 10/11")}
    assert {"Komorebi", "GlazeWM", "FancyWM", "AltSnap", "YASB"} <= kept
    assert "Windows Terminal" not in kept
    # a list whose own description holds the whole query does not make every entry a match
    loose = [pj.Entry("Tools", "Rofi", "https://github.com/davatorium/rofi", "https://github.com/davatorium/rofi", "a launcher")]
    assert pj.list_matches(loose, weights, "a tiling window manager desktop for windows") == []


@pytest.mark.parametrize("facts, want", [
    ({"name": "0PandaDEV/awesome-windows", "topics": ["awesome", "awesome-list"], "description": ""}, True),
    ({"name": "sindresorhus/awesome-nodejs", "topics": ["awesome"], "description": "Delightful Node.js packages"}, True),
    ({"name": "x/awesome-mcp-servers", "topics": [], "description": "A curated list of MCP servers"}, True),
    ({"name": "punkpeye/awesome-mcp-servers", "topics": ["ai", "mcp"], "description": "A collection of MCP servers."}, True),
    # the awesome window manager's configurations are no lists
    ({"name": "shshwtsrkr/awesome-window-manager", "topics": [], "description": "A minimal Awesome dynamic tiling window manager configuration"}, False),
    ({"name": "milind-j-gh/AwesomeWM-Config", "topics": ["awesome"], "description": "my config"}, False),
])
def test_is_list(facts, want):
    assert pj._is_list(facts) is want


def test_neighbours_of_the_seed():
    seed = pj._seed_of({"name": "glzr-io/glazewm", "url": "https://github.com/glzr-io/glazewm", "description": "",
                        "stars": 1, "forks": 0, "updated": "", "language": "", "license": "", "topics": [],
                        "homepage": "", "archived": False})
    sections = pj._neighbours(pj.parse_list(AWESOME), seed)
    assert list(sections) == ["Window Management"]
    assert [e["name"] for e in sections["Window Management"]] == ["AltSnap", "Komorebi", "FancyWM"]


ALT_SOFTWARE = """<html><head><title>GlazeWM Alternatives</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"ItemList","name":"GlazeWM Alternatives",
"itemListElement":[{"@type":"ListItem","position":1,"url":"https://alternativeto.net/software/hyprland/about/","name":"Hyprland"},
{"@type":"ListItem","position":2,"url":"https://alternativeto.net/software/komorebi----/about/","name":"Komorebi Window Manager"}]}</script>
</head><body>
<a href="/software/aliasvault/about/">AliasVault ad</a>
<li data-testid="item-hyprland"><article><a title="Learn more about Hyprland" href="/software/hyprland/about/">x</a>
<p>A dynamic tiling Wayland compositor that does not sacrifice on its looks.</p></article></li>
<li data-testid="item-komorebi----"><article><a title="Learn more about Komorebi Window Manager" href="/software/komorebi----/about/">x</a>
<p>Tiling window manager for Windows written in Rust.</p></article></li>
</body></html>"""


ALT_SEARCH = """<html><body><a href="/software/aliasvault/about/">AliasVault</a>
<li data-testid="item-komorebi----"><article><a title="Learn more about Komorebi Window Manager" href="/software/komorebi----/about/">k</a>
<p>Tiling window manager for Windows written in Rust.</p></article></li>
<li data-testid="item-glazewm"><article><a title="Learn more about GlazeWM" href="/software/glazewm/about/">g</a>
<p>GlazeWM is a tiling window manager for Windows inspired by i3.</p></article></li></body></html>"""


def test_alternativeto_items():
    items = pj.alternativeto_items(ALT_SOFTWARE)
    assert [(n, s) for n, s, _ in items] == [("Hyprland", "hyprland"), ("Komorebi Window Manager", "komorebi----")]
    assert items[1][2].startswith("Tiling window manager for Windows")
    # a search page has no item list: its cards, and the ad outside them is left out
    assert [s for _, s, _ in pj.alternativeto_items(ALT_SEARCH)] == ["komorebi----", "glazewm"]


PYPI_CHALLENGE = """<!DOCTYPE html><html lang="en"><head><title>Client Challenge</title>
<link href="/_fs-ch-1T1wmsGaOgGaSxcX/assets/styles.css" rel="stylesheet" /></head>
<body><noscript>JavaScript is disabled in your browser.</noscript></body></html>"""


PYPI_RESULTS = """<html><body><ul>
<li><a class="package-snippet" href="/project/qtile/"><h3><span class="package-snippet__name">qtile</span>
<span class="package-snippet__version">0.33.0</span></h3><p class="package-snippet__description">A pure-Python tiling window manager.</p></a></li>
<li><a class="package-snippet" href="/project/pywinwm/"><h3><span class="package-snippet__name">pywinwm</span></h3></a></li>
</ul></body></html>"""


def test_pypi_results():
    assert pj.pypi_results(PYPI_CHALLENGE) is None
    assert pj.pypi_results(PYPI_RESULTS) == ["qtile", "pywinwm"]
    assert pj.pypi_results("<html><p>There were no results for 'zzz'</p></html>") == []


def test_pypi_facts():
    data = {"info": {"name": "qtile", "summary": "A pure-Python tiling window manager.", "license": None,
                     "license_expression": "MIT", "keywords": "wm, tiling",
                     "project_urls": {"Homepage": "https://qtile.org", "Code": "https://github.com/qtile/qtile/",
                                      "Documentation": "https://docs.qtile.org/"}},
            "urls": [{"upload_time": "2026-09-20T09:44:35"}, {"upload_time": "2026-09-20T09:40:00"}]}
    f = pj.pypi_facts(data)
    assert f["repo"] == "https://github.com/qtile/qtile" and f["license"] == "MIT"
    assert f["updated"] == "2026-09-20" and f["homepage"] == "https://qtile.org" and f["keywords"] == ["wm", "tiling"]
    # a license given only as a classifier
    data["info"].update(license_expression=None, classifiers=["License :: OSI Approved :: BSD License"])
    assert pj.pypi_facts(data)["license"] == "BSD License"


@pytest.mark.parametrize("title, want", [
    ("Show HN: Komorebi – A tiling window manager for Windows 10/11 written in Rust",
     ("Komorebi", "A tiling window manager for Windows 10/11 written in Rust")),
    ("Show HN: HyprMac: Keyboard-driven tiling window manager for macOS", ("HyprMac", "Keyboard-driven tiling window manager for macOS")),
    ("Show HN: Oxbow, a dynamic tiling window manager", ("Oxbow", "a dynamic tiling window manager")),
    ("Show HN: A Native Tiling Window Manager for Windows 10, Inspired by I3wm",
     ("", "A Native Tiling Window Manager for Windows 10, Inspired by I3wm")),
])
def test_show_hn_name(title, want):
    assert pj.show_hn_name(title) == want


def test_snippet_facts():
    f = pj.snippet_facts("A tiling WM · ★1,234 · topics: wm, tiling · active 2026-01-02")
    assert (f["description"], f["stars"], f["topics"], f["updated"]) == ("A tiling WM", 1234, ["wm", "tiling"], "2026-01-02")
    f = pj.snippet_facts("a forgejo wm · ★12 · Rust · updated 2025-05-05")
    assert (f["stars"], f["language"], f["updated"]) == (12, "Rust", "2025-05-05")
    assert pj.snippet_facts("")["stars"] is None


def test_repo_links():
    text = ("try https://github.com/LGUG2Z/komorebi). or [glaze](https://github.com/glzr-io/glazewm/releases) and "
            "again https://github.com/lgug2z/komorebi")
    assert pj.repo_links(text) == [("https://github.com/LGUG2Z/komorebi", 2), ("https://github.com/glzr-io/glazewm", 1)]


# -- the plan ---------------------------------------------------------------------------

def test_inputs():
    assert pj.script_lang("电子书阅读器 开源") == "zh" and pj.script_lang("тайлинг") == "ru"
    assert pj.script_lang("タイル") == "ja" and pj.script_lang("tiling wm") == "en"
    assert pj.split_qualifiers("tiling wm language:rust stars:>100") == ("tiling wm", ["language:rust", "stars:>100"])
    assert pj.texts_of("ebook reader", ["zh", "en"]) == [("en", "ebook reader"), ("zh", "ebook reader")]
    assert pj.texts_of("ebook reader", {"zh": "电子书 阅读器"}) == [("en", "ebook reader"), ("zh", "电子书 阅读器")]
    sources, named, unknown = pj.pick_sources(["packages", "hn", "gitee", "nonsense"])
    assert sources == {"npm", "crates", "pypi", "showhn", "gitee"} and named == {"showhn", "gitee"} and unknown == ["nonsense"]
    assert pj.pick_sources(None)[0] == set(pj.SOURCES)
    assert pj.awesome_queries(["tiling", "window", "manager", "windows"]) == ["awesome tiling window manager", "awesome windows"]
    # the narrow ecosystem word, not the broad one
    assert pj.awesome_queries(["multilingual", "web", "search", "mcp", "server"])[1] == "awesome mcp"
    assert pj.looser("multilingual web search mcp server") == "web search mcp server" and pj.looser("tiling wm") == ""
    assert pj.core_text("电子书阅读器 开源") == "电子书阅读器" and pj.core_text("the best open source ebook reader") == "ebook reader"
    assert pj.core_text("open source") == "open source"
    assert pj.ordered_words("GlazeWM is a tiling window manager for macOS and Windows inspired by i3wm.", {"glazewm"}) == \
        ["tiling", "window", "manager", "macos", "windows", "i3wm"]


def test_weights_from_seed():
    seed = pj._seed_of({"name": "glzr-io/glazewm", "url": "https://github.com/glzr-io/glazewm",
                        "description": "GlazeWM is a tiling window manager for macOS and Windows inspired by i3wm.",
                        "stars": 13037, "forks": 452, "updated": "2026-06-20", "language": "Rust", "license": "GPL-3.0",
                        "topics": ["i3wm", "macos", "rust", "tiling-window-manager", "window-manager", "windows"],
                        "homepage": "", "archived": False})
    w = pj.weights_of("", seed)
    assert w["tiling"] == 1.0 and w["i3wm"] == 0.7 and w["rust"] == 0.3 and "glazewm" not in w
    # its two platforms are one group: one of them is enough
    assert w[("macos", "windows")] == 1.0 and "windows" not in w and "macos" not in w
    assert pj._specific_topics(seed) == (["tiling-window-manager", "window-manager", "i3wm"], ["macos", "windows"])
    fancywm = pj.words_of("FancyWM/fancywm", "FancyWM - Dynamic Tiling Window Manager for Windows", ["windows-10"])
    yabai = pj.words_of("asmvik/yabai", "A tiling window manager for macOS", [])
    assert pj.relevance(w, fancywm) == pytest.approx(pj.relevance(w, yabai)) == pytest.approx(4 / 5)
    i3 = pj.words_of("i3/i3", "A tiling window manager for X11", ["i3wm", "tiling-window-manager"])
    assert pj.relevance(w, i3) == pytest.approx(3.7 / 5)
    assert [pj.keyword_label(k) for k in w][-1] == "macos|windows"


# -- rank ---------------------------------------------------------------------------------

def _m(name, stars, description, topics=(), updated="2026-10-01", sources=("github",)):
    return pj.Merged(key=name.lower(), name=name, url=f"https://github.com/{name}", description=description, stars=stars,
                     updated=updated, topics=list(topics), sources=list(sources), facts=True)


def test_rank_prefers_every_word_over_stars():
    weights = pj.weights_of("tiling window manager windows", None)
    komorebi = _m("LGUG2Z/komorebi", 15407, "A tiling window manager for Windows")
    fancywm = _m("FancyWM/fancywm", 1257, "FancyWM - Dynamic Tiling Window Manager for Windows", ["windows-10"])
    yabai = _m("asmvik/yabai", 29861, "A tiling window manager for macOS based on binary space partitioning")
    i3 = _m("i3/i3", 10626, "A tiling window manager for X11", ["tiling-window-manager"])
    old = _m("fuhsjr00/bug.n", 3433, "Tiling Window Manager for Windows", updated="2023-01-05")
    ranked = sorted([yabai, i3, old, fancywm, komorebi], key=lambda m: -pj.score(m, weights))
    assert [m.name for m in ranked[:2]] == ["LGUG2Z/komorebi", "FancyWM/fancywm"]
    assert ranked.index(yabai) > ranked.index(fancywm) and ranked.index(i3) > ranked.index(fancywm)
    # a platform is matched exactly: "window" is no "windows"
    assert pj.relevance(weights, pj.words_of(yabai.name, yabai.description, [])) == pytest.approx(0.75)
    assert pj.relevance(weights, pj.words_of("x/y", "tiling window manager for win32", [])) == 1.0


def test_relevance_of_a_cjk_query():
    weights = pj.weights_of("电子书阅读器 开源", None)
    assert "开源" not in weights and "阅读" in weights
    assert pj.relevance(weights, pj.words_of("x/koodo-reader", "A modern ebook manager and reader", [])) is None
    assert pj.relevance(weights, pj.words_of("x/y", "一款开源的电子书阅读器", [])) == 1.0


def test_each_project_is_judged_in_its_own_language():
    profiles = [pj.weights_of("电子书阅读器 开源", None), pj.weights_of("open source ebook reader", None)]
    english = pj.words_of("readest/readest", "Readest is a modern, feature-rich ebook reader", [])
    chinese = pj.words_of("x/y", "一款开源的电子书阅读器", [])
    assert pj.fit(profiles, english) == 1.0 and pj.fit(profiles, chinese) == 1.0
    assert pj.fit(profiles[:1], english) is None
    assert set(pj.union(profiles)) == set(profiles[0]) | set(profiles[1])


def test_graphql_lookup_signed_in(monkeypatch):
    sent = {}

    async def http(run, url, *, params=None, headers=None, method="GET", json_body=None, document=False, check=False):
        sent.update(url=url, method=method, query=json_body["query"], headers=headers)
        return Resp(200, url=url, data={"data": {
            "r0": {"nameWithOwner": "LGUG2Z/komorebi", "url": "https://github.com/LGUG2Z/komorebi", "description": "A tiling wm",
                   "stargazerCount": 15407, "forkCount": 500, "pushedAt": "2026-11-15T00:00:00Z", "isArchived": False,
                   "isFork": False, "isPrivate": False, "visibility": "PUBLIC", "homepageUrl": "",
                   "primaryLanguage": {"name": "Rust"}, "licenseInfo": {"spdxId": "NOASSERTION"},
                   "repositoryTopics": {"nodes": [{"topic": {"name": "tiling-window-manager"}}]}},
            "r1": None}, "errors": [{"type": "NOT_FOUND", "path": ["r1"]}]})

    async def headers(cfg, accept="application/vnd.github+json"):
        return {"Accept": accept, "Authorization": "Bearer t"}

    monkeypatch.setattr(pj, "_http", http)
    monkeypatch.setattr(pj.github, "headers", headers)
    run = pj._Run(fake_rt())
    run.login = "t"
    merged = pj.merge([pj.Cand(name="a", url="https://github.com/lgug2z/komorebi", source="awesome list", why="x"),
                       pj.Cand(name="b", url="https://github.com/a/gone", source="awesome list", why="y")])
    found = asyncio.run(pj._gh_graphql(run, list(merged.values())))
    assert sent["method"] == "POST" and sent["url"] == "https://api.github.com/graphql"
    assert 'r0: repository(owner: "lgug2z", name: "komorebi")' in sent["query"]
    f = found["https://github.com/lgug2z/komorebi"]
    assert f["public"] and "visibility" in sent["query"] and "isPrivate" in sent["query"]
    assert (f["stars"], f["language"], f["license"], f["topics"]) == (15407, "Rust", "other", ["tiling-window-manager"])
    assert "https://github.com/a/gone" not in found


@pytest.mark.parametrize("repo, answer, want", [
    ("https://gitlab.com/group/sub/proj", {"path_with_namespace": "group/sub/proj", "web_url": "https://gitlab.com/group/sub/proj",
                                           "star_count": 42, "forks_count": 3, "last_activity_at": "2026-02-02T00:00:00Z",
                                           "topics": ["wm"]}, (42, "2026-02-02", ["wm"])),
    ("https://codeberg.org/o/r", {"full_name": "o/r", "html_url": "https://codeberg.org/o/r", "stars_count": 7, "forks_count": 1,
                                  "updated_at": "2026-03-03T00:00:00Z", "language": "Go", "topics": []}, (7, "2026-03-03", [])),
    ("https://gitee.com/o/r", {"full_name": "o/r", "html_url": "https://gitee.com/o/r", "stargazers_count": 9, "forks_count": 2,
                               "pushed_at": "2026-04-04T00:00:00+08:00", "language": "Java", "license": "MIT"}, (9, "2026-04-04", [])),
])
def test_other_code_hosts(monkeypatch, repo, answer, want):
    asked = []

    async def http(run, url, **kw):
        asked.append(url)
        return Resp(200, url=url, data=answer)

    monkeypatch.setattr(pj, "_http", http)
    f = asyncio.run(pj._other_repo(pj._Run(fake_rt()), repo))
    assert (f["stars"], f["updated"], f["topics"]) == want and f["url"] == repo
    if "gitlab" in repo:
        assert asked == ["https://gitlab.com/api/v4/projects/group%2Fsub%2Fproj"]


def test_a_batch_of_vanished_repositories(monkeypatch):
    async def api(http, engine, path, params, **kw):
        raise pj.QueryError("github: Validation Failed")
    monkeypatch.setattr(pj.github, "api", api)
    run = pj._Run(fake_rt())
    gone = pj.merge([pj.Cand(name="a/gone", url="https://github.com/a/gone", source="awesome list", why="x")])
    assert asyncio.run(pj._gh_batch(run, list(gone.values()))) == {}
    assert "none of them can be searched" in run.ran[-1] and not run.failed


def test_merge_joins_mentions():
    cands = [
        pj.Cand(name="FancyWM", url="https://www.microsoft.com/p/fancywm", source="show hn", why="show hn post", names=["FancyWM"]),
        pj.Cand(name="FancyWM/fancywm", url="https://github.com/FancyWM/fancywm", source="github", why="github search",
                stars=1257, updated="2026-09-21", facts=True),
        pj.Cand(name="Komorebi Window Manager", url="https://alternativeto.net/software/komorebi----/about/",
                source="alternativeto", why="alternative #2", names=["Komorebi Window Manager", "komorebi"]),
        pj.Cand(name="LGUG2Z/komorebi", url="https://github.com/lgug2z/komorebi", source="awesome list", why="listed",
                description="Tiles windows dynamically."),
        pj.Cand(name="LGUG2Z/komorebi", url="https://github.com/LGUG2Z/komorebi/releases", source="github", why="github",
                description="A tiling window manager for Windows", stars=15407, facts=True),
    ]
    merged = pj.merge(cands)
    assert len(merged) == 4  # the two komorebi repository urls are one
    assert pj.merge_names(merged) == 2
    by = {m.url: m for m in merged.values()}
    k = by["https://github.com/LGUG2Z/komorebi"]
    assert k.stars == 15407 and k.description == "A tiling window manager for Windows"
    assert set(k.sources) == {"awesome list", "github", "alternativeto"}
    assert "https://alternativeto.net/software/komorebi----/about/" in k.links
    assert set(by["https://github.com/FancyWM/fancywm"].sources) == {"show hn", "github"}


def test_never_raises(monkeypatch):
    async def boom(*a, **kw):
        raise RuntimeError("bug")
    monkeypatch.setattr(pj, "_find", boom)
    reply = asyncio.run(pj.find_projects(fake_rt(), "x"))
    assert "internal RuntimeError: bug" in reply.error


def test_nothing_to_search():
    assert "nothing to search" in asyncio.run(pj.find_projects(fake_rt(), "  ")).error
    reply = asyncio.run(pj.find_projects(fake_rt(), "x", kinds=["nonsense"]))
    assert "no source left" in reply.error and "nonsense" in reply.notes[0]


def test_gh_check_rate_limit():
    with pytest.raises(net.RateLimited) as e:
        pj._gh_check(Resp(403, headers={"x-ratelimit-remaining": "0", "retry-after": "42"}), False)
    assert e.value.retry_after == 42 and "anonymous" in str(e.value)
    with pytest.raises(net.RateLimited):
        pj._gh_check(Resp(403), True)
    pj._gh_check(Resp(200), True)


async def _vet_without_dns(url):
    """net.vet_url without a lookup: an address is judged for real, a name
    stands for a public address."""
    net.check_scheme(url)
    host = urlsplit(url).hostname
    try:
        net.vet_ip(url, host)
    except ValueError:
        return host, 443, [PUBLIC_IP]
    return host, 443, [host]


def _scripted_http(monkeypatch, tmp_path, answer):
    """a real net.Http whose projects session answers each hop with
    answer(url); (the http, the (url, headers) of every hop sent). the hops
    are net's own: vetted, pinned, followed by net.Http._follow."""
    monkeypatch.setattr(net, "vet_url", _vet_without_dns)
    http, sent = net.Http(config(), QuietBreakers(), tmp_path), []

    async def request(method, url, headers=None, **kw):
        sent.append((url, dict(headers or {})))
        resp = answer(url)
        resp.primary_ip = PUBLIC_IP
        return resp

    http.session(pj.SESSION).request = request
    return http, sent


def test_http_has_every_hop_vetted_and_keeps_the_login_home(monkeypatch, tmp_path):
    def answer(url):
        if url == "https://api.github.com/x":
            return Resp(301, url=url, headers={"location": "https://cdn.example.org/y"})
        return Resp(302, url=url, headers={"location": "http://127.0.0.1/admin"})

    http, sent = _scripted_http(monkeypatch, tmp_path, answer)
    run = pj._Run(SimpleNamespace(http=http))
    with pytest.raises(net.UnsafeUrl, match="loopback"):
        asyncio.run(pj._http(run, "https://api.github.com/x", headers={"Authorization": "Bearer t"}))
    # the hop into this machine is refused before it goes out
    assert [u for u, _ in sent] == ["https://api.github.com/x", "https://cdn.example.org/y"]
    assert sent[0][1]["Authorization"] == "Bearer t" and "Authorization" not in sent[1][1]


# -- whole runs against fake sources ----------------------------------------------------------

def _repo(full, stars, desc, topics=(), pushed="2026-10-01T00:00:00Z", lang="Rust", lic="MIT", homepage=""):
    return {"full_name": full, "html_url": f"https://github.com/{full}", "description": desc, "stargazers_count": stars,
            "forks_count": stars // 20, "pushed_at": pushed, "language": lang,
            "license": {"spdx_id": lic} if lic else None, "topics": list(topics), "homepage": homepage,
            "archived": False, "fork": False, "default_branch": "main", "private": False, "visibility": "public"}


REPOS = {r["full_name"].lower(): r for r in [
    _repo("LGUG2Z/komorebi", 15407, "A tiling window manager for Windows", ["rust", "tiling-window-manager"],
          homepage="https://lgug2z.github.io/komorebi/"),
    _repo("glzr-io/glazewm", 13037, "GlazeWM is a tiling window manager for macOS and Windows inspired by i3wm.",
          ["i3wm", "macos", "rust", "tiling-window-manager", "window-manager", "windows"], pushed="2026-06-20T06:02:04Z",
          lic="GPL-3.0"),
    _repo("asmvik/yabai", 29861, "A tiling window manager for macOS based on binary space partitioning", lang="C"),
    _repo("FancyWM/fancywm", 1257, "FancyWM - Dynamic Tiling Window Manager for Windows",
          ["tiling-window-manager", "windows-10"], lang="C#", lic="NOASSERTION"),
    _repo("workspacer/workspacer", 1795, "a tiling window manager for Windows", ["tiling-window-manager", "windows"],
          pushed="2025-06-15T00:00:00Z", lang="C#"),
    _repo("i3/i3", 10626, "A tiling window manager for X11", ["i3", "tiling-window-manager"], lang="C", lic="BSD-3-Clause"),
    _repo("RamonUnch/AltSnap", 3100, "Maximize, move and resize windows using Alt + Mouse", lang="C"),
    _repo("amnweb/yasb", 5823, "A highly configurable Windows status bar", ["windows"], lang="Python"),
    _repo("0PandaDEV/awesome-windows", 3206, "An awesome & curated list of tools and apps for Windows 10/11.",
          ["awesome", "awesome-list", "windows"], lang=None, lic=None),
    _repo("hyprwm/Hyprland", 40772, "Hyprland is an independent, highly customizable, dynamic tiling Wayland compositor",
          ["compositor", "wayland"], lang="C++", lic="BSD-3-Clause"),
    _repo("FuelLabs/sway", 61325, "Empowering everyone to build reliable and efficient smart contracts.", ["compiler"]),
]}


GLAZE_README = """# GlazeWM

GlazeWM lets you easily organize windows.

## Similar projects
- [komorebi](https://github.com/LGUG2Z/komorebi) - tiling for windows, written in rust
"""


def _github_api(calls):
    async def api(http, engine, path, params, **kw):
        q = params["q"]
        calls.append(q)
        if q.startswith("repo:"):
            wanted = [part.split(":", 1)[1].lower() for part in q.split()]
            return {"total_count": len(wanted), "items": [REPOS[w] for w in wanted if w in REPOS]}
        if q.endswith(" in:name"):
            names = q.removesuffix(" in:name").split(" OR ")
            items = [r for r in sorted(REPOS.values(), key=lambda r: -r["stargazers_count"])
                     if r["full_name"].split("/")[1].lower() in names]
            return {"total_count": len(items), "items": items}
        if q.startswith("awesome"):
            # a list that only mentions windows, more starred than the one named after it
            apis = _repo("TonnyL/Awesome_APIs", 13224, "A collection of APIs for windows and the web", ["awesome-list"], lang=None)
            return {"total_count": 2, "items": [apis, REPOS["0pandadev/awesome-windows"]]}
        if q.startswith("topic:"):
            items = [REPOS[k] for k in ("lgug2z/komorebi", "i3/i3", "fancywm/fancywm", "workspacer/workspacer")]
            return {"total_count": len(items), "items": items}
        if q.endswith("alternative"):
            return {"total_count": 0, "items": []}
        order = ["asmvik/yabai", "lgug2z/komorebi", "glzr-io/glazewm", "i3/i3", "workspacer/workspacer", "fancywm/fancywm"]
        return {"total_count": 1571, "items": [REPOS[k] for k in order]}
    return api


def _http_fake(calls):
    async def http(run, url, *, params=None, headers=None, method="GET", json_body=None, document=False, check=False):
        calls.append(url)
        if url == "https://pypi.org/search/":
            return Resp(200, PYPI_CHALLENGE, url)
        if url == "https://pypi.org/pypi/qtile/json":
            return Resp(200, url=url, data={"info": {"name": "qtile", "summary": "A pure-Python tiling window manager.",
                                                     "license_expression": "MIT",
                                                     "project_urls": {"Code": "https://github.com/qtile/qtile"}},
                                            "urls": [{"upload_time": "2026-09-20T09:44:35"}]})
        if url == "https://hn.algolia.com/api/v1/search":
            return Resp(200, url=url, data={"hits": [
                {"title": "Show HN: FancyWM – Dynamic Tiling WM for Windows, Inspired by I3wm, FancyZones",
                 "url": "https://www.microsoft.com/en-gb/p/fancywm/9p1741lkhqs9", "objectID": "1", "points": 20,
                 "created_at": "2022-01-04T00:00:00Z"},
                {"title": "Show HN: Komorebi – A tiling window manager for Windows 10/11 written in Rust",
                 "url": "https://github.com/LGUG2Z/komorebi", "objectID": "2", "points": 229, "created_at": "2022-10-11T00:00:00Z"}]})
        if url == "https://registry.npmjs.org/-/v1/search":
            return Resp(200, url=url, data={"objects": [{"package": {
                "name": "tiling-wm-js", "description": "tiling window manager widgets", "date": "2024-01-01T00:00:00Z",
                "links": {"npm": "https://www.npmjs.com/package/tiling-wm-js", "repository": "git+https://github.com/x/tiling-wm-js.git"}}}]})
        if url == "https://crates.io/api/v1/crates":
            assert not (headers or {}).get("User-Agent")  # crates.io answers the browser fingerprint, refuses plain clients
            return Resp(200, url=url, data={"crates": [{"name": "komorebi-client", "description": "komorebi's client",
                                                        "repository": "https://github.com/LGUG2Z/komorebi",
                                                        "updated_at": "2026-11-01T00:00:00Z"}]})
        if url == "https://raw.githubusercontent.com/0PandaDEV/awesome-windows/main/README.md":
            return Resp(200, AWESOME, url)
        if url == "https://raw.githubusercontent.com/glzr-io/glazewm/main/README.md":
            return Resp(200, GLAZE_README, url)
        if url.startswith("https://alternativeto.net/browse/search/"):
            return Resp(200, ALT_SEARCH + " " * 3000, url)
        if url == "https://alternativeto.net/software/glazewm/":
            return Resp(200, ALT_SOFTWARE + " " * 3000, url)
        if url == "https://awesome.ecosyste.ms/api/v1/projects/lookup":
            assert params == {"url": "https://github.com/glzr-io/glazewm"}
            # ecosyste.ms refuses browsers with http 402: a plain client agent, without the tool's name
            assert headers == {"User-Agent": "curl/8.11.1"}
            return Resp(200, url=url, data={"id": 13573829})
        if url == "https://awesome.ecosyste.ms/api/v1/projects/13573829/lists":
            return Resp(200, url=url, data=[{"name": "awesome-windows", "url": "https://github.com/0pandadev/awesome-windows",
                                             "description": "An awesome list", "readme": AWESOME,
                                             "repository": {"full_name": "0PandaDEV/awesome-windows", "stargazers_count": 3206}}])
        return Resp(404, url=url)
    return http


def _search_fake(calls):
    async def search(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None, **kw):
        calls.append((query, lang, tuple(engines_arg or ()), tuple(sites or ())))
        if sites == ["pypi.org"]:
            hits = [Hit(title="qtile · PyPI", url="https://pypi.org/project/qtile/", engines=["duckduckgo"])]
            return SearchReply(query=query, lang="en", region="", results=hits, summary="1 results from duckduckgo",
                               engines=[EngineStatus(engine="duckduckgo", ok=True, count=1)])
        if sites == ["reddit.com"]:
            hits = [Hit(title="Best tiling WM for Windows?", url="https://www.reddit.com/r/windows/comments/abc/best/",
                        engines=["startpage"])]
            return SearchReply(query=query, lang="en", region="", results=hits, summary="1 results from startpage",
                               engines=[EngineStatus(engine="startpage", ok=True, count=1),
                                        EngineStatus(engine="duckduckgo", ok=False, count=0, note="rate limited")])
        hits = [Hit(title="someone/tilewm", url="https://gitlab.com/someone/tilewm", engines=["gitlab"],
                    snippet="A tiling window manager for Windows · ★42 · active 2026-02-02")]
        statuses = [EngineStatus(engine=e, ok=True, count=1 if e == "gitlab" else 0) for e in engines_arg or ()]
        return SearchReply(query=query, lang=lang or "en", region="", results=hits, engines=statuses, summary="1 results")
    return search


async def _fetch_many(rt, requests, concurrency=3):
    text = ("I moved from https://github.com/LGUG2Z/komorebi to glazewm, and workspacer is dead. "
            "see also https://github.com/amnweb/yasb for a bar")
    return [FetchReply(url=r.url, text=text, chars_total=len(text), offset=0, chars_returned=len(text), truncated=False)
            for r in requests]


@pytest.fixture
def fakes(monkeypatch):
    calls = {"github": [], "http": [], "search": []}

    async def no_token(cfg):
        return ""

    async def no_headers(cfg, accept="application/vnd.github+json"):
        return {"Accept": accept}

    monkeypatch.setattr(pj.github, "api", _github_api(calls["github"]))
    monkeypatch.setattr(pj.github, "token", no_token)
    monkeypatch.setattr(pj.github, "headers", no_headers)
    monkeypatch.setattr(pj, "_http", _http_fake(calls["http"]))
    monkeypatch.setattr(pj.search_mod, "search", _search_fake(calls["search"]))
    monkeypatch.setattr(pj.fetch_mod, "fetch_many", _fetch_many)
    return calls


def test_github_answers_are_cached_under_the_login_they_were_asked_with(fakes, monkeypatch):
    rt = fake_rt()
    rt.config.GITHUB_AUTH = "gh"
    rt.http = SimpleNamespace(config=rt.config)
    public = pj.search_mod.with_limits(rt, GITHUB_AUTH="none")
    asked = []

    async def token(cfg):
        return "placeholder" if cfg.GITHUB_AUTH == "gh" else ""

    async def api(http, engine, path, params, *, anonymous=False):
        asked.append("public" if anonymous else "member")
        return {"items": [_repo("a/tool", 10, asked[-1])]}

    monkeypatch.setattr(pj.github, "token", token)
    monkeypatch.setattr(pj.github, "api", api)
    member = asyncio.run(pj.find_projects(rt, "tool", kinds=["github"]))
    assert not member.cached and member.projects[0].description == "member"
    signed = asyncio.run(pj.find_projects(rt, "tool", kinds=["github"]))
    assert signed.cached and signed.projects[0].description == "member"
    anon = asyncio.run(pj.find_projects(public, "tool", kinds=["github"]))
    assert not anon.cached and anon.projects[0].description == "public"
    assert asyncio.run(pj.find_projects(public, "tool", kinds=["github"])).cached
    run = pj._Run(rt)
    run.login = "placeholder"
    assert asyncio.run(pj.gh_repo(run, "a/tool"))["description"] == "member"
    assert asyncio.run(pj.gh_repo(pj._Run(rt), "a/tool"))["description"] == "public"
    # the second find of each scope came from the cache
    assert asked == ["member", "member", "public", "public", "member", "public"]
    assert "member" not in str({k: v for k, v in rt.cache.data.items() if "member-v2-4097889236a2af26" not in k})


def test_github_answers_of_one_account_are_not_served_to_another(fakes, monkeypatch):
    # one "member-v1" scope for every login: after a gh account switch the old account's private repos came back
    rt = fake_rt()
    rt.config.GITHUB_AUTH = "gh"
    rt.http = SimpleNamespace(config=rt.config)
    login = {"value": "placeholder-a"}
    asked = []

    async def token(cfg):
        return login["value"]

    async def api(http, engine, path, params, *, anonymous=False):
        asked.append(login["value"])
        return {"items": [_repo("a/tool", 10, "asked as " + login["value"])]}

    monkeypatch.setattr(pj.github, "token", token)
    monkeypatch.setattr(pj.github, "api", api)
    first = asyncio.run(pj.find_projects(rt, "tool", kinds=["github"]))
    assert not first.cached and first.projects[0].description == "asked as placeholder-a"
    login["value"] = "placeholder-b"
    second = asyncio.run(pj.find_projects(rt, "tool", kinds=["github"]))
    assert not second.cached and second.projects[0].description == "asked as placeholder-b"
    login["value"] = "placeholder-a"
    assert asyncio.run(pj.find_projects(rt, "tool", kinds=["github"])).cached
    assert asked == ["placeholder-a", "placeholder-a", "placeholder-b", "placeholder-b"]
    run = pj._Run(rt)
    run.login = "placeholder-a"
    other = pj._Run(rt)
    other.login = "placeholder-b"
    assert pj._github_key(run, "x") == pj._github_key(run, "x") != pj._github_key(other, "x")
    assert pj._github_key(run, "x").endswith('"member-v2-d76428f6be8afb32"]')
    assert "placeholder" not in repr(list(rt.cache.data)) + pj._github_key(run, "x")


def test_project_search_and_enrichment_keep_the_login_of_the_reply_key(monkeypatch):
    rt = fake_rt()
    rt.config.GITHUB_AUTH = "gh"
    login = {"value": "placeholder-a"}
    monkeypatch.setattr(pj.github, "_token", login)
    sent = []

    async def lookup(key, ttl):
        login["value"] = "placeholder-b"
        return rt.cache.data.get(key)

    async def request(session, method, url, *, extra_headers, **kw):
        path = urlsplit(url).path
        if "npmjs.org" in url:
            return await _http_fake([])(None, url)
        sent.append((path, extra_headers.get("Authorization")))
        if path == "/search/repositories":
            return Resp(url=url, data={"items": []})
        if path == "/graphql":
            return Resp(url=url, data={"data": {"r0": None}})
        return Resp(url=url, data=_repo("x/tiling-wm-js", 10, "tiling"))

    monkeypatch.setattr(rt.cache, "get", lookup)
    rt.http = SimpleNamespace(config=rt.config, request=request)
    reply = asyncio.run(pj.find_projects(rt, "tiling", kinds=["github", "npm"]))
    assert reply.projects and reply.projects[0].stars == 10
    assert {path for path, _ in sent} == {"/search/repositories", "/graphql", "/repos/x/tiling-wm-js"}
    assert {auth for _, auth in sent} == {"Bearer placeholder-a"}
    assert asyncio.run(pj.github.token(rt.config)) == "placeholder-b"


@pytest.mark.parametrize("visibility", [{"private": True}, {"private": False, "visibility": "internal"}, {}])
def test_nonpublic_github_seed_stays_out_of_public_sources_and_their_caches(fakes, monkeypatch, visibility):
    rt = fake_rt()
    repo = {"full_name": "org/hidden", "html_url": "https://github.com/org/hidden", "description": "classified widgets",
            "topics": ["unlisted"], **visibility}
    monkeypatch.setitem(REPOS, "org/hidden", repo)

    async def token(cfg):
        return "placeholder"

    monkeypatch.setattr(pj.github, "token", token)
    reply = asyncio.run(pj.find_projects(rt, None, like="org/hidden"))
    assert reply.seed and reply.seed.description == "classified widgets"
    assert not fakes["http"] and not fakes["search"]
    assert any("public" in n for n in reply.notes)
    shared = [k for k in rt.cache.data if "member-" not in k]
    assert not any(word in repr(shared) for word in ("hidden", "classified", "unlisted"))

    asyncio.run(pj.find_projects(rt, "tiling", like="org/hidden", kinds=["npm", "reddit"]))
    assert pj._ck("npm", "tiling") in rt.cache.data
    assert [q[0] for q in fakes["search"]] == ["tiling"]


def test_bare_name_prefers_an_exact_public_match_to_a_more_starred_private_one(fakes, monkeypatch):
    monkeypatch.setitem(REPOS, "demo/i3", _repo("demo/i3", 99999, "classified") | {"private": True})
    reply = asyncio.run(pj.find_projects(fake_rt(), None, like="i3", kinds=["repos"]))
    assert reply.seed and reply.seed.name == "i3/i3"


async def _token_of_alice(cfg):
    return "token-of-alice"


def _sent(fakes):
    """every github query, url and web search the fakes were sent, as one string."""
    return repr(fakes)


def test_bare_name_whose_only_exact_match_is_private_goes_on_to_the_registries(fakes, monkeypatch):
    # signed in, the private exact match was seeded, _seed_repo refused it and the registries were never asked
    monkeypatch.setattr(pj.github, "token", _token_of_alice)
    monkeypatch.setitem(REPOS, "hidden-org/zzuniqtool", _repo("hidden-org/zzuniqtool", 5, "classified") | {"private": True})
    monkeypatch.setitem(REPOS, "pub/zzuniqtool-src", _repo("pub/zzuniqtool-src", 50, "a public widget toolkit"))
    fake = pj._http

    async def http(run, url, **kw):
        if url == "https://registry.npmjs.org/zzuniqtool/latest":
            return Resp(200, url=url, data={"repository": "git+https://github.com/pub/zzuniqtool-src.git"})
        return await fake(run, url, **kw)

    monkeypatch.setattr(pj, "_http", http)
    rt = fake_rt()
    reply = asyncio.run(pj.find_projects(rt, None, like="zzuniqtool", kinds=["repos"]))
    assert reply.seed and reply.seed.name == "pub/zzuniqtool-src", (reply.error, reply.notes)
    assert "https://pypi.org/pypi/zzuniqtool/json" in fakes["http"]
    # the private repository's name went nowhere after the name search that found it
    assert "hidden-org" not in _sent(fakes) + reply_json(reply)


def test_a_name_only_a_private_repository_holds_says_owner_repo_reaches_it(fakes, monkeypatch):
    # skipping the private match dropped the hint that owner/repo requests it directly (fix review 2026-12-17)
    monkeypatch.setattr(pj.github, "token", _token_of_alice)
    monkeypatch.setitem(REPOS, "hidden-org/zzlonetool", _repo("hidden-org/zzlonetool", 5, "classified") | {"private": True})
    reply = asyncio.run(pj.find_projects(fake_rt(), None, like="zzlonetool", kinds=["repos"]))
    assert not reply.seed and "given as owner/repo" in reply.error, (reply.error, reply.notes)
    assert "hidden-org" not in reply_json(reply)


def test_bare_name_without_an_exact_match_falls_back_to_a_public_one(fakes, monkeypatch):
    monkeypatch.setattr(pj.github, "token", _token_of_alice)
    real = pj.github.api

    async def api(http, engine, path, params, **kw):
        data = await real(http, engine, path, params, **kw)
        if params["q"] == "zzwidget in:name":
            return {"total_count": 2, "items": [_repo("hidden-org/zzwidget-pro", 900, "classified") | {"private": True},
                                                _repo("pub/zzwidget-lite", 10, "a public widget")]}
        return data

    monkeypatch.setattr(pj.github, "api", api)
    monkeypatch.setitem(REPOS, "pub/zzwidget-lite", _repo("pub/zzwidget-lite", 10, "a public widget"))
    reply = asyncio.run(pj.find_projects(fake_rt(), None, like="zzwidget", kinds=["repos"]))
    assert reply.seed and reply.seed.name == "pub/zzwidget-lite", (reply.error, reply.notes)
    assert "hidden-org" not in _sent(fakes) + reply_json(reply)


def test_private_repositories_from_seed_searches_stay_out(fakes, monkeypatch):
    # the seed's topic and "<name> alternative" searches are not the user's own words: public results only
    monkeypatch.setattr(pj.github, "token", _token_of_alice)
    real = pj.github.api

    async def api(http, engine, path, params, **kw):
        data = await real(http, engine, path, params, **kw)
        if params["q"] == "glazewm alternative":
            return {"total_count": 1, "items": [_repo("hidden-org/glaze-clone", 900, "a tiling window manager for windows",
                                                      ["tiling-window-manager"]) | {"private": True}]}
        return data

    monkeypatch.setattr(pj.github, "api", api)
    rt = fake_rt()
    reply = asyncio.run(pj.find_projects(rt, None, like="glzr-io/glazewm"))
    assert "glazewm alternative" in fakes["github"] and reply.projects
    assert "hidden-org" not in reply_json(reply) + _sent(fakes)
    assert "hidden-org" not in repr({k: v for k, v in rt.cache.data.items() if "member-" not in k})


def test_private_awesome_lists_are_not_read(fakes, monkeypatch):
    monkeypatch.setattr(pj.github, "token", _token_of_alice)
    real = pj.github.api

    async def api(http, engine, path, params, **kw):
        data = await real(http, engine, path, params, **kw)
        if params["q"].startswith("awesome"):
            # named after a word of the query and the most starred: it would be read first
            hidden = _repo("hidden-org/awesome-tiling", 90000, "a curated list", ["awesome-list"]) | {"private": True}
            data = {"total_count": data["total_count"] + 1, "items": [hidden, *data["items"]]}
        return data

    monkeypatch.setattr(pj.github, "api", api)
    rt = fake_rt()
    reply = asyncio.run(pj.find_projects(rt, "tiling window manager windows", kinds=["awesome"]))
    assert reply.lists == ["https://github.com/0PandaDEV/awesome-windows"], reply.notes
    assert "hidden-org" not in reply_json(reply) + _sent(fakes)


def test_names_are_not_resolved_to_a_private_namesake(fakes, monkeypatch):
    # alternativeto's "Hyprland" is looked up by name; the private namesake is more starred and on topic
    monkeypatch.setattr(pj.github, "token", _token_of_alice)
    monkeypatch.setitem(REPOS, "hidden-org/hyprland", _repo("hidden-org/Hyprland", 99999, "a tiling window manager and "
                                                            "wayland compositor", ["tiling-window-manager"]) | {"private": True})
    rt = fake_rt()
    reply = asyncio.run(pj.find_projects(rt, None, like="glzr-io/glazewm", kinds=["alternativeto"]))
    assert any(q.endswith(" in:name") and "hyprland" in q.lower() for q in fakes["github"]), fakes["github"]
    assert "hyprwm/Hyprland" in [p.name for p in reply.projects]
    assert "hidden-org" not in reply_json(reply) + _sent(fakes)


def test_external_links_cannot_select_private_github_metadata(fakes, monkeypatch):
    rt = fake_rt()
    rt.config.GITHUB_AUTH = "gh"
    monkeypatch.setitem(REPOS, "x/tiling-wm-js", _repo("x/tiling-wm-js", 19, "classified") | {"private": True})

    async def token(cfg):
        return "placeholder" if cfg.GITHUB_AUTH == "gh" else ""

    async def fetch(rt, url, *args, **kw):
        return FetchReply(url=url, text='<a href="https://github.com/x/tiling-wm-js">source</a>',
                          chars_total=51, offset=0, chars_returned=51, truncated=False)

    monkeypatch.setattr(pj.github, "token", token)
    monkeypatch.setattr(pj.fetch_mod, "fetch", fetch)
    linked = asyncio.run(pj.find_projects(rt, None, like="https://example.org/", kinds=["npm"]))
    assert linked.seed is None and "classified" not in reply_json(linked)
    package = asyncio.run(pj.find_projects(rt, "tiling", kinds=["npm"]))
    assert package.projects and "classified" not in reply_json(package)
    direct = asyncio.run(pj.find_projects(rt, None, like="x/tiling-wm-js", kinds=["npm"]))
    assert direct.seed.description == "classified"


def test_public_project_search_ignores_legacy_github_cache(fakes):
    rt = fake_rt()
    path = "lgug2z/komorebi"
    legacy = {"name": path, "url": "https://github.com/" + path, "topics": [], "description": "legacy"}
    rt.cache.data[pj._ck("ghrepo", path)] = legacy
    rt.cache.data[pj._ck("gh", f"repo:{path}", None, 5)] = {"items": [legacy], "total": 1}
    assert asyncio.run(pj.gh_repo(pj._Run(rt), path))["description"] != "legacy"
    assert fakes["github"] == [f"repo:{path}"]


def test_find_projects_for_a_query(fakes):
    rt = fake_rt()
    reply = asyncio.run(pj.find_projects(rt, "tiling window manager windows"))
    assert reply.error == "", reply.notes
    names = [p.name for p in reply.projects]
    assert set(names[:3]) == {"LGUG2Z/komorebi", "glzr-io/glazewm", "FancyWM/fancywm"}, names
    assert names.index("FancyWM/fancywm") < names.index("asmvik/yabai")
    k = reply.projects[names.index("LGUG2Z/komorebi")]
    assert {"github", "awesome list", "show hn", "alternativeto", "crates", "reddit"} <= set(k.sources)
    assert k.stars == 15407 and k.license == "MIT" and k.why
    # the show hn post that links the microsoft store joined the repository by its name
    f = reply.projects[names.index("FancyWM/fancywm")]
    assert "show hn" in f.sources and f.license == "other"
    # an awesome list is a list, not a project
    assert "0PandaDEV/awesome-windows" not in names
    assert reply.lists[0] == "https://github.com/0PandaDEV/awesome-windows"
    # altsnap came from the list without numbers: looked up in one repo: search
    assert reply.projects[names.index("RamonUnch/AltSnap")].stars == 3100
    assert any(q.startswith("repo:") and "repo:RamonUnch/AltSnap" in q for q in fakes["github"])
    # pypi's search is walled: the web engines' index of pypi.org, and the reason said
    assert any("client challenge" in n for n in reply.notes)
    assert "qtile/qtile" in names
    assert any(q[3] == ("pypi.org",) for q in fakes["search"])
    # the code engines are asked without github, which is asked directly
    assert any(q[2] == ("codeberg", "gitlab") for q in fakes["search"])
    assert "someone/tilewm" in names
    assert reply.queries_run and reply.keywords[:4] == ["manager", "tiling", "window", "windows"]
    again = asyncio.run(pj.find_projects(rt, "tiling window manager windows"))
    assert again.cached and [p.name for p in again.projects] == names


def test_find_projects_like_a_repository(fakes):
    rt = fake_rt()
    reply = asyncio.run(pj.find_projects(rt, None, like="glzr-io/glazewm"))
    assert reply.error == "", reply.notes
    assert reply.seed.name == "glzr-io/glazewm" and reply.seed.stars == 13037
    names = [p.name for p in reply.projects]
    assert "glzr-io/glazewm" not in names
    k = reply.projects[names.index("LGUG2Z/komorebi")]
    assert {"readme", "awesome list", "alternativeto"} <= set(k.sources)
    assert any("next to glazewm in 0PandaDEV/awesome-windows § Window Management" in w for w in k.why)
    # alternativeto's hyprland was tied to its repository by a name search; the
    # smart-contract sway would have been refused had it been asked for
    assert "hyprwm/Hyprland" in names
    gh = fakes["github"]
    assert gh[0] == "repo:glzr-io/glazewm"
    # a topic is asked with a star floor: the seed's own topics draw spam (TOPIC_MIN_STARS)
    assert "topic:tiling-window-manager stars:>=5" in gh and "topic:tiling-window-manager topic:macos stars:>=5" in gh
    assert "topic:tiling-window-manager topic:windows stars:>=5" in gh and "glazewm alternative" in gh
    # a rust project: its peers are looked for among crates, not npm or pypi packages
    hosts = {u.split("/")[2] for u in fakes["http"]}
    assert "crates.io" in hosts and "registry.npmjs.org" not in hosts and "pypi.org" not in hosts
    assert "tiling" in reply.keywords and "glazewm" not in reply.keywords


def test_cjk_query_asks_what_reads_it(fakes):
    reply = asyncio.run(pj.find_projects(fake_rt(), "电子书阅读器 开源"))
    # every term must match on github and gitee: "open source" is left out
    assert any(q == ("电子书阅读器", "zh", ("gitee",), ()) for q in fakes["search"])
    assert "电子书阅读器" in fakes["github"]
    assert any("no latin-script words" in n for n in reply.notes)
    assert not any("hn.algolia.com" in u for u in fakes["http"])


def test_a_failed_source_is_named_and_not_cached(fakes, monkeypatch):
    real = pj._http

    async def http(run, url, **kw):
        if "hn.algolia.com" in url:
            raise net.Unavailable("http 503 from hn.algolia.com")
        return await real(run, url, **kw)

    monkeypatch.setattr(pj, "_http", http)
    rt = fake_rt()
    reply = asyncio.run(pj.find_projects(rt, "tiling window manager windows", kinds=["repos", "hn"]))
    assert reply.projects and any(n.startswith("show hn: server error") for n in reply.notes)
    assert not any(k.startswith(REPLY_KEY) for k in rt.cache.data)
    assert any(k.startswith(f"projects|v{pj.DOC_VERSION}|") for k in rt.cache.data)  # the sources that answered are kept


def test_resolve_refuses_a_namesake(fakes):
    run = pj._Run(fake_rt())
    sway = pj.Cand(name="Sway", url="https://alternativeto.net/software/sway/about/", source="alternativeto",
                   why="alternative #3", description="i3-compatible Wayland compositor", names=["Sway", "sway"])
    merged = pj.merge([sway])
    asyncio.run(pj._resolve(run, merged, pj.weights_of("tiling window manager", None)))
    m = next(iter(merged.values()))
    # FuelLabs/sway shares no word with a compositor or a window manager
    assert m.url == "https://alternativeto.net/software/sway/about/"


# -- attack review 2026-11-24: one regression test per bug found ------------------------------

async def _no_headers(cfg, accept="application/vnd.github+json"):
    return {"Accept": accept}


# lines anyone can put into a readme. before: the heading took more than 20 s
# at 2,000 spaces (cubic backtracking), the others seconds at 32,000
# characters (quadratic); a regex holds the gil, so in a thread too it froze
# every tool call of the session
PATHOLOGICAL = {
    "heading of spaces": "# a" + " " * 1500 + "b",
    "many <": "- [x](https://e.org) " + "<" * 50000,
    "many ![": "- [x](https://e.org) " + "![" * 25000,
    "unclosed <a href>": "- " + '<a href="https://e.org/">x' * 2000,
    "<a without >": "- " + "<a x" * 12500,
}


@pytest.mark.parametrize("label", PATHOLOGICAL)
def test_the_markdown_patterns_do_not_backtrack(label):
    line = PATHOLOGICAL[label]
    t = time.perf_counter()
    pj._HEADING.match(line)
    pj._md_text(line)
    pj._line_links(line, {})
    pj.parse_list(line)
    assert time.perf_counter() - t < 1.0


def test_a_heading_keeps_a_hash_of_its_name():
    assert pj.parse_list("## C#\n- [Rider](https://jetbrains.com/rider) - an ide\n")[0].section == "C#"
    assert pj.parse_list("## Tools ##\n- [x](https://e.org) - y\n")[0].section == "Tools"


def test_parse_list_says_what_it_cut(monkeypatch):
    monkeypatch.setattr(pj, "LIST_ENTRIES_MAX", 3)
    notes = []
    text = "\n".join(f"- [e{i}](https://e.org/{i}) - d" for i in range(5)) + "\n- [long](https://e.org/" + "x" * 5000 + ")"
    entries = pj.parse_list(text, notes)
    assert len(entries) == 3 and any("LIST_ENTRIES_MAX" in n for n in notes) and any("LINE_MAX" in n for n in notes)
    # a long line no entry is read from (a block of contributors' avatars) is cut without a word
    notes = []
    pj.parse_list("<a href='https://e.org/'><img src='x'/></a> " * 200 + "\n- [x](https://e.org) - y\n", notes)
    assert notes == []


def test_the_seeds_readme_is_parsed_off_the_loop(monkeypatch):
    # on the loop, the readme of `like` was the one parse no thread protected
    seen = []
    real = asyncio.to_thread

    async def to_thread(fn, *a, **kw):
        seen.append(fn.__name__)
        return await real(fn, *a, **kw)
    monkeypatch.setattr(pj.asyncio, "to_thread", to_thread)
    seed = pj._seed_of(pj.gh_facts(REPOS["glzr-io/glazewm"]), readme=GLAZE_README)
    run = pj._Run(fake_rt())
    asyncio.run(pj._seed_readme_peers(run, seed))
    assert "parse_list" in seen and [c.name for c in run.found] == ["LGUG2Z/komorebi"]


def test_a_lone_surrogate_anywhere_still_gives_a_reply(fakes, monkeypatch, tmp_path):
    # json allows "\ud800", utf-8 cannot hold it: the reply could not be
    # serialized, and every cache write raised
    fake = pj.github.api

    async def api(http, engine, path, params, **kw):
        data = await fake(http, engine, path, params, **kw)
        return {**data, "items": [{**it, "description": f"{it['description']} \udcff"} for it in data["items"]]}
    monkeypatch.setattr(pj.github, "api", api)
    rt = fake_rt()
    rt.cache = state.Cache(tmp_path)  # a real one: it writes utf-8
    reply = asyncio.run(pj.find_projects(rt, "tiling \ud800 window manager", kinds=["github"]))
    assert reply.projects and not reply.error
    # in what is searched, a space: github searched U+FFFD as a word and found nothing
    assert reply.query == "tiling window manager" and fakes["github"][0] == "tiling window manager"
    text = reply_json(reply)
    assert "\\ufffd" in text or "\N{REPLACEMENT CHARACTER}" in text
    again = asyncio.run(pj.find_projects(rt, "tiling \ud800 window manager", kinds=["github"]))
    assert again.cached


def test_malformed_github_items_do_not_crash_the_rank(fakes, monkeypatch):
    # a star count sent as "1200" or -5 raised in score() and lost the whole reply
    async def api(http, engine, path, params, **kw):
        return {"total_count": "many", "items": [
            {"full_name": "a/good", "html_url": "https://github.com/a/good", "stargazers_count": "1200",
             "description": "tiling window manager", "topics": "not-a-list", "pushed_at": 20260101, "homepage": 7,
             "license": "MIT"},
            {"full_name": "b/neg", "html_url": "https://github.com/b/neg", "stargazers_count": -5, "description": ["x"]},
            "not an object", None]}
    monkeypatch.setattr(pj.github, "api", api)
    reply = asyncio.run(pj.find_projects(fake_rt(), "tiling window manager", kinds=["github"]))
    assert not reply.error, reply.notes
    good = next(p for p in reply.projects if p.name == "a/good")
    assert (good.stars, good.topics, good.updated, good.license) == (1200, [], "", "")
    assert next(p for p in reply.projects if p.name == "b/neg").stars is None


@pytest.mark.parametrize("element", ['"abc"', '[1, null, "x"]', '{"url": "https://alternativeto.net/software/y/"}',
                                     '[{"url": "https://alternativeto.net/software/x/", "name": ["a", "b"]}]',
                                     '[{"url": 5, "name": {"a": 1}}]'])
def test_alternativeto_takes_any_json_ld(element):
    # a list as a name failed the reply model; a string as the list raised
    html = f'<script type="application/ld+json">{{"@type": "ItemList", "itemListElement": {element}}}</script>'
    assert all(isinstance(v, str) for item in pj.alternativeto_items(html) for v in item)


@pytest.mark.parametrize("kw, note", [
    (dict(langs=5), "langs=5 is neither"),
    (dict(kinds=7), "kinds=7 is no list"),
    (dict(max_results=float("inf")), "max_results=inf is no whole number"),
    (dict(max_results=float("nan")), "is no whole number"),
    (dict(max_results="abc"), "is no whole number"),
    (dict(max_results=500), "outside 1 to 100"),
    (dict(langs=["../../etc", "zh-Hans"]), "../../etc is no language code"),
])
def test_arguments_of_the_wrong_type_are_named_not_fatal(fakes, kw, note):
    reply = asyncio.run(pj.find_projects(fake_rt(), "tiling window manager", **{"kinds": ["github"], **kw}))
    assert "internal" not in reply.error and any(note in n for n in reply.notes), reply.notes


def test_the_notes_name_what_was_not_asked_and_why(fakes):
    # qualifiers only, with kinds=["repos"]: no source went unasked, and the
    # note blamed the script
    reply = asyncio.run(pj.find_projects(fake_rt(), "language:zig stars:>500", kinds=["repos"]))
    assert not any("not asked" in n for n in reply.notes), reply.notes
    reply = asyncio.run(pj.find_projects(fake_rt(), "language:zig stars:>500", kinds=["repos", "npm", "hn"]))
    assert any(n.startswith("the query holds github qualifiers only: npm, show hn not asked") for n in reply.notes)
    # a seed without description or topics: nothing to judge relevance by, said
    reply = asyncio.run(pj.find_projects(fake_rt(), None, like="https://git.sr.ht/~sircmpwn/aerc", kinds=["repos"]))
    assert any(n.startswith("relevance: neither the query nor") for n in reply.notes), reply.notes


def test_a_word_without_letters_is_not_searched_for():
    # "🦀 terminal emulator gpu" found 1 repository on github
    assert pj.core_text("🦀 terminal emulator gpu") == "terminal emulator gpu"
    assert pj.core_text("c++ - gui language:rust") == "c++ gui language:rust" and pj.core_text("🦀") == "🦀"


def test_the_same_words_go_to_the_code_hosts_once(fakes):
    # langs as codes asked gitlab and codeberg the same words once per language
    asyncio.run(pj.find_projects(fake_rt(), "password manager", langs=["de", "fr", "es"], kinds=["repos"]))
    code = [q for q in fakes["search"] if q[2] == ("codeberg", "gitlab")]
    assert len(code) == 1 and fakes["github"].count("password manager") == 2  # by stars and by recent pushes


def test_langs_are_capped_and_said():
    notes = []
    texts = pj.texts_of("password manager", ["de", "fr", "es", "it", "pt", "nl", "pl"], notes)
    assert len(texts) == 1 + pj.LANGS_MAX and any("LANGS_MAX" in n and "nl, pl" in n for n in notes)
    assert pj.texts_of("x", {"fr", "de"}) == [("en", "x"), ("de", "x"), ("fr", "x")]
    notes = []
    assert pj.texts_of("x", {"de": None, "fr": ["a"], "es": "uno\N{ZERO WIDTH SPACE}dos"}, notes) == [("en", "x"), ("es", "uno dos")]
    assert any("de, fr given without a wording" in n for n in notes)


def test_invisible_characters_in_a_query_are_spaces():
    # pasted text carries zero-width spaces and direction marks inside words
    notes = []
    assert pj._inputs("tiling\N{ZERO WIDTH SPACE} window\N{ZERO WIDTH NO-BREAK SPACE}\N{LEFT-TO-RIGHT MARK} manager", None, 30, notes)[0] == "tiling window manager"


def test_a_huge_query_and_like_are_cut_and_said(fakes):
    reply = asyncio.run(pj.find_projects(fake_rt(), " ".join(f"word{i}" for i in range(20000)), kinds=["github"]))
    assert len(reply.query) <= pj.QUERY_MAX_CHARS and any("QUERY_MAX_CHARS" in n for n in reply.notes)
    assert all(len(q) <= pj.QUERY_MAX_CHARS for q in fakes["github"])
    reply = asyncio.run(pj.find_projects(fake_rt(), None, like="https://github.com/" + "a" * 5000))
    assert "nothing to search" in reply.error and any("LIKE_MAX_CHARS" in n for n in reply.notes)


def test_a_renamed_repository_is_followed_by_the_rest_api(monkeypatch, tmp_path):
    # github answers repo:facebook/jest with 422 (it moved to jestjs/jest),
    # and like=facebook/jest failed whole on it instead of asking the rest api
    async def api(http, engine, path, params, **kw):
        raise pj.QueryError("github: Validation Failed")

    def answer(url):
        if url == "https://api.github.com/repos/facebook/jest":
            return Resp(301, url=url, headers={"location": "https://api.github.com/repositories/15062869"})
        return Resp(200, url=url, data=_repo("jestjs/jest", 44000, "Delightful JavaScript Testing.", lang="TypeScript"))
    monkeypatch.setattr(pj.github, "api", api)
    monkeypatch.setattr(pj.github, "headers", _no_headers)
    rt = fake_rt()
    rt.http, sent = _scripted_http(monkeypatch, tmp_path, answer)
    f = asyncio.run(pj.gh_repo(pj._Run(rt), "facebook/jest"))
    assert f["name"] == "jestjs/jest" and [u for u, _ in sent] == ["https://api.github.com/repos/facebook/jest",
                                                                   "https://api.github.com/repositories/15062869"]


def test_odd_values_in_small_parsers():
    # "★," raised on int("") and lost every gitlab and codeberg hit of a search
    assert pj.snippet_facts("desc · ★, · ★12 · Rust")["stars"] == 12
    # package.json may name its repository as an object
    assert pj.git_url({"type": "git", "url": "git+https://github.com/a/b.git"}) == "https://github.com/a/b"
    assert pj.git_url(["x"]) is None and pj.repo_url(5) is None and pj.repo_url("https://github.com:x/a/b") is None
    html = ('<a class="package-snippet"><span class="package-snippet__name">good-name</span></a>'
            '<a class="package-snippet"><span class="package-snippet__name">bad name; x</span></a>')
    assert pj.pypi_results(html) == ["good-name"]
    m = pj.Merged(key="k", name="-sway", url="https://alternativeto.net/software/sway/about/", names=["-sway"])
    assert pj.search_term(m) == "sway"  # a leading "-" is github's NOT
    assert pj._ck("reply", "a|b", "") != pj._ck("reply", "a", "b|") and "\ud800" not in pj._ck("x", "\ud800")


def test_an_incomplete_github_answer_is_used_not_kept(monkeypatch):
    async def api(http, engine, path, params, **kw):
        return {"total_count": 3, "incomplete_results": True, "items": [_repo("a/b", 5, "x")]}
    monkeypatch.setattr(pj.github, "api", api)
    rt = fake_rt()
    run = pj._Run(rt)
    items, _, _ = asyncio.run(pj.gh_search(run, "x"))
    assert [f["name"] for f in items] == ["a/b"] and run.failed and any("incomplete" in n for n in run.notes)
    assert not rt.cache.data


def test_a_readme_is_asked_for_in_a_range_and_cut_where_a_line_ends(monkeypatch):
    # github takes files up to 100 mb; the whole file was read, parsed and cached
    sent = []

    async def http(run, url, *, headers=None, **kw):
        sent.append((url, headers))
        body = "- [x](https://e.org) - y\n" * 10
        return Resp(206, body, url, headers={"content-range": f"bytes 0-{len(body) - 1}/50000000"})
    monkeypatch.setattr(pj, "_http", http)
    monkeypatch.setattr(pj, "README_MAX_BYTES", 100)
    text, cut = asyncio.run(pj.gh_readme(pj._Run(fake_rt()), "a/b", "feature#1"))
    # "#" in a branch had made the rest of the url a fragment
    assert sent == [("https://raw.githubusercontent.com/a/b/feature%231/README.md", {"Range": "bytes=0-99"})]
    assert text.endswith("\n") and len(text.encode()) <= 100 and "50,000,000 bytes" in cut


def test_an_api_answer_too_big_or_too_deep_is_an_answer_not_a_crash(monkeypatch):
    async def http(run, url, **kw):
        if url.endswith("/big"):
            return Resp(200, "[" + "1," * 1000 + "1]", url)
        return Resp(200, "[" * 100000 + "]" * 100000, url)  # json.loads: RecursionError, not ValueError
    monkeypatch.setattr(pj, "_http", http)
    run = pj._Run(fake_rt())
    with pytest.raises(pj._Answer, match="more than"):
        asyncio.run(pj._api(run, "https://e.org/big", max_bytes=100))
    with pytest.raises(pj._Answer, match="without json"):
        asyncio.run(pj._api(run, "https://e.org/deep"))


def test_awesome_ecosystems_lists_are_parsed_within_their_caps():
    # a project in a hundred lists brought a hundred readmes, all parsed
    seed = pj._seed_of(pj.gh_facts(REPOS["glzr-io/glazewm"]))
    lists = [{"name": f"awesome-{i}", "url": f"https://github.com/o/awesome-{i}", "description": "", "readme": AWESOME,
              "repository": {"full_name": f"o/awesome-{i}", "stargazers_count": i}} for i in range(20)]
    value = pj._lists_with_neighbours(lists + ["junk", None], seed)
    assert len(value["lists"]) == pj.ECO_LISTS_PARSED and value["known"] == 20 and value["lists"][0]["stars"] == 19
    assert any("ECO_LISTS_PARSED" in c for c in value["cut"]) and all("readme" not in lst for lst in value["lists"])


async def _stubborn():
    try:
        await asyncio.sleep(30)
    finally:
        await asyncio.sleep(30)  # a cleanup that does not end (a browser closing)


def test_a_cut_job_whose_cleanup_hangs_does_not_hold_the_call(monkeypatch):
    # gather() after cancel() waited for the cleanup: the call outlived its deadline
    monkeypatch.setattr(pj, "CANCEL_GRACE_S", 0.2)
    run = pj._Run(fake_rt())
    t = time.perf_counter()
    asyncio.run(pj._bounded(run, [("stubborn", _stubborn())], 0.2))
    assert time.perf_counter() - t < 5 and run.failed and run.notes[0].startswith("stubborn: not finished")
    t = time.perf_counter()
    with pytest.raises(TimeoutError, match="no answer within"):
        asyncio.run(pj._within(_stubborn(), 0.2, "reading"))
    assert time.perf_counter() - t < 5


def test_a_cancelled_call_cancels_its_sources():
    # the sources went on asking after the call itself was cancelled
    async def main():
        started, cancelled = asyncio.Event(), []

        async def source():
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
        outer = asyncio.ensure_future(pj._bounded(pj._Run(fake_rt()), [("s", source())], 60))
        await started.wait()
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer
        await asyncio.sleep(0.05)
        return list(cancelled)
    assert asyncio.run(main()) == [True]


def test_the_whole_call_ends_within_its_deadline(fakes, monkeypatch):
    # seed, sources and lookups had 30 + 75 + 35 s of their own, and a cut
    # read waited for its cleanup on top
    for name, value in (("TOTAL_DEADLINE_S", 3), ("SOURCES_DEADLINE_S", 2), ("AFTER_DEADLINE_S", 2),
                        ("SEED_DEADLINE_S", 1), ("AFTER_MIN_S", 0.5), ("FINISH_S", 0.2), ("CANCEL_GRACE_S", 0.2)):
        monkeypatch.setattr(pj, name, value)

    async def hang(*a, **kw):
        await _stubborn()
    monkeypatch.setattr(pj.github, "api", hang)
    monkeypatch.setattr(pj, "_http", hang)
    monkeypatch.setattr(pj.search_mod, "search", hang)
    t = time.perf_counter()
    reply = asyncio.run(pj.find_projects(fake_rt(), "tiling window manager", like="glzr-io/glazewm"))
    assert time.perf_counter() - t < 8
    assert any("no answer within" in n for n in reply.notes) and any("not finished within" in n for n in reply.notes)


@pytest.mark.parametrize("location, check", [
    ("http://api.github.com/y", "downgrade"),
    ("http://[::1", "unreadable"),
    ("https://api.github.com/x", "loop"),
])
def test_redirects_keep_the_login_home_and_refuse_odd_addresses(monkeypatch, tmp_path, location, check):
    def answer(url):
        return Resp(301, url=url, headers={"location": location}) if url.startswith("https://") else Resp(200, url=url)

    http, sent = _scripted_http(monkeypatch, tmp_path, answer)
    run = pj._Run(SimpleNamespace(http=http))
    if check == "downgrade":
        # the host alone was compared: the login went out over plain http
        asyncio.run(pj._http(run, "https://api.github.com/x", headers={"Authorization": "Bearer t"}))
        assert "Authorization" in sent[0][1] and "Authorization" not in sent[1][1]
    elif check == "unreadable":
        # urljoin's ValueError came back as a weltsuche bug
        with pytest.raises(net.UnsafeUrl, match="redirect to 'http://\\[::1' cannot be read"):
            asyncio.run(pj._http(run, "https://api.github.com/x"))
        assert len(sent) == 1
    else:
        # a refusal of the address, never "a network error, worth a retry later"
        with pytest.raises(net.Rejected) as e:
            asyncio.run(pj._http(run, "https://api.github.com/x"))
        assert len(sent) == 9 and pj._reason(e.value).startswith("refused the request: more than 8 redirects")


def test_reddit_reads_reddit_threads_only(monkeypatch):
    # an engine that ignores site: answered with any page holding /comments/
    async def search(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None, **kw):
        hits = [Hit(title="spam", url="https://evil.example/comments/1/x", engines=["bing"]),
                Hit(title="real", url="https://old.reddit.com/r/x/comments/2/y/", engines=["startpage"])]
        return SearchReply(query=query, lang="en", region="", results=hits, summary="2 results", engines=[])
    read = []

    async def fetch_many(rt, requests, concurrency=3):
        read.extend(r.url for r in requests)
        return await _fetch_many(rt, requests)
    monkeypatch.setattr(pj.search_mod, "search", search)
    monkeypatch.setattr(pj.fetch_mod, "fetch_many", fetch_many)
    asyncio.run(pj._src_reddit(pj._Run(fake_rt()), "tiling wm"))
    assert read == ["https://old.reddit.com/r/x/comments/2/y/"]


@pytest.mark.parametrize("like", ["!!!", "x" * 150])
def test_a_like_that_is_no_name_is_not_searched_for(fakes, like):
    reply = asyncio.run(pj.find_projects(fake_rt(), None, like=like))
    assert "no name to look up" in reply.error and fakes["github"] == []


def test_answers_that_are_no_answer_are_not_kept(fakes, monkeypatch):
    # alternativeto: a page without its next.js markup and without a list is a
    # wall or a new layout; it was kept a day as "no alternatives"
    fake = pj._http

    async def http(run, url, **kw):
        if "alternativeto.net" in url:
            return Resp(200, "<html><body>" + "please wait " * 500 + "</body></html>", url)
        if "npmjs.org" in url or "crates.io" in url or "algolia" in url:
            return Resp(200, url=url, data={"error": "busy"})
        return await fake(run, url, **kw)
    monkeypatch.setattr(pj, "_http", http)
    rt = fake_rt()
    with pytest.raises(pj._Answer, match="usual page"):
        asyncio.run(pj._src_alternativeto(pj._Run(rt), text="tiling window manager", loose=False))
    for source in (pj._src_npm, pj._src_crates, pj._src_showhn):
        with pytest.raises(pj._Answer, match="without a list"):
            asyncio.run(source(pj._Run(rt), "tiling"))
    assert not rt.cache.data


def test_a_registry_that_did_not_answer_keeps_the_reply_out_of_the_cache(fakes, monkeypatch):
    # pypi rate limited, npm named another project: kept a day before
    fake = pj._http

    async def http(run, url, **kw):
        if url.startswith("https://pypi.org/pypi/"):
            raise net.RateLimited("http 429 from pypi.org", 30)
        if url == "https://registry.npmjs.org/somepkg/latest":
            return Resp(200, url=url, data={"repository": {"type": "git", "url": "git+https://github.com/i3/i3.git"}})
        if url.startswith("https://raw.githubusercontent.com/i3/i3/"):
            return Resp(200, "# i3\n", url)
        return await fake(run, url, **kw)
    monkeypatch.setattr(pj, "_http", http)
    rt = fake_rt()
    reply = asyncio.run(pj.find_projects(rt, None, like="somepkg", kinds=["repos"]))
    assert reply.seed is not None and reply.seed.name == "i3/i3" and reply.projects
    assert any("pypi: rate limited" in n for n in reply.notes)
    assert not any(k.startswith(REPLY_KEY) for k in rt.cache.data)


def test_a_registrys_bug_in_the_like_lookup_is_logged_where_the_note_says(fakes, monkeypatch, caplog):
    # the note says the traceback is in weltsuche.log, so the log must hold it
    fake = pj._http

    async def http(run, url, **kw):
        if url.startswith("https://pypi.org/pypi/"):
            raise RuntimeError("a parser bug")
        if url == "https://registry.npmjs.org/somepkg/latest":
            return Resp(200, url=url, data={"repository": {"type": "git", "url": "git+https://github.com/i3/i3.git"}})
        if url.startswith("https://raw.githubusercontent.com/i3/i3/"):
            return Resp(200, "# i3\n", url)
        return await fake(run, url, **kw)
    monkeypatch.setattr(pj, "_http", http)
    with caplog.at_level("WARNING", logger="weltsuche.projects"):
        reply = asyncio.run(pj.find_projects(fake_rt(), None, like="somepkg", kinds=["repos"]))
    assert reply.seed is not None and reply.seed.name == "i3/i3"
    assert any("pypi: internal RuntimeError: a parser bug (a weltsuche bug; the traceback is in weltsuche.log" in n
               for n in reply.notes), reply.notes
    assert [str(r.exc_info[1]) for r in caplog.records if r.exc_info] == ["a parser bug"]


def test_a_namesake_is_not_taken_on_its_name_alone(monkeypatch):
    # alternativeto's description names the app itself, so the name matched
    # its own description and HIPS/Spearmint (bayesian optimization) stood in
    # for a javascript test generator (like=jest, 2026-11-24)
    async def api(http, engine, path, params, **kw):
        return {"total_count": 2, "items": [_repo("HIPS/Spearmint", 1573, "Spearmint Bayesian optimization codebase"),
                                            _repo("open-source-labs/spearmint", 700, "Generate tests for React and Redux")]}
    monkeypatch.setattr(pj.github, "api", api)
    run = pj._Run(fake_rt())
    entry = pj.Cand(name="Spearmint", url="https://alternativeto.net/software/spearmint/about/", source="alternativeto",
                    why="alternative #9", description="Spearmint helps developers easily create functional tests for React",
                    names=["Spearmint", "spearmint"])
    merged = pj.merge([entry])
    asyncio.run(pj._resolve(run, merged, pj.weights_of("", pj._seed_of(pj.gh_facts(JEST)))))
    assert next(iter(merged.values())).url == "https://github.com/open-source-labs/spearmint"


def test_one_shared_word_makes_no_namesake_the_one_meant(monkeypatch):
    # like=inkscape (gitlab), 2026-11-24: "image" alone made ecceman/affinity,
    # symbols for network diagrams, the alternative "Affinity" designer
    async def api(http, engine, path, params, **kw):
        return {"total_count": 1, "items": [_repo("ecceman/affinity", 820, "Free 2D symbols for computer network diagrams",
                                                  ["diagram", "icon", "image", "network", "symbol"])]}
    monkeypatch.setattr(pj.github, "api", api)
    inkscape = pj._seed_of(pj.gh_facts(_repo("inkscape/inkscape", 4029, "Inkscape is a vector image editor.",
                                             ["svg", "vectorgraphics", "gtk4"], lang="C++")))
    entry = pj.Cand(name="Affinity", url="https://alternativeto.net/software/affinity-1/about/", source="alternativeto",
                    why="alternative #1", description="Professional vector graphic design software", names=["Affinity"])
    merged = pj.merge([entry])
    asyncio.run(pj._resolve(pj._Run(fake_rt()), merged, pj.weights_of("", inkscape)))
    assert next(iter(merged.values())).url == "https://alternativeto.net/software/affinity-1/about/"


def _alt_html(title, intro, slugs):
    items = ",".join(f'{{"@type":"ListItem","url":"https://alternativeto.net/software/{s}/about/","name":"{s.title()}"}}'
                     for s in slugs)
    return (f'<html><head><title>{title}</title><script type="application/ld+json">{{"@type":"ItemList",'
            f'"itemListElement":[{items}]}}</script></head><body><div data-testid="app-intro">{intro}</div>'
            f'<script>self.__next_f.push([])</script>' + " " * 3000 + "</body></html>")


def test_alternativeto_takes_the_seeds_own_page_only(monkeypatch):
    # like=httpx: alternativeto has no httpx page; the first page the web
    # engines found was http's, and ipfs and zeronet came out as the
    # alternatives to an http client (2026-11-24)
    httpx = pj._seed_of(pj.gh_facts(_repo("encode/httpx", 15851, "A next generation HTTP client for Python.",
                                          ["asyncio", "http", "python", "trio"], lang="Python")))

    async def alt_page(run, url):
        if url.endswith("/software/httpx/"):
            raise pj._Answer("no such page on alternativeto (http 404)")
        return _alt_html("HTTP Alternatives: Top 9 Decentralized Networks &amp; Similar Apps", "x", ["ipfs"]), ""

    async def search(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None, sites=None, **kw):
        hits = [Hit(title="HTTP Alternatives", url="https://alternativeto.net/software/http/about/", engines=["brave"])]
        return SearchReply(query=query, lang="en", region="", results=hits, summary="1 results from brave", engines=[])
    monkeypatch.setattr(pj, "_alt_page", alt_page)
    monkeypatch.setattr(pj.search_mod, "search", search)
    with pytest.raises(pj._Answer, match="none of that name"):
        asyncio.run(pj._src_alternativeto(pj._Run(fake_rt()), seed=httpx))


def test_an_alternativeto_page_about_a_namesake_is_not_taken(monkeypatch):
    # alternativeto's "zed" is the code editor: its alternatives are no
    # alternatives to a log query tool of that name, and PEER_FLOOR would
    # have ranked every one of them up
    zed = pj._seed_of(pj.gh_facts(_repo("acme/zed", 900, "A tool for querying structured logs", ["logs", "query", "jq"])))
    pages = {
        "zed": _alt_html("Zed Alternatives: Top 12 Code Editors &amp; Similar Apps",
                         "Apps similar to Zed include Visual Studio Code. A high-performance, multiplayer code editor.",
                         ["visual-studio-code", "sublime-text"]),
        "glazewm": _alt_html("GlazeWM Alternatives: Top 12 Window Managers &amp; Similar Apps",
                             "Window Managers like GlazeWM are a crowded field. A tiling window manager.", ["komorebi"]),
    }

    async def alt_page(run, url):
        return pages[url.rstrip("/").rsplit("/", 1)[-1]], ""
    monkeypatch.setattr(pj, "_alt_page", alt_page)
    run = pj._Run(fake_rt())
    asyncio.run(pj._src_alternativeto(run, seed=zed))
    assert run.found == [] and any("about another app" in n and "Code Editors" in n for n in run.notes)
    run = pj._Run(fake_rt())
    asyncio.run(pj._src_alternativeto(run, seed=pj._seed_of(pj.gh_facts(REPOS["glzr-io/glazewm"]))))
    assert [c.name for c in run.found] == ["Komorebi"] and run.found[0].peer


JEST = _repo("jestjs/jest", 45476, "Delightful JavaScript Testing.", ["easy", "expectation", "facebook", "immersive",
             "javascript", "painless", "painless-javascript-testing", "snapshot", "testing"], lang="TypeScript")


def test_named_alternatives_outrank_topic_spam_and_copies_are_no_alternatives():
    # like=jest, live 2026-11-24: jest's topics are its branding, which only
    # spam and copies share; three 0-star topic copies ranked first, eight
    # copies of jest were listed, and vitest (named by alternativeto) ranked
    # below 30
    seed = pj._seed_of(pj.gh_facts(JEST))
    profile = pj.weights_of("", seed)
    vitest = _m("vitest-dev/vitest", 15800, "Next generation testing framework powered by Vite.", sources=("alternativeto",))
    vitest.peer = True
    spam = _m("sdgsdggsdgdgsdgsd/test3", 0, "Test code to verify functionality",
              ["easy", "expectation", "facebook", "painless-javascript-testing"])
    copy = _m("pkg-nec/jest", 0, "Delightful JavaScript Testing.")
    assert pj.score(vitest, profile) > pj.score(spam, profile)
    assert pj.copies_of(seed, {m.key: m for m in (vitest, spam, copy)}) == [copy]
    # a copy shorter than COPY_MIN_CHARS says too little to be one
    assert pj.copies_of(pj._seed_of(pj.gh_facts(_repo("a/b", 5, "A cli."))), {copy.key: _m("c/d", 1, "A cli.")}) == []


def test_acknowledgements_name_no_alternatives():
    readme = ("# x\n## Acknowledgements\n- [serde](https://github.com/serde-rs/serde) - serialization\n"
              "## Alternatives\n- [y](https://github.com/a/y) - the same, older\n")
    seed = pj._seed_of(pj.gh_facts(_repo("o/x", 10, "a thing")), readme=readme)
    run = pj._Run(fake_rt())
    asyncio.run(pj._seed_readme_peers(run, seed))
    assert [c.name for c in run.found] == ["a/y"] and all(c.peer for c in run.found)


def test_the_seeds_copies_are_named_when_left_out(fakes, monkeypatch):
    fake = pj._http

    async def http(run, url, **kw):
        if url == "https://registry.npmjs.org/-/v1/search":
            return Resp(200, url=url, data={"objects": [{"package": {
                "name": "glaze-copy", "description": REPOS["glzr-io/glazewm"]["description"],
                "links": {"npm": "https://www.npmjs.com/package/glaze-copy",
                          "repository": "git+https://github.com/someone/glaze-copy.git"}}}]})
        return await fake(run, url, **kw)
    monkeypatch.setattr(pj, "_http", http)
    reply = asyncio.run(pj.find_projects(fake_rt(), None, like="glzr-io/glazewm", kinds=["repos", "npm"]))
    assert "someone/glaze-copy" not in [p.name for p in reply.projects]
    assert any("1 copy of glzr-io/glazewm" in n and "someone/glaze-copy" in n for n in reply.notes), reply.notes


def test_what_the_reply_cuts_per_project_is_said(fakes, monkeypatch):
    def plan(run, seed, texts, sources, named, explicit, profiles):
        async def source():
            run.found.append(pj.Cand(name="a/many", url="https://github.com/a/many", source="github", why="x", stars=10,
                                     facts=True, topics=[f"t{i}" for i in range(15)],
                                     links=[f"https://e.org/{i}" for i in range(9)]))
        return [("fake", source())], texts
    monkeypatch.setattr(pj, "_plan", plan)
    reply = asyncio.run(pj.find_projects(fake_rt(), "many things"))
    p = reply.projects[0]
    assert len(p.links) == pj.LINKS_MAX and len(p.topics) == pj.TOPICS_MAX
    assert any("LINKS_MAX" in n and "the links of 1 and the topics of 1" in n for n in reply.notes)


# -- invisible characters and lone surrogates --------------------------------------------

def test_invisible_characters_have_one_set():
    # each table lives in text.py, and the modules read that one
    assert pj.INVISIBLE_CHARS is text.INVISIBLE_CHARS
    assert ss.run.CONTROL_CHARS is pj.CONTROL_CHARS is text.CONTROL_CHARS
    # the soft hyphen and direction marks are in the fuller set sitesearch had not
    assert pj.INVISIBLE_CHARS.sub("", "Ober\u00adfläche\u202a\u200b") == "Oberfläche"


def test_a_query_keeps_the_joiners_its_words_are_spelled_with():
    # a zero-width non-joiner is part of the persian word: github got two words
    assert pj._asked("کتاب\u200cخانه") == "کتاب\u200cخانه"
    # direction isolates, embeddings and zero-width spaces sit between pasted words
    assert pj._asked("a\u2066b\u2069c\u202ad\u200be") == "a b c d e"


def test_projects_api_json_has_no_lone_surrogates(monkeypatch):
    class Resp:
        status_code, url, headers = 200, "https://e.example.org/x", {}

        def __init__(self, content):
            self.content = content

    bodies = {"/s": b'{"name": "a\\ud800b"}', "/u16": '{"n": 1}'.encode("utf-16")}

    async def http(run, url, **kw):
        return Resp(bodies["/" + url.rsplit("/", 1)[1]])
    monkeypatch.setattr(pj, "_http", http)
    run = SimpleNamespace(rt=None, signed_in=False)
    assert asyncio.run(pj._api(run, "https://e.example.org/s")) == {"name": "a�b"}
    assert asyncio.run(pj._api(run, "https://e.example.org/u16")) == {"n": 1}


def test_a_homepage_seed_reads_the_repository_its_page_links(monkeypatch):
    # unpacked as two values, the three of links.extract raised ValueError on every homepage (review 2026-12-01)
    async def fetch(rt, url, lang, max_chars, raw=False):
        assert rt.config.GITHUB_AUTH == "none"
        return FetchReply(url=url, text='<html><a href="https://github.com/alice/tool">source</a></html>',
                          chars_total=60, offset=0, chars_returned=60, truncated=False)

    async def seed_repo(run, repo, item=None):
        return repo

    monkeypatch.setattr(pj.fetch_mod, "fetch", fetch)
    monkeypatch.setattr(pj, "_seed_repo", seed_repo)
    run = pj._Run(fake_rt())
    run.rt.config.GITHUB_AUTH = "gh"
    assert asyncio.run(pj._seed_page(run, "https://tool.example/")) == "https://github.com/alice/tool"
