"""fuzz checks: random and hostile input to every parser must raise nothing
but the module's own error types, and no call may use more cpu than LIMIT_S.

no fuzzing library: every test seeds its own random.Random with its name, so
a run is reproducible; ROUNDS sets how many inputs each target gets (raise it
for a deeper run, e.g. ROUNDS = 400). inputs are byte and character mutations
of the captured pages under tests/pages and tests/fixtures (a missing,
gitignored fixture is skipped), random unicode with surrogates, controls and
bidi marks, very long tokens, deep nesting, unclosed tags, huge and special
numbers, and json with null, lists and strings where objects belong. json
objects are built from the string constants of the module under test, so
they carry the keys the parser looks for. the regression cases of each group
are inputs the fuzzer found crashes with."""

import ast
import asyncio
import faulthandler
import functools
import gzip
import inspect
import io
import json
import random
import re
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from curl_cffi.requests.exceptions import RequestException

from tests.helpers import R, _DATE_ROWS, FakeRepo, NullCache, _docx, _rels, _tar, _xlsx, config, make_delta
from weltsuche import anubis, dorks, engines, formats, forums, jsonshape, maps, net, papers, pdftext, suggest
from weltsuche import repo as rp
from weltsuche import text as text_mod
from weltsuche import tolls, tor
from weltsuche.engines import common as engine_common
from weltsuche.engines.common import NeedsLogin, ParseError, QueryError
from weltsuche.formats import DocumentError
from weltsuche.jsonshape import PathError
from weltsuche.repo import actions as rp_actions
from weltsuche.repo import archive as rp_archive
from weltsuche.repo import models as rp_models
from weltsuche.sites import bilibili as s_bilibili
from weltsuche.sites import bluesky as s_bluesky
from weltsuche.sites import codehosts as s_codehosts
from weltsuche.sites import common as s_common
from weltsuche.sites import hn as s_hn
from weltsuche.sites import imdb as s_imdb
from weltsuche.sites import instagram as s_instagram
from weltsuche.sites import linkedin as s_linkedin
from weltsuche.sites import mastodon as s_mastodon
from weltsuche.sites import quora as s_quora
from weltsuche.sites import reddit as s_reddit
from weltsuche.sites import shops as s_shops
from weltsuche.sites import stack_exchange as s_stack
from weltsuche.sites import table as s_table
from weltsuche.sites import tiktok as s_tiktok
from weltsuche.sites import weibo as s_weibo
from weltsuche.sites import x as s_x
from weltsuche.sites import youtube as s_youtube
from weltsuche.sites.common import ApiError
from weltsuche.sitesearch import feeds as ss_feeds
from weltsuche.sitesearch import forms as ss_forms
from weltsuche.sitesearch import htmlhits as ss_htmlhits
from weltsuche.sitesearch import indexes as ss_indexes
from weltsuche.sitesearch import opensearch as ss_opensearch
from weltsuche.sitesearch import platforms as ss_platforms
from weltsuche.sitesearch import site as ss_site
from weltsuche.sitesearch.models import Method, _Drift

ROUNDS = 40
LIMIT_S = 2.0
# a call that never returns cannot be timed: the watchdog ends the run with
# every thread's traceback instead of hanging the suite. per test, at 40
# rounds; more rounds get proportionally longer
WATCHDOG_S = 120

TESTS = Path(__file__).parent
PAGES = TESTS / "pages"
FIXTURES = TESTS / "fixtures"


