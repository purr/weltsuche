"""what the engine modules share: their errors, the json request of an api
engine, the judging of a results page, and turning html snippets and raw hits
into text and models.Hit.

a web engine requests with check=False and hands the response to `settle`,
which judges it by status first, parses it, and looks for refusal markers
only when the page yielded no hits: a results page whose snippets quote
"captcha" is still a results page. parsing returns an empty list when the
page has a "no results" marker, and raises `ParseError` when the page is big
but nothing matched, because that means the markup changed and the parser
needs a fix, not that the web is empty. an api engine (github, velog, ...)
reads json through `api_json`.
"""

import html
import logging
import math
import re
import unicodedata
from contextlib import contextmanager
from typing import Any
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

from selectolax.parser import HTMLParser

from .. import browser, jsonshape, net
from ..models import SNIPPET_MAX_CHARS, Hit
from ..text import _INLINE_SET, NO_MARKS, human_size

log = logging.getLogger("weltsuche.engines")


class ParseError(Exception):
    """the page came back but the selectors found nothing. markup drift."""
    page: str = ""  # set by settle() so engines.run can show the page start


class QueryError(Exception):
    """the engine rejected the query itself (github: http 422 for a
    malformed qualifier). no breaker: the next query may be fine."""


_YES = ("1", "true", "yes")
_NO = ("0", "false", "no")


def describe_params(allowed):
    """an engine's PARAMS as one line: name (choices or kind)."""
    def kind(k):
        return "|".join(k) if isinstance(k, tuple) else "yyyy-mm-dd" if k is date else k.__name__
    return ", ".join(f"{name} ({kind(k)})" for name, k in allowed.items())


def check_params(engine, allowed, params):
    """(the params `engine` takes, converted; the names it does not take).
    `allowed` is the engine's PARAMS: name -> a tuple of choices, or a kind
    (float, int, bool, str, date). a value that does not fit raises
    QueryError naming what would."""
    used, unused = {}, []
    for name, value in (params or {}).items():
        k = allowed.get(name)
        if k is None:
            unused.append(name)
            continue
        try:
            if isinstance(k, tuple):
                if str(value) not in k:
                    raise ValueError
                used[name] = str(value)
            elif k is bool:
                # a word that is neither yes nor no is refused: read as no,
                # `sold="ja"` turned the filter off without a word
                word = str(value).strip().lower()
                if not isinstance(value, bool) and word not in _YES + _NO:
                    raise ValueError
                used[name] = value if isinstance(value, bool) else word in _YES
            elif k is date:
                used[name] = date.fromisoformat(str(value)).isoformat()
            elif k in (int, float):
                # prices, counts and distances: nan, inf and negatives would
                # go out as `low-price=nan`
                used[name] = k(value)
                if not math.isfinite(used[name]) or used[name] < 0:
                    raise ValueError
            else:
                used[name] = k(value)
        except (TypeError, ValueError):
            raise QueryError(f"{engine}: {name}={value!r} does not fit; it takes {describe_params(allowed)}") from None
    return used, unused


# the days each `time` value reaches back. a month is 31 days, so a month
# asked on the 31st still keeps the 1st of the month before
SINCE_DAYS = {"day": 1, "week": 7, "month": 31, "year": 365}


def epoch_date(epoch):
    """an api's unix time as yyyy-mm-dd (utc), "" when it cannot be dated."""
    if not isinstance(epoch, int) or epoch <= 0:
        return ""
    try:
        return f"{datetime.fromtimestamp(epoch, timezone.utc):%Y-%m-%d}"
    # a pubdate past what the platform can date (windows: past the year 3000,
    # OSError; 10**20, OverflowError) failed the whole search as a weltsuche bug
    except (OverflowError, ValueError, OSError):
        return ""


def clock(seconds):
    """a video's length in seconds as "m:ss" or "h:mm:ss", "" without one."""
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return ""
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def iso_day(value):
    """the yyyy-mm-dd an api's iso 8601 time starts with, "" otherwise."""
    return value[:10] if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value) else ""


