"""autocomplete suggestions from many engines, for query expansion: how
people phrase a thing in each language, the model numbers and variants they
type, the questions they ask, what they search for next.

each engine is the json (or jsonp) endpoint that a browser's search box or
address bar calls on every keystroke, asked keyless with the project's
browser fingerprint: one request per engine, the engines in parallel. the
lists are merged and ranked by agreement: how many independent engines offer
a suggestion, then how high they put it. duckduckgo and qwant relay bing's
own list (the same suggestions in the same order, measured 2026-11-24), so
together with bing they are one voice. wikipedia articles, brave's entities,
google trends topics and the sites google suggests come back as `entities`,
not as suggestions.

`alphabet` adds the classic keyword-research run on google: "<query> a" ..
"<query> z" and "0" .. "9" for latin scripts; for chinese, japanese, korean,
russian and ukrainian the language's common follow-up words first (评测 推荐,
評価 比較, 후기 추천, отзывы купить), then the letters of the script (kana,
hangul initials, cyrillic). at most ALPHABET_MAX requests, one at a time and
spaced; what they add comes back in `expanded`.

an engine that fails never fails the call: its reason is in `notes`. an
endpoint that refuses (403, a challenge page, a toll that cannot be paid) is
asked again under the other browser profiles, then the engine's next
endpoint is tried; a refusal, a rate limit or a network fault rests that host
(the breakers of state.py, shared by every weltsuche process). an answer from
this machine or its network (a hosts file, a dns blocker, a redirect that led
there) is never read; one that another host gave after a redirect is read and
named, and a consent page a redirect led to is named and passed over. answers
with suggestions are cached a day; failures, empty answers and the answers of
a fallback endpoint or another host (yahoo's us site for a german query)
never are. the whole call ends within ALPHABET_DEADLINE_S, the probe in
flight included.

the text of a suggestion is kept as the engine wrote it: "&nbsp; html",
"<br> tag" and "vector<int> c++" are what people type, and japanese keeps the
space of "東京 天気". only ebay's html entities are decoded, and only chinese
gets google's spaced-out words closed up.

the request format of every endpoint is in its plan below, with the day it
was measured. yahoo japan's endpoint wants the application id that
search.yahoo.co.jp's page carries; it is read from that page and kept a day.
left out: google's shopping dataset (ds=sh), which returned a near-copy of
the web list (2026-11-24).
"""

import asyncio
import codecs
import html
import json
import logging
import random
import re
import time
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Callable
from urllib.parse import quote, urlsplit

from curl_cffi.requests.exceptions import DNSError, RequestException
from pydantic import BaseModel, Field

from . import jsonshape, net
from .engines.common import ParseError
from .engines.duckduckgo import region_code
from .search import parse_lang

log = logging.getLogger("weltsuche.suggest")

# suggestions follow what people search, which moves over days, not minutes
CACHE_TTL_S = 86400
# 2: clean() no longer unescapes, strips tags or closes up japanese; entries
# of version 1 hold texts it had changed (2026-11-24)
CACHE_VERSION = 2
# an autocomplete endpoint takes a request per keystroke from every user of
# its engine; a second between two of ours to one host is slower than anyone
# types. ENGINE_GAP_S (5 s plus jitter) is for results pages and would stretch
# an alphabet run of 36 probes to four minutes
GAP_S = 1.0
# the alphabet run: at most this many probes, a random pause after each
# answer, and the longest the run may take. the pause has to outlast GAP_S to
# show: the host's slot already waits GAP_S from the last request, and a
# shorter pause only hid inside it, so 36 probes ticked at exactly 1.0 s and
# took 35 s (measured 2026-11-24, no refusal). with 0.7 to 1.3 s, 24 probes
# went out 0.96 to 1.19 s apart and took 27 s (same day, no refusal)
ALPHABET_MAX = 36
ALPHABET_JITTER_S = (0.7, 1.3)
# counted from the start of the call, and the probe in flight is cut there
# too: an mcp client gives a tool call about two minutes. checked only
# between probes (and 120 s), the last probe could start at 119 s and run its
# 45 s, 165 s in all (found 2026-11-24)
ALPHABET_DEADLINE_S = 100
# a probe is not started with less than this left: it would only be cut
ALPHABET_MIN_LEFT_S = 3
# one engine, every endpoint and browser profile included
ENGINE_DEADLINE_S = 45
# suggestions complete what a person types; no engine completes a longer
# text, and a 5000-character query went to every host as it was (2026-11-24)
MAX_QUERY_CHARS = 200
# the answers are 0.1 to 3 kb (measured 2026-11-24); anything this big is no
# suggestion list. a 3.5 mb list took 1.5 s to read on the event loop, which
# serves every tool call of the session, so a big answer is read in a thread
MAX_ANSWER_BYTES = 1_000_000
THREAD_READ_BYTES = 65_536
# google answers a client it throttles with http 403 per address, whatever
# the fingerprint; on its basic results page that lifted within two to five
# minutes (engines/google.py, 2026-11-24). its suggestion hosts are treated
# the same: a rest, no round of other profiles
GOOGLE_REST_S = 300
# max_per_engine is clamped to this; no endpoint here gives more than 20
MAX_PER_ENGINE = 50
# reply caps; what is cut is named in notes
MAX_MERGED = 60
MAX_ENTITIES = 30
MAX_EXPANDED = 400


# -- reply ------------------------------------------------------------------------

class Suggestion(BaseModel):
    """one suggestion: the text as the first engine wrote it, and every
    engine that offered it."""
    text: str
    engines: list[str] = Field(default_factory=list)


class Entity(BaseModel):
    """a named thing the engines recognised: a wikipedia article, a site
    google suggests opening, a product, a place, a band."""
    name: str
    kind: str = ""
    description: str = ""
    url: str = ""
    engines: list[str] = Field(default_factory=list)


class SuggestReply(BaseModel):
    """`suggestions` merged and ranked by agreement (the query itself left
    out); `per_engine` each engine's own list in its order; `entities` what
    the engines recognised; `expanded` what the alphabet run added; `notes`
    what was cut, cached, failed and why; `error` why there is nothing."""
    query: str
    lang: str = ""
    region: str = ""
    suggestions: list[Suggestion] = Field(default_factory=list)
    per_engine: dict[str, list[str]] = Field(default_factory=dict)
    entities: list[Entity] = Field(default_factory=list)
    expanded: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    error: str = ""


# -- the shapes of the work -----------------------------------------------------------

class SetupFailed(Exception):
    """what an engine needs before its first request could not be had (yahoo
    japan's application id): the reason, with the page that was asked."""


class AuthRefused(Exception):
    """the endpoint refused the application id the request carried."""


class Moved(ParseError):
    """the endpoint redirected to something that is no suggestion list (a
    consent page): named with where it went."""


@dataclass
class Answer:
    """what one endpoint said: suggestion texts in its order, entities as
    dicts of Entity's fields, what the parser left out and why, and the host
    and path that answered when a redirect led away from the one asked."""
    items: list[str] = field(default_factory=list)
    entities: list[dict] = field(default_factory=list)
    skipped: str = ""
    moved: str = ""


@dataclass(frozen=True)
class Ask:
    """one endpoint request of an engine. `charset` is used when the answer's
    content type names none. `throttle`: a 403 from this host is a per-address
    throttle (google's), not a fingerprint wall: it rests the host this many
    seconds instead of being asked again under the other browser profiles.
    `auth`: a 401 or 403 in json is the endpoint refusing the request's
    application id (AuthRefused), not a wall."""
    url: str
    params: dict
    parse: Callable[[str], Answer]
    referer: str | None = None
    charset: str = "utf-8"
    throttle: int = 0
    auth: bool = False

    @property
    def host(self):
        return urlsplit(self.url).hostname or ""

    @property
    def label(self):
        """the endpoint as notes name it; google trends carries the query in
        its path, which a note does not need twice"""
        path = urlsplit(self.url).path
        return self.host + (path.rsplit("/", 1)[0] + "/..." if "/autocomplete/" in path else path)


@dataclass(frozen=True)
class Engine:
    """an engine: its endpoints in the order they are tried (`plan`), the
    voice it counts as in the ranking (`family`, default its name), whether
    its items join the merged suggestions (`merge`; wikipedia titles and
    trends topics are entities), whether it serves a region (`fit`:
    (lang, region) -> (why not, what it asks instead), ("", "") when it
    does), and what its requests need first (`setup`: async (rt, fresh) ->
    (params added to every request, whether they came from the cache), or
    SetupFailed)."""
    name: str
    plan: Callable[[str, str, str], list[Ask]]
    family: str = ""
    merge: bool = True
    fit: Callable[[str, str], tuple[str, str]] | None = None
    setup: Callable | None = None


@dataclass
class Outcome:
    engine: str
    items: list[str] = field(default_factory=list)
    entities: list[dict] = field(default_factory=list)
    error: str = ""
    via: str = ""
    tried: list[str] = field(default_factory=list)
    cached: bool = False
    skipped: str = ""


# -- reading answers ------------------------------------------------------------------

_CHARSET = re.compile(r"charset=[\"']?([\w.:-]+)", re.I)
# gb18030 is a superset of gbk and gb2312: a character outside gb2312 in a
# page labelled gb2312 still decodes
_SUPERSETS = {"gbk": "gb18030", "gb2312": "gb18030", "x-gbk": "gb18030"}


def decode(body, content_type, fallback="utf-8"):
    """the text of a body in the charset its content type names, else
    `fallback`, else utf-8; undecodable bytes become U+FFFD."""
    m = _CHARSET.search(content_type or "")
    for enc in (m.group(1) if m else None, fallback, "utf-8"):
        if not enc:
            continue
        enc = _SUPERSETS.get(enc.lower(), enc)
        try:
            codecs.lookup(enc)
        except LookupError:
            continue  # a charset python does not know: the next candidate
        return body.decode(enc, errors="replace")
    return body.decode("utf-8", errors="replace")