@pytest.fixture(autouse=True)
def _watchdog():
    faulthandler.dump_traceback_later(WATCHDOG_S * max(1.0, ROUNDS / 40), exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


# --- generators --------------------------------------------------------------

HOSTILE = [
    "", " ", "\x00", "\ud800", "\udfff", "\U0010ffff", "\u202e", "\u200f", "\u200b", "\ufeff", "\x85", "\u2028",
    "\x1b[31m", "\r\n", "\t", "\x7f", "\uffff", "\u00a0", "e\u0301\u0301\u0301", "\U0001d518\U0001d52b",
    "\u4e2d\u6587", "\u0627\u062e\u062a\u0628\u0627\u0631", "\u0451", "\u0661\u0662\u0663", "\uff11\uff12",
    "<", ">", "&", "&amp", "&#0;", "&#x110000;", "&#99999999999;", "&#xD800;", "<!--", "-->", "<![CDATA[", "]]>",
    "<script>", "</script>", "<style>", "<?xml", "<!DOCTYPE x [<!ENTITY a 'b'>]>", "&a;", "</", "<a href='", "<a href=",
    '"', "'", "`", "\\", "\\u", "\\ud800", "\\x", "%", "%zz", "%00", "%ff%fe", "1e999", "-1e999", "-0", "NaN",
    "Infinity", "-1", "0", "9" * 40, "0x1f", "1_000", "javascript:alert(1)", "data:,x", "http://", "https://",
    "//", "http://[::1", "http://[::1]:99999/", "http://a@b@c/", "http://xn--/", "http://0x7f.1/", "http://2130706433/",
    "http://%30/", "file:///etc/passwd", "ftp://x", "http://example.com/a b", "http://example.com/" + "a/" * 300,
    "{", "}", "[", "]", ":", ",", "null", "true", "{}", "[]", '{"a":', "(", ")", "|", "OR", "AND", "-", "+", "*", "?",
    "site:", "filetype:", "intitle:", "inurl:", "after:", "before:", 'site:"', "-site:", "((((", "))))", '"""',
    "a" * 5000, "x" * 70000, "-" * 3000, " " * 3000, "<a>" * 200, "[" * 500, "{" * 300, "(" * 400,
]

_RANGES = [(0x20, 0x7e), (0x00, 0x1f), (0x7f, 0xff), (0x0300, 0x036f), (0x0590, 0x06ff), (0x200b, 0x202e),
           (0x3040, 0x30ff), (0x4e00, 0x9fff), (0xac00, 0xd7a3), (0xd800, 0xdfff), (0xe000, 0xf8ff),
           (0xfff0, 0xffff), (0x10000, 0x10ffff)]
_TAGS = ["a", "div", "span", "p", "li", "ul", "table", "tr", "td", "h1", "h2", "h3", "article", "section", "script",
         "style", "meta", "link", "title", "head", "body", "html", "pre", "code", "br", "img", "form", "input", "item",
         "entry", "url", "loc", "feed", "rss", "channel", "svg", "template", "noscript", "iframe", "time", "blockquote"]
_ATTRS = ["class", "id", "href", "src", "content", "name", "property", "data-id", "rel", "type", "datetime", "title",
          "value", "action", "method", "charset", "http-equiv", "lang", "dir", "itemprop", "aria-label", "style"]


def rand_text(rng, n=None, surrogates=True):
    n = rng.randint(0, 60) if n is None else n
    out = []
    for _ in range(n):
        if rng.random() < 0.15:
            out.append(rng.choice(HOSTILE))
            continue
        lo, hi = rng.choice(_RANGES)
        ch = rng.randint(lo, hi)
        out.append(chr(ch))
    text = "".join(out)
    return text if surrogates else _no_surrogates(text)


def _no_surrogates(text):
    # what a decoded page holds: decode_html and curl_cffi decode with
    # "replace", so only json strings carry lone surrogates
    return text.encode("utf-8", "replace").decode("utf-8")


def deep(rng):
    k = rng.choice([50, 500, 3000])
    pick = rng.choice(["<a>", "<div>", "<a><b>", "[", "{\"a\":", "(", "<!--", "<x:y>", "<li>", "<table><tr><td>",
                       "<![CDATA[", "&", "\\", "\"", "*", "a*"])
    return pick * k


def module_words(*mods):
    """the identifiers in the modules' string constants: class names, keys,
    attribute names and json fields their parsers look for."""
    words = set()
    for mod in mods:
        for node in ast.walk(ast.parse(inspect.getsource(mod))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) < 200:
                words.update(re.findall(r"[A-Za-z_][\w:-]{0,40}", node.value))
    return sorted(words) or ["x"]


def rand_html(rng, words, depth=0):
    parts = []
    for _ in range(rng.randint(1, 4)):
        if rng.random() < 0.25 or depth > 6:
            parts.append(rand_text(rng, rng.randint(0, 12), surrogates=False))
            continue
        tag = rng.choice(_TAGS) if rng.random() < 0.7 else rng.choice(words)
        attrs = []
        for _ in range(rng.randint(0, 4)):
            name = rng.choice(_ATTRS) if rng.random() < 0.8 else rng.choice(words)
            value = " ".join(rng.choice(words) for _ in range(rng.randint(1, 3))) if rng.random() < 0.6 \
                else rand_text(rng, 8, surrogates=False)
            attrs.append(f' {name}="{value}"' if rng.random() < 0.9 else f" {name}={value}")
        inner = rand_html(rng, words, depth + 1) if rng.random() < 0.6 else ""
        close = f"</{tag}>" if rng.random() < 0.85 else ""
        parts.append(f"<{tag}{''.join(attrs)}>{inner}{close}")
    return "".join(parts)


def rand_json(rng, words, depth=0):
    r = rng.random()
    if depth > 5 or r < 0.3:
        return rng.choice([None, True, False, 0, -1, 1, 2**63, -(2**70), 0.5, -0.0, float("inf"), float("-inf"),
                           float("nan"), 1e308, "", "0", "-1", "2026-11-25", "2026-11-25T10:00:00Z", "1e999",
                           "http://example.com/x", "/relative", rand_text(rng), rng.choice(words),
                           rng.choice(HOSTILE)])
    if r < 0.45:
        return [rand_json(rng, words, depth + 1) for _ in range(rng.randint(0, 4))]
    return {rng.choice(words) if rng.random() < 0.85 else rand_text(rng, 5): rand_json(rng, words, depth + 1)
            for _ in range(rng.randint(0, 7))}


def mutate_json(rng, value, words):
    """`value` with one random subtree replaced by a random value."""
    if isinstance(value, dict) and value and rng.random() < 0.8:
        key = rng.choice(list(value))
        return {**value, key: mutate_json(rng, value[key], words)}
    if isinstance(value, list) and value and rng.random() < 0.8:
        i = rng.randrange(len(value))
        return value[:i] + [mutate_json(rng, value[i], words)] + value[i + 1:]
    return rand_json(rng, words, depth=3)


def mutate(rng, s):
    """one to four random edits of a str or bytes."""
    is_bytes = isinstance(s, bytes)
    for _ in range(rng.randint(1, 4)):
        n = len(s)
        op = rng.randrange(7)
        i = rng.randint(0, n)
        j = min(n, i + rng.randint(0, 400))
        if is_bytes:
            junk = rng.choice([bytes([rng.randrange(256)]), bytes(rng.randrange(256) for _ in range(rng.randint(1, 40))),
                               rng.choice(HOSTILE).encode("utf-8", "surrogatepass"), deep(rng).encode()])
        else:
            junk = rng.choice([rand_text(rng, rng.randint(1, 20)), rng.choice(HOSTILE), deep(rng)])
        if op == 0:
            s = s[:i] + junk + s[i:]
        elif op == 1:
            s = s[:i] + s[j:]
        elif op == 2:
            s = s[:i] + s[i:j] * rng.randint(2, 5) + s[j:]
        elif op == 3:
            s = s[:i]
        elif op == 4 and n:
            if is_bytes:
                s = s[:i] + bytes([rng.randrange(256)]) + s[i + 1:]
            else:
                s = s[:i] + chr(rng.randint(0, 0x10ffff)) + s[i + 1:]
        elif op == 5:
            s = s[i:]
        else:
            s = s[:i] + junk + s[j:]
    return s


def fixture_texts(*names):
    """the captured pages with these relative paths under tests/pages or
    tests/fixtures. one that is in neither (tests/fixtures is gitignored)
    skips the test, named: dropped in silence, the seeds and every random
    input drawn after them differed from one checkout to another, and a
    crash found here did not reproduce there (review 2026-11-27)."""
    out = []
    for name in names:
        found = [root / name for root in (PAGES, FIXTURES) if (root / name).is_file()]
        if not found:
            pytest.skip(f"{name}: a capture under tests/fixtures, which is not in this checkout")
        out += [path.read_text("utf-8", "replace") for path in found]
    return out


def text_inputs(rng, words, seeds=(), html=True, surrogates=True):
    """ROUNDS strings: mutations of `seeds`, random markup built from
    `words`, hostile tokens, deep nesting and random text."""
    out = [*seeds, "", *rng.sample(HOSTILE, 12)]
    while len(out) < ROUNDS + len(seeds) + 13:
        r = rng.random()
        if seeds and r < 0.45:
            out.append(mutate(rng, rng.choice(seeds)))
        elif html and r < 0.7:
            out.append(rand_html(rng, words))
        elif r < 0.8:
            out.append(deep(rng))
        else:
            out.append(rand_text(rng, rng.randint(0, 300)))
    return out if surrogates else [_no_surrogates(s) for s in out]


def json_inputs(rng, words, seeds=(), top=None):
    """ROUNDS json values: subtree mutations of `seeds`, values built from
    `words`, and null, lists and strings where an object belongs. `top`
    (dict or list) keeps the top level to what the caller already checks."""
    out = [*seeds, None, [], {}, "", 0, float("nan"), [None], {"": None}]
    while len(out) < ROUNDS + len(seeds) + 8:
        if seeds and rng.random() < 0.5:
            value = rng.choice(seeds)
            for _ in range(rng.randint(1, 5)):
                value = mutate_json(rng, value, words)
            out.append(value)
        else:
            out.append(rand_json(rng, words))
    if top is not None:
        out = [v if isinstance(v, top) else ({"x": v} if top is dict else [v]) for v in out]
    return out


# --- the harness -------------------------------------------------------------


def _where(e):
    frames = []
    tb = e.__traceback__
    while tb is not None:
        frames.append(f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}")
        tb = tb.tb_next
    return " < ".join(reversed(frames[-3:]))


def _short(x, n=300):
    text = repr(x)
    return text if len(text) <= n else f"{text[:n]}... ({len(text)} chars)"


def check(fn, inputs, allowed=()):
    """call fn on every input; fail on an exception outside `allowed` or a
    call slower than LIMIT_S, naming the first input of each failure."""
    allowed = tuple(allowed)
    seen = {}
    for x in inputs:
        # cpu, not the clock: a busy machine read as a slow parser (2.9 s on
        # bytes(range(256)) * 20, 0.05 s of it cpu, review 2026-11-27); a hang
        # is the watchdog's
        started = time.process_time()
        try:
            fn(x)
        except allowed:
            pass
        except Exception as e:  # noqa: BLE001 - every escape is a finding, collected and reported below
            seen.setdefault((type(e).__name__, _where(e)),
                            f"{type(e).__name__}: {str(e)[:200]} at {_where(e)}\n    input: {_short(x)}")
        took = time.process_time() - started
        if took > LIMIT_S:
            seen.setdefault(("slow",), f"took {took:.1f}s of cpu\n    input: {_short(x)}")
    assert not seen, f"{getattr(fn, '__qualname__', fn)}:\n" + "\n".join(seen.values())


@pytest.fixture
def rng(request):
    return random.Random(request.node.name)


def test_the_harness_times_a_call_by_its_cpu_and_names_a_missing_capture(monkeypatch):
    monkeypatch.setitem(globals(), "LIMIT_S", 0.05)
    check(time.sleep, [0.2])  # waits, as a busy machine makes a parser wait: no cpu
    with pytest.raises(AssertionError, match=r"took \d+\.\ds of cpu"):
        check(lambda n: sum(range(n)), [10 ** 7])
    with pytest.raises(pytest.skip.Exception, match="^sites/no-such-capture.html: a capture under tests/fixtures, "
                                                    "which is not in this checkout$"):
        fixture_texts("sites/no-such-capture.html")


def test_no_test_module_is_loaded_a_second_time_under_the_tests_package():
    # `from tests import test_formats, test_repo` ran both module bodies again
    # beside pytest's own test_formats and test_repo, two FakeRepo classes
    # among them; the builders two files share are in tests/helpers.py
    assert sorted(m for m in sys.modules if m.startswith("tests.test_")) == []


def test_rand_text_mixes_in_every_hostile_token(rng):
    # HOSTILE[:120] left the last two tokens out of every text rand_text built
    text = rand_text(rng, 3000)
    assert ("{" * 300 in text, "(" * 400 in text) == (True, True)


# --- engines -----------------------------------------------------------------

# what engines.run reports as the engine's own failure; anything else is
# reported as "internal error, a weltsuche bug"
ENGINE_ERRORS = (ParseError, QueryError, NeedsLogin, net.Blocked, net.RateLimited, net.Rejected, net.Resting,
                 tor.Refusal, RequestException)

# captured answers per engine, under tests/pages/<engine>/ or tests/fixtures
_ENGINE_PAGES = {"naver": ["engines/naver-web.html"], "naver_blog": ["engines/naver-blog.html"],
                 "reddit": ["redlib/search.html", "redlib/search_week.html"]}
# searches that go through the real browser or tor; their parsers are fed
# directly below
_NOT_THROUGH_HTTP = {"amazon", "vimeo", "ahmia", "darksearch", "notevil"}


class _Resp:
    def __init__(self, body, url):
        self.text = body
        self.content = body.encode("utf-8", "surrogatepass")
        self.status_code = 200
        self.headers = {"content-type": "text/html; charset=utf-8"}
        self.url = url
        self.cookies = {}

    def json(self):
        return json.loads(self.text)


class _Breakers:
    async def open(self, *a, **k):
        pass

    async def all(self):
        return {}


_CONFIG = config()


class FakeHttp:
    """every request answers 200 with the same body; one past the request's
    max_bytes is refused as net.Http refuses it. `data_dir` is the data
    folder an engine keeps its files in (iuphar's): test_engine_search sets
    a fresh one."""

    data_dir = None

    def __init__(self, body):
        self.body = body
        self.config = _CONFIG
        self.breakers = _Breakers()
        # the runtime's cache, which the reddit engine reads its instance list from
        self.cache = NullCache()

    async def request(self, name, method, url, max_bytes=None, **kw):
        resp = _Resp(self.body, url)
        if max_bytes is not None and len(resp.content) > max_bytes:
            raise net.TooLarge(f"{url} answered more than {max_bytes} bytes; not read further")
        return resp

    async def get(self, name, url, **kw):
        return _Resp(self.body, url)

    async def post(self, name, url, **kw):
        return _Resp(self.body, url)

    async def has_cookie(self, *a, **k):
        return True

    async def import_cookies(self, *a, **k):
        pass

    async def warm_up(self, *a, **k):
        pass

    def session_name(self, name, profile):
        return name


def _engine_bodies(rng, name, mod):
    words = module_words(mod)
    seeds = []
    for path in sorted((PAGES / name).glob("*")) if (PAGES / name).is_dir() else []:
        seeds.append(path.read_text("utf-8", "replace"))
    seeds += fixture_texts(*_ENGINE_PAGES.get(name, []))
    # an engine hands an anubis toll page to anubis.pay, which needs a real
    # session; tests/test_tolls.py tests the tolls (startpage's anubis.html
    # fixture reached it with FakeHttp, 2026-11-28)
    seeds = [s for s in seeds if not anubis.detect(s)]
    json_seeds = []
    for s in seeds:
        try:
            json_seeds.append(json.loads(s))
        except ValueError:
            pass
    bodies = text_inputs(rng, words, seeds, surrogates=False)
    if "json" in inspect.getsource(mod):
        bodies += [_no_surrogates(json.dumps(v, ensure_ascii=rng.random() < 0.5))
                   for v in json_inputs(rng, words, json_seeds, top=dict)]
    return bodies


@pytest.mark.parametrize("name", sorted(set(engines.MODULES) - _NOT_THROUGH_HTTP))
def test_engine_search(name, rng, tmp_path, monkeypatch):
    # a folder of its own: iuphar reads a copy stored there before it downloads
    monkeypatch.setattr(FakeHttp, "data_dir", tmp_path)
    mod = engines.MODULES[name]
    lang, region = ("de", "DE") if name in ("rechtsinformationen", "kleinanzeigen", "geizhals", "idealo") else ("en", "US")

    with asyncio.Runner() as runner:
        check(lambda body: runner.run(_search(mod, body, lang, region)), _engine_bodies(rng, name, mod), ENGINE_ERRORS)


async def _search(mod, body, lang="en", region="US"):
    """the hits of one search answered with `body`, as the reply carries them."""
    if hasattr(mod, "_catalogue"):
        mod._catalogue.update(at=0.0, records=[])  # ema keeps its catalogue between searches
    hits = engine_common.clean_hits(await mod.search(FakeHttp(body), "test query", lang, region, 10), 10)
    return [h.model_dump_json() for h in hits]


@pytest.mark.parametrize("name", sorted(_NOT_THROUGH_HTTP))
def test_engine_parse(name, rng):
    mod = engines.MODULES[name]
    check(lambda body: [h.model_dump_json() for h in engine_common.clean_hits(mod.parse(body), 10)],
          text_inputs(rng, module_words(mod), surrogates=False), ENGINE_ERRORS)


# inputs the fuzzer found: an answer of another shape than the api documents
# is drift (ParseError), never an AttributeError reported as a weltsuche bug
_ENGINE_CASES = [
    ("crates", '{"crates": ["x"]}'),
    ("codeberg", '{"data": 1.5}'),
    ("csdn", '{"result_vos": {"a": 1}}'),
    ("wikipedia", '{"query": []}'),
    ("stackexchange", '{"items": [{"tags": 5}], "backoff": {}}'),
    ("github", '{"items": [{"html_url": {"a": 1}}]}'),
    ("openfda", '{"results": [{"effective_time": ["x"]}]}'),
    ("youtube", '{"contents": "x"}'),
    ("bilibili", '{"code": 0, "data": {"result": [["x"]]}}'),
    ("velog", '{"errors": {"a": 1}}'),
    ("crates", "[" * 100_000),
]


@pytest.mark.parametrize("name,body", _ENGINE_CASES)
def test_engine_regressions(name, body):
    with pytest.raises(ParseError):
        asyncio.run(_search(engines.MODULES[name], body))


def test_engine_hit_with_a_lone_surrogate_serializes():
    # json keeps "\ud83d" (half of a cut emoji) as a lone surrogate, which
    # utf-8 cannot write: the whole search reply failed to serialize
    hits = asyncio.run(_search(engines.MODULES["crates"], '{"crates": [{"name": "a\\ud83d", "description": "b"}]}'))
    assert json.loads(hits[0])["title"] == "a\ufffd"


# --- site readers ------------------------------------------------------------

# (parser, captured page), the parser taking the page's html
_SITE_HTML = [
    (s_common.json_scripts, None), (s_common._meta, None),
    (lambda h: s_instagram.meta_post(h, "Cabc123"), "sites/instagram-post.html"),
    (lambda h: s_instagram.instagram_profile(h, "alice"), "sites/instagram-profile.html"),
    (lambda h: s_instagram.threads_profile(h, "alice"), None),
    (s_linkedin.linkedin_job_text, "sites/linkedin-job.html"),
    (s_linkedin.linkedin_job_cards, "sites/linkedin-jobs.html"),
    (lambda h: s_quora.quora_answers(h, "What-is-x"), "sites/quora-question.html"),
    (s_reddit.reddit_check, "sites/reddit-check.html"),
    (s_reddit.reddit_answer, "sites/reddit-check.html"),
    (s_reddit.reddit_thread, "sites/reddit-post.html"),
    (s_reddit.reddit_more, "sites/reddit-post.html"),
    (s_reddit.reddit_listing, "sites/reddit-post.html"),
    (s_reddit.reddit_more_posts, "sites/reddit-post.html"),
    (lambda h: s_tiktok.tiktok_text(s_tiktok.tiktok_scope(h)), "sites/tiktok-video.html"),
    (lambda h: s_tiktok.tiktok_caption_track(s_tiktok.tiktok_scope(h)), "sites/tiktok-video.html"),
    (s_tiktok.vtt_transcript, None),
    (s_youtube.youtube_listing, "sites/youtube-channel.html"),
    (s_youtube._transcript, None),
    (s_weibo._weibo_text, None),
]
_SITE_HTML_IDS = ["json_scripts", "meta", "meta_post", "instagram_profile", "threads_profile", "linkedin_job_text",
                  "linkedin_job_cards", "quora_answers", "reddit_check", "reddit_answer", "reddit_thread", "reddit_more",
                  "reddit_listing", "reddit_more_posts", "tiktok", "tiktok_caption_track", "vtt_transcript", "youtube_listing", "youtube_transcript", "weibo_text"]
# reddit_answer and the transcript readers say a changed shape with
# ValueError, which their callers turn into the reply's error
_SITE_RAISES = {s_reddit.reddit_answer: ValueError, s_youtube._transcript: ValueError,
                s_tiktok.vtt_transcript: ValueError}


@pytest.mark.parametrize("i", range(len(_SITE_HTML)), ids=_SITE_HTML_IDS)
def test_site_html_readers(i, rng):
    fn, page = _SITE_HTML[i]
    words = module_words(s_common, s_instagram, s_linkedin, s_quora, s_reddit, s_tiktok, s_youtube, s_weibo)
    allowed = (ApiError, _SITE_RAISES.get(fn, ApiError))
    check(fn, text_inputs(rng, words, fixture_texts(page) if page else (), surrogates=False), allowed)


# (reader, its arguments as json kinds: dict or list), fed json the api sent
_SITE_JSON = [
    (s_bilibili.bilibili_text, (dict, list)), (s_bluesky.bluesky_profile_text, (dict, list)),
    (s_codehosts.github_issue_text, (dict, list)), (s_hn.hn_text, (dict,)), (s_imdb.imdb_title_text, (dict,)),
    (s_imdb.imdb_name_text, (dict,)), (s_mastodon.mastodon_status_lines, (dict,)),
    (s_weibo.weibo_post_lines, (dict,)), (s_x.x_conversation_text, (dict,)), (s_x.x_syndication_text, (dict,)),
]


@pytest.mark.parametrize("i", range(len(_SITE_JSON)), ids=[f.__name__ for f, _ in _SITE_JSON])
def test_site_json_readers(i, rng):
    fn, kinds = _SITE_JSON[i]
    words = module_words(s_bilibili, s_bluesky, s_codehosts, s_hn, s_imdb, s_mastodon, s_weibo, s_x)
    seeds = [json.loads(t) for t in fixture_texts("sites/fxtwitter-conversation.json")] \
        if fn is s_x.x_conversation_text else []
    columns = [json_inputs(rng, words, seeds if k is dict else (), top=k) for k in kinds]
    check(lambda args: fn(*args), list(zip(*columns)), (ApiError,))


# inputs the fuzzer found: an api answer of another shape is the route's
# ApiError, which fetch reports and follows with the next route
_SITE_JSON_CASES = [
    (s_bilibili.bilibili_text, ({"owner": [1]}, [])),
    (s_bilibili.bilibili_text, ({}, [None])),
    (s_bluesky.bluesky_profile_text, ({}, {"feed": [{"post": [1]}]})),
    (s_codehosts.github_issue_text, ({"pull_request": {"merged_at": {"a": 1}}}, [])),
    (s_codehosts.github_issue_text, ({}, [None])),
    (s_mastodon.mastodon_status_lines, ({"created_at": True},)),
]


@pytest.mark.parametrize("fn,args", _SITE_JSON_CASES)
def test_site_json_regressions(fn, args):
    with pytest.raises(ApiError):
        fn(*args)


def test_site_json_readers_of_another_shape_raise_api_error():
    # found at 400 rounds: the readers that had passed at 40
    for fn, arg in ((s_hn.hn_text, {"author": "a", "url": ["x"]}), (s_imdb.imdb_title_text, {"titleText": "x"}),
                    (s_imdb.imdb_name_text, {"nameText": [1]}),
                    (s_x.x_conversation_text, {"status": {}, "thread": 5}),
                    (s_x.x_syndication_text, {"text": {"a": 1}})):
        with pytest.raises(ApiError):
            fn(arg)


def test_site_timestamp_of_another_type_is_no_date():
    # _iso said "" for a timestamp it cannot read, but a list raised TypeError
    assert s_common._iso([1]) == ""
    assert "views" in s_bilibili.bilibili_text({"pubdate": [1]}, [])


_SITE_URLS = [s_codehosts.raw_file_url, s_shops.amazon_asin, s_shops.airbnb_room_url, s_stack.stackexchange_target,
              s_table.match]


def url_inputs(rng):
    hosts = ["github.com", "gitlab.com", "www.reddit.com", "x.com", "www.youtube.com", "youtu.be", "amazon.de",
             "www.airbnb.com", "stackoverflow.com", "m.weibo.cn", "news.ycombinator.com", "mastodon.social",
             "[::1]", "127.0.0.1", "xn--fa-hia.de", "fa\u00df.de", "a..b", "example.com:99999", "@", ""]
    out = []
    for _ in range(ROUNDS):
        path = "/".join(rng.choice(["", "a", "status", "watch", "dp", "rooms", "questions", "r", "comments",
                                    "blob", "-", "%2F", "..", rand_text(rng, 5), "9" * rng.randint(1, 30)])
                        for _ in range(rng.randint(0, 6)))
        query = rng.choice(["", "?v=" + rand_text(rng, 11), "?id=1&id=2", "?" + rand_text(rng, 20), "?cid=" + "9" * 30])
        url = f"{rng.choice(['https', 'http', 'ftp', ''])}://{rng.choice(hosts)}/{path}{query}"
        out.append(mutate(rng, url) if rng.random() < 0.3 else url)
    return out + rng.sample(HOSTILE, 20)


def _splits(url):
    try:
        urlsplit(url)
    except ValueError:
        return False
    return True


@pytest.mark.parametrize("fn", _SITE_URLS, ids=lambda f: f.__name__)
def test_site_url_parsers(fn, rng):
    # fetch refuses a url urlsplit cannot read before any site route sees it
    # (fetch._unreadable), so the routes get only urls that split
    check(fn, [u for u in url_inputs(rng) if _splits(u)], (ApiError,))


# --- forums, text ------------------------------------------------------------


def test_forums_thread(rng):
    pages = fixture_texts(*(f"forums/{p.name}" for p in sorted((PAGES / "forums").glob("*.html"))))
    check(lambda h: forums.thread(h, "https://forum.example.com/t/1"),
          text_inputs(rng, module_words(forums), pages, surrogates=False))


_TEXT_FNS = {"visible_text": text_mod.visible_text, "script_chars": text_mod.script_chars,
             "head_meta": text_mod.head_meta, "excerpt": lambda t: text_mod.excerpt(t, 50), "tokens": text_mod.tokens,
             "tidy": text_mod.tidy, "cut": lambda t: text_mod.cut(t, 0, 100, 30),
             "chars_for": lambda t: text_mod.chars_for(t, 50)}


@pytest.mark.parametrize("name", list(_TEXT_FNS))
def test_text(name, rng):
    pages = [p.read_text("utf-8", "replace") for p in sorted(PAGES.glob("*/*.html"))[:4]]
    check(_TEXT_FNS[name], text_inputs(rng, module_words(text_mod), pages, surrogates=False))


def test_decode_html(rng):
    types = ["", "text/html", "text/html; charset=utf-8", "text/html; charset=shift_jis", "text/html; charset=nope",
             "text/html; charset=utf-7", "text/html; charset=" + "x" * 300, "text/html; charset=\x00", "charset=utf-16"]
    bodies = [b"", b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff\x00", b'<meta charset="cp1251">\xe0\xe1',
              b'<meta http-equiv="content-type" content="text/html; charset=bogus">x', bytes(range(256)) * 20]
    while len(bodies) < ROUNDS:
        bodies.append(mutate(rng, rng.choice(bodies[:7]) + rand_html(rng, ["meta", "charset"]).encode("utf-8")))
    check(lambda b: (text_mod.decode_html(b, rng.choice(types)), text_mod.is_html(rng.choice(types), b)), bodies)


# --- formats -----------------------------------------------------------------


def _zip_of(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data.encode("utf-8", "surrogatepass") if isinstance(data, str) else data)
    return buf.getvalue()


def _office_seeds():
    pres = (f'<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" {R}>'
            '<p:sldIdLst><p:sldId id="256" r:id="s1"/></p:sldIdLst></p:presentation>')
    slide = ('<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
             'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:p><a:r><a:t>hello</a:t></a:r>'
             "</a:p></p:sld>")
    odf = ('<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
           'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
           'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"><office:body>{}</office:body>'
           "</office:document-content>")
    cells = ('<table:table table:name="t"><table:table-row table:number-rows-repeated="2">'
             '<table:table-cell table:number-columns-repeated="3" office:value-type="date" '
             'office:date-value="2026-01-01"><text:p>c</text:p></table:table-cell></table:table-row></table:table>')
    zipped = {"docx": _docx(), "xlsx": _xlsx(_DATE_ROWS)}
    out = {kind: {n: z.read(n).decode() for n in z.namelist()}
           for kind, z in ((k, zipfile.ZipFile(v)) for k, v in zipped.items())}
    out["pptx"] = {"ppt/presentation.xml": pres,
                   "ppt/_rels/presentation.xml.rels": _rels(("s1", "slide", "slides/slide1.xml")),
                   "ppt/slides/slide1.xml": slide}
    out["epub"] = {"mimetype": "application/epub+zip",
                   "META-INF/container.xml": '<container><rootfiles><rootfile full-path="b.opf"/></rootfiles>'
                                             "</container>",
                   "b.opf": '<package xmlns="http://www.idpf.org/2007/opf"><manifest><item id="c1" href="one.xhtml"/>'
                            '</manifest><spine><itemref idref="c1"/></spine></package>',
                   "one.xhtml": "<html><body><p>chapter one</p></body></html>"}
    out["odt"] = {"mimetype": "application/vnd.oasis.opendocument.text",
                  "content.xml": odf.format(f"<office:text><text:h>Head</text:h><text:p>para</text:p>{cells}"
                                            "</office:text>")}
    out["ods"] = {"mimetype": "application/vnd.oasis.opendocument.spreadsheet",
                  "content.xml": odf.format(f"<office:spreadsheet>{cells}</office:spreadsheet>")}
    return out


def office_inputs(rng):
    """(kind, bytes): documents with one member's xml mutated, whole files
    with their bytes mutated, and csv."""
    seeds = _office_seeds()
    out = [("csv", b""), ("csv", b"a;b\n1;2\n"), ("csv", b'"' * 5000), ("csv", b"\x00" * 100),
           ("csv", "\u00e4,\u00f6".encode("cp1252"))]
    out += [(kind, _zip_of(members)) for kind, members in seeds.items()]
    words = module_words(formats)
    while len(out) < ROUNDS * 2:
        kind = rng.choice(list(seeds))
        members = dict(seeds[kind])
        r = rng.random()
        if r < 0.6:
            name = rng.choice(list(members))
            members[name] = mutate(rng, members[name]) if rng.random() < 0.7 else rand_html(rng, words)
            out.append((kind, _zip_of(members)))
        elif r < 0.85:
            out.append((kind, mutate(rng, _zip_of(members))))
        else:
            out.append(("csv", mutate(rng, b'a,b,c\n1,2,3\n"x\ny",z,\n')))
    return out


def test_office_text(rng):
    charsets = ["", "text/csv; charset=latin-1", "text/csv; charset=nope"]

    def one(arg):
        kind, data = arg
        body = io.BytesIO(data)
        formats.office_text(body, kind, 100_000, rng.choice(charsets))
        formats.zip_directory_size(body)
        formats.office_kind("application/octet-stream", "https://example.com/f", data[:4096], "f.bin")
    check(one, office_inputs(rng), (DocumentError,))


_SITEMAP = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://'
            "example.com/a?x=1&amp;y=2</loc><lastmod>2026-01-01</lastmod></url><url><loc>"
            "<![CDATA[https://example.com/b]]></loc></url></urlset>")