# a torrent's hit points at its .torrent file in itorrents' cache, the same
# address for every torrent engine, so the merge joins the engines that list
# one torrent; it served the files of 3 of 3 infohashes tried (2026-12-04)
TORRENT_FILE = "https://itorrents.net/torrent/{}.torrent"
_INFOHASH = re.compile(r"[0-9A-Fa-f]{40}")


def torrent_hit(name, infohash, size, seeders, leechers, date="", page=""):
    """a torrent as a hit: its name, size, peers, date, the page that lists
    it and its magnet link. None without a v1 infohash (40 hex digits)."""
    infohash = str(infohash or "").upper()
    # the trackers' names carry html entities ("Rapha&euml;l"), as apibay and knaben pass them on
    name = html.unescape(name)
    if not name or not _INFOHASH.fullmatch(infohash):
        return None
    # an api's null, string or object is no count (knaben's missing peers read "None leechers")
    peers = f"{seeders} seeders, {leechers} leechers" if type(seeders) is int and type(leechers) is int else ""
    magnet = f"magnet:?xt=urn:btih:{infohash}&dn={quote(name)}"
    facts = [human_size(size) if type(size) is int and size > 0 else "", peers, date, page, magnet]
    return {"title": name, "url": TORRENT_FILE.format(infohash), "snippet": " · ".join(f for f in facts if f)}


def since_date(value, today=None):
    """the first day a `time` value keeps, counted back from `today` (utc)."""
    today = today or datetime.now(timezone.utc).date()
    return today - timedelta(days=SINCE_DAYS[value])


def rss_date(value):
    """an rss pubDate as yyyy-mm-dd hh:mm utc; the text as it is when it does
    not parse."""
    try:
        when = parsedate_to_datetime(value)
        # a feed's own offset turned to utc: "10:00 +0900" was shown as 10:00 UTC
        # (review 2026-11-27). a naive time ("-0000") is utc already, and
        # astimezone would take it for this machine's local time
        when = when.astimezone(timezone.utc) if when.tzinfo else when
    # OverflowError: a date that utc puts past the year 9999 ("31 Dec 9999
    # 23:00 -0900") failed the whole feed as a weltsuche bug
    except (TypeError, ValueError, OverflowError):
        return (value or "").strip()
    return f"{when:%Y-%m-%d %H:%M} UTC"


def safe_value(table, params):
    """the engine's own value (its SAFE table) for the safe-search level
    'off', 'moderate' or 'strict' in params['safe']; None without one, and
    the engine then sends what it always sent."""
    return table.get((params or {}).get("safe"))


def amount(value):
    """a number as a url parameter: 300.0 as "300", 299.5 as "299.5", and
    1500000.0 as "1500000", where format(1500000.0, "g") gives "1.5e+06"."""
    return f"{value:f}".rstrip("0").rstrip(".")


class NeedsLogin(Exception):
    """the engine works only signed in (github code search). no breaker: it
    answers once the login exists."""


async def api_json(http, name, url, query, *, lang="en", params=None, json_body=None, method="GET", headers=None,
                   spaced=True, expect: Any = dict, bucket=None) -> Any:
    """one json api request through the engine's session: refusals by status
    (429, 403, 5xx) raise as for a results page; an answer that is not json,
    or not of the `expect` type at its top, is drift. `spaced=False` for the
    second request of one search (the details after the ids), which a
    person's browser sends without a pause. `bucket` is the queue the request
    is spaced in (default `name`): an engine's BREAKER when it shares an
    api's limit with another (ncbi_gene with pubmed)."""
    resp = await http.request(name, method, url, lang=lang, document=False, check=False, params=params,
                              json_body=json_body, extra_headers=headers, spaced=spaced, bucket=bucket)
    net.classify(resp, query, markers=False)
    return decode_json(resp, query, expect)


