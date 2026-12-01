"""startpage, google index.

startpage fronts its pages with anubis, a sha-256 proof-of-work toll
(difficulty 4 to 5 as measured: 65k to 1M hashes, one to several seconds in
python). `anubis.py` pays it the way a browser does. the auth cookie it buys
lived minutes when measured 2026-09-29, not the week it once did, so the toll
comes round often; a fresh session sometimes gets no challenge at all.

after the toll, startpage wants what its own form sends: a fresh `sc` code
scraped from the homepage form, a POST with the form fields, and a
`preferences` cookie with language and region. a request that gets the
captcha page (`/sp/captcha`) means startpage still thinks this is a bot: the
search goes out under the other browser profiles (net.request, idempotent),
and only a captcha under every one parks the engine for an hour.
"""

import json
import time
from urllib.parse import urlencode

from selectolax.parser import HTMLParser

from .. import anubis, net
from .common import ParseError, plain, safe_value, settle

NAME = "startpage"
HOME = "https://www.startpage.com/"
URL = HOME + "sp/search"
CAPTCHA = HOME + "sp/captcha"

#: an `sc` code stays valid for a while; searxng reuses one for an hour.
SC_TTL_S = 3600

# startpage names its interface languages; these are the values its settings
# form uses for `language` / `lui`. unknown languages fall back to english,
# which still returns results in the query's language via google.
LANG = {
    "en": "english", "de": "deutsch", "fr": "francais", "es": "espanol", "it": "italiano",
    "nl": "nederlands", "pt": "portugues", "pl": "polski", "sv": "svenska", "da": "dansk",
    "nb": "norsk", "fi": "suomi", "tr": "turkce", "ru": "russian", "uk": "ukrainian",
    "he": "hebrew", "ar": "arabic", "ja": "japanese", "zh": "jiantizhongwen", "ko": "hangul",
    "cs": "czech", "hu": "hungarian", "ro": "romanian", "el": "greek", "vi": "vietnamese",
    "th": "thai", "id": "indonesian", "hi": "hindi", "fa": "persian", "bg": "bulgarian",
}

# `search_results_region` values from the same form. a language without a
# row here searches with region "all", which google then reads from the query.
REGION = {
    ("en", "us"): "en_US", ("en", "gb"): "en-GB_GB", ("en", "au"): "en_AU", ("en", "ca"): "en_CA",
    ("en", "in"): "en_IN", ("en", "ie"): "en_IE", ("en", "nz"): "en_NZ", ("en", "sg"): "en_SG",
    ("de", "de"): "de_DE", ("de", "at"): "de_AT", ("de", "ch"): "de_CH", ("fr", "fr"): "fr_FR",
    ("fr", "be"): "fr_BE", ("fr", "ca"): "fr_CA", ("fr", "ch"): "fr_CH", ("es", "es"): "es_ES",
    ("es", "mx"): "es_MX", ("es", "ar"): "es_AR", ("it", "it"): "it_IT", ("nl", "nl"): "nl_NL",
    ("nl", "be"): "nl_BE", ("pt", "br"): "pt-BR_BR", ("pt", "pt"): "pt_PT", ("pl", "pl"): "pl_PL",
    ("ru", "ru"): "ru_RU", ("ru", "by"): "ru_BY", ("uk", "ua"): "uk_UA", ("ja", "jp"): "ja_JP",
    ("ko", "kr"): "ko_KR", ("zh", "cn"): "zh-CN_CN", ("zh", "tw"): "zh-TW_TW", ("zh", "hk"): "zh-TW_HK",
    ("tr", "tr"): "tr_TR", ("cs", "cz"): "cs_CZ", ("sv", "se"): "sv_SE", ("da", "dk"): "da_DK",
    ("fi", "fi"): "fi_FI", ("nb", "no"): "no_NO", ("hu", "hu"): "hu_HU", ("ro", "ro"): "ro_RO",
    ("el", "gr"): "el_GR", ("ar", "eg"): "ar_EG", ("vi", "vn"): "vi_VN", ("id", "id"): "id_ID",
    ("hi", "in"): "hi_IN", ("bg", "bg"): "bg_BG", ("et", "ee"): "et_EE",
}