_RSS = ('<rss version="2.0" xml:base="https://example.com/"><channel><item><title>A</title><link>/a</link><pubDate>'
        "Tue, 10 Jun 2025 04:00:00 GMT</pubDate><description>&lt;b&gt;x&lt;/b&gt;</description></item></channel></rss>")
_ATOM = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title><link rel="alternate" href="b"/>'
         "<updated>2026-01-01T00:00:00Z</updated><summary>s</summary></entry></feed>")


def test_sitemap_and_feed(rng):
    seeds = [_SITEMAP, _RSS, _ATOM, *fixture_texts("google_news/search.xml", "bing_news/search.xml", "papers/jats.xml")]

    def one(xml):
        formats.sitemap(xml, 100, [])
        formats.feed(xml, "https://example.com/feed", 50, [])
    check(one, text_inputs(rng, module_words(formats), seeds, surrogates=False))


def test_json_feed(rng):
    seed = {"version": "https://jsonfeed.org/version/1.1", "items": [
        {"id": "1", "url": "/a", "title": "A", "content_html": "<p>x</p>", "date_published": "2026-01-01T00:00:00Z"}]}
    check(lambda d: formats.json_feed(d, "https://example.com/feed.json"),
          json_inputs(rng, module_words(formats) + ["version", "items"], [seed]))