def _json(text):
    """the json of an answer, past an anti-hijacking prefix (google trends'
    )]}') and a jsonp call around it (`window.google.ac.h(...)`, ebay's
    `/**/vjo.darwin...AutoFill._do(...)`), read by jsonshape as fetch and
    http_request read them."""
    try:
        return jsonshape.parse_json(text, jsonp=True)[0]
    except ValueError as e:
        raise ParseError(f"not json ({e}); it starts {text[:80]!r}") from None


_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]")


def text_key(text):
    """what makes two suggestions the same: case, width and spacing do not
    count, and in chinese, japanese and korean no space does (one engine
    writes 咖啡机 全自动, another 咖啡机全自动)."""
    k = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    return k.replace(" ", "") if _CJK.search(k) else k


# google answers a chinese prefix that ends in a space with every word of its
# suggestions spaced out ("降 噪 耳机 最 好 的", 2026-11-24); chinese puts no
# space between characters. japanese and korean text keeps its spaces: there
# they part words ("로봇청소기 추천", "ロボット掃除機 おすすめ", and with kanji
# only, "東京 天気": judged by the text alone, that lost its space)
_HAN = "㐀-䶿一-鿿豈-﫿"
_HAN_GAP = re.compile(f"(?<=[{_HAN}]) +(?=[{_HAN}])")
_KANA_HANGUL = re.compile(r"[぀-ヿᄀ-ᇿ㄰-㆏가-힯]")