#: the hidden fields of the homepage's search form, as last scraped. the form
#: is copied whole rather than rebuilt from a list: a redesign of 2026-11
#: changed the flags (abd/abe 1 -> 0, new abp and hsrc) and a post with the
#: old set was sent to cdn.startpage.com/sp/cdn/error-pages/blocked.html
_sc = {"code": "", "at": 0.0, "fields": {}}

#: where startpage sends a client it refuses outright (measured 2026-11-24:
#: a 200 after a redirect, so the status alone says nothing)
BLOCKED_PAGE = "/error-pages/blocked"

#: the form fields of 2026-11 when the homepage form cannot be read
class FormRefused(net.Blocked):
    """startpage sent the search to its blocked page (BLOCKED_PAGE)."""


FORM_DEFAULTS = {"t": "device", "segment": "startpage.udog", "cat": "web", "abd": "0", "abe": "0", "abp": "0",
                 "hsrc": "control-hero"}


async def _page(http, method, url, lang, **kw):
    """a startpage page, paying the anubis toll once if it is asked for.
    judged by status and url here; refusal phrases by `settle`, once the
    page is known to hold no results."""
    # the search is a POST that asks for a page and changes nothing: walled,
    # it goes out under the other profiles as a GET does (2026-11-30)
    resp = await http.request(NAME, method, url, lang=lang, check=False, idempotent=True, **kw)
    if anubis.detect(resp.text):
        await anubis.pay(http, NAME, str(resp.url), resp.text, lang)
        resp = await http.request(NAME, method, url, lang=lang, check=False, spaced=False, idempotent=True, **kw)
        if anubis.detect(resp.text):
            raise net.Blocked("anubis challenge again right after paying it")
    # named without their query, as net.brief_url names a wall: the captcha's
    # names the visitor's country and internet provider (bc=, bi=), and it
    # went into every reply and the eval logs (2026-11-28)
    if str(resp.url).startswith(CAPTCHA):
        raise net.Blocked(f"startpage captcha at {net.brief_url(resp.url)}")
    if BLOCKED_PAGE in str(resp.url):
        # the form was stale or the client distrusted; a new form next time
        _sc["code"] = ""
        raise FormRefused(f"startpage refused the search: sent to {net.brief_url(resp.url)}")
    net.classify(resp, markers=False)
    return resp


async def _sc_code(http, lang):
    if _sc["code"] and time.time() - _sc["at"] < SC_TTL_S:
        return _sc["code"]
    resp = await _page(http, "GET", HOME, lang)
    tree = HTMLParser(resp.text)
    form = tree.css_first("form#search") or tree.css_first('form[action="/sp/search"]')
    node = (form or tree).css_first('input[name="sc"]')
    if node is None or not node.attributes.get("value"):
        raise ParseError("no sc code in the startpage search form")
    fields = {}
    for field in (form.css("input[type=hidden]") if form is not None else []):
        name = field.attributes.get("name")
        if name and name != "query":
            fields[name] = field.attributes.get("value") or ""
    _sc["code"] = node.attributes["value"]
    _sc["fields"] = fields
    _sc["at"] = time.time()
    return _sc["code"]


def _preferences(ui_lang, region_code):
    """the `preferences` cookie, with only what weltsuche needs set. the
    fourteen-key cookie the settings page used to write sent every search to
    cdn.startpage.com/.../blocked.html from 2026-11 (a 200 that read as markup
    drift); without `enable_proxy_safety_suggest` and `lang_homepage` it still
    did. these three keys alone pass (measured 2026-11-24); everything else
    keeps startpage's defaults."""
    prefs = [("language", ui_lang), ("language_ui", ui_lang), ("search_results_region", region_code)]
    return "N1N".join(f"{k}EEE{v}" for k, v in prefs)


PAYLOAD_MARK = "React.createElement(UIStartpage.AppSerpWeb, {"