def test_structured_and_link_words(rng):
    seed = ('<script type="application/ld+json">{"@type":"Article","name":"x"}</script>'
            '<meta property="og:title" content="t"><script id="__NEXT_DATA__" type="application/json">{"a":[1]}'
            '</script><script>window.__INITIAL_STATE__ = {"b": 2};</script><a href=/x>link words</a>')
    pages = [seed, *(p.read_text("utf-8", "replace") for p in sorted(PAGES.glob("*/*.html"))[:3])]

    def one(h):
        formats.structured(h, 2000, 5000)
        formats.link_words(h)
    check(one, text_inputs(rng, module_words(formats), pages, surrogates=False))


def test_gzip(rng):
    seeds = [gzip.compress(b"hello " * 100), gzip.compress(b"a") + gzip.compress(b"b") + b"junk", b"\x1f\x8b", b""]

    def one(data):
        formats.gzip_start(data, 4096)
        formats.gunzip(io.BytesIO(data), 10_000)
    check(one, seeds + [mutate(rng, rng.choice(seeds)) for _ in range(ROUNDS)])


def test_disposition_name(rng):
    names = ['attachment; filename="a.pdf"', "attachment; filename*=UTF-8''%E2%82%AC.pdf", "filename*=x''",
             'inline; filename="../../x"', "attachment; filename*=utf-8'en'%ff%fe", 'filename="' + "a" * 5000]
    # a header value is decoded strictly (curl_cffi), so it holds no lone surrogate
    check(formats.disposition_name, [_no_surrogates(v) for v in names + [mutate(rng, rng.choice(names))
                                                                         for _ in range(ROUNDS)] + rng.sample(HOSTILE, 20)])