def decode_json(resp, query="", expect: Any = dict) -> Any:
    """the json of an api answer, of the `expect` type at its top. an answer
    that is not json is a challenge page when it reads like one (grep.app
    answers clients it distrusts that way), else drift (ParseError)."""
    try:
        # scrubbed: json keeps "\ud83d" (half of an emoji an api cut) as a
        # lone surrogate, and a hit holding one failed the whole search reply
        # to serialize. RecursionError: 100,000 nested brackets (found by
        # tests/test_fuzz.py, 2026-11-25)
        data = jsonshape.scrub(resp.json())
    except (ValueError, RecursionError) as e:
        net.classify(resp, query)
        raise ParseError(f"answered http {resp.status_code} without json ({resp.headers.get('content-type', 'no content type')})") from e
    if not isinstance(data, expect):
        # a list or a null where an object belongs raised AttributeError in
        # the engine, reported as a weltsuche bug (review 2026-11-25)
        raise ParseError(f"answered http {resp.status_code} with a json {type(data).__name__}, "
                         f"not the {expect.__name__} its api gives")
    return data


# the error codes of mediawiki's api that are the server's state, not the query's
_MEDIAWIKI_BUSY = ("maxlag", "readonly")


def mediawiki_error(site, error):
    """the exception for the error object of a mediawiki api (wikipedia's,
    commons'), named for `site`: a rate limit, the server's own state, or
    the query's fault. a RuntimeError reached the catch-all of engines.run
    as a weltsuche bug (review 2026-11-25)."""
    error = error if isinstance(error, dict) else {"info": error}
    code = str(error.get("code") or "")
    what = f"{site} api error {code or 'without a code'}: {error.get('info') or ''}".rstrip(": ")
    if code == "ratelimited":
        return net.RateLimited(what)
    if code in _MEDIAWIKI_BUSY or code.startswith("internal_api_error"):
        return net.Unavailable(what)
    return QueryError(what)


# what reading a json answer the way its api documents it raises when a value
# has another type: a string where an object belongs (.get), an object where
# a list belongs (a slice is a KeyError), a list where a string belongs
SHAPE_ERRORS = (AttributeError, TypeError, KeyError, IndexError, ValueError)


@contextmanager
def answer_shape(error=ParseError):
    """around the code that reads a decoded json answer: a value of another
    type than the api documents is drift (`error`, ParseError for an
    engine), like a results page whose markup changed, not a weltsuche bug.
    the fuzz tests found such answers raising AttributeError and TypeError
    in nearly every api engine (tests/test_fuzz.py, 2026-11-25)."""
    try:
        yield
    except SHAPE_ERRORS as e:
        raise _shape_drift(e, error) from e


def _shape_drift(e, error=ParseError):
    return error(f"the answer has another shape than its api documents ({type(e).__name__}: {e})")


def hits_of(name, entries, to_hit):
    """to_hit(entry) of each entry of an api's result list; an entry it gives
    None for is left out. an entry of another shape than the api documents
    is left out too, with a log line: one such entry made the whole answer
    drift and lost the others (review 2026-11-27). drift (ParseError) only
    when such entries left no hit at all."""
    hits, wrong, seen = [], [], 0
    for entry in entries:
        seen += 1
        try:
            hit = to_hit(entry)
        except SHAPE_ERRORS as e:
            wrong.append(e)
            continue
        if hit is not None:
            hits.append(hit)
    if wrong and not hits:
        raise _shape_drift(wrong[0]) from wrong[0]
    if wrong:
        log.info("engine %s: %d of %d entries left out, of another shape than its api documents (%s: %s)",
                 name, len(wrong), seen, type(wrong[0]).__name__, wrong[0])
    return hits