def clean(value):
    """a suggestion as text: runs of whitespace (the ideographic space too)
    made one space, nothing else changed. decoding entities and dropping
    tags for every engine turned "&nbsp; html" into "html", "<br> tag" into
    "tag" and "vector<int> c++" into "vector c++" (2026-11-24); ebay, the one
    endpoint that sends entities, decodes its own (parse_ebay)."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def close_han(text, lang):
    """`text` without the spaces between two chinese characters, unless it is
    japanese or korean (by `lang`, or by kana or hangul in it)."""
    if lang in ("ja", "ko") or _KANA_HANGUL.search(text):
        return text
    return _HAN_GAP.sub("", text)


def _texts(values, lang=None):
    """the distinct non-empty texts of a list, in order; with `lang`, chinese
    closed up (close_han)."""
    out, seen = [], set()
    for v in values or []:
        s = clean(v)
        if s and lang is not None:
            s = close_han(s, lang)
        if s and text_key(s) not in seen:
            seen.add(text_key(s))
            out.append(s)
    return out


def _list_at(data, i):
    return data[i] if isinstance(data, list) and len(data) > i and isinstance(data[i], list) else []


def parse_opensearch(text):
    """the opensearch suggestions format, [query, [suggestions], [descriptions],
    [urls], {extras}], plain or as jsonp: google's firefox client, youtube via
    suggestqueries, bing's osjson, yandex, daum, ecosia, duckduckgo's
    type=list."""
    data = _json(text)
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        raise ParseError(f"not an opensearch list [query, [suggestions], ...]: {text[:80]!r}")
    return Answer(_texts(data[1]))


def parse_google(text):
    """google's chrome client: [query, [suggestions], [descriptions], [],
    {"google:suggesttype": [...], ...}] (the firefox client has no
    descriptions and its extras at [3]). a NAVIGATION suggestion is a url to
    open ("https://github.com/", described "How people build software ·
    GitHub"): an entity of kind site, not a query."""
    data = _json(text)
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        raise ParseError(f"not google's [query, [suggestions], ...]: {text[:80]!r}")
    extras = next((d for d in data[2:] if isinstance(d, dict)), {})
    kinds = extras.get("google:suggesttype") or []
    descriptions = _list_at(data, 2)
    queries, entities = [], []
    for i, s in enumerate(data[1]):
        kind = kinds[i] if i < len(kinds) and isinstance(kinds[i], str) else "QUERY"
        if kind == "NAVIGATION" and isinstance(s, str):
            desc = clean(descriptions[i]) if i < len(descriptions) else ""
            entities.append({"name": desc or s, "kind": "site", "url": s})
        else:
            queries.append(s)
    return Answer(_texts(queries), entities)


def parse_youtube(text):
    """youtube's own client: window.google.ac.h([query, [[text, 0, [512]], ...], {...}])."""
    data = _json(text)
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        raise ParseError(f"not youtube's [query, [[text, ...], ...]]: {text[:80]!r}")
    return Answer(_texts(row[0] if isinstance(row, list) and row else row for row in data[1]))


def parse_bing_qsonhs(text):
    """{"AS": {"Results": [{"Suggests": [{"Txt": ...}]}]}}; no Results when
    bing knows no completion."""
    data = _json(text)
    if not isinstance(data, dict) or not isinstance(data.get("AS"), dict):
        raise ParseError(f'no "AS" object: {text[:80]!r}')
    out = []
    for group in data["AS"].get("Results") or []:
        out += [s.get("Txt") for s in (group.get("Suggests") or []) if isinstance(s, dict)]
    return Answer(_texts(out))


def parse_duckduckgo(text):
    """[{"phrase": ...}, ...]."""
    data = _json(text)
    if not isinstance(data, list):
        raise ParseError(f"not a list of phrases: {text[:80]!r}")
    return Answer(_texts(d.get("phrase") for d in data if isinstance(d, dict)))


def parse_yahoo(text):
    """{"q": ..., "r": [{"k": ...}]} (output=sd1); the older gossip shape
    {"gossip": {"results": [{"key": ...}]}} is read too."""
    data = _json(text)
    if not isinstance(data, dict):
        raise ParseError(f"not a json object: {text[:80]!r}")
    if "r" in data:
        return Answer(_texts(d.get("k") for d in data.get("r") or [] if isinstance(d, dict)))
    gossip = data.get("gossip")
    if isinstance(gossip, dict):
        return Answer(_texts(d.get("key") for d in gossip.get("results") or [] if isinstance(d, dict)))
    raise ParseError(f'no "r" list: {text[:80]!r}')


def parse_yahoo_japan(text):
    """{"@query": ..., "@totalResultsReturned": n, "Result": [{"Suggest": ...,
    "Mark": "web_short_raw", "Url": ...}]}, plain or as jsonp. a Mark of
    web_search_trend is a trending completion, still a suggestion."""
    data = _json(text)
    if not isinstance(data, dict) or not isinstance(data.get("Result"), list):
        raise ParseError(f'no "Result" list: {text[:80]!r}')
    return Answer(_texts(d.get("Suggest") for d in data["Result"] if isinstance(d, dict)))


def parse_brave(text):
    """[query, [items]] where rich=true makes an item {"type": "entity"|"query",
    "q": ..., "name", "desc", "category"}: every q is a suggestion, every
    entity an entity too."""
    data = _json(text)
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        raise ParseError(f"not brave's [query, [items]]: {text[:80]!r}")
    queries, entities = [], []
    for item in data[1]:
        if isinstance(item, str):
            queries.append(item)
        elif isinstance(item, dict):
            queries.append(item.get("q"))
            if item.get("is_entity") and item.get("name"):
                entities.append({"name": clean(item.get("name")), "kind": clean(item.get("category")),
                                 "description": clean(item.get("desc"))})
    return Answer(_texts(queries), entities)


def parse_qwant(text):
    """{"status": "success", "data": {"items": [{"value": ...}]}}."""
    data = _json(text)
    if not isinstance(data, dict) or data.get("status") != "success":
        status = data.get("status") if isinstance(data, dict) else None
        raise ParseError(f"qwant answered status {status!r}: {text[:80]!r}")
    # no completion is {"items": []}; a "data" of another kind is drift, and
    # read as {} it passed for "no suggestions" (2026-11-24)
    if not isinstance(data.get("data"), dict):
        raise ParseError(f'no "data" object in qwant\'s answer: {text[:80]!r}')
    return Answer(_texts(d.get("value") for d in data["data"].get("items") or [] if isinstance(d, dict)))


def parse_baidu(text):
    """sugrec: {"q": ..., "g": [{"type": "sug", "q": ...}]}; without "g" when
    baidu knows no completion."""
    data = _json(text)
    if not isinstance(data, dict) or "q" not in data:
        raise ParseError(f'no "q" in baidu\'s answer: {text[:80]!r}')
    return Answer(_texts(d.get("q") for d in data.get("g") or [] if isinstance(d, dict)))


_BAIDU_SU = re.compile(r"[{,]\s*s\s*:\s*(?=\[)")


def parse_baidu_su(text):
    """suggestion.baidu.com/su: javascript, not json, in gbk:
    cb({q:"咖啡机",p:false,s:["咖啡机什么牌子好",...]}); the list is read by
    the json decoder from its [, since a pattern up to the first ] cut a
    suggestion that holds one (review 2026-11-25)."""
    m = _BAIDU_SU.search(text)
    if m is None:
        raise ParseError(f"no s:[...] list in baidu's answer: {text[:80]!r}")
    try:
        value, _ = json.JSONDecoder().raw_decode(text, m.end())
    except (ValueError, RecursionError) as e:
        raise ParseError(f"baidu's s:[...] list is no json ({e}): {text[:80]!r}") from None
    return Answer(_texts(value))


def parse_so360(text):
    """{"query": ..., "result": [{"word": ...}]}."""
    data = _json(text)
    if not isinstance(data, dict) or "result" not in data:
        raise ParseError(f'no "result" in 360\'s answer: {text[:80]!r}')
    return Answer(_texts(d.get("word") for d in data.get("result") or [] if isinstance(d, dict)))


def parse_naver(text):
    """{"query": [...], "items": [[["text", "0"], ...]]} (the older answer has
    [["text"], ...] rows)."""
    data = _json(text)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ParseError(f'no "items" in naver\'s answer: {text[:80]!r}')
    rows = data["items"][0] if data["items"] and isinstance(data["items"][0], list) else []
    return Answer(_texts(row[0] if isinstance(row, list) and row else row for row in rows))


def parse_seznam(text):
    """{"result": [{"text": [{"text": ..., "emphasized": bool}], "itemType": ...}]}:
    a suggestion's text comes in highlighted pieces."""
    data = _json(text)
    if not isinstance(data, dict) or not isinstance(data.get("result"), list):
        raise ParseError(f'no "result" list in seznam\'s answer: {text[:80]!r}')
    out = []
    for item in data["result"]:
        parts = item.get("text") if isinstance(item, dict) else None
        if isinstance(parts, list):
            out.append("".join(p.get("text", "") for p in parts if isinstance(p, dict)))
        elif isinstance(parts, str):
            out.append(parts)
    return Answer(_texts(out))


def parse_wikipedia(text):
    """opensearch with articles: [query, [titles], [descriptions], [urls]].
    the titles are the canonical names; each is an entity with its url."""
    data = _json(text)
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        raise ParseError(f"not wikipedia's [query, [titles], ...]: {text[:80]!r}")
    descriptions, urls = _list_at(data, 2), _list_at(data, 3)
    titles, entities = [], []
    for i, title in enumerate(data[1]):
        name = clean(title)
        if not name:
            continue
        titles.append(name)
        entities.append({"name": name, "kind": "wikipedia article",
                         "description": clean(descriptions[i]) if i < len(descriptions) else "",
                         "url": urls[i] if i < len(urls) and isinstance(urls[i], str) else ""})
    return Answer(_texts(titles), entities)


def parse_amazon(text):
    """{"suggestions": [{"type": "KEYWORD", "value": ...}]}: keyword
    suggestions only; a widget or a store link is no query."""
    data = _json(text)
    if not isinstance(data, dict) or not isinstance(data.get("suggestions"), list):
        raise ParseError(f'no "suggestions" list in amazon\'s answer: {text[:80]!r}')
    rows = [s for s in data["suggestions"] if isinstance(s, dict)]
    keywords = [s for s in rows if s.get("type", "KEYWORD") == "KEYWORD"]
    # all 220 suggestions of 2026-11-24 were keywords; whatever else comes is
    # named, not dropped unseen
    other = [s for s in rows if s.get("type", "KEYWORD") != "KEYWORD"]
    skipped = (f"left out {len(other)} that {'are' if len(other) > 1 else 'is'} no search "
               f"({', '.join(f'{clean(s.get('value'))[:40]!r} {s.get('type')}' for s in other[:3])}"
               f"{', ...' if len(other) > 3 else ''})") if other else ""
    return Answer(_texts(s.get("value") for s in keywords), skipped=skipped)


def parse_ebay(text):
    """jsonp: /**/vjo.darwin.domain.finding.autofill.AutoFill._do({"prefix": ...,
    "res": {"sug": [...], "categories": [...]}}); no "res" without a
    completion. ebay writes its accents as html entities ("machine &agrave;
    caf&eacute;", ebay.fr and ebay.it, 2026-11-24), the one endpoint here
    that does."""
    data = _json(text)
    if not isinstance(data, dict) or "prefix" not in data:
        raise ParseError(f'no "prefix" in ebay\'s answer: {text[:80]!r}')
    res = data.get("res") or {}
    sug = (res.get("sug") or []) if isinstance(res, dict) else None
    if not isinstance(sug, list):
        raise ParseError(f'no "res.sug" list in ebay\'s answer: {text[:80]!r}')
    return Answer(_texts(html.unescape(s) for s in sug if isinstance(s, str)))


def parse_taobao(text):
    """{"result": [["咖啡机家用小型", "100"], ...]}."""
    data = _json(text)
    if not isinstance(data, dict) or not isinstance(data.get("result"), list):
        raise ParseError(f'no "result" list in taobao\'s answer: {text[:80]!r}')
    return Answer(_texts(row[0] if isinstance(row, list) and row else row for row in data["result"]))


def parse_bilibili(text):
    """{"code": 0, "result": {"tag": [{"value": ...}]}}; "result" is an
    empty list or object without a completion."""
    data = _json(text)
    if not isinstance(data, dict) or data.get("code") not in (0, "0"):
        raise ParseError(f"bilibili answered code {data.get('code') if isinstance(data, dict) else None!r}: {text[:80]!r}")
    result = data.get("result")
    tags = result.get("tag") if isinstance(result, dict) else []
    return Answer(_texts(t.get("value") for t in tags or [] if isinstance(t, dict)))


def parse_trends(text):
    """google trends' topics: )]}' then {"default": {"topics": [{"mid", "title",
    "type"}]}}. a topic is an entity ("Espressomaschine", kind "Küchengerät";
    a product with its model number)."""
    data = _json(text)
    topics = (data.get("default") or {}).get("topics") if isinstance(data, dict) else None
    if not isinstance(topics, list):
        raise ParseError(f'no "default.topics" in trends\' answer: {text[:80]!r}')
    entities = [{"name": clean(t.get("title")), "kind": clean(t.get("type"))}
                for t in topics if isinstance(t, dict) and clean(t.get("title"))]
    return Answer(_texts(e["name"] for e in entities), entities)


# -- lang and region per engine ----------------------------------------------------------

def google_hl(lang, region):
    """google's interface language: chinese and portuguese by their script
    and country (zh-TW suggests traditional characters)."""
    if lang == "zh":
        return "zh-TW" if region in ("tw", "hk", "mo") else "zh-CN"
    if lang == "pt":
        return "pt-PT" if region == "pt" else "pt-BR"
    return lang


# yahoo's regional suggestion hosts, https://<cc>.search.yahoo.com/sugg/gossip/
# gossip-<cc>-ura/, each answering in its own language and market. measured
# 2026-11-24: us (search.yahoo.com), de, fr, uk, es, tw, br, it, nl, at, ca,
# au, mx, hk, in; then, by the review, se, ch, sg, ph, id, vn, th, nz, dk, no,
# fi, pe, co, cl, ve, ar, and my, whose host is malaysia.search.yahoo.com
# (my. redirects there). left out on that day: be (http 404; yahoo belgium's
# own page asks the us suggestions, gossip-us-fastbreak_ai) and ie (an empty
# list for "coffee" and "weather")
YAHOO_SITES = {"de", "fr", "uk", "es", "tw", "br", "it", "nl", "at", "ca", "au", "mx", "hk", "in", "se", "ch", "sg",
               "ph", "my", "id", "vn", "th", "nz", "dk", "no", "fi", "pe", "co", "cl", "ve", "ar"}
YAHOO_HOSTS = {"my": "malaysia"}


def yahoo_site(region):
    """yahoo's country code for a region, "" for the us site."""
    cc = "uk" if region == "gb" else region
    return cc if cc in YAHOO_SITES else ""


# amazon's completion service per store: region -> (store tld, marketplace id,
# lop, the tld of the region's completion service). every store's own host
# answered with its marketplace id (2026-11-24), except completion.amazon.in
# (cloudfront 502 "the request could not be satisfied"). the service is
# regional: completion.amazon.co.uk answered for the german and the indian
# marketplace ids, completion.amazon.com answered the indian one with an
# empty list, and a marketplace id on another region's host gives an empty
# list (the us id on completion.amazon.de). so a store's own host first, then
# its region's service; india the other way round. completion.amazon.co.jp
# answered for the australian and singaporean ids too (same day)
AMAZON = {
    "us": ("com", "ATVPDKIKX0DER", "en_US", "com"),
    "ca": ("ca", "A2EUQ1WTGCTBG2", "en_CA", "com"),
    "mx": ("com.mx", "A1AM78C64UM0Y8", "es_MX", "com"),
    "br": ("com.br", "A2Q3Y263D00KWC", "pt_BR", "com"),
    "gb": ("co.uk", "A1F83G8C2ARO7P", "en_GB", "co.uk"),
    "de": ("de", "A1PA6795UKMFR9", "de_DE", "co.uk"),
    "fr": ("fr", "A13V1IB3VIYZZH", "fr_FR", "co.uk"),
    "it": ("it", "APJ6JRA9NG5V4", "it_IT", "co.uk"),
    "es": ("es", "A1RKKUPIHCS9HS", "es_ES", "co.uk"),
    "nl": ("nl", "A1805IZSGTT6HS", "nl_NL", "co.uk"),
    "se": ("se", "A2NODRKZP88ZB9", "sv_SE", "co.uk"),
    "pl": ("pl", "A1C3SOZRARQ6R3", "pl_PL", "co.uk"),
    "tr": ("com.tr", "A33AVAJ2PDY3EV", "tr_TR", "co.uk"),
    "be": ("com.be", "AMEN7PMS3EDWL", "fr_BE", "co.uk"),
    "in": ("in", "A21TJRUUN4KGV", "en_IN", "co.uk"),
    "ae": ("ae", "A2VIGQ35RCS4UG", "en_AE", "co.uk"),
    "sa": ("sa", "A17E79C6D8DWNP", "ar_SA", "co.uk"),
    "eg": ("eg", "ARBP9OOSHTCHU", "en_AE", "co.uk"),
    "jp": ("co.jp", "A1VC38T7YXB528", "ja_JP", "co.jp"),
    "au": ("com.au", "A39IBJ37TRP1C6", "en_AU", "co.jp"),
    "sg": ("sg", "A19VAU5U5O7RUS", "en_SG", "co.jp"),
}
# countries an amazon store serves without one of its own
AMAZON_ALIAS = {"uk": "gb", "ie": "gb", "at": "de", "ch": "de", "lu": "de"}

# ebay's site ids: region -> (site id, site). measured 2026-11-24 on
# autosug.ebay.com: 0 us, 77 de, 3 uk, 71 fr, 101 it, 186 es, 15 au; the
# others are ebay's published site ids
EBAY = {
    "us": (0, "ebay.com"), "de": (77, "ebay.de"), "gb": (3, "ebay.co.uk"), "uk": (3, "ebay.co.uk"),
    "fr": (71, "ebay.fr"), "it": (101, "ebay.it"), "es": (186, "ebay.es"), "au": (15, "ebay.com.au"),
    "ca": (2, "ebay.ca"), "at": (16, "ebay.at"), "ch": (193, "ebay.ch"), "nl": (146, "ebay.nl"),
    "be": (23, "befr.ebay.be"), "ie": (205, "ebay.ie"), "pl": (212, "ebay.pl"), "in": (203, "ebay.in"),
    "sg": (216, "ebay.com.sg"), "my": (207, "ebay.com.my"), "ph": (211, "ebay.ph"), "hk": (201, "ebay.com.hk"),
}

# languages yandex's own suggestion host serves; the rest go to yandex.com
_YANDEX_RU = ("ru", "uk", "be", "kk", "tt", "ba", "uz")
# a language whose wikipedia edition has another code: norwegian bokmål is
# no., filipino tl. (fil.wikipedia.org does not resolve, 2026-11-24)
_WIKI = {"nb": "no", "fil": "tl"}
# what a language code looks like (iso 639-1 or -3, as search.parse_lang
# gives it), and a country code (iso 3166-1 alpha-2)
_LANG_CODE = re.compile(r"[a-z]{2,3}")
_REGION_CODE = re.compile(r"[a-z]{2}")


# -- the engines: their endpoints and request formats -----------------------------------
# every plan below was measured live on 2026-11-24 (status 200, the shape its
# parser reads), unless its comment says otherwise.

_GOOGLE = "https://suggestqueries.google.com/complete/search"


def _plan_google(query, lang, region):
    # client=chrome: 15 suggestions with their types (QUERY, NAVIGATION);
    # client=firefox: the plain opensearch list of 10. both utf-8, also for
    # hl=ru, where older reports needed oe=utf-8
    base = {"hl": google_hl(lang, region), "q": query, **({"gl": region} if region else {})}
    return [Ask(_GOOGLE, {"client": "chrome", **base}, parse_google, throttle=GOOGLE_REST_S),
            Ask(_GOOGLE, {"client": "firefox", **base}, parse_google, throttle=GOOGLE_REST_S)]


def _plan_youtube(query, lang, region):
    # ds=yt is youtube's dataset; youtube's own host answers jsonp
    base = {"ds": "yt", "hl": google_hl(lang, region), "q": query, **({"gl": region} if region else {})}
    return [Ask(_GOOGLE, {"client": "firefox", **base}, parse_opensearch, throttle=GOOGLE_REST_S),
            Ask("https://suggestqueries-clients6.youtube.com/complete/search", {"client": "youtube", **base},
                parse_youtube, referer="https://www.youtube.com/", throttle=GOOGLE_REST_S)]


def _plan_bing(query, lang, region):
    market = {"market": f"{lang}-{region.upper()}"} if region else {}
    # osjson: opensearch with "google:suggestrelevance"; qsonhs: bing's own
    # {"AS": ...} shape, same host
    return [Ask("https://api.bing.com/osjson.aspx", {"query": query, **market}, parse_opensearch),
            Ask("https://api.bing.com/qsonhs.aspx", {"type": "cb", "q": query,
                                                     **({"mkt": market["market"]} if market else {})},
                parse_bing_qsonhs)]


def _plan_duckduckgo(query, lang, region):
    return [Ask("https://duckduckgo.com/ac/", {"q": query, "kl": region_code(lang, region)}, parse_duckduckgo,
                referer="https://duckduckgo.com/")]


def _plan_yahoo(query, lang, region):
    params = {"output": "sd1", "command": query, "nresults": "15"}
    us = Ask("https://search.yahoo.com/sugg/gossip/gossip-us-ura/", params, parse_yahoo,
             referer="https://search.yahoo.com/")
    cc = yahoo_site(region)
    if not cc:
        return [us]
    host = f"{YAHOO_HOSTS.get(cc, cc)}.search.yahoo.com"
    return [Ask(f"https://{host}/sugg/gossip/gossip-{cc}-ura/", params, parse_yahoo, referer=f"https://{host}/"), us]


def _fit_yahoo(lang, region):
    if region and region != "us" and not yahoo_site(region):
        return f"yahoo has no site for {region}", "asked search.yahoo.com (us suggestions)"
    return "", ""


YAHOO_JAPAN_PAGE = "https://search.yahoo.co.jp/"
# the page's next.js data holds searchBox.config.options.appid, the one
# "appid" on it (2026-11-24); its search box sends it with every keystroke
_APPID = r"[\w.~-]{8,200}"
_YAHOO_JAPAN_APPID = re.compile(rf'"appid"\s*:\s*"({_APPID})"')


def _plan_yahoo_japan(query, lang, region):
    # the parameters the page's search box sends, its jsonp callback and
    # logging fields left out: answered 200 json with 10 suggestions for
    # 東京, ロボット掃除機 and おすすめ (2026-11-24). without the appid
    # http 401, with a wrong one 403, both json (same day)
    return [Ask("https://n-assist-search.yahooapis.jp/SuggestSearchService/V5/webassistSearch",
                {"query": query, "device": "pc", "gen": "2", ".src": "srcht"}, parse_yahoo_japan,
                referer=YAHOO_JAPAN_PAGE, auth=True)]


def _fit_yahoo_japan(lang, region):
    if region and region != "jp":
        return "yahoo japan serves japan only", "asked search.yahoo.co.jp (japanese suggestions)"
    return "", ""


async def _setup_yahoo_japan(rt, fresh):
    """({"appid": ...}, cached): the application id from the cache (a day),
    else from search.yahoo.co.jp's page; SetupFailed when the page cannot be
    had or carries none."""
    key = f"suggest|v{CACHE_VERSION}|yahoo_japan|appid"
    if not fresh:
        hit = await rt.cache.get(key, CACHE_TTL_S)
        if isinstance(hit, dict) and isinstance(hit.get("appid"), str) and re.fullmatch(_APPID, hit["appid"]):
            return {"appid": hit["appid"]}, True
    host = urlsplit(YAHOO_JAPAN_PAGE).hostname
    where = f"{host}/ (the page that carries the application id)"
    bucket = f"suggest:{host}"
    config = rt.config
    is_open, reason, left = await rt.breakers.status(bucket)
    if is_open:
        raise SetupFailed(f"{where} resting {left}s ({reason[:120]})")
    try:
        resp = await rt.http.get("suggest_yahoo_japan", YAHOO_JAPAN_PAGE, lang="ja", document=True, check=False,
                                 bucket=bucket, gap=GAP_S)
        net.classify(resp, markers=False)
        m = _YAHOO_JAPAN_APPID.search(resp.text or "")
        if not m:
            # a wall served with http 200 carries no id either: named and
            # rested as one, not read again on every call as "the page changed"
            net.classify(resp)
    except net.Resting as e:
        raise SetupFailed(f"{where} {e}") from None
    except net.RateLimited as e:
        seconds = min(e.retry_after if e.retry_after is not None else config.BREAKER_RATE_LIMIT_S,
                      config.BREAKER_BLOCK_S)
        await rt.breakers.open(bucket, seconds, str(e)[:200])
        raise SetupFailed(f"{where}: rate limited, resting {seconds}s: {e}") from None
    except net.Blocked as e:
        await rt.breakers.open(bucket, config.BREAKER_BLOCK_S, str(e)[:200])
        raise SetupFailed(f"{where}: refused, resting {config.BREAKER_BLOCK_S}s: {e}") from None
    except net.Rejected as e:
        raise SetupFailed(f"{where}: {e}") from None
    except (net.UnsafeUrl, RequestException) as e:
        await rt.breakers.open(bucket, config.BREAKER_NETWORK_S, net.describe(e))
        raise SetupFailed(f"{where}: network error, resting {config.BREAKER_NETWORK_S}s: "
                          f"{net.describe(e)}") from None
    if not m:
        raise SetupFailed(f"{where}: http {resp.status_code}, {len(resp.content or b'')} bytes, and no "
                          f"application id in it: the page changed, or it was no search page")
    await rt.cache.put(key, {"appid": m.group(1)})
    return {"appid": m.group(1)}, False


def _plan_brave(query, lang, region):
    # rich=true adds entities (name, desc, category) to the plain queries
    return [Ask("https://search.brave.com/api/suggest",
                {"q": query, "rich": "true", "source": "web", **({"country": region} if region else {})},
                parse_brave, referer="https://search.brave.com/")]


def _plan_qwant(query, lang, region):
    return [Ask("https://api.qwant.com/v3/suggest", {"q": query, "locale": f"{lang}_{(region or 'us').upper()}"},
                parse_qwant, referer="https://www.qwant.com/")]


def _plan_ecosia(query, lang, region):
    # no market parameter is known; ecosia picks by the client's address
    return [Ask("https://ac.ecosia.org/autocomplete", {"q": query, "type": "list"}, parse_opensearch,
                referer="https://www.ecosia.org/")]


def _plan_baidu(query, lang, region):
    # sugrec answers utf-8 json; suggestion.baidu.com/su is the older
    # javascript answer in gbk (content type "text/javascript; charset=gbk")
    return [Ask("https://www.baidu.com/sugrec", {"prod": "pc", "wd": query}, parse_baidu,
                referer="https://www.baidu.com/"),
            Ask("https://suggestion.baidu.com/su", {"wd": query, "ie": "utf-8", "cb": "cb"}, parse_baidu_su,
                referer="https://www.baidu.com/", charset="gbk")]


def _plan_so360(query, lang, region):
    return [Ask("https://sug.so.360.cn/suggest", {"word": query, "encodein": "utf-8", "encodeout": "utf-8",
                                                  "format": "json"}, parse_so360, referer="https://www.so.com/")]


def _plan_yandex(query, lang, region):
    # suggest-ff.cgi is the opensearch endpoint firefox's yandex search uses.
    # yandex.com answered an english query with russian-region completions
    # ("coffee machine владивосток"): yandex is a voice for the languages of
    # its own region
    own = "suggest.yandex.ru" if lang in _YANDEX_RU else "suggest.yandex.com"
    other = "suggest.yandex.com" if own == "suggest.yandex.ru" else "suggest.yandex.ru"
    return [Ask(f"https://{host}/suggest-ff.cgi", {"part": query, "uil": lang}, parse_opensearch)
            for host in (own, other)]


def _plan_naver(query, lang, region):
    # the parameters naver's own search box sends; t_koreng=1 also reads a
    # query typed on an english keyboard layout as hangul
    return [Ask("https://ac.search.naver.com/nx/ac",
                {"q": query, "con": "1", "frm": "nv", "ans": "2", "r_format": "json", "r_enc": "UTF-8",
                 "r_unicode": "0", "t_koreng": "1", "run": "2", "rev": "4", "q_enc": "UTF-8", "st": "100"},
                parse_naver, referer="https://www.naver.com/")]


def _plan_daum(query, lang, region):
    # opensearch; its urls (index 3) are daum search pages, not results
    return [Ask("https://suggest.search.daum.net/sushi/opensearch/pc", {"q": query}, parse_opensearch,
                referer="https://www.daum.net/")]


def _plan_seznam(query, lang, region):
    return [Ask("https://suggest.seznam.cz/fulltext/cs", {"phrase": query, "format": "json-2", "count": "15"},
                parse_seznam, referer="https://www.seznam.cz/")]


def _plan_wikipedia(query, lang, region):
    # the one host made from the caller's words. suggest() admits only a
    # language code, and this checks again: lang "0/x" made the host "0"
    # (0.0.0.0, this machine on linux), "ab?" a name on the local network
    # (found 2026-11-24)
    edition = _WIKI.get(lang, lang)
    if not _LANG_CODE.fullmatch(edition or ""):
        return []
    return [Ask(f"https://{edition}.wikipedia.org/w/api.php",
                {"action": "opensearch", "search": query, "limit": "15", "namespace": "0", "format": "json"},
                parse_wikipedia)]


def amazon_store(region):
    """(store tld, marketplace id, lop, service tld) for a region, the us
    store for a region amazon has no store for."""
    return AMAZON.get(AMAZON_ALIAS.get(region, region)) or AMAZON["us"]


def _plan_amazon(query, lang, region):
    tld, mid, lop, service = amazon_store(region)
    params = {"mid": mid, "alias": "aps", "prefix": query, "limit": "11", "lop": lop, "site-variant": "desktop",
              "client-info": "amazon-search-ui"}
    hosts = [tld] if service == tld else ([service, tld] if tld == "in" else [tld, service])
    return [Ask(f"https://completion.amazon.{host}/api/2017/suggestions", params, parse_amazon,
                referer=f"https://www.amazon.{tld}/") for host in hosts]


def _fit_amazon(lang, region):
    if region and AMAZON_ALIAS.get(region, region) not in AMAZON:
        return f"amazon has no store for {region}", "asked amazon.com"
    return "", ""


def _plan_ebay(query, lang, region):
    site_id, site = EBAY.get(region) or EBAY["us"]
    return [Ask("https://autosug.ebay.com/autosug", {"kwd": query, "sId": str(site_id), "_jgr": "1", "_ch": "0"},
                parse_ebay, referer=f"https://www.{site}/")]


def _fit_ebay(lang, region):
    if region and region not in EBAY:
        return f"ebay has no site for {region}", "asked ebay.com"
    return "", ""


def _plan_taobao(query, lang, region):
    return [Ask("https://suggest.taobao.com/sug", {"code": "utf-8", "q": query}, parse_taobao,
                referer="https://www.taobao.com/")]


def _plan_bilibili(query, lang, region):
    return [Ask("https://s.search.bilibili.com/main/suggest", {"term": query}, parse_bilibili,
                referer="https://www.bilibili.com/")]


def _plan_trends(query, lang, region):
    # the query is part of the path; the answer starts with google's )]}'.
    # quote leaves dots alone, and a query "." or ".." made a dot segment,
    # which curl resolves away (to /trends/api/ for "..")
    segment = quote(query, safe="")
    if segment in (".", ".."):
        segment = segment.replace(".", "%2E")
    return [Ask(f"https://trends.google.com/trends/api/autocomplete/{segment}",
                {"hl": google_hl(lang, region), "tz": "0"}, parse_trends, referer="https://trends.google.com/",
                throttle=GOOGLE_REST_S)]


ENGINES = {e.name: e for e in (
    Engine("google", _plan_google),
    Engine("bing", _plan_bing),
    Engine("duckduckgo", _plan_duckduckgo, family="bing"),
    Engine("yahoo", _plan_yahoo, fit=_fit_yahoo),
    Engine("yahoo_japan", _plan_yahoo_japan, fit=_fit_yahoo_japan, setup=_setup_yahoo_japan),
    Engine("brave", _plan_brave),
    Engine("qwant", _plan_qwant, family="bing"),
    Engine("ecosia", _plan_ecosia),
    Engine("baidu", _plan_baidu),
    Engine("so360", _plan_so360),
    Engine("yandex", _plan_yandex),
    Engine("naver", _plan_naver),
    Engine("daum", _plan_daum),
    Engine("seznam", _plan_seznam),
    Engine("youtube", _plan_youtube),
    Engine("bilibili", _plan_bilibili),
    Engine("amazon", _plan_amazon, fit=_fit_amazon),
    Engine("ebay", _plan_ebay, fit=_fit_ebay),
    Engine("taobao", _plan_taobao),
    Engine("wikipedia", _plan_wikipedia, merge=False),
    Engine("google_trends", _plan_trends, merge=False),
)}

# other spellings a caller may use
ALIASES = {"ddg": "duckduckgo", "so": "so360", "360": "so360", "so.com": "so360", "yt": "youtube",
           "trends": "google_trends", "wiki": "wikipedia", "amazon.com": "amazon", "ebay.com": "ebay",
           "yahoo.co.jp": "yahoo_japan"}

# the engines a language adds to google, bing and duckduckgo
_BY_LANG = {"zh": ["baidu", "so360"], "ru": ["yandex"], "uk": ["yandex"], "kk": ["yandex"], "be": ["yandex"],
            "ko": ["naver", "daum"], "cs": ["seznam"], "ja": ["yahoo_japan"]}


def default_engines(lang, region):
    """google, the language's own engines, bing and duckduckgo, and yahoo
    where it has a site of its own for the region (or for english): its
    suggestions are its own, not bing's, so it is a third voice; japanese
    gets yahoo japan (for japan), a service with its own suggestions. baidu and 360 are mainland
    china's: for a zh-TW query they answered in simplified characters with
    mainland phrasing (2026-11-24), so taiwan, hong kong and macau get
    google, bing and yahoo, and the mainland engines only when named."""
    own = [] if lang == "zh" and region in ("tw", "hk", "mo") else _BY_LANG.get(lang, [])
    own = [m for m in own if not _fit(m, lang, region)[0]]
    out = ["google", *own, "bing", "duckduckgo"]
    if yahoo_site(region) or (lang == "en" and region in ("", "us")):
        out.append("yahoo")
    return out


SETS = {
    "default": default_engines,
    # what people look for in shops, on top of the defaults
    "shopping": lambda lang, region: [*default_engines(lang, region), "amazon", "ebay",
                                      *(["taobao"] if lang == "zh" else [])],
    # what people look for in videos, on top of the defaults
    "video": lambda lang, region: [*default_engines(lang, region), "youtube",
                                   *(["bilibili"] if lang == "zh" else [])],
    "all": lambda lang, region: list(ENGINES),
}


def _fit(name, lang, region):
    """(why the engine does not serve this region, what it does instead),
    or ("", "") where it serves it."""
    engine = ENGINES[name]
    return engine.fit(lang, region) if engine.fit else ("", "")


def pick_engines(lang, region, engines_arg=None):
    """(engine names to ask, notes): the caller's names and set names in
    order, repeats dropped; the language's defaults when none is given or
    none is known. a set leaves out a member that does not serve the region
    (amazon without a store there) and says so; an engine asked by name is
    asked, with a note on how it reads the region; "all" is every engine,
    each that does not serve the region named with what it asks instead
    (amazon.com for korea was asked unnamed, found 2026-11-24)."""
    out, notes, unknown, left_out = [], [], [], {}
    if isinstance(engines_arg, str):
        engines_arg = re.split(r"[,\s]+", engines_arg)
    elif engines_arg is not None and not isinstance(engines_arg, (list, tuple, set, frozenset, dict)):
        notes.append(f"engines={engines_arg!r:.80} is no list of engine names: the defaults were asked")
        engines_arg = None

    def add(m):
        if m not in out:
            out.append(m)
            reason, action = _fit(m, lang, region)
            if reason:
                notes.append(f"{m}: {reason}: {action}")

    for given in engines_arg or []:
        name = (str(given or "")).strip().lower()
        if not name:
            continue
        name = ALIASES.get(name, name)
        if name in SETS:
            for m in SETS[name](lang, region):
                reason, _ = _fit(m, lang, region)
                if name != "all" and reason:
                    left_out.setdefault(m, reason)
                else:
                    add(m)
        elif name in ENGINES:
            add(name)
        else:
            unknown.append(given)
    # a member a set left out but the caller also named is asked: not "left out"
    left_out = [f"{m} ({reason})" for m, reason in left_out.items() if m not in out]
    if left_out:
        notes.append(f"left out of the set for region {region or 'none'}: {'; '.join(left_out)}; "
                     f"name the engine to ask it anyway")
    if unknown:
        notes.append(f"unknown engine{'s' if len(unknown) > 1 else ''} {', '.join(map(repr, unknown))} not asked; "
                     f"engines: {', '.join(ENGINES)}; sets: {', '.join(SETS)}")
    if not out:
        out = default_engines(lang, region)
        if unknown:
            notes.append(f"asked the defaults for {lang or 'the language'} instead: {', '.join(out)}")
    return out, notes


# -- asking -------------------------------------------------------------------------------

def _cache_key(engine, query, lang, region):
    return f"suggest|v{CACHE_VERSION}|{engine}|{lang}|{region}|{query}"


async def _cached(rt, engine, query, lang, region):
    """the cached Outcome of an engine for this query, None for a miss. the
    texts are cleaned again: an entry written before a fix of `clean` reads
    like a fresh answer."""
    hit = await rt.cache.get(_cache_key(engine, query, lang, region), CACHE_TTL_S)
    if not isinstance(hit, dict) or not isinstance(hit.get("items"), list) or not isinstance(hit.get("entities", []), list):
        return None
    return Outcome(engine, _texts(hit["items"], lang), [e for e in hit.get("entities", []) if isinstance(e, dict)],
                   via=str(hit.get("via", "")), cached=True, skipped=str(hit.get("skipped") or ""))


def _short(url, n=110):
    url = str(url)
    return url if len(url) <= n else url[:n] + "..."


def read_answer(resp, ask, query):
    """the Answer in one response, or the error that says why there is
    none: a refusal, a rate limit, a server fault, a rejected request; an
    answer from a private address (net.UnsafeUrl); an answer that is no json
    is a refusal when it reads like a challenge page, else ParseError (Moved
    after a redirect), and so is json of a shape its parser does not know.
    an answer another host gave after a redirect is read, and its host and
    path set in `moved`."""
    ip = getattr(resp, "primary_ip", "") or ""
    if ip:
        # what a private address answers is not the engine's, whatever it
        # says (its status included): a hosts file or a dns blocker that
        # points the host at this machine, or a redirect that led there
        try:
            net.vet_ip(_short(resp.url), ip)
        except net.UnsafeUrl:
            raise net.UnsafeUrl(f"answered from {ip}, which is no public address") from None
        except ValueError:
            pass  # an address python cannot read: nothing to judge it by, curl connected anyway
    if (resp.headers.get("x-amzn-waf-action") or "").lower() == "challenge":
        # amazon's waf answers http 202, which classify reads as a pause
        raise net.Blocked(f"aws waf javascript challenge from {resp.url}")
    if ask.auth and resp.status_code in (401, 403) and "json" in (resp.headers.get("content-type") or ""):
        raise AuthRefused(f"http {resp.status_code} from {ask.host}, its application id refused: "
                          f"{(resp.text or '')[:120]!r}")
    if ask.throttle and resp.status_code == 403:
        raise net.RateLimited(f"http 403 from {ask.host}: google throttles this address for a while (no other "
                              f"browser profile changes that)", ask.throttle)
    # a suggestion list has no challenge phrases to look for: "just a moment"
    # and "are you a robot" are fine suggestions for "just a" and "are you".
    # a captcha redirect (google's /sorry/, yandex's showcaptcha) is judged
    # here by its url: a refusal, not a redirect to read
    net.classify(resp, query, markers=False)
    # a redirect to another host: yahoo's my. sent its suggestions on to
    # malaysia. (2026-11-24, now asked there directly). what came back is read
    # when it is a suggestion list, and named, since it may be another
    # market's (a country site sending to the us one); refusing it gave the
    # us list instead of malaysia's. what is no list (a consent page) says
    # where the redirect went, not "the format may have changed"
    final = urlsplit(str(resp.url))
    moved = f"{final.hostname}{final.path}" if final.hostname and final.hostname != ask.host else ""
    body = resp.content or b""
    if len(body) > MAX_ANSWER_BYTES:
        raise ParseError(f"an answer of {len(body)} bytes, where suggestion lists are a few kilobytes "
                         f"(MAX_ANSWER_BYTES {MAX_ANSWER_BYTES}): not read")
    text = decode(body, resp.headers.get("content-type"), ask.charset)
    try:
        answer = ask.parse(text)
    except ParseError as e:
        net.classify(resp, query)
        if moved:
            raise Moved(f"redirected to {_short(resp.url)}, which is no suggestion list ({e})") from None
        raise
    except (TypeError, AttributeError, KeyError, IndexError, ValueError) as e:
        # json of another shape than the parser knows ({"result": 5}, a dict
        # where a list was) is drift, not a weltsuche bug; the traceback is
        # logged in case it is one (found 2026-11-24: five parsers raised
        # TypeError, AttributeError or KeyError on such answers)
        log.warning("suggest: %s: unexpected shape", ask.label, exc_info=True)
        raise ParseError(f"json of an unexpected shape ({net.describe(e)}): {text[:80]!r}") from None
    answer.moved = moved
    return answer


async def _read_answer(resp, ask, query):
    """read_answer, in a thread for a big answer: the event loop serves every
    tool call of the session."""
    if len(resp.content or b"") > THREAD_READ_BYTES:
        return await asyncio.to_thread(read_answer, resp, ask, query)
    return read_answer(resp, ask, query)


async def _ask(rt, engine, ask, query, lang):
    """one endpoint, under the other browser profiles at once when the
    first is refused (as net.Http does for pages; its rotation needs
    check=True, whose marker test would read suggestions as walls). a
    refusal is a wall in the answer or one raised by the request itself (a
    toll that could not be paid): asked only around the answer, the second
    skipped the other profiles and was reported as refused under all of
    them (found 2026-11-24)."""
    session, bucket = f"suggest_{engine}", f"suggest:{ask.host}"
    profiles = rt.http.profiles()[:1] if ask.throttle else rt.http.profiles()
    refused = []
    for i, profile in enumerate(profiles):
        try:
            resp = await rt.http.get(session, ask.url, lang=lang, params=ask.params or None, referer=ask.referer,
                                     document=False, check=False, bucket=bucket, gap=GAP_S, impersonate=profile,
                                     spaced=i == 0)
            return await _read_answer(resp, ask, query)
        except net.Blocked as e:
            refused.append(f"{profile}: {e}")
            if i + 1 < len(profiles):
                log.info("suggest: %s refused %s, trying %s", ask.label, profile, profiles[i + 1])
    raise net.Blocked("; ".join(refused) if len(refused) > 1 else refused[0].split(": ", 1)[1])


async def _ask_set_up(rt, engine, ask, query, lang, fresh):
    """_ask with the params the engine's setup gives (yahoo japan's
    application id). a cached id the endpoint refuses is read again from its
    page once: the page may carry another one since."""
    if not engine.setup:
        return await _ask(rt, engine.name, ask, query, lang)
    extra, cached = await engine.setup(rt, fresh)
    try:
        return await _ask(rt, engine.name, replace(ask, params={**ask.params, **extra}), query, lang)
    except AuthRefused:
        if not cached:
            raise
    extra, _ = await engine.setup(rt, True)
    return await _ask(rt, engine.name, replace(ask, params={**ask.params, **extra}), query, lang)


async def ask_engine(rt, name, query, lang, region, fresh=False):
    """one engine as an Outcome, never raising: the cache, then each
    endpoint of its plan in turn until one answers. a host whose breaker is
    open is passed over; a refusal, rate limit or network fault opens it.
    only an answer of the plan's first endpoint is cached: a fallback's is
    another market's (yahoo's us site for a german query, yandex.com for
    russian) or comes from a host that just failed, and cached for a day it
    was served as the engine's own answer, its fallback note gone (found
    2026-11-24)."""
    engine = ENGINES[name]
    if not fresh:
        hit = await _cached(rt, name, query, lang, region)
        if hit is not None:
            return hit
    config = rt.config
    tried = []
    plan = engine.plan(query, lang, region)
    if not plan:
        return Outcome(name, error=f"no endpoint for the language {lang!r}")
    for ask in plan:
        bucket = f"suggest:{ask.host}"
        is_open, reason, left = await rt.breakers.status(bucket)
        if is_open:
            tried.append(f"{ask.label} resting {left}s ({reason[:120]})")
            continue
        try:
            answer = await _ask_set_up(rt, engine, ask, query, lang, fresh)
        except net.Resting as e:
            tried.append(f"{ask.label} {e}")
            continue
        except net.RateLimited as e:
            seconds = min(e.retry_after if e.retry_after is not None else config.BREAKER_RATE_LIMIT_S,
                          config.BREAKER_BLOCK_S)
            await rt.breakers.open(bucket, seconds, str(e)[:200])
            what = "server error" if isinstance(e, net.Unavailable) else "rate limited"
            tried.append(f"{ask.label}: {what}, resting {seconds}s: {e}")
            continue
        except net.Blocked as e:
            await rt.breakers.open(bucket, config.BREAKER_BLOCK_S, str(e)[:200])
            who = (f"under {rt.http.profiles()[0]} (google's hosts throttle by address; another profile is not tried)"
                   if ask.throttle else "under every browser profile")
            tried.append(f"{ask.label}: refused {who}, resting {config.BREAKER_BLOCK_S}s: {e}")
            continue
        except SetupFailed as e:
            tried.append(str(e))
            continue
        except AuthRefused as e:
            # only an id just read from the page gets here (a cached one is
            # read again first): asking again repeats page and refusal each call
            await rt.breakers.open(bucket, config.BREAKER_BLOCK_S, str(e)[:200])
            tried.append(f"{ask.label}: {e}; resting {config.BREAKER_BLOCK_S}s")
            continue
        except net.Rejected as e:
            tried.append(f"{ask.label}: the request was refused: {e}")
            continue
        except Moved as e:
            tried.append(f"{ask.label}: {e}")
            continue
        except net.UnsafeUrl as e:
            await rt.breakers.open(bucket, config.BREAKER_NETWORK_S, str(e)[:200])
            tried.append(f"{ask.label}: not read, {e} (a hosts file or dns blocker here?); resting "
                         f"{config.BREAKER_NETWORK_S}s")
            continue
        except ParseError as e:
            log.warning("suggest: %s: %s", ask.label, e)
            tried.append(f"{ask.label}: unreadable answer, the format may have changed: {e}")
            continue
        except DNSError as e:
            if name == "wikipedia":
                # most likely no such language edition, a fault of the
                # language, so no rest; but dns that is down here reads the
                # same, and "there is no de.wikipedia.org" said otherwise
                tried.append(f"{ask.host} does not resolve: no wikipedia in this language, or dns failed here "
                             f"(then the other engines failed too)")
                continue
            await rt.breakers.open(bucket, config.BREAKER_NETWORK_S, net.describe(e))
            tried.append(f"{ask.label}: network error, resting {config.BREAKER_NETWORK_S}s: {net.describe(e)}")
            continue
        except RequestException as e:
            await rt.breakers.open(bucket, config.BREAKER_NETWORK_S, net.describe(e))
            tried.append(f"{ask.label}: network error, resting {config.BREAKER_NETWORK_S}s: {net.describe(e)}")
            continue
        items, via = _texts(answer.items, lang), ask.label
        if answer.moved:
            # another host answered: said, and not cached as this endpoint's own
            tried.append(f"{ask.label} redirected there")
            via = answer.moved
        if (items or answer.entities) and not tried:
            await rt.cache.put(_cache_key(name, query, lang, region),
                               {"items": items, "entities": answer.entities, "via": via, "skipped": answer.skipped})
        return Outcome(name, items, answer.entities, via=via, tried=tried, skipped=answer.skipped)
    return Outcome(name, error="; ".join(tried), tried=tried)


async def _bounded(rt, name, query, lang, region, fresh):
    """ask_engine within ENGINE_DEADLINE_S, any fault an Outcome."""
    try:
        return await asyncio.wait_for(ask_engine(rt, name, query, lang, region, fresh), ENGINE_DEADLINE_S)
    except TimeoutError:
        return Outcome(name, error=f"no answer within {ENGINE_DEADLINE_S}s, every endpoint and profile included; "
                                   f"worth a retry later")
    except Exception as e:  # noqa: BLE001 - one engine's bug must not take the others' answers down; logged
        log.exception("suggest: %s failed for %r", name, query)
        return Outcome(name, error=f"internal error, a weltsuche bug (the traceback is in weltsuche.log): {net.describe(e)}")


# -- the alphabet run ----------------------------------------------------------------------

DIGITS = "0123456789"
LETTERS = {
    "latin": "abcdefghijklmnopqrstuvwxyz",
    # ё, й, ъ, ы and ь begin next to no russian word; ґ and й next to no ukrainian one
    "cyrillic": "абвгдежзиклмнопрстуфхцчшщэюя",
    "cyrillic_uk": "абвгдеєжзиіїклмнопрстуфхцчшщюя",
    "kana": "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわ",
    # korean search boxes complete an initial consonant (초성) to every word with it
    "hangul": "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ",
    "greek": "αβγδεζηθικλμνξοπρστυφχψω",
    "hebrew": "אבגדהוזחטיכלמנסעפצקרשת",
    "arabic": "ابتثجحخدذرزسشصضطظعغفقكلمنهوي",
}
# what people add to a product or topic when they want to decide: reviews,
# comparisons, prices, problems, how-to. asked before the letters
FOLLOW_UPS = {
    "zh": ["评测", "推荐", "价格", "怎么样", "区别", "哪个好", "排行榜", "缺点", "教程", "对比", "品牌", "参数", "多少钱", "选购"],
    "ja": ["評価", "比較", "おすすめ", "口コミ", "価格", "使い方", "違い", "デメリット"],
    "ko": ["후기", "추천", "비교", "가격", "단점", "사용법", "차이", "순위", "리뷰"],
    "ru": ["отзывы", "купить", "сравнение", "цена", "обзор", "как выбрать", "минусы", "лучший"],
    "uk": ["відгуки", "купити", "порівняння", "ціна", "огляд", "як вибрати"],
}
# the script a language is written in, where it is not latin
LANG_SCRIPT = {
    "zh": "cjk", "ja": "kana", "ko": "hangul", "ru": "cyrillic", "be": "cyrillic", "bg": "cyrillic", "kk": "cyrillic",
    "mk": "cyrillic", "mn": "cyrillic", "uk": "cyrillic_uk", "el": "greek", "he": "hebrew", "yi": "hebrew",
    "ar": "arabic", "fa": "arabic", "ur": "arabic", "th": "thai", "hi": "devanagari", "mr": "devanagari",
    "ne": "devanagari", "bn": "bengali", "ta": "tamil", "te": "telugu", "ka": "georgian", "hy": "armenian",
    "km": "khmer", "lo": "lao", "my": "myanmar", "am": "ethiopic",
}
_SCRIPT_NAMES = {"LATIN": "latin", "CYRILLIC": "cyrillic", "GREEK": "greek", "HEBREW": "hebrew", "ARABIC": "arabic",
                 "HIRAGANA": "kana", "KATAKANA": "kana", "KATAKANA-HIRAGANA": "kana", "HANGUL": "hangul",
                 "CJK": "cjk"}


def script_of(text):
    """the script most letters of `text` are in ("latin", "cyrillic", "cjk",
    "kana", "hangul", ...), "" without letters."""
    counts = {}
    for ch in unicodedata.normalize("NFKC", text):
        if ch.isalpha():
            name = unicodedata.name(ch, "").split(" ", 1)[0]
            script = _SCRIPT_NAMES.get(name, name.lower() or "other")
            counts[script] = counts.get(script, 0) + 1
    return max(counts, key=counts.get) if counts else ""


def alphabet_probes(query, lang):
    """(the suffixes of the alphabet run, notes): the language's follow-up
    words, then the letters of its script (a known language's own script,
    else the query's), at most ALPHABET_MAX with the cut named; then the
    digits as far as ALPHABET_MAX leaves room (model numbers: "iphone 1").
    latin gives a..z, 0..9: 36."""
    script = LANG_SCRIPT.get(lang) or script_of(query) or "latin"
    probes = list(dict.fromkeys([*FOLLOW_UPS.get(lang, []), *LETTERS.get(script, "")]))
    if not probes:
        return [], [f"alphabet: no letters or follow-up words known for {script} script ({lang}); nothing extra "
                    f"was asked, pass the words to try as separate queries"]
    notes = []
    if len(probes) > ALPHABET_MAX:
        notes.append(f"alphabet: {len(probes)} probes for {lang}, the first {ALPHABET_MAX} asked (ALPHABET_MAX); "
                     f"not asked: {' '.join(probes[ALPHABET_MAX:])}")
        probes = probes[:ALPHABET_MAX]
    return probes + list(DIGITS[:ALPHABET_MAX - len(probes)]), notes


async def _alphabet(rt, query, lang, region, fresh, deadline):
    """[(probe, google's suggestions for "<query> <probe>")] in probe order,
    notes, and how many probes were asked and read from the cache. one probe
    at a time; the first failure ends the run (a blocked or rate-limited
    google is not asked 35 more times), and so does `deadline`, a
    time.monotonic() value: a probe gets only the time left before it, its
    cache read and pause included, so the run never outlasts it. never
    raises."""
    probes, notes = alphabet_probes(query, lang)
    out, asked, cached = [], 0, 0
    for i, probe in enumerate(probes):
        left = deadline - time.monotonic()
        if left < ALPHABET_MIN_LEFT_S:
            notes.append(f"alphabet: stopped after {i} of {len(probes)} probes at the {ALPHABET_DEADLINE_S}s limit; "
                         f"not asked: {' '.join(probes[i:])}")
            break
        q = f"{query} {probe}"
        try:
            async with asyncio.timeout(min(ENGINE_DEADLINE_S, left)):
                outcome = None if fresh else await _cached(rt, "google", q, lang, region)
                if outcome is None:
                    if asked:
                        await asyncio.sleep(random.uniform(*ALPHABET_JITTER_S))
                    asked += 1
                    outcome = await ask_engine(rt, "google", q, lang, region, True)
                else:
                    cached += 1
        except TimeoutError:
            outcome = Outcome("google", error=f"no answer before the run's {ALPHABET_DEADLINE_S}s limit"
                              if left < ENGINE_DEADLINE_S else f"no answer within {ENGINE_DEADLINE_S}s")
        except Exception as e:  # noqa: BLE001 - the run ends with what it has; the traceback is logged
            log.exception("suggest: alphabet probe %r failed", q)
            outcome = Outcome("google", error=f"internal error, a weltsuche bug (the traceback is in weltsuche.log): "
                                              f"{net.describe(e)}")
        if outcome.error:
            notes.append(f"alphabet: stopped after {i} of {len(probes)} probes, google failed on {q!r}: "
                         f"{outcome.error}; unanswered: {' '.join(probes[i:])}")
            break
        out.append((probe, outcome.items))
    return out, notes, asked, cached


# -- merging -------------------------------------------------------------------------------

def merge(lists, families=None):
    """[(engine, [texts])] -> [Suggestion], one per text (text_key), ranked
    by agreement: the number of independent voices that offer it (engines
    of one family count once: duckduckgo and qwant relay bing), then the sum
    of each voice's best 1/rank, then first appearance."""
    families = families if families is not None else {n: e.family or n for n, e in ENGINES.items()}
    entries, order = {}, []
    for engine, texts in lists:
        voice = families.get(engine, engine)
        for rank, text in enumerate(texts):
            key = text_key(text)
            entry = entries.get(key)
            if entry is None:
                entry = entries[key] = {"text": text, "engines": [], "voices": {}}
                order.append(key)
            if engine not in entry["engines"]:
                entry["engines"].append(engine)
            entry["voices"][voice] = max(entry["voices"].get(voice, 0.0), 1.0 / (rank + 1))
    first = {k: i for i, k in enumerate(order)}
    ranked = sorted(order, key=lambda k: (-len(entries[k]["voices"]), -sum(entries[k]["voices"].values()), first[k]))
    return [Suggestion(text=entries[k]["text"], engines=entries[k]["engines"]) for k in ranked]


def merge_entities(outcomes):
    """the entities of every engine, one per name: fields filled from the
    first engine that has them, the most engines first."""
    entries, order = {}, []
    for o in outcomes:
        for e in o.entities:
            name = clean(e.get("name"))
            if not name:
                continue
            key = text_key(name) if not e.get("url") or e.get("kind") != "site" else e["url"]
            entry = entries.get(key)
            if entry is None:
                entry = entries[key] = Entity(name=name)
                order.append(key)
            for f in ("kind", "description", "url"):
                if not getattr(entry, f) and isinstance(e.get(f), str) and e[f]:
                    setattr(entry, f, clean(e[f]) if f != "url" else e[f])
            if o.engine not in entry.engines:
                entry.engines.append(o.engine)
    first = {k: i for i, k in enumerate(order)}
    return [entries[k] for k in sorted(order, key=lambda k: (-len(entries[k].engines), first[k]))]


# -- the tool ------------------------------------------------------------------------------

async def suggest(rt, query, lang=None, region=None, engines=None, alphabet=False, max_per_engine=10, fresh=False):
    """autocomplete suggestions for `query` from several engines at once, as
    a SuggestReply. `engines` takes engine names and set names (default,
    shopping, video, all); without them the language's defaults.
    `alphabet` also runs "<query> a".."z", "0".."9" (or the language's
    follow-up words and letters) on google. never raises: every failure is
    in `error` or `notes`; the call ends within ALPHABET_DEADLINE_S."""
    started = time.monotonic()
    notes = []
    query = " ".join(str(query or "").split())
    # a lone surrogate (json "\ud800") cannot be encoded for a url or a cache
    # key: every engine failed as a weltsuche bug (found 2026-11-24)
    text = query.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if text != query:
        notes.append("the query held lone surrogates, which are no characters: replaced by U+FFFD")
        query = text
    if len(query) > MAX_QUERY_CHARS:
        # whole words: the last space at or before the limit, unless that
        # keeps less than half of it ("a " and 300 letters was cut to "a",
        # review 2026-11-25): the hard cut then
        head = query[:MAX_QUERY_CHARS + 1]
        cut = head.rsplit(" ", 1)[0] if " " in head else ""
        if len(cut) < MAX_QUERY_CHARS // 2:
            cut = query[:MAX_QUERY_CHARS]
        notes.append(f"query cut to its first {len(cut)} of {len(query)} characters (MAX_QUERY_CHARS "
                     f"{MAX_QUERY_CHARS}): suggestions complete what a person types, none completes a longer text")
        query = cut
    given_lang, given_region = lang, region
    try:
        # judged as the caller wrote it: parse_lang keeps only the letters,
        # so "x.y" asked xy.wikipedia.org (review 2026-11-25)
        primary = (lang or rt.config.DEFAULT_LANG).strip().lower().replace("_", "-").split("-")[0]
        lang, region = parse_lang(rt.config, lang, region)
        if not _LANG_CODE.fullmatch(primary) or not _LANG_CODE.fullmatch(lang):
            # the language names a host (wikipedia's edition) and goes into
            # every request: only a code is used
            bad = lang
            lang, region = parse_lang(rt.config, None, given_region)
            notes.append(f"lang {given_lang!r} is no language code (iso 639: de, zh-TW, fil): {lang} used")
            if not _LANG_CODE.fullmatch(lang):
                return SuggestReply(query=query, notes=notes, error=f"not asked: neither lang {bad!r} nor "
                                                                    f"DEFAULT_LANG {lang!r} is a language code")
    except Exception as e:  # noqa: BLE001 - a malformed lang must not fail the call; named
        return SuggestReply(query=query, notes=notes,
                            error=f"not asked: lang {given_lang!r} / region {given_region!r} unreadable: {e}")
    # parse_lang drops a region that is no two-letter code ("usa", "all")
    # without a word; "ää" it keeps
    if (region and not _REGION_CODE.fullmatch(region)) or (given_region and not region):
        notes.append(f"region {given_region or region!r} is no country code (iso 3166-1 alpha-2, like de, jp): "
                     f"no region used")
        region = ""
    # "uk" is what people write; the code is gb (bing's market en-GB)
    region = "gb" if region == "uk" else region
    reply = SuggestReply(query=query, lang=lang, region=region)
    if not query:
        return reply.model_copy(update={"notes": notes, "error": "empty query: nothing was asked"})
    try:
        return await _suggest(rt, reply, engines, _flag(alphabet), max_per_engine, _flag(fresh), notes, started)
    except Exception as e:  # noqa: BLE001 - every call gets an answer; the traceback is logged
        log.exception("suggest: %r failed", query)
        return reply.model_copy(update={
            "notes": notes,
            "error": f"internal error, a weltsuche bug (the traceback is in weltsuche.log): {net.describe(e)}"})


def _flag(value):
    """a yes/no argument as a bool: the string "false" is no (as a string it
    was true, and asked google 36 more times, found 2026-11-24)."""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


async def _suggest(rt, reply, engines_arg, alphabet, max_per_engine, fresh, notes, started):
    query, lang, region = reply.query, reply.lang, reply.region
    try:
        if isinstance(max_per_engine, bool):
            raise TypeError("a bool")
        n = int(max_per_engine)
    except (TypeError, ValueError, OverflowError):
        n = 10
        notes.append(f"max_per_engine={max_per_engine!r} is no number: 10 used")
    if not 1 <= n <= MAX_PER_ENGINE:
        notes.append(f"max_per_engine={n} out of range: {min(max(n, 1), MAX_PER_ENGINE)} used")
        n = min(max(n, 1), MAX_PER_ENGINE)
    names, picked = pick_engines(lang, region, engines_arg)
    notes += picked

    async def alphabet_run():
        if not alphabet:
            return [], [], 0, 0
        try:
            return await _alphabet(rt, query, lang, region, fresh, started + ALPHABET_DEADLINE_S)
        except Exception as e:  # noqa: BLE001 - the engines' answers stand without it; the traceback is logged
            log.exception("suggest: alphabet run for %r failed", query)
            return [], [f"alphabet: internal error, a weltsuche bug (the traceback is in weltsuche.log): "
                        f"{net.describe(e)}; nothing was added"], 0, 0

    outcomes, (alpha, alpha_notes, asked, from_cache) = await asyncio.gather(
        asyncio.gather(*(_bounded(rt, name, query, lang, region, fresh) for name in names)), alphabet_run())

    answered = [o for o in outcomes if not o.error and (o.items or o.entities)]
    per_engine = {o.engine: o.items[:n] for o in answered if o.items}
    capped = [f"{o.engine} had {len(o.items)}" for o in answered if len(o.items) > n]
    qkey = text_key(query)
    merged = merge([(name, items) for name, items in per_engine.items() if ENGINES[name].merge])
    echo = next((s for s in merged if text_key(s.text) == qkey), None)
    merged = [s for s in merged if text_key(s.text) != qkey]
    entities = merge_entities(answered)

    for o in outcomes:
        if o.error:
            notes.append(f"{o.engine}: {o.error}")
        elif o.tried:
            notes.append(f"{o.engine}: answered by {o.via} after {'; '.join(o.tried)}")
        if o.skipped:
            notes.append(f"{o.engine}: {o.skipped}")
    empty =[o.engine for o in outcomes if not o.error and not o.items and not o.entities]
    if empty:
        notes.append(f"no suggestions from {', '.join(empty)}")
    cached = [o.engine for o in answered if o.cached]
    if cached:
        notes.append(f"from the cache (up to a day old): {', '.join(cached)}")
    if capped:
        notes.append(f"capped at max_per_engine={n}: {', '.join(capped)}")
    if echo is not None:
        notes.append(f"{query!r} itself is a suggestion of {', '.join(echo.engines)}: people search it as written")
    if len(merged) > MAX_MERGED:
        single = all(len(s.engines) == 1 for s in merged[MAX_MERGED:])
        notes.append(f"{len(merged)} suggestions, the first {MAX_MERGED} shown; the other {len(merged) - MAX_MERGED} "
                     f"({'each offered by one engine' if single else 'the lowest-ranked'}) are in per_engine")
        merged = merged[:MAX_MERGED]
    if len(entities) > MAX_ENTITIES:
        notes.append(f"{len(entities)} entities, the first {MAX_ENTITIES} shown")
        entities = entities[:MAX_ENTITIES]

    expanded = []
    if alphabet:
        seen = {qkey} | {text_key(t) for items in per_engine.values() for t in items}
        echoes = 0
        for probe, items in alpha:
            echo_key = text_key(f"{query} {probe}")
            for text in items[:n]:
                key = text_key(text)
                if key == echo_key:
                    echoes += 1
                    continue
                if key in seen:
                    continue
                seen.add(key)
                expanded.append(text)
        if alpha:
            silent = [p for p, items in alpha if not items]
            past = sum(max(0, len(items) - n) for _, items in alpha)
            notes.append(f"alphabet: {len(alpha)} probes on google ({' '.join(p for p, _ in alpha)}), the first "
                         f"{n} suggestions of each (max_per_engine): {len(expanded)} not listed above"
                         + (f"; {past} more past max_per_engine not read" if past else "")
                         + (f"; {echoes} that were the probe itself ({query!r} + letter) left out" if echoes else "")
                         + (f"; {from_cache} probes from the cache" if from_cache else "")
                         + (f"; no completion for {' '.join(silent)}" if silent else ""))
        notes += alpha_notes
        if len(expanded) > MAX_EXPANDED:
            notes.append(f"alphabet: {len(expanded)} new suggestions, the first {MAX_EXPANDED} shown")
            expanded = expanded[:MAX_EXPANDED]
        log.info("suggest: alphabet run for %r: %d probes asked, %d cached, %d new", query, asked, from_cache,
                 len(expanded))

    error = ""
    if not per_engine and not entities and not expanded:
        failed = [o.engine for o in outcomes if o.error]
        if failed and not empty:
            error = "no suggestions: every engine failed; why is in notes"
        elif failed:
            error = (f"no suggestions: {', '.join(empty)} know no completion of this text and "
                     f"{', '.join(failed)} failed (see notes)")
        else:
            error = ("no suggestions: no engine knows a completion of this text (a rare or long query; "
                     "fewer words or the start of a word find more)")
    return reply.model_copy(update={"suggestions": merged, "per_engine": per_engine, "entities": entities,
                                    "expanded": expanded, "notes": notes, "error": error})


def describe():
    """the engines and sets, one line each, for the tool description."""
    return (f"engines: {', '.join(ENGINES)}; sets: default (google, bing, duckduckgo, yahoo where it has a site for "
            f"the region, and the language's own: baidu and so360 for mainland zh, yandex for ru/uk/kk/be, naver "
            f"and daum for ko, seznam for cs, yahoo_japan for ja), shopping (default + amazon and ebay where they have a store for the "
            f"region, taobao for zh), video (default + youtube, bilibili for zh), all (every engine)")