# --- jsonshape, pdftext ------------------------------------------------------


def json_texts(rng, words):
    out = ['{"a": [1, 2, {"b": null}]}', ")]}'\n{\"a\": 1}", "cb({\"a\": 1});", "while(1);[1]", "\ufeff[]", "1e999",
           "-0", "NaN", "[" * 100_000, '{"a":' * 50_000, '"\\ud800"', "9" * 5000, "[1,]", "{'a': 1}"]
    out += [json.dumps(v) for v in json_inputs(rng, words)]
    return out + [mutate(rng, rng.choice(out)) for _ in range(ROUNDS)]


def test_jsonshape_scrubs_raw_surrogates():
    # projects decodes answers with "surrogatepass", which leaves a lone
    # surrogate unescaped: loads looked only for its escape and kept it
    assert jsonshape.loads(b'["\xed\xa0\x80"]'.decode("utf-8", "surrogatepass")) == ["\ufffd"]
    assert jsonshape.loads('["\\ud800"]') == ["\ufffd"]


def test_json_too_deep_is_refused_the_same_on_every_stack():
    # 6,000 levels fit windows' stack and linux's on python 3.14: json.loads read both, so the
    # refusal came only where the stack ran out (ci on linux, 2026-12-01); python 3.13 stops at
    # its recursion limit, about 1,000 (ci on python 3.13, 2026-12-01)
    for depth in (1000, 6000):
        deep = "[" * depth + "]" * depth
        for read in (jsonshape.read, jsonshape.loads, lambda t: jsonshape.raw_read("x = " + t, 4)):
            with pytest.raises(jsonshape.TooDeep, match="more than 900 levels"):
                read(deep)
        with pytest.raises(jsonshape.TooDeep):
            jsonshape.read(deep.encode("utf-16"))
    # brackets inside strings, and those after the value ends, are no nesting
    assert jsonshape.read('["' + "[" * 6000 + '\\"' + "{" * 6000 + '"]') == ["[" * 6000 + '"' + "{" * 6000]
    assert jsonshape.raw_read("[1] " + "[" * 6000, 0) == ([1], 3)
    value = jsonshape.read("[" * 900 + "]" * 900)
    for _ in range(899):
        value = value[0]
    assert value == []


def test_jsonshape_parse(rng):
    def one(raw):
        for jsonp in (False, True):
            try:
                value, _ = jsonshape.parse_json(raw, jsonp)
            except ValueError:
                continue
            jsonshape.scrub(value)
            jsonshape.shape(value, 2000, "")
            jsonshape.example(value)
            jsonshape.deeper_than(value, 40)
    check(one, json_texts(rng, module_words(jsonshape)))


def test_jsonshape_paths(rng):
    paths = ["a.b[0]", "items[*].id", "items[2:5]", "[-1]", "a[", "a]]", "a..b", "['x']", '["a.b"]', "[*][*]",
             "[99999999999999999999]", "[1:2:3]", "a[0x1]", "\\", "a." * 1500, "[" * 3000]
    value = {"a": {"b": [1, {"c": [None, "x" * 50]}]}, "items": [{"id": i} for i in range(5)]}

    def one(path):
        jsonshape.pick(value, jsonshape.parse_path(path))
    check(one, paths + [mutate(rng, rng.choice(paths)) for _ in range(ROUNDS)] + rng.sample(HOSTILE, 30),
          (PathError,))


def _pdf(text="Hello"):
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    stream = f"BT /F1 12 Tf 72 712 Td ({text}) Tj ET".encode()
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        if body is None:
            out += f"{i} 0 obj << /Length {len(stream)} >> stream\n".encode() + stream + b"\nendstream endobj\n"
        else:
            out += f"{i} 0 obj {body} endobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer << /Size {len(objs) + 1} /Root 1 0 R /Info << /Title (t) >> >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(out)


def test_pdf_text(rng):
    seed = _pdf()
    assert pdftext.pdf_text(seed, 5)[0] == "Hello"
    # every error is allowed: fetch and repo report any of them as an
    # unreadable pdf. what counts here is the time a broken file takes
    check(lambda data: pdftext.pdf_text(data, 0.5), [seed] + [mutate(rng, seed) for _ in range(ROUNDS)], (Exception,))


# --- dorks -------------------------------------------------------------------

_DORK_PARTS = ["site:example.com", "-site:a.org", "filetype:pdf", "intitle:x", 'intitle:"a b"', "inurl:docs",
               "intext:y", "allintitle:a b", '"exact phrase"', "-word", "OR", "AND", "|", "(", ")",
               "(site:a.com OR site:b.com)", "after:2026-01-01", "before:2025-13-40", "after:1", "ext:docx",
               "related:x.com", "cache:x", "*", "~word", "+word", "-", '"', "site:", "lang:de", "site:*.gov",
               "-(a OR b)", "((a))", "a OR", "OR b", "site:xn--fa-hia.de", "site:fa\u00df.de", "inurl:", "AROUND(3)"]


def dork_queries(rng):
    out = list(_DORK_PARTS)
    while len(out) < ROUNDS * 2:
        parts = [rng.choice(_DORK_PARTS) if rng.random() < 0.7 else rand_text(rng, rng.randint(1, 8))
                 for _ in range(rng.randint(1, 8))]
        q = " ".join(parts)
        out.append(mutate(rng, q) if rng.random() < 0.3 else q)
    return out + rng.sample(HOSTILE, 30) + [deep(rng) for _ in range(5)]


def test_dorks(rng):
    engines_ = list(dorks.WEB_ENGINES) + ["github", "pubmed", "amazon"]

    def one(q):
        dorks.tokenize(q)
        for engine in rng.sample(engines_, 3):
            dorks.rewrite(q, engine)
            dorks.translate(q, engine)
        dorks.filters(q)
    check(one, dork_queries(rng))