_HIGHLIGHT = re.compile(r"</?(?:em|mark|b|strong)\b[^>]*>", re.I)
# a punctuation mark right after an inline element, and an opening bracket
# right before one: plain's own space there read "mit den Kranhäusern , dem
# Dom" (wikicommons) and "( Highlight Search Terms )" (bailii, 2026-11-28)
_CLOSING = re.compile(r"[,.;:!?)\]]")
_OPENING = ("(", "[")


def _block_of(node):
    """the mem_id of the nearest ancestor of `node` that is no inline element."""
    node = node.parent
    while node is not None and node.tag in _INLINE_SET:
        node = node.parent
    return node.mem_id if node is not None else None


def plain(html):
    """visible text of an html snippet, with a space at every tag boundary so
    words in neighbouring elements do not glue together ("Python'sasyncio"),
    but none at an inline element's edge that a punctuation mark follows or
    an opening bracket comes before ("<a>Dom</a>," and "(<a>Dom</a>)").
    search highlights (<em>, <b>, <mark>, <strong>) are removed first: they
    sit inside a word as often as around one, and a space there split
    chinese words and russian compounds ("爬虫 的进阶", "Python -приложение",
    csdn, habr, startpage and baidu, 2026-09-29)."""
    body = HTMLParser(_HIGHLIGHT.sub("", html or "")).body
    if body is None:
        return ""
    parts, last = [], None
    for node in body.traverse(include_text=True):
        piece = node.text(deep=False) if node.tag == "-text" else ""
        if not piece:
            continue
        block = _block_of(node)
        if parts and not (block == last and (_CLOSING.match(piece) or parts[-1].endswith(_OPENING))):
            parts.append(" ")
        parts.append(piece)
        last = block
    return " ".join("".join(parts).split())


def text(node):
    """`plain` for a parsed node."""
    return plain(node.html) if node is not None else ""


def settle(resp, parse, query):
    """hits from a results page: status and url checked first, then the
    parser; refusal markers only when the page yielded nothing."""
    net.classify(resp, query, markers=False)
    try:
        hits = parse(resp.text)
    except ParseError as e:
        net.classify(resp, query)
        # engines.run shows the start of its visible text (EngineStatus.raw)
        e.page = resp.text
        raise
    if not hits:
        net.classify(resp, query)
    return hits


# what no address holds as it is: blank space and control characters, which
# a link's markup or an engine's decoding may leave in it. the c1 controls,
# the no-break space and u+2028/u+2029 too: str.splitlines and many
# renderers break a line at \x85 or u+2028 as at \n (review 2026-11-24)
_URL_NOISE = re.compile(r"[\x00-\x20\x7f-\xa0\u2028\u2029]")


def clean_hits(raw, n):
    """raw hits to models.Hit: absolute http urls only, with blank space and
    control characters in them escaped (a line break in an address made a
    line of its own in the reply; found in review 2026-10-30), strings
    trimmed and without invisible marks (text.INVISIBLE_MARKS: daum's runs
    of zero-width spaces), capped at n; a hit whose title, url or snippet
    is no string is left out. a hit's doi goes on (models.Hit spells it
    with bare_doi); one that is no string is dropped and the hit kept. a
    parser that found hits of which none survive has drifted (relative
    links, say), which must not read as "no results"."""
    out, mistyped = [], ""
    for h in raw:
        wrong = [k for k in ("title", "url", "snippet") if not isinstance(h.get(k) or "", str)]
        if wrong:
            # an api's object where its string belongs went on to .strip() and
            # failed as a weltsuche bug (tests/test_fuzz.py, 2026-11-25). that
            # hit is left out: raised, it cost the other hits of the answer
            # (review 2026-11-27), and with none left the raise below says drift
            why = f"a hit's {wrong[0]} is a json {type(h[wrong[0]]).__name__}, not a string"
            log.info("engines: a hit left out, %s", why)
            mistyped = mistyped or why
            continue
        url = _URL_NOISE.sub(lambda m: quote(m.group()), (h.get("url") or "").strip())
        if not url.startswith("http"):
            continue
        doi = h.get("doi") or ""
        if not isinstance(doi, str):
            # the doi only joins one paper's hits (search.hit_key): such a hit
            # stays, counted by its address
            log.info("engines: a hit's doi left out, a json %s, not a string", type(doi).__name__)
            doi = ""
        out.append(Hit(
            title=" ".join((h.get("title") or "").translate(NO_MARKS).split())[:300],
            url=url,
            snippet=" ".join((h.get("snippet") or "").translate(NO_MARKS).split())[:SNIPPET_MAX_CHARS],
            doi=doi,
        ))
        if len(out) >= n:
            break
    if raw and not out:
        why = f"none usable ({mistyped})" if mistyped else f"none with an absolute http url (first: {raw[0].get('url')!r})"
        raise ParseError(f"{len(raw)} hits parsed, {why}")
    return out