def parse(html):
    """results ride inside the react bootstrap call on the page. the object is
    cut with a balanced decoder: it contains "})" in string values, so a
    search for the closing bracket lands in the middle of it."""
    i = html.find(PAYLOAD_MARK)
    if i < 0:
        low = html.lower()
        if "no results" in low or "did not match any" in low:
            return []
        raise ParseError("no UIStartpage.AppSerpWeb payload on the page")
    data, _ = json.JSONDecoder().raw_decode(html[i + len(PAYLOAD_MARK) - 1:])
    regions = data.get("render", {}).get("presenter", {}).get("regions", {})
    mainline = regions.get("mainline", [])
    hits = []
    for block in mainline:
        if block.get("display_type") != "web-google":
            continue
        for item in block.get("results", []):
            hits.append({
                "title": plain(item.get("title")),
                "url": item.get("clickUrl") or item.get("url") or "",
                "snippet": plain(item.get("description")),
            })
    if not hits:
        # a query with no results carries a "notice-noresults-empty" block
        # (measured 2026-09-29); a payload with neither that nor a web-google
        # block is markup drift, which must not read as "no results"
        types = [str(block.get("display_type")) for block in mainline]
        if not any("noresults" in t for t in types):
            raise ParseError(f"no web-google block in the payload (blocks: {', '.join(types) or 'none'})")
    return hits


PARAMS = {"time": ("day", "week", "month", "year")}
# safe search, the form's `qadf` (heavy, moderate the default, none).
# searxng also sets disable_family_filter in the preferences cookie; that
# waits for a live test that a fourth key does not send searches to
# /error-pages/blocked like the fourteen-key cookie did
# no moderate: it is the engine's default, so SAFE_SEARCH=moderate (the
# default) sends nothing and the request stays the one sent before; with
# it every search carried a parameter it never had (review 2026-11-24)
SAFE = {"off": "none", "strict": "heavy"}


def query_params(query, lang, params, sc=None):
    """the fields of a search: with the form's `sc` code, those search()
    posts on top of the form's own; without, the query string of a GET of
    the results page, which names the web category itself."""
    ui_lang = LANG.get(lang, "english")
    q = {"query": query, **({"sc": sc} if sc is not None else {"cat": "web"}), "language": ui_lang, "lui": ui_lang}
    if (params or {}).get("time"):
        q["with_date"] = params["time"][0]  # d, w, m, y: startpage's "any time" menu
    if safe_value(SAFE, params):
        q["qadf"] = safe_value(SAFE, params)
    return q


async def _post(http, query, lang, region, params):
    ui_lang = LANG.get(lang, "english")
    sc = await _sc_code(http, lang)
    # the form as the homepage serves it, with the query and the language put
    # in; operators (site:, filetype:, intitle:, "quotes", -word, OR) travel
    # inside `query` untouched and google reads them
    data = {**FORM_DEFAULTS, **_sc["fields"], **query_params(query, lang, params, sc)}
    return await _page(
        http, "POST", URL, lang, data=data, referer=HOME,
        extra_headers={"Origin": HOME.rstrip("/")},
        cookies={"preferences": _preferences(ui_lang, REGION.get((lang, region), "all"))},
    )


async def search(http, query, lang, region, n, params=None):
    cached = bool(_sc["code"]) and time.time() - _sc["at"] < SC_TTL_S
    try:
        resp = await _post(http, query, lang, region, params)
    except FormRefused:
        if not cached:
            raise
        # a form code kept from an earlier search may have gone stale: one
        # more try with the homepage's current form before the hour's rest
        # a block takes (2026-11-30)
        resp = await _post(http, query, lang, region, params)
    return settle(resp, parse, query)[:n]


def browser_url(query, lang, region, params=None):
    """a GET of the results page, for the real browser when this client is
    blocked (engines.run): the browser pays the anubis toll with its own
    script, and the page carries the same AppSerpWeb payload `parse` reads.
    the region rides in the preferences cookie, which a url cannot set."""
    return f"{URL}?{urlencode(query_params(query, lang, params))}"