def test_dork_presets(rng):
    def one(q):
        for name in dorks.PRESETS:
            dorks.plan(name, q, rng.choice([None, "de", "zh", "xx", ""]), rng.choice([None, ["pdf"], "xlsx, csv", "@@"]))
        dorks.assign([q, q + " x"], list(dorks.WEB_ENGINES))
    check(one, dork_queries(rng)[:ROUNDS])


# --- sitesearch --------------------------------------------------------------


@functools.cache
def ss_words():
    return module_words(ss_feeds, ss_forms, ss_htmlhits, ss_indexes, ss_opensearch, ss_platforms)


@pytest.mark.parametrize("kind", sorted(ss_feeds.PARSERS))
def test_sitesearch_json_answers(kind, rng):
    m = Method(kind=kind, family=kind, label=kind, url="https://example.com/api/search")
    check(lambda data: ss_feeds._parsed(m, data, "rust async", 10), json_inputs(rng, ss_words()), (_Drift,))


def test_sitesearch_link_urlsplit_refuses_is_no_hit():
    # a result page's href "http://[::1" raised ValueError out of html_hits
    assert ss_htmlhits._absolute("http://[::1/x", "https://forum.example.com/") == ""


def test_sitesearch_pages(rng):
    pages = fixture_texts(*(f"forums/{p.name}" for p in sorted((PAGES / "forums").glob("*.html"))))
    t = ss_site.target("forum.example.com")

    def one(h):
        ss_htmlhits.html_hits(h, "https://forum.example.com/search?q=rust", "rust async", {"forum.example.com"},
                              home=ss_htmlhits.home_links(h, "https://forum.example.com/"))
        ss_htmlhits.unhighlight(h)
        ss_htmlhits.looks_scripted(h)
        ss_htmlhits.challenge(h)
        ss_htmlhits.thin_home(h)
        ss_forms.form_methods(h, "https://forum.example.com/", "https://forum.example.com", ss_site.page_charset(h))
        ss_platforms.detect(h, "https://forum.example.com/", "https://forum.example.com")
        ss_platforms.algolia_config(h)
        ss_platforms.script_urls(h, "https://forum.example.com/", "https://forum.example.com")
        ss_opensearch.opensearch_links(h, "https://forum.example.com/")
        ss_feeds.rss_hits(h, "https://forum.example.com/")
        ss_forms.pattern_methods(t)
    check(one, text_inputs(rng, ss_words(), pages, surrogates=False))


def test_sitesearch_opensearch(rng):
    seed = ('<?xml version="1.0"?><OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">'
            "<ShortName>x</ShortName><InputEncoding>UTF-8</InputEncoding><Url type=\"text/html\" method=\"get\" "
            'template="https://example.com/s?q={searchTerms}&amp;p={startPage?}"/></OpenSearchDescription>')

    def one(text):
        osd = ss_opensearch.parse_opensearch(text, "https://example.com/")
        ss_opensearch.opensearch_methods(osd, "https://example.com")
        for u in osd["urls"]:
            ss_site.fill(u["template"], "a b&c", 10, osd["encoding"], "de")
    check(one, text_inputs(rng, ss_words(), [seed], surrogates=False), (_Drift,))


def test_sitesearch_indexes(rng):
    seeds = {"sphinx": 'Search.setIndex({"docnames":["a"],"filenames":["a.rst"],"titles":["A"],"terms":{"x":0},'
                       '"titleterms":{"a":0},"objects":{"":[[0,0,1,0,"f"]]},"objnames":{"0":["py","function","f"]},'
                       '"objtypes":{"0":"py:function"}})',
             "mkdocs": '{"docs":[{"location":"a/","title":"A","text":"rust async"}]}',
             "mdbook": "window.search = Object.assign(window.search, JSON.parse('{\"doc_urls\":[\"a.html\"],"
                       "\"index\":{\"documentStore\":{\"docs\":{\"0\":{\"body\":\"rust\",\"title\":\"A\"}}}}}'));",
             "ghost": '{"posts":[{"url":"https://example.com/p","title":"rust","excerpt":"async"}]}',
             "json": '[{"url":"/a","title":"rust async"}]'}

    def one(arg):
        kind, text = arg
        data = ss_indexes._parse_index(kind, text)
        if kind == "sphinx":
            ss_indexes.sphinx_search(data, "rust async f", 10, "https://example.com/docs/")
        else:
            ss_indexes.docs_search(data, "rust async", 10, "https://example.com/docs/")
    inputs = list(seeds.items())
    while len(inputs) < ROUNDS * 2:
        kind = rng.choice(list(seeds))
        if rng.random() < 0.5:
            inputs.append((kind, mutate(rng, seeds[kind])))
        else:
            value = json.dumps(json_inputs(rng, ss_words(), [json.loads(seeds["mkdocs"])])[-1])
            inputs.append((kind, f"Search.setIndex({value})" if kind == "sphinx" else value))
    check(one, inputs, (ValueError,))


def test_sitesearch_site_target(rng):
    sites = ["discuss.python.org", "https://docs.python.org/3.12/", "http://[::1]/", "a..b", "xn--/", "fa\u00df.de",
             "https://example.com:99999/", "user@host", "//x", "javascript:x"]
    check(lambda s: ss_site.target(s), sites + url_inputs(rng), (ValueError,))
    check(lambda s: ss_algolia(s), json_inputs(rng, ss_words(), [{"hits": [{"url": "/a", "hierarchy": {"lvl0": "x"}}]}]),
          (_Drift,))


def ss_algolia(data):
    return ss_platforms.algolia_hits(data, 10)


# --- repo --------------------------------------------------------------------

REPO_ERRORS = (rp.models.PackError, rp.models.GitError, rp.models._Failed, rp.models._TooBig, rp.models._TooBroad)


def test_repo_pack(rng, tmp_path):
    fake = FakeRepo({"README.md": b"# demo\n", "src/a.py": b"x = 1\n", "link": b"README.md"}, sub="f" * 40)
    pack = fake.pack()
    path = tmp_path / "p.pack"

    def one(data):
        path.write_bytes(data)
        rp.pack.build_from_pack(path, fake.sha, tmp_path / "s.zip", rng.random() < 0.3)
    check(one, [pack] + [mutate(rng, pack) for _ in range(ROUNDS)], REPO_ERRORS)


def test_repo_objects(rng):
    base = b"the quick brown fox " * 20
    delta, _ = make_delta(base, [("insert", b"THE "), ("copy", 4, 100)])
    tree = b"100644 a.txt\0" + b"\x01" * 20 + b"40000 d\0" + b"\x02" * 20
    commit = b"tree " + b"a" * 40 + b"\nauthor A <a@example.com> 1700000000 -0500\n\nsubject\n"

    def one(data):
        try:
            rp.pack.apply_delta(base, data, 10_000)
        except rp_models._TooLarge:
            pass  # a target past the limit, as apply_delta documents
        rp.pack.tree_entries(data)
        rp.pack.parse_commit("c" * 40, data)
    seeds = [delta, tree, commit]
    check(one, seeds + [mutate(rng, rng.choice(seeds)) for _ in range(ROUNDS * 2)], REPO_ERRORS)


def test_repo_pkt_lines(rng):
    body = (rp.gitproto.pkt("# service=git-upload-pack\n") + rp.gitproto.FLUSH
            + rp.gitproto.pkt(("a" * 40 + " HEAD\0symref=HEAD:refs/heads/main filter\n").encode())
            + rp.gitproto.pkt("a" * 40 + " refs/heads/main\n") + rp.gitproto.pkt("c" * 40 + " refs/tags/v1^{}\n") + rp.gitproto.FLUSH)
    v2 = rp.gitproto.pkt("a" * 40 + " HEAD symref-target:refs/heads/main\n") + rp.gitproto.pkt("b" * 40 + " refs/tags/v1 peeled:"
                                                                              + "c" * 40 + "\n") + rp.gitproto.FLUSH

    def one(data):
        lines = rp.gitproto.pkt_lines(data)
        refs = rp.gitproto.parse_v0("https://example.com/r", lines)
        rp.gitproto.parse_ls_refs(rp.gitproto.Refs(base="https://example.com/r", v2=True), lines)
        for ref in (None, "main", "v1", "a" * 7, "refs/heads/main"):
            try:
                rp.gitproto.resolve_ref(refs, rp.source.parse_source("https://github.com/o/r/tree/main/x"), ref)
            except rp.models._Failed:
                pass
    check(one, [body, v2] + [mutate(rng, rng.choice([body, v2])) for _ in range(ROUNDS)], REPO_ERRORS)


def test_repo_archive(rng, tmp_path):
    tar = _tar([("p-1/", "dir", b""), ("p-1/README", "file", b"hello\n"), ("p-1/up", "link", b"../x")])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("pkg/mod.py", b"print(1)\n")
        z.writestr("../escape.txt", b"no\n")
    seeds = [tar, buf.getvalue(), gzip.compress(b"x" * 600)]
    path = tmp_path / "a.tar.gz"

    def one(data):
        path.write_bytes(data)
        rp.archive.build_from_archive(path, tmp_path / "s.zip")
    check(one, seeds + [mutate(rng, rng.choice(seeds)) for _ in range(ROUNDS)], REPO_ERRORS)