# scripts written without spaces between words (chinese, japanese, thai,
# lao, burmese, khmer) and hangul: a query's words cannot be told apart, so
# every two-character window of a run counts too
_UNSPACED = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff]+")
# chinese and japanese characters: about two make a word
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿]")
_NUMBER = re.compile(r"\d{3,}")


def word_count(query):
    """how many words a query has: its parts between spaces, and a part in
    chinese or japanese script as one word per two characters, the length of
    a common word there ("如何在家里种植番茄" is four words, not one). korean
    puts spaces between its words; thai and its neighbours put them between
    phrases, and their words run longer, so they count by spaces."""
    return sum(max(1, len(_CJK.findall(part)) // 2) for part in query.split())


def _words(text):
    """runs of letters and the marks that belong to them. a hindi or bengali
    vowel sign is a combining mark, which ends a word for the regex \\w:
    "समीक्षा" fell apart into pieces under three letters, and focus and the
    decoy check saw no word at all (found in review 2026-10-03)."""
    run = []
    for ch in text + " ":
        if unicodedata.category(ch)[0] in "LM":
            run.append(ch)
        elif run:
            yield "".join(run)
            run = []


# an operator of a dorked query and its value, which is no word a result
# has to mention: "site:reddit.com" made "site", "reddit" and "com" tokens,
# and any .com url passed the decoy check (review 2026-11-24). the text
# operators (intitle:, intext:, inurl:) keep their words
_OPERATOR_TERM = re.compile(r"(?:^|(?<=[\s(]))-?(?:site|filetype|ext|mime|link|related|cache|before|after|lang|loc|"
                            r"location|source)\s*:\s*\S+", re.I)
_TEXT_OPERATOR = re.compile(r"\b(?:allintitle|intitle|allintext|intext|allinurl|inurl)\s*:", re.I)
# words that every page has, which say nothing about a result: with them a
# decoy that named "plain" and "and" would mention two words of the query
_STOPWORDS = frozenset((
    "the", "and", "for", "with", "from", "that", "this", "what", "how", "why", "are", "was", "not", "but", "you",
    "your", "can", "does", "der", "die", "das", "und", "mit", "für", "von", "ist", "ein", "eine", "wie", "les",
    "des", "une", "pour", "avec", "que", "los", "las", "con", "por", "una", "del",
))


def query_tokens(query):
    """the parts of a query a real result would have to mention: words of
    three letters or more (operators and their values, and _STOPWORDS,
    left out), numbers of three digits or more, and every two-character
    window of a run in a script without spaces."""
    q = _TEXT_OPERATOR.sub(" ", _OPERATOR_TERM.sub(" ", query)).lower()
    tokens = {w for w in _words(q) if sum(unicodedata.category(c)[0] == "L" for c in w) >= 3 and w not in _STOPWORDS}
    tokens.update(_NUMBER.findall(q))
    for run in _UNSPACED.findall(q):
        if len(run) > 1:
            tokens.update(run[i:i + 2] for i in range(len(run) - 1))
        else:
            tokens.add(run)
    return tokens


# a -word or -"phrase" is no term a page has to name: counted, it refused searxng's on-topic answers to
# "laptop -apple -dell ...", and the tie-breaks of search.merge and angles.fuse put the very hits the query
# excludes first (review 2026-12-09)
EXCLUDED = re.compile(r'(?:^|(?<=\s))-(?:"[^"]*"|\S+)')


def wanted_tokens(query):
    """query_tokens of `query` without its exclusions (-word, -"phrase"):
    the terms a result is worth more for showing."""
    return query_tokens(EXCLUDED.sub(" ", query))


# "showing results for X" and "including results for X" (bing) are how
# search engines report an auto-corrected query; X is the corrected form
_CORRECTION_RE = re.compile(
    r"\b(?:showing|including)\s+results\s+for\s+(.{2,100}?)(?:[.\n]|instead\b)",
    re.I,
)


def find_correction(html):
    """corrected query when an engine auto-applied a spelling correction,
    visible as 'showing results for X' or 'including results for X' in the
    page's first few kilobytes. empty when the engine did not correct the
    query."""
    visible = plain(html[:8000])
    m = _CORRECTION_RE.search(visible)
    return m.group(1).strip().strip("'\"\u201c\u201d\u2018\u2019") if m else ""


class HitsResult(list):
    """a list of raw hit dicts with an optional `corrected` attribute: the
    query the engine auto-corrected the original to (e.g. 'python' for
    'pytohn'). compatible with any code that treats the result as a plain list.
    engines that detect a correction set this attribute; others do not, and
    callers read it with getattr(result, 'corrected', ''). `note` says what
    an answer lacks (crates: one of its two lists failed): engines.run shows
    it in the engine's status and does not cache such hits."""
    corrected: str = ""
    note: str = ""


def looks_relevant(query, hits, corrected=""):
    """false when no hit mentions the query: none names one of its words,
    or, for a query of three words or more, none names two.

    bing in particular answers a client it distrusts with a perfectly formed
    results page for some other query. its decoys for "plain text accounting
    beancount importer" were five pages that each named "plain" alone
    (playplain.app, plaingame.app, 2026-11-24). such a page is a decoy, not
    an answer, and must not be cached.

    when an engine auto-corrected the query (corrected="python" for "pytohn"),
    the hits are judged against either the original or the corrected tokens, so
    a correctly spelled result page is not wrongly flagged as a decoy.
    """
    tokens = query_tokens(query)
    if not tokens or not hits:
        return True
    need = 2 if len(tokens) >= 3 else 1
    if corrected:
        tokens = tokens | query_tokens(corrected)
    tokens = {_fold(t) for t in tokens}
    for h in hits:
        text = _fold(f"{h.title} {h.snippet} {h.url}")
        words = list(_words(text))
        if sum(t in text or _stem_shown(t, words) for t in tokens) >= need:
            return True
    return False


def _fold(text):
    """`text` casefolded and without the accents of latin, greek and
    cyrillic letters ("Mietverträge" as "mietvertrage", "ё" as "е"), so a
    query typed without them still matches; the marks of other scripts
    stay, and hangul and kana recompose."""
    out = []
    for ch in unicodedata.normalize("NFKD", text.casefold()):
        if out and out[-1] < "\u0530" and unicodedata.category(ch) == "Mn":
            continue
        out.append(ch)
    return unicodedata.normalize("NFC", "".join(out))


def _stem_shown(token, words):
    """whether one of `words` shares the stem of a word `token` of five
    letters or more: its first 60 %, at least four letters, in a word at
    most four letters longer than `token` (an ending, where "schimmel" and
    "schimpfwörter" share "schim" alone). an inflected language changes a
    word's end, and by substrings "лечение сахарного диабета" found nothing
    in "Сахарный диабет: лечения", so the decoy check threw a right answer
    away (2026-11-30)."""
    if len(token) < 5 or not token.isalpha() or _UNSPACED.search(token):
        return False
    stem = token[:max(4, math.ceil(len(token) * 0.6))]
    return any(w.startswith(stem) and len(w) <= len(token) + 4 for w in words)


def tokens_shown(tokens, text):
    """how many of a query's `tokens` (query_tokens) the lowercase `text`
    shows: a token of five letters or more, a number or a run of a script
    without spaces anywhere in it ("statin" in simvastatin), a shorter word
    only at the start of one of its words, and a longer one also by its
    stem (_stem_shown). by substrings alone ema's Quintanrix showed "line"
    inside GlaxoSmithKline (2026-11-29)."""
    text = _fold(text)
    words = list(_words(text))
    return sum(t in text or _stem_shown(t, words) if len(t) >= 5 or not t.isalpha() or _UNSPACED.match(t)
               else any(w.startswith(t) for w in words) for t in map(_fold, tokens))


def hit_shows(tokens, hit):
    """how many of a query's `tokens` a hit's title, snippet and address show."""
    return tokens_shown(tokens, f"{hit.title} {hit.snippet} {hit.url}".lower())


# the fingerprint of a session that sends the real browser's cookies:
# camoufox is a firefox, and its cookies under another fingerprint look taken
BROWSER_PROFILE = "firefox"
# what one harvest may take of SEARCH_ENGINE_DEADLINE_S, the browser's start
# included: a cold camoufox took 27 s to start, and with 30 s in all the
# render of amazon.de had 3 s left for aws waf's challenge (2026-11-25)
HARVEST_BUDGET_S = 45


def _browser_session(http, name):
    return http.session_name(f"{name}-browser", BROWSER_PROFILE)


async def browser_cookies_held(http, name, home, cookie):
    """whether the engine's browser session (browser_session_get) holds the
    `cookie` a harvest on `home` left, and the browser's user agent to send
    it with."""
    domain = (urlsplit(home).hostname or "").removeprefix("www.")
    rt = SimpleNamespace(config=http.config, http=http)
    return bool(await browser.user_agent(rt)) and await http.has_cookie(_browser_session(http, name), cookie,
                                                                         domain=domain)


async def browser_session_get(http, name, home, url, *, lang, wall, cookie, bucket=None, jar=(), **kw):
    """`url` through a session that carries the cookies the real browser
    earned on `home` (browser.harvest), sent with the browser's user agent
    and firefox's fingerprint: for a site that walls the plain client off
    and lets the browser in. amazon.de answered curl with aws waf's
    challenge, and curl with the browser's cookies with its results, 6 of 6
    times over 7 minutes (2026-11-25).

    the cookies are harvested when the session holds no `cookie` for the
    site, and once more when its answer is a wall (`wall(resp)` names it,
    None for a page). raises net.Blocked when the browser is walled itself
    or its fresh cookies do not pass either. `bucket` spaces and rests the
    requests (default `name`); `jar` (cookies as import_cookies takes them)
    goes into the session before each request, over what a harvest left."""
    session = _browser_session(http, name)
    rt = SimpleNamespace(config=http.config, http=http)
    why = ""
    for fresh in ((False, True) if await browser_cookies_held(http, name, home, cookie) else (True,)):
        if fresh:
            try:
                await browser.harvest(rt, home, session, lang, budget_s=HARVEST_BUDGET_S)
            except (browser.BrowserError, net.UnsafeUrl) as e:
                raise net.Blocked(f"{why + '; ' if why else ''}the browser earned no cookies on {home}: {e}") from None
        if jar:
            await http.import_cookies(session, jar)
        try:
            resp = await http.get(session, url, lang=lang, impersonate=BROWSER_PROFILE, bucket=bucket or name, check=False,
                                  extra_headers={"User-Agent": await browser.user_agent(rt)}, **kw)
        except net.Blocked as e:
            # net raises for a clear wall even with check=False
            why = str(e)
            continue
        why = wall(resp)
        if not why:
            return resp
    raise net.Blocked(f"{why}, with fresh cookies of the real browser on {home} too")