def test_repo_names_and_globs(rng):
    globs = ["**/*.pdf", "*.{ts,tsx}", "src/**", "!tests/**", "{a,{b,c}}", "{" * 50, "[a-", "**/**/**/**", "a,b,,c",
             "{a,b}{c,d}{e,f}{g,h}{i,j}{k,l}{m,n}{o,p}{q,r}{s,t}{u,v}", "\\", "*" * 500, "?" * 100, "[!]]"]
    paths = ["src/a.py", "README.md", "a/b/c/d/e.pdf", "", "/", "..", "x" * 300]

    def one(g):
        test = rp.globs.matcher(rng.choice(["", "src", "src/a.py", "..", "/abs"]), g)
        for p in paths:
            test(p)
        rp_archive.member_path(g)
    check(one, globs + [mutate(rng, rng.choice(globs)) for _ in range(ROUNDS)] + rng.sample(HOSTILE, 20), REPO_ERRORS)


def test_repo_slice_and_source(rng):
    texts = ["", "a\nb\nc", "\n" * 5000, "x" * 100_000, "a\r\nb\rc\u2028d\x85e", "\ud800\n\udfff"]

    def one(t):
        for line, offset in ((1, None), (None, 0), (3, None), (None, len(t) - 1), (10**9, None), (None, -5), (0, None)):
            rp_actions.slice_text(t, line, offset, 50)
    check(one, texts + [rand_text(rng, rng.randint(0, 400)) for _ in range(ROUNDS)])
    check(rp.source.parse_source, url_inputs(rng) + ["owner/repo", "npm:@scope/x@1", "pypi:x==1", "crates:x@", "o/r/../x",
                                             "https://github.com/o", "git@github.com:o/r.git"],
          (ValueError, rp.models._Failed))


def test_repo_grep_pattern(rng):
    pats = ["(a+)+$", "(a|aa)+", "[", "\\", "(?P<x>", "a{1000000}", "(?i)x", "\\p{L}", "a" * 3000, "(" * 200]
    check(lambda p: rp.grep.compile_pattern(p, rng.random() < 0.5, rng.random() < 0.3),
          pats + [mutate(rng, rng.choice(pats)) for _ in range(ROUNDS)])


# --- papers ------------------------------------------------------------------


def test_papers_ids(rng):
    ids = ["10.1000/xyz123", "doi:10.1038/nature12373", "https://doi.org/10.1000/x%2Fy", "PMC123456", "pmid:123",
           "12345678", "arXiv:2101.00001v2", "hep-th/9901001", "https://arxiv.org/abs/2101.00001",
           "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1/", "10." + "1" * 300 + "/x", "10.1000/" + "x" * 5000,
           "https://www.sciencedirect.com/science/article/pii/S0000000000000000", "https://[::1/"]

    def one(v):
        try:
            papers.identify(v)
        except papers.Unusable:
            pass
        papers.clean_doi(v)
        papers.doi_in(v)
        papers.pmcid(v)
        papers.pii_in(v)
        papers.paywalled(v)
        papers.carries_title(v, "a paper title here")
    check(one, ids + [mutate(rng, rng.choice(ids)) for _ in range(ROUNDS)] + rng.sample(HOSTILE, 20))


def test_papers_pages(rng):
    pages = fixture_texts("papers/article.html", "papers/highwire.html")
    check(papers.page_meta, text_inputs(rng, module_words(papers), pages, surrogates=False))


def test_papers_xml(rng):
    seeds = fixture_texts("papers/jats.xml") + [
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/2101.00001v1</id><title>T</title>'
        "<summary>S</summary><author><name>A</name></author><published>2021-01-01T00:00:00Z</published></entry></feed>"]

    def one(xml):
        for read in (papers.jats_text, papers.arxiv_meta):
            try:
                read(xml)
            except papers.RouteFailed:
                pass  # the route's documented failure for xml that is no jats or arxiv answer
    check(one, text_inputs(rng, module_words(papers), seeds, surrogates=False))


@pytest.mark.parametrize("fn", [papers.crossref_meta, papers.openalex_meta, papers.europepmc_meta],
                         ids=lambda f: f.__name__)
def test_papers_json(fn, rng):
    def one(data):
        found = SimpleNamespace(notes=[], tried=[])
        meta = papers.merge({"doi": "", "pmid": "", "pmcid": "", "arxiv": ""}, papers._meta_of(found, "x", fn, data))
        papers.clean_doi(meta.get("doi") or "")
        papers._open_locations(found, data)
    check(one, json_inputs(rng, module_words(papers), top=dict))


def test_paper_ids_urlsplit_refuses_are_unusable():
    # "never raises", says the paper tool: a url urlsplit refuses raised ValueError
    with pytest.raises(papers.Unusable):
        papers.identify("https://[::1/")


def test_paper_candidate_urls_of_another_shape_are_skipped():
    # an open location's pdf_url that urlsplit refuses, or an object where the
    # url belongs, raised out of _Reader.take and ended the whole paper read
    async def never(url, rescue):
        raise AssertionError("not read")
    found = SimpleNamespace(notes=[], tried=[])
    reader = papers._Reader(never, found)
    assert asyncio.run(reader.take("openalex pdf_url", "https://[::1/x.pdf")) is False
    assert asyncio.run(reader.take("openalex pdf_url", {"url": "https://example.com/x.pdf"})) is False
    assert found.tried == ["openalex pdf_url: https://[::1/x.pdf: not a url that can be read"]


def test_paper_metadata_of_another_shape_is_a_note():
    # europe pmc's authorString as an object raised AttributeError out of the
    # whole paper read: that source is left out, and the reply says why
    found = SimpleNamespace(notes=[], tried=[])
    assert papers._meta_of(found, "europe pmc", papers.europepmc_meta, {"authorString": {"a": 1}}) is None
    assert found.notes and found.notes[0].startswith("metadata: europe pmc: the answer has another shape")
    assert papers._meta_of(found, "crossref", papers.crossref_meta, {"DOI": {"a": 1}}) is None
    assert papers._open_locations(found, {"locations": [5]}) == []
    assert found.tried[0].startswith("openalex: the answer has another shape")


# --- maps --------------------------------------------------------------------


def rand_array(rng, depth=0):
    """google's positional json: lists of every length, nested."""
    if depth > 6 or rng.random() < 0.2 + 0.1 * depth:
        return rng.choice([None, 0, 1.5, -200.0, 1e308, float("nan"), "x", "0x1:0x2", "", "ChIJ" + "A" * 20,
                           rand_text(rng, 8), True, [], {}])
    # a wide list (google's place array has 200 slots) holds mostly leaves,
    # or the value grows to millions of nodes
    n = rng.choice([0, 1, 2, 5, 12, 20, 40, 70, 90])
    return [rand_array(rng, depth + 1 if n < 15 or rng.random() < 0.1 else 7) for _ in range(n)]


def test_maps_google_json(rng):
    def one(data):
        maps.search_infos(data)
        maps.parse_search(data, 20)
        maps.single_match(data)
        maps.search_anchor(data)
        for info in (data, maps._at(data, 0), maps._at(data, 6)):
            maps.place_from_info(info)
            maps.details_from_info(info, "q")
        maps.parse_directions(data)
    # google's answers come through jsonshape.parse_json, which scrubs lone surrogates
    check(one, [jsonshape.scrub(v) for v in [rand_array(rng) for _ in range(ROUNDS * 2)] + json_inputs(rng, ["x"])],
          (maps.MapsError,))


def test_maps_osm_json(rng):
    words = module_words(maps)

    def one(found):
        maps.best_nominatim(found if isinstance(found, list) else [found], "de")
        maps.place_from_osm(found, "cafe", "en")
        maps.place_from_nominatim(found)
        maps.place_from_photon(found)
        maps.parse_osrm(found, "driving", "osrm", ("a", "b"))
        maps.parse_transitous(found)
    check(one, json_inputs(rng, words), (maps.MapsError,))


def test_maps_text(rng):
    pages = ['<div role="feed"><div role="article"><a aria-label="Cafe" href="/maps/place/x/data=!3d1.5!4d2.5"></a>'
             "4.5(120) Cafe</div></div>", '<div aria-label="45% busy at 6 PM."></div>',
             '<link href="/maps/preview/place?x=1&amp;pb=!1m2" as="fetch" rel="preload">']

    def one(h):
        maps.parse_cards(h)
        maps.parse_popular_times(h)
        maps.preload_url(h)
    check(one, text_inputs(rng, module_words(maps), pages, surrogates=False), (maps.MapsError,))
    urls = ["https://www.google.com/maps/place/Cafe/@1.5,2.5,17z/data=!3m1!4b1!4m6!3m5!1s0x1:0x2!8m2!3d1!4d2",
            "https://maps.google.com/?cid=12345678901234567890", "https://goo.gl/maps/x", "45.5,-73.5",
            "https://www.google.com/maps/search/?api=1&query=x&query_place_id=ChIJN1t_tDeuEmsRUsoyG83frY4"]

    def one_url(u):
        maps.parse_maps_url(u)
        maps.latlon(u)
        # places clips its query to MAX_TEXT_CHARS before it splits it
        maps.split_near(u[:maps.MAX_TEXT_CHARS])
        maps.near_me(u[:maps.MAX_TEXT_CHARS])
        maps.fid_from_place_id(u)
        maps.fid_from_cid(u)
        maps.pb_text(u)
    check(one_url, urls + url_inputs(rng) + [mutate(rng, rng.choice(urls)) for _ in range(ROUNDS)], (maps.MapsError,))


def test_maps_open_api_json_is_scrubbed():
    # nominatim, photon and osrm answers were read with json.loads alone: a
    # lone surrogate in a place name failed the reply's serialization
    rt = SimpleNamespace(http=FakeHttp('[{"name": "a\\ud800"}]'))
    assert asyncio.run(maps._open_get(rt, "nominatim", "https://nominatim.example.com/s", {}, "en")) == [
        {"name": "a\ufffd"}]


def test_maps_url_whose_host_urlsplit_refuses():
    # "https://www.google.com[/..." as a places query raised ValueError out of
    # the tool; the query part is read without the host
    assert maps.parse_maps_url("https://www.google.com[/maps/search/?api=1&query=Cafe")[2] == "Cafe"


# --- suggest -----------------------------------------------------------------

_SUGGEST_SEEDS = {
    "opensearch": '["q", ["q one", "q two"]]', "google": '["q",["q one"],[],{"google:suggesttype":["QUERY"]}]',
    "youtube": 'window.google.ac.h(["q",[["q one",0]],{}])', "duckduckgo": '[{"phrase":"q one"}]',
    "baidu": 'window.baidu.sug({q:"q",p:false,s:["q one"]});', "wikipedia": '["q",["Q"],[""],["https://x/Q"]]',
}


@pytest.mark.parametrize("name", sorted(n[6:] for n, f in vars(suggest).items()
                                         if n.startswith("parse_") and f.__module__ == suggest.__name__))
def test_suggest_parsers(name, rng):
    fn = getattr(suggest, f"parse_{name}")
    seeds = [_SUGGEST_SEEDS.get(name, '["q", ["q one"]]')]
    # the answer comes through suggest.decode, which replaces what does not decode
    texts = text_inputs(rng, module_words(suggest), seeds, surrogates=False) + [
        json.dumps(v) for v in json_inputs(rng, module_words(suggest))]
    # read_answer is where a parser runs: it turns json of another shape into
    # ParseError, so the parser is fed through it
    ask = SimpleNamespace(parse=fn, auth=False, throttle=None, host="suggest.example.com", label=name, charset="utf-8")

    def one(text):
        resp = _Resp(text, "https://suggest.example.com/s")
        resp.headers = {"content-type": "application/json; charset=utf-8"}
        suggest.read_answer(resp, ask, "q")
    check(one, texts, (ParseError,))


def test_suggest_decode(rng):
    bodies = [b"", "q\u00e9".encode("cp1252"), b"\xff\xfe\x00", "\u4e2d".encode("gbk")]
    types = ["", "text/javascript; charset=gbk", "application/json; charset=nope", "charset=utf-16"]
    check(lambda b: suggest.decode(b, rng.choice(types), rng.choice(["utf-8", "gb18030", "nope"])),
          bodies + [mutate(rng, rng.choice(bodies)) for _ in range(ROUNDS)])


# --- tolls, anubis -----------------------------------------------------------

_TOLL_SEEDS = [
    '<html><head><meta http-equiv="refresh" content="0; url=/next"></head></html>',
    "<script>document.cookie = 'a=' + (1 + 2) + '; path=/'; location.reload();</script>",
    '<script>location.href = "/go?x=1";</script>',
    '<body onload="document.forms[0].submit()"><form method="post" action="/x"><input type="hidden" name="a" value="1">'
    "</form></body>",
    '<script>var i = 12; var j = i + Number("34" + "56"); bm-verify "tok"</script>',
    '<script src="/.within.website/x/cmd/anubis/static/js/main.mjs"></script>'
    '<script id="anubis_challenge" type="application/json">{"rules":{"algorithm":"fast","difficulty":4},'
    '"challenge":"abc"}</script>',
    "<script>var slowAES={};function toNumbers(d){}document.cookie=\"__test=\"+toHex(slowAES.decrypt(c,2,a,b));"
    "</script>",
]


def test_tolls(rng):
    url = "https://www.example.com/page?x=1"

    def one(h):
        for status in (200, 403, 503):
            tolls.detect(status, url, h)
        tolls.refresh_target(h, url)
        tolls.js_target(h, url)
        tolls.auto_form(url, h)
        tolls.cookie_effects(url, h)
        tolls.visible_text(h)
        tolls.with_refresh(h, "5; url=" + h[:50])
        try:
            tolls.akamai_answer(url, h)
        except net.Blocked:
            pass
        tolls.amazon_form(url, h)
        anubis.detect(h)
        anubis._embedded(h, "anubis_challenge")
    check(one, text_inputs(rng, module_words(tolls, anubis), _TOLL_SEEDS, surrogates=False), (net.Blocked,))


def test_anubis_challenge(rng):
    seed = {"rules": {"algorithm": "fast", "difficulty": 4, "report_as": 4}, "challenge": "abc"}
    check(lambda p: anubis._challenge(p, "https://example.com"), json_inputs(rng, module_words(anubis), [seed]),
          (net.Blocked,))


# --- net ---------------------------------------------------------------------


def test_net_hosts(rng):
    hosts = ["127.0.0.1", "2130706433", "0x7f000001", "0177.0.0.1", "127.1", "1.2.3.4.5", "0x", "00000000000000000001",
             "9" * 400, "0x" + "f" * 400, "1.1", "256.1.1.1", "::1", "[::ffff:127.0.0.1]", "example.com", "a.local",
             "xn--fa-hia.de", "fa\u00df.de", "", ".", "..", "a" * 300, "localhost.", "0", "4294967296", "-1", "1e3"]

    def one(h):
        number = net.numeric_host(h)
        if number is not None:
            try:
                net.vet_ip("http://x/", number)
            except net.UnsafeUrl:
                pass
        net.local_name(h)
        net.secret_param(h, "example.com")
        # the host of a cookie's page comes out of urlsplit, so it splits
        host = urlsplit(f"//{h}").hostname if _splits(f"//{h}") else None
        if host:
            net.cookie_domain_ok(host, rng.choice(["example.com", "com", "", host, h]))
    check(one, hosts + [mutate(rng, rng.choice(hosts)) for _ in range(ROUNDS)] + rng.sample(HOSTILE, 20))


def test_net_urls(rng):
    async def fake_getaddrinfo(host, port, **kw):
        return [(2, 1, 6, "", ("93.184.215.14", port))]

    def one(u):
        if _splits(u):
            # a response's url and an engine's links: curl or a parser made them
            net.brief_url(u)
            net.ascii_host(u)
            try:
                net.check_scheme(u)
            except net.UnsafeUrl:
                pass
        net.onion_host(u)
        net.holds_onion(u)
        net.cut_onions(u)
        net.onion_addresses(u)
        # vet_url gets any url (a redirect's Location too): UnsafeUrl or DNSError, nothing else
        with asyncio.Runner() as runner:
            runner.get_loop().getaddrinfo = fake_getaddrinfo
            runner.run(net.vet_url(u))
    urls = url_inputs(rng) + ["http://2130706433/", "http://[::ffff:7f00:1]/", "http://0x7f.1/", "http://a..b/",
                              "http://" + "a" * 64 + ".com/", "http://xn--/", "http://[::1]:99999/",
                              "http://abcdefghijklmnopabcdefghijklmnopabcdefghijklmnopabcd.onion/"]
    check(one, urls, (net.UnsafeUrl, net.DNSError))


def test_vet_url_of_a_url_urlsplit_refuses_is_unsafe():
    # vet_url promises UnsafeUrl: an algolia url from a page's config
    # ("https://[x") raised ValueError out of site_search
    with pytest.raises(net.UnsafeUrl):
        asyncio.run(net.vet_url("https://[x/1/indexes"))


def test_net_headers(rng):
    values = ["120", "-1", "1e999", "Wed, 21 Oct 2015 07:28:00 GMT", "Wed, 99 Oct 2015 07:28:00 GMT", "9" * 400, ""]

    def one(v):
        net.retry_after_s(v)
        net.wall_header(403, {"server": v, "cf-mitigated": v, "x-amzn-waf-action": v})
        net.challenge_marker(rng.choice([200, 403, 503]), "https://example.com/" + v[:50], v, "q", {"server": v})
        net.accept_language(v[:20])
    check(one, values + [rand_text(rng, rng.randint(0, 50), surrogates=False) for _ in range(ROUNDS)]
          + rng.sample(HOSTILE, 20))
