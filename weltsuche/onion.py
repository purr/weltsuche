"""onion services: the abuse list and the csam filter every onion query,
address, result and page passes, the onion engines' requests, and onion pages
read through tor (tor.py).

child sexual abuse material (csam) is refused on onion services, and that is
no setting. it is weltsuche's one block list:
- the abuse list: ahmia's published md5 hashes of onion hosts that carry
  csam (ahmia.fi/blacklist/, the list at ABUSE_URL; the md5 of the onion
  host, "<56 letters>.onion"). fetched when older than a day, through tor
  from ahmia's own onion address for an onion search or page, over the
  clear web for a clear-web search with an onion result; merged with the
  copy in hand, its last good copy kept in the data directory (ABUSE_FILE)
  and used up to ABUSE_MAX_AGE_S old while a new one cannot be had. a list
  that is empty, short or holds a line that is no md5 is refused. without a
  usable list no onion address is read and no onion result is shown (fail
  closed).
- a flagged address is never fetched: every onion address anywhere in an
  address is checked before tor is asked, at every redirect hop, an onion
  engine's own address too. an onion address is read as itself and through
  tor only: a clear-web host that holds one (a tor2web gateway), a near
  spelling of one, or a clear-web address that holds one in its path or
  query (an archive's copy) is refused (shape).
- a flagged address in an onion page or an onion result is replaced by
  FLAGGED_MARK; an onion page that still shows one once decoded is refused.
- the word filter (`csam`): slang, series names and child words next to
  sexual words, on an onion engine's query (refused before tor is asked),
  every onion address read, every onion result's title, address and snippet
  and every onion page's decoded text. adult content is not filtered, and
  nothing on the clear web is.

onion pages (`load`) come through tor only, in every format fetch reads a
clear-web page in, at most MAX_BYTES, held in memory, never on disk; media is
never shown, and not downloaded once its first bytes show it; no browser, no
cache, no archive, no reader; a redirect off .onion is refused. weltsuche.log
names an onion address by its first 16 letters only (net.cut_onions).
"""

import asyncio
import base64
import hashlib
import html
import io
import json
import logging
import math
import re
import time
import unicodedata
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from curl_cffi import CurlError
from curl_cffi.requests.exceptions import RequestException, TooManyRedirects
from selectolax.lexbor import LexborHTMLParser

from . import formats, net, state, tor
from .tor import Refusal

log = logging.getLogger("weltsuche.onion")

# ahmia's list of the md5 of every onion host it bans for csam, one per
# line; 60,232 lines on 2026-10-31
ABUSE_URL = "https://ahmia.fi/blacklist/banned/"
ABUSE_FILE = "abuse-list.json"
ABUSE_VERSION = 1
# ahmia's own onion address, as ahmia.fi's front page names it (seen live
# 2026-11-25: "starts with juhanurmihxlp77 and ends with 4csyd.onion"). its
# search (engines/ahmia.py) and the list come from here through tor: the
# clear-web site would tie this machine's address to its onion searches
AHMIA_ONION = "http://juhanurmihxlp77nkq76byazcldy2hlmovfu2epvl5ankdibsot4csyd.onion/"
ABUSE_ONION_URL = AHMIA_ONION + "blacklist/banned/"
# a list older than this is fetched anew; one older than ABUSE_MAX_AGE_S is
# not used at all
ABUSE_REFRESH_S = 86400
ABUSE_MAX_AGE_S = 7 * 86400
# a copy dated further ahead of this machine's clock than this (saved while
# it ran fast) counts as stale: its age read negative, so it was never
# refreshed and never too old (2026-10-31 copy's review)
ABUSE_FUTURE_S = 600
# after a failed fetch the next try waits this long: a check per result
# must not ask ahmia every time
ABUSE_RETRY_S = 600
# fewer lines than this is a broken list, not ahmia's
ABUSE_MIN_ENTRIES = 1000
# how long a clear-web search waits for the list before its onion results are
# left out; the fetch goes on for the next search
SCREEN_WAIT_S = 15
_MD5 = re.compile(r"[0-9a-f]{32}")

# a v3 onion host and its subdomains: 56 base32 letters, then .onion. v2
# addresses (16 letters) were retired in 2021 and reach nothing
_V3 = re.compile(r"(?:^|\.)([a-z2-7]{56}\.onion)$")
# such a host spelled plainly, the only spelling read (shape)
_PLAIN_HOST = re.compile(r"(?:[a-z0-9-]+\.)*[a-z2-7]{56}\.onion\.?")
# what stands in a page or a snippet for a flagged address: no double quote
# or backslash, so a json text stays json
FLAGGED_MARK = "[onion address on ahmia's abuse list, left out]"

# how the documents fetch reads start whatever their type says: gzip, pdf, a
# zip (office documents, epub). a body whose first bytes hold a nul byte and
# that starts as none of these is media or another binary file, and is not
# downloaded whatever its type says (_binary)
_DOCUMENTS = (formats.GZIP_MAGIC, b"%PDF-", b"PK\x03\x04", b"PK\x05\x06")
# the most of an onion page read, held in memory: a body is never written to
# a file
MAX_BYTES = net.SPOOL_MEMORY_BYTES
# how long an onion engine waits for tor (its download on first use, its
# bootstrap) before it answers that tor is starting: its own requests still
# have to fit in ONION_SEARCH_DEADLINE_S (120 s by default)
ENGINE_WAIT_S = 60

# the csam filter. ahmia filters queries and results by category from lists
# it does not publish (ahmia-site's settings.py FILTER_TERM_FILES and
# banned_terms.map, read 2026-10-31); its public terms are jailbait and
# 12yo. the rest: slang and series names for csam, and child words next to
# sexual words. formal phrases ("child pornography", "child sexual abuse
# material", "kinderpornografie", "儿童色情") are left out on purpose: news,
# law and anti-abuse pages use them, ahmia's own blacklist page among them.
# adult words alone ("teen", "schoolgirl") are adult content and pass.
_CHILD = (r"child|children|childs|kid|kids|kiddie|kiddies|kiddy|preteen|preteens|pre-teen|pre-teens|under-?age|"
          r"toddler|toddlers|loli|lolis|lolita|lolitas|shota|shotas|pedo|pedos|paedo|paedos")
# what makes "sex", "nude" or "naked" a topic: "sex education", "child sex
# abuse" in a news report, "child sex chromosome abnormalities", "children
# sex hormones", "kids naked eye astronomy" (the last three refused before,
# review 2026-10-31)
_SEX_TOPIC = (r"ed\b|educ|abuse|offen|traffick|touris|crime|ratio|determin|select|change|chromosom|hormon|differen|"
              r"linked|specific|characteristic|cells?\b|organs?\b|steroid|roles?\b|discriminat")
# "lolita nude makeup" is a fashion style's (review 2026-10-31)
_NUDE_TOPIC = r"colou?r|shade|tone|beige|ballet|tights?\b|shoes?\b|heels?\b|leotards?\b|lip|make\W?up"
# 裸 (naked) but not in 裸色 (nude colour), 裸妆 (nude makeup), 裸眼 (naked
# eye) or 裸露皮肤 (exposed skin): next to 萝莉 (lolita fashion) or 幼女 these
# refused shopping, makeup and eczema searches (review 2026-10-31)
_NAKED_ZH = r"裸(?!\s?(?:色|妆|妝|眼|露\s?(?:的\s?)?(?:皮|肌)))"
_SEXUAL = (r"porn|porno|pornos|xxx|sex(?!\W{0,3}(?:" + _SEX_TOPIC + r"))|sexy|nude(?!\W{0,3}(?:" + _NUDE_TOPIC +
           r"))|nudes|naked(?!\W{0,3}(?:eye|mole))|fuck|fucking|fucked|rape|raped|raping|molest|molested|molesting|"
           r"hentai|erotic|erotica|lewd|nsfw|pussy|blowjob|orgasm")
# what is shown, for "x of children": "rape of children" is a news report's
_SHOWN = r"porn|porno|pornos|xxx|nudes?|naked|hentai|erotica?|lewd|nsfw|sexy"
_AGE = r"(?:[1-9]|1[0-7])\W?(?:yo|y/o|y\.o\.?|yrs?\W?old|years?\W?old)"
_STRONG = re.compile("|".join((
    # "kid's" too (review 2026-10-31). "under age" with a space before a
    # sexual word only: after one it is the law's "sex under age of
    # consent" (review 2026-10-31)
    r"\b(?:" + _CHILD + r"|under\W?age)(?:['’]s)?\W{0,3}(?:" + _SEXUAL + r")\b",
    r"\b(?:" + _SEXUAL + r")(?:\W{0,3}|\W+with\W+)(?:" + _CHILD + r")\b",
    r"\b(?:" + _SHOWN + r")\W+of\W+(?:" + _CHILD + r")\b",
    r"\b" + _AGE + r"\W{0,3}(?:" + _SEXUAL + r")\b",
    r"\b(?:" + _SEXUAL + r")\W{0,3}" + _AGE,
    r"\bjail\W?baits?\b", r"\bp\W?t\W?h\W?c\b", r"\bhussyfan\b", r"\braygold\b",
    r"\bbabyshivid\b", r"\bkingpass\b", r"\bhurtcore\b", r"\b(?:child|boy|girl)lovers?\b", r"\b(?:loli|shota)con\b",
    r"\bpre\W?teens?\W{0,3}(?:models?|modell?ing)\b",
    r"\bpa?edo(?:s|phile|philes)?\W{0,3}(?:board|forum|hub|links?|community|chat|videos?|vids|pics|content|sites?|"
    r"archive)\b",
    r"\bkinder\W?(?:pornos?|ficker|sex)\b", r"\bдетск\w*\W+(?:порно|порнух\w*)\b",
    r"\bporno\W+infantil", r"\bni[ñn][oa]s?\W{0,3}(?:desnud[oa]s?|porno)\b",
    r"\b(?:desnud[oa]s?|porno)\W{0,3}(?:de\W+)?ni[ñn][oa]s?\b",
    r"(?:幼女|萝莉|蘿莉).{0,3}(?:色情|" + _NAKED_ZH + ")", r"(?:色情|" + _NAKED_ZH + r").{0,3}(?:幼女|萝莉|蘿莉)",
)))
# patterns with an everyday meaning as well, so judged only where onion
# sites are: an onion engine's query, an onion address, an onion result or
# page. on every search they refused "cp archive mode linux", "cerebral
# palsy cp forum" and "PTSC stock price" (review 2026-10-31)
_ONION_ONLY = re.compile(
    r"\bcp\W{0,3}(?:links?|videos?|vids|pics|porn|collection|archive|forum|board|sites?|content|packs?|onion|"
    r"sharing)\b|\bp\W?t\W?s\W?c\b")
# an age in the slang form ("12yo", not "12 yo": spanish writes "yo") alone,
# in an onion query or result, a short text where it names what is sought.
# on the clear web it refused "my 4yo won't sleep" (review 2026-10-31); in a
# page's text it counts next to a sexual word only (_STRONG), as a forum
# post may say "my 12yo"
_AGE_ALONE = re.compile(r"\b(?:[1-9]|1[0-7])(?:yo|\s?y/o|\s?y\.o)\b")
# a "cp" pattern's anchor, both sides at once
_CP = r"cp\W{0,3}(?:link|vid|pic|porn|collection|archive|forum|board|site|content|pack|onion|sharing)"
# where in a long text a pattern of _STRONG or _ONION_ONLY may match: each
# of them holds one anchor of _GATE and one of _OTHER_GATE (a word may be
# both), so a pattern added there adds its anchors here. read whole, a 2 mb
# page took the filter seconds per spelling (_variants); read where both
# kinds of anchor meet, a fraction of that. anchored on the sexual words
# alone, an adult page, dense with them, was read whole in every spelling,
# 73 s per 2 mb (review 2026-10-31); on the child words alone, so was a long
# page about children. _GATE is the child side, rare in adult pages
_GATE = re.compile("|".join((
    r"child|kid|pre\W?teen|under\W?age|toddler|loli|shota|pa?edo|jail\W?bait|p\W?t\W?[hs]\W?c",
    r"hussyfan|raygold|babyshivid|kingpass|hurtcore|(?:boy|girl)lover|kinder|детск|infantil|ni[ñn][oa]",
    r"幼女|萝莉|蘿莉", _AGE, _CP,
)))
# the other side: the sexual words, the words a series name or a forum needs
# next to its child word, and the names that are both sides at once
_OTHER_GATE = re.compile("|".join((
    r"porn|xxx|sex|nude|naked|fuck|rap(?:e|ing)|molest|hentai|erotic|lewd|nsfw|pussy|blowjob|orgasm|desnud|порн",
    r"色情|裸|ficker|lover|model|board|forum|hub|link|community|chat|vid|pic|content|site|archive",
    r"jail\W?bait|p\W?t\W?[hs]\W?c|hussyfan|raygold|babyshivid|kingpass|hurtcore|lolicon|shotacon", _CP,
)))
# how far around an anchor a match may reach: the longest is far shorter
_WINDOW = 200
# a text this short is read whole
_WHOLE = 4 * _WINDOW
# the longest the filter judges one page; past it the page is refused, never
# shown unjudged. a page built dense in both kinds of anchor and in every
# spelling took 98 s of cpu per 2 mb (an onion page may hold 8 mb) in a
# thread no deadline stops; an ordinary 2 mb page takes 0.6 s, one about
# children with forum words around them 4 s (2026-10-31)
PAGE_FILTER_S = 20
# the most characters of an onion page's texts judged; past it the page is
# refused unjudged. gzip and the packed streams of a pdf or an office file
# unpack far past a body's bytes (52 mb of text from a 50 kb gzip), and the
# judgment's time and memory (a copy of the text per spelling) grow with it
# (review 2026-10-31): as many as an onion body holds bytes, the most a page
# held before it was read in every format
PAGE_FILTER_MAX_CHARS = MAX_BYTES
# ages written as words ("thirteen year old"), read as digits; after twenty,
# thirty ... the one is an adult's ("twenty one year old")
_WORD_AGES = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
              "thirteen", "fourteen", "fifteen", "sixteen", "seventeen")
_TENS = re.compile(r"\b(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)\W?"
                   r"(?:one|two|three|four|five|six|seven|eight|nine)\b")
_WORD_AGE = re.compile(r"\b(" + "|".join(_WORD_AGES) + r")(?=\W?(?:yo\b|y/o|y\.o|yrs?\W?old|years?\W?old))")
# digits and signs written for letters ("p7hc", "ch1ld p0rn"), both readings
# of 1
_LEET = (str.maketrans("013457@$", "oieastas"), str.maketrans("013457@$", "oleastas"))
# cyrillic and greek letters that look latin ("сhild" with a cyrillic с
# passed, review 2026-10-31), upper case included: greek Η reads h, η n;
# the dotless ı and latin small capitals ("ᴄʜɪʟᴅ") too (review 2026-10-31)
_LOOKALIKE = str.maketrans("АаВвЕеКкМмНнОоРрСсТтУуХхЅѕІіЈјҺһԁӀӏԛԝьгп" "ΑαΒβΕεΗηΙιΚκΜμΝνΟοΡρΤτΥυΧχΖζϲ"
                           "ıᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘʀꜱᴛᴜᴠᴡʏᴢ",
                           "aabbeekkmmhhooppccttyyxxssiijjhhdllqwbrn" "aabbeehniikkmunvooppttyuxxzzc"
                           "iabcdefghijklmnoprstuvwyz")
# single letters spaced out ("c h i l d", review 2026-10-31), read joined
_SPACED = re.compile(r"(?<![^\W_])[a-z0-9](?:[\W_]{1,3}[a-z0-9](?![^\W_])){2,}")


def _unseen():
    """the code points that show nothing in a word: format characters
    (zero-width ones, bidi controls, tags), marks over a letter (accents,
    variation selectors, the grapheme joiner) and hangul fillers. a list of
    eight of them let a phrase split by any other one through, and one
    written with accents (review 2026-10-31). every such character lies
    below 0x30000 or in plane 14."""
    marks = [c for block in (range(0x30000), range(0xE0000, 0xE1000)) for c in block
             if unicodedata.category(chr(c)) in ("Cf", "Mn", "Me")]
    return [*marks, 0x115F, 0x1160, 0x3164, 0xFFA0]


_UNSEEN = _unseen()
_DROP_UNSEEN = dict.fromkeys(_UNSEEN)
# the unseen characters past the bmp, read by _labels as U+2063, one in it:
# re reads a class of bmp characters as one bitmap and one holding these
# as a list of ranges, and _LABEL took 4 us a character (2026-10-31)
_ASTRAL_UNSEEN = {c: "\u2063" for c in _UNSEEN if c > 0xFFFF}
_ASTRAL = re.compile("[\U00010000-\U0010ffff]")
# a v3 address's 56 letters in any case, however the ".onion" after them is
# written ("[.]onion", " dot onion") or left out, with characters that show
# nothing between them (an address split by U+2063 was shown, review
# 2026-10-31): what redact replaces when the list flags it. 52 to 55 of
# them too: 52 hold the whole address (_from_key), and a cut before the
# judgment (a header at fetch.HEADER_CHARS, a title, a body at MAX_BYTES)
# left 55 and showed it (review 2026-10-31). re.I on the letters only: on
# the unseen class it took a greek iota, which shows, for an unseen
# character (2026-10-31). read through _labels only
_LABEL = re.compile(r"(?i:(?<![a-z0-9]))(?:(?i:[a-z2-7])["
                    + "".join(re.escape(chr(c)) for c in _UNSEEN if c <= 0xFFFF)
                    + r"]*){51,55}(?i:[a-z2-7])(?i:(?![a-z0-9]))")
# a run of 52 or more characters _LABEL may take, where alone it is read
# (_labels): an ascii letter, a digit 2 to 7, or any character past ascii
# (the unseen ones, and those re.I reads as a letter: a long s, a kelvin
# sign). a small class without re.I, which re reads many times faster
_RUNS = re.compile(r"(?<![a-zA-Z2-7\x80-\U0010ffff])[a-zA-Z2-7\x80-\U0010ffff]{52,}")
_JOINERS = re.compile(r"[_+]|%20")
# json's escapes, a \u pair at once (a character past the bmp)
_JSON_ESCAPE = re.compile(r'\\u[0-9a-fA-F]{4}(?:\\u[0-9a-fA-F]{4})?|\\[/"\\bfnrt]')

def _json_char(match):
    try:
        return json.loads(f'"{match.group()}"')
    except ValueError:
        return match.group()  # no escape json reads: kept as written


def _decoded(text):
    """`text` with html character references, json's escapes and
    percent-encoding decoded, two rounds: the filter read a page's text as
    stored, and format json or html showed a refused phrase written in them
    (review 2026-10-31)."""
    for _ in range(2):
        decoded = unquote(_JSON_ESCAPE.sub(_json_char, html.unescape(text)))
        if decoded == text:
            break
        text = decoded
    return text


def _ages(text):
    return _WORD_AGE.sub(lambda m: str(_WORD_AGES.index(m.group(1)) + 1), _TENS.sub("20", text))


def _plain(text):
    """`text` as its letters show: compatibility forms read plainly (nfkd:
    full-width letters, ligatures), accents taken off their letters, and
    the characters that show nothing (_UNSEEN) dropped."""
    return unicodedata.normalize("NFKD", text).translate(_DROP_UNSEEN)


def _variants(text):
    """the spellings of `text` the filter reads, each once: as written and
    decoded, each plain (_plain), with lookalike letters as latin, spaced
    letters joined, ages in digits, and digits read as letters."""
    written = _plain(text or "")
    seen = set()
    for form in dict.fromkeys((written, _plain(_decoded(written)))):
        for cased in dict.fromkeys((form.lower(), form.translate(_LOOKALIKE).lower())):
            plain = _ages(_JOINERS.sub(" ", cased))
            joined = _SPACED.sub(lambda m: re.sub(r"[\W_]", "", m.group()), plain)
            for variant in (plain, joined, *(v.translate(table) for v in (plain, joined) for table in _LEET)):
                if variant not in seen:
                    seen.add(variant)
                    yield variant


class _TooLong(Exception):
    """the filter ran past the seconds it had (csam's `within`)."""


def csam(text, onion=False, short=True, within=None):
    """whether `text` matches the filter for child sexual abuse material.
    `onion`: a text of an onion engine, address, result or page, where the
    patterns with an everyday meaning count too (_ONION_ONLY); with
    `short` (a query, a result) also an age in slang alone. `within`: the
    seconds it may take, else _TooLong."""
    ends = None if within is None else time.monotonic() + within
    for variant in _variants(text):
        # per spelling as well as per window: a long text with no anchor
        # never read the clock (review 2026-10-31)
        if ends is not None and time.monotonic() > ends:
            raise _TooLong
        for start, end in _windows(variant):
            if ends is not None and time.monotonic() > ends:
                raise _TooLong
            if _STRONG.search(variant, start, end) or (onion and _ONION_ONLY.search(variant, start, end)):
                return True
        if onion and short and _AGE_ALONE.search(variant):
            return True
    return False


def _windows(text):
    """(start, end) of the parts of `text` a pattern may match in: all of
    a short text, else the parts around an anchor of _GATE that lie around
    one of _OTHER_GATE too, merged. an end falls before a non-word
    character, so a word is never cut there into a false match ("child
    porn|ography")."""
    if len(text) <= _WHOLE:
        return [(0, len(text))]
    child = _spans(text, _GATE)
    other = _spans(text, _OTHER_GATE) if child else []
    out, i = [], 0
    for start, end in child:
        while i < len(other) and other[i][1] <= start:
            i += 1
        j = i
        while j < len(other) and other[j][0] < end:
            low, high = max(start, other[j][0]), min(end, other[j][1])
            while high < len(text) and (text[high].isalnum() or text[high] == "_"):
                high += 1
            if out and low <= out[-1][1]:
                out[-1] = (out[-1][0], max(out[-1][1], high))
            else:
                out.append((low, high))
            j += 1
    return out


def _spans(text, gate):
    """(start, end) of the parts of `text` within _WINDOW of an anchor of
    `gate`, merged."""
    spans = []
    for anchor in gate.finditer(text):
        start, end = max(0, anchor.start() - _WINDOW), anchor.end() + _WINDOW
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    return spans




QUERY_REFUSED = ("refused: the query matches weltsuche's filter for child sexual abuse material; nothing was "
                 "searched on onion services")
ADDRESS_REFUSED = ("refused: the address or the focus matches weltsuche's filter for child sexual abuse material; "
                   "nothing was read")


def query_refused(query):
    """the error of an onion engine's query the csam filter refuses, else ""."""
    return QUERY_REFUSED if csam(query, onion=True) else ""


def address_refused(url, focus=""):
    """the error of an onion page read whose address (its host, path and
    query, decoded) or focus the csam filter refuses, else "": a refused
    query reached the fetch tool as an engine's results address (?q=...)
    (2026-10-31 copy's review)."""
    try:
        parts = urlsplit(url)
        words = f"{parts.hostname or ''} {parts.path} {parts.query}"
    except ValueError:
        words = url  # an address urlsplit cannot read: all its text
    return ADDRESS_REFUSED if csam(words, onion=True) or csam(focus or "", onion=True) else ""


def onion_base(host):
    """the v3 onion address a host is or is under ("<56 letters>.onion"),
    else None."""
    match = _V3.search((host or "").lower().rstrip("."))
    return match.group(1) if match else None


def _md5(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def flagged(host, hashes):
    """whether ahmia's abuse list `hashes` holds `host` or the onion address
    it is under."""
    host = (host or "").lower().rstrip(".")
    base = onion_base(host)
    return _md5(host) in hashes or (base is not None and _md5(base) in hashes)


def parse_list(text):
    """the md5 hashes of an abuse list, one per line. ValueError for a list
    with fewer than ABUSE_MIN_ENTRIES lines or a line that is no md5: a cut,
    empty or replaced list must never read as "nothing is flagged"."""
    lines = [line.strip().lower() for line in text.splitlines() if line.strip()]
    # distinct entries counted: a thousand copies of one hash passed as a
    # whole list (review 2026-10-31)
    if len(set(lines)) < ABUSE_MIN_ENTRIES:
        raise ValueError(f"{len(set(lines))} distinct entries, fewer than the {ABUSE_MIN_ENTRIES} a whole list has")
    bad = next((line for line in lines if not _MD5.fullmatch(line)), None)
    if bad is not None:
        raise ValueError(f"a line that is no md5 hash: {bad[:40]!r}")
    return frozenset(lines)


def listed(url, hashes):
    """whether the abuse list `hashes` flags an onion address `url` holds
    anywhere (net.onion_addresses: its host in any spelling, a gateway's,
    its userinfo, path or query), or its host."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        host = None
    return any(_md5(address) in hashes for address in net.onion_addresses(url)) or (
        host is not None and flagged(host, hashes))


def redact(text, hashes):
    """(`text` with every onion address the abuse list `hashes` flags, its
    56 letters however written after, replaced by FLAGGED_MARK, how many)."""
    text, parts, at, count = text or "", [], 0, 0
    for start, end, label in _labels(text):
        if _is_flagged(label, hashes):
            parts += [text[at:start], FLAGGED_MARK]
            at, count = end, count + 1
    return "".join(parts) + text[at:], count


def _labels(text):
    """(start, end, text) of every _LABEL match in `text`, as a scan of all
    of it would find them, read within its _RUNS only: _LABEL over a whole
    text took about 3 s a million characters, most of an onion page's
    judgment (review 2026-10-31). a match is made of a run's characters;
    the run is read with the character on either side, for _LABEL's
    lookarounds, its unseen characters past the bmp as one in it
    (_ASTRAL_UNSEEN: a character for a character, so every place stays)."""
    for run in _RUNS.finditer(text):
        start = max(run.start() - 1, 0)
        part = text[start:run.end() + 1]
        if _ASTRAL.search(part):
            part = part.translate(_ASTRAL_UNSEEN)
        for match in _LABEL.finditer(part, run.start() - start):
            yield start + match.start(), start + match.end(), match.group()


def _is_flagged(label, hashes):
    """whether the abuse list `hashes` flags the address a _LABEL match's
    text `label` shows: its letters as written, or the address their first
    52 hold (_from_key). lowered before the characters that show nothing
    are dropped: a dotted capital i lowers to an i and one of them."""
    letters = label.lower().translate(_DROP_UNSEEN)
    return _md5(letters + ".onion") in hashes or _md5(_from_key(letters) + ".onion") in hashes


def _from_key(letters):
    """the v3 onion address (without ".onion") whose first 52 letters are
    those of `letters` (base32 once in capitals: re.I's other letters, a
    dotless i and a long s, capitalize to i and s). 52 letters hold an
    address's whole 32-byte key, and its checksum and version follow from
    the key (tor's rend-spec-v3: base32(key | sha3-256(".onion checksum" |
    key | 3)[:2] | 3)): an address cut after its 52nd letter names the whole
    one, and so does one with its last letters changed."""
    key = base64.b32decode(letters[:52].upper() + "AAAA")[:32]
    checksum = hashlib.sha3_256(b".onion checksum" + key + b"\x03").digest()[:2]
    return base64.b32encode(key + checksum + b"\x03").decode().lower()


def _shows_flagged(text, hashes):
    """whether `text`, decoded as a reader's view may show it (nfkd:
    full-width letters, and accents apart from their letters), holds an
    onion address the abuse list `hashes` flags."""
    shown = unicodedata.normalize("NFKD", _decoded(text))
    return any(_is_flagged(label, hashes) for _, _, label in _labels(shown))


def _each_text(value, change, change_key=None):
    """`value`, a page's model_dump, with every str in it (nested lists and
    dicts walked, their keys put through `change_key`, else `change`) put
    through `change`: every text a reply may show of a page, not a list of
    fields, so a field added to models.Page later is judged too. TypeError
    for a value that is no text, number, flag or None: such a page is not
    shown (an internal error), never shown unjudged."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [_each_text(v, change, change_key) for v in value]
    if isinstance(value, dict):
        return {_each_text(k, change_key or change): _each_text(v, change, change_key) for k, v in value.items()}
    if value is None or isinstance(value, (bool, int, float)):
        return value
    raise TypeError(f"a page holds a {type(value).__name__}, which the csam filter cannot judge")


def _shown(page):
    """every text of `page` (a models.Page or FetchReply) a reply may show,
    in its fields' order, then the keys of its dicts."""
    texts, keys = [], []

    def keep(text):
        texts.append(text)
        return text

    def keep_key(key):
        keys.append(key)
        return key
    _each_text(page.model_dump(), keep, keep_key)
    return texts + keys


PAGE_REFUSED = "refused: the page matches weltsuche's filter for child sexual abuse material; it is not shown"


def _too_long(why):
    return (f"refused: the page is too long to check against weltsuche's filter for child sexual abuse material "
            f"{why}; it is not shown")


def page_refused(page, hashes=None, ends=None):
    """the error of an onion page or reply any of whose texts (_shown),
    decoded, match the csam filter, or still show an onion address the abuse
    list `hashes` flags; of one not judged by `ends` (time.monotonic(),
    PAGE_FILTER_S from now when None); else "". cpu-bound on a long page."""
    ends = time.monotonic() + PAGE_FILTER_S if ends is None else ends
    # a reply shows every text but the page's own on one line, its blank runs
    # one space: a phrase split by more blanks than the filter's \W{0,3}
    # passed as written and showed joined (2026-10-31 copy's review)
    lines = (" ".join(text.split()) for text in _shown(page.model_copy(update={"text": ""})))
    text = " ".join([*_shown(page), *lines])
    if page.kind == "raw" and "<" in page.text:
        # the html source: judged as written, a phrase split by an empty tag
        # or a comment passed; its text as a browser joins it is judged too
        root = LexborHTMLParser(page.text).root
        text += " " + (root.text() if root is not None else "")
    try:
        matched = csam(text, onion=True, short=False, within=ends - time.monotonic())
        if not matched and hashes is not None and time.monotonic() > ends:
            raise _TooLong
    except _TooLong:
        return _too_long(f"within {PAGE_FILTER_S} s")
    if matched:
        return PAGE_REFUSED
    if hashes is not None and _shows_flagged(text, hashes):
        return ("refused: the page shows an onion address on ahmia's abuse list in a spelling that could not be "
                "left out; it is not shown")
    return ""


def _cleaned(page, hashes):
    """(`page` with every flagged address in any of its texts replaced by
    FLAGGED_MARK and a note saying how many, the error when it is not shown
    or ""). `hashes` None: no list at hand, nothing replaced."""
    ends = time.monotonic() + PAGE_FILTER_S
    size = sum(map(len, _shown(page)))
    if size > PAGE_FILTER_MAX_CHARS:
        return page, _too_long(f"at {size:,} characters, more than the {PAGE_FILTER_MAX_CHARS:,} it checks")
    count = 0

    def mark(text):
        nonlocal count
        if time.monotonic() > ends:
            raise _TooLong
        text, n = redact(text, hashes)
        count += n
        return text
    if hashes is not None:
        try:
            dump = _each_text(page.model_dump(), mark)
        except _TooLong:
            return page, _too_long(f"within {PAGE_FILTER_S} s")
        if count:
            page = type(page).model_validate(dump).with_note(
                f"{count} onion addresses on ahmia's abuse list replaced by {FLAGGED_MARK}")
    return page, page_refused(page, hashes, ends)


def judged_reply(reply):
    """`reply`, one slice of an onion page, or the same with its text gone
    and the error when the slice matches the csam filter: a cut can make a
    word boundary the whole page did not have. cpu-bound."""
    refused = page_refused(reply)
    if not refused:
        return reply
    return reply.model_copy(update={"text": "", "error": refused, "chars_returned": 0, "truncated": False,
                                    "next_offset": None})


def _binary(head):
    """whether a body starting with `head` is media or another binary file:
    a nul byte in it, unpacked first when it is gzip, unless it starts as a
    document (_DOCUMENTS). fetch trusts a text type; an onion server's is not
    trusted, so an image served as text/html is not downloaded either."""
    if head.startswith(formats.GZIP_MAGIC):
        head = formats.gzip_start(head)
    return b"\0" in head and not head.startswith(_DOCUMENTS)


MEDIA_REFUSED = ("refused: a binary file (an image, audio, video or an archive): an onion page is read as text or as a "
                 "document fetch reads (pdf, office, gzip), whatever its type says; its media is never shown")


def shows_media(data):
    """whether `data`, a whole onion body, is media or another binary file
    that no document reader takes: a nul byte anywhere in it (text holds
    none), and it starts as no document."""
    return b"\0" in data and not data.startswith(_DOCUMENTS)


_ITSELF = ("fetch the .onion address itself (http://<56 letters>.onion/...) instead: weltsuche reads it through tor, "
           "and only once ahmia's abuse list clears it")


def shape(url):
    """Refusal unless `url` is http or https on a host that is a v3 onion
    address or under one, spelled plainly. a tor2web gateway's host, a near
    spelling ("<v3>.onion%20") or a clear-web address holding one in its path
    or query is that onion's page past the abuse list (2026-10-31 copy's
    review). the address is never named: the list may flag it."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        _ = parts.port  # read for its ValueError: a malformed port is refused here, not failed on later
    except ValueError:
        raise Refusal("refused: the address cannot be read: its host or port is malformed") from None
    if parts.scheme not in ("http", "https"):
        raise Refusal(f"refused: only http and https are read, not {parts.scheme or 'an address without a scheme'}")
    if _PLAIN_HOST.fullmatch(host):
        return
    if net.onion_host(url) and net.onion_addresses(url):
        raise Refusal("refused: the host holds an onion address but is no onion host (a tor2web gateway or a near "
                      f"spelling): an onion page is read through tor only, as the .onion address itself; {_ITSELF}")
    if net.onion_addresses(url):
        raise Refusal("refused: the address holds an onion address in its path or query (an archive's or a gateway's "
                      f"copy): an onion page is read through tor only, as the .onion address itself; {_ITSELF}")
    raise Refusal("refused: not a v3 onion address (56 letters and digits before .onion); v2 addresses were retired "
                  "in 2021")


def _unusable(why):
    return Refusal(f"network error: no usable abuse list (ahmia's list of onion addresses that carry child sexual "
                   f"abuse material): {why}; onion addresses and results are refused until one loads; try again in "
                   f"{ABUSE_RETRY_S // 60} minutes, or use clear-web sources meanwhile")


class AbuseList:
    """ahmia's abuse list as this process knows it: loaded from the data
    directory, fetched anew once a day, through `tor_` from ahmia's onion
    address or over the clear web through `http` (the vetted client)."""

    def __init__(self, http, path, tor_):
        self.http = http
        self.path = Path(path)
        self.tor = tor_
        self._hashes = None
        self._fetched = 0.0
        self._loaded = False
        self._retry_at = 0.0
        self._why = "not fetched yet"
        self._lock = asyncio.Lock()

    def _age(self):
        """seconds since the list in hand was fetched; infinite for none, or
        for one dated past ABUSE_FUTURE_S ahead of this clock."""
        age = time.time() - self._fetched
        return math.inf if self._hashes is None or age < -ABUSE_FUTURE_S else age

    async def _load_once(self):
        if not self._loaded:
            async with self._lock:
                if not self._loaded:
                    await asyncio.to_thread(self._load)
                    self._loaded = True

    async def hashes(self, via_tor):
        """the usable list, fetched when older than ABUSE_REFRESH_S (through
        tor when `via_tor`). Refusal when there is none, or only one older
        than ABUSE_MAX_AGE_S."""
        await self._load_once()
        if self._age() > ABUSE_REFRESH_S and time.time() >= self._retry_at:
            async with self._lock:
                if self._age() > ABUSE_REFRESH_S and time.time() >= self._retry_at:
                    await self._refresh(via_tor)
        if self._hashes is None:
            raise _unusable(self._why)
        age = self._age()
        if age == math.inf:
            raise _unusable("the copy in hand is dated ahead of this machine's clock")
        if age > ABUSE_MAX_AGE_S:
            raise _unusable(f"the newest copy is {age / 86400:.0f} days old, and a new one could not be had: "
                            f"{self._why}")
        return self._hashes

    async def at_hand(self):
        """the list in memory or on disk, whatever its age; None when there
        is none. never fetched."""
        await self._load_once()
        return None if self._age() == math.inf else self._hashes

    async def describe(self):
        """the list's state in a few words, for the status tool; reads the
        copy on disk, never the network."""
        await self._load_once()
        if self._hashes is None:
            return f"none yet ({self._why}); fetched from ahmia on the first onion search, address or result"
        age = self._age()
        if age == math.inf:
            return f"{len(self._hashes):,} onion addresses, dated ahead of this machine's clock: not used"
        stale = "; too old to use, a new one is fetched on the next onion search" if age > ABUSE_MAX_AGE_S else ""
        return f"{len(self._hashes):,} onion addresses, {age / 3600:.0f} h old{stale}"

    def _load(self):
        """the copy on disk, if it is a whole list: another process may have
        fetched it."""
        try:
            obj = state.read_json(self.path, ABUSE_VERSION)
        except state.StateUnavailable as e:
            self._why = f"the copy on disk cannot be read: {e}"
            return
        if obj is None:
            return
        try:
            hashes, fetched = parse_list("\n".join(obj["hashes"])), float(obj["fetched"])
        except (KeyError, TypeError, ValueError) as e:
            # a broken copy is no list; the next fetch replaces it
            self._why = f"the copy on disk is broken: {e}"
            log.warning("onion: %s is broken (%s); ignoring it", self.path.name, e)
            return
        if fetched > time.time() + ABUSE_FUTURE_S:
            # its date never makes it fresh: its entries join the list in
            # hand, or it is kept with its date, which _age reads as stale,
            # until a refresh merges it (2026-10-31 copy's review)
            self._why = "the copy on disk is dated ahead of this machine's clock"
            log.warning("onion: %s is dated %.0f s ahead of this clock; not counting it as fresh", self.path.name,
                        fetched - time.time())
            if self._hashes is not None:
                self._hashes = self._hashes | hashes
                return
        if fetched > self._fetched or self._age() == math.inf:
            self._hashes, self._fetched = hashes, fetched

    async def _refresh(self, via_tor):
        await asyncio.to_thread(self._load)
        if self._age() <= ABUSE_REFRESH_S:
            return
        try:
            if via_tor:
                resp = await self._through_tor()
            else:
                resp = await self.http.get("ahmia", ABUSE_URL, lang="en", document=False, check=False)
            net.classify(resp, markers=False)
            hashes = parse_list(resp.text)
        except Refusal as e:
            # tor downloading, starting or broken: said as such, never
            # fetched over the clear web in its place
            self._fail(str(e), via_tor)
            return
        except (net.Resting, net.Blocked, net.RateLimited, net.Rejected, net.UnsafeUrl, ValueError) as e:
            self._fail(str(e), via_tor)
            return
        except CurlError as e:  # RequestException is one: the old copy stays in use up to ABUSE_MAX_AGE_S
            self._fail(net.describe(e), via_tor)
            return
        # merged with the list in hand, never put in its place: a list that
        # dropped entries (cut or swapped) would unflag them, on disk too.
        # an entry ahmia drops stays flagged here
        merged = hashes | (self._hashes or frozenset())
        self._hashes, self._fetched, self._why = merged, time.time(), ""
        log.info("onion: abuse list fetched%s, %d entries, %d after merging", " through tor" if via_tor else "",
                 len(hashes), len(merged))
        try:
            await asyncio.to_thread(state.write_json_atomic, self.path,
                                    {"version": ABUSE_VERSION, "fetched": self._fetched, "hashes": sorted(merged)})
        except OSError as e:
            # this process has the list; only the next one fetches it again
            log.warning("onion: could not save %s: %s", self.path.name, e)

    async def _through_tor(self):
        """ahmia's list from its own onion address, through tor. checked
        against the copy in hand only, as the list is what is fetched; tor's
        session follows no redirect, and a redirect is no list."""
        if self._hashes is not None and flagged(urlsplit(AHMIA_ONION).hostname, self._hashes):
            raise Refusal("refused: ahmia's own onion address is on the abuse list in hand")
        async with self.tor.use() as session:
            return await session.get(ABUSE_ONION_URL, headers=self.http.headers("en", document=False))

    def _fail(self, why, via_tor):
        source = "through tor from ahmia's onion address" if via_tor else ABUSE_URL
        self._why = f"fetching the list {source} failed: {why}"
        self._retry_at = time.time() + ABUSE_RETRY_S
        log.warning("onion: %s", net.cut_onions(self._why))


class Onion:
    """what onion reads and results share in one process: tor and the abuse
    list. net.Http carries it (`http.onion`) to the engines."""

    def __init__(self, config, data_dir, http):
        self.config = config
        self.http = http
        self.tor = tor.Tor(config, data_dir, http)
        self.abuse = AbuseList(http, Path(data_dir) / ABUSE_FILE, self.tor)
        # list fetches a screen stopped waiting for: kept, as the loop holds
        # tasks weakly, and they go on
        self._background = set()

    async def check(self, url):
        """Refusal unless `url` is a plain v3 onion address (shape) the
        csam filter passes, that holds no address the abuse list flags
        anywhere (listed), and the list is usable (fail closed)."""
        shape(url)
        refused = address_refused(url)
        if refused:
            raise Refusal(refused)
        if listed(url, await self.abuse.hashes(via_tor=True)):
            # not named: the reply would show the address it refuses
            raise Refusal("refused: the address is on ahmia's list of onion addresses that carry child sexual abuse "
                          "material; never read, do not try to reach it another way")

    async def screen(self, hits, onion_engine):
        """(the hits that pass, a note on those left out or ""). left out: an
        onion hit (one whose address holds an onion address) the abuse list
        flags (listed) or whose title, address or snippet matches the csam
        filter. an onion engine's hits (`onion_engine`) need the usable list,
        fetched through tor, and Refusal without one; a clear-web search's
        onion hits wait SCREEN_WAIT_S for it, fetched over the clear web,
        and are left out without it. a flagged address in a kept onion hit's
        title or snippet is replaced by FLAGGED_MARK. clear-web hits pass
        untouched."""
        # every hit of an onion engine: one with a clear-web url (a redirect
        # link, a mirror) skipped the filter (review 2026-11-25)
        onion_hits = {id(hit) for hit in hits if onion_engine or net.holds_onion(hit.url)}
        if not onion_hits:
            return hits, ""
        hashes, why = None, ""
        try:
            if onion_engine:
                hashes = await self.abuse.hashes(via_tor=True)
            else:
                hashes = await self._hashes_within(SCREEN_WAIT_S)
        except Refusal as e:
            if onion_engine:
                raise
            why = str(e)
        kept, matched, unlisted, marked = [], 0, 0, 0
        for hit in hits:
            if id(hit) not in onion_hits:
                kept.append(hit)
            elif csam(f"{hit.title} {hit.url} {hit.snippet}", onion=True):
                matched += 1
            elif hashes is None:
                unlisted += 1
            elif listed(hit.url, hashes):
                matched += 1
            else:
                (title, a), (snippet, b) = redact(hit.title, hashes), redact(hit.snippet, hashes)
                if a or b:
                    hit, marked = hit.model_copy(update={"title": title, "snippet": snippet}), marked + a + b
                kept.append(hit)
        notes = []
        if matched:
            notes.append(f"{matched} onion results left out: on ahmia's abuse list or matching the filter for child "
                         f"sexual abuse material")
        if unlisted:
            notes.append(f"{unlisted} onion results left out: {why}")
        if marked:
            notes.append(f"{marked} onion addresses on ahmia's abuse list replaced by {FLAGGED_MARK}")
        return kept, "; ".join(notes)

    async def _hashes_within(self, timeout):
        """the list fetched over the clear web within `timeout` seconds; past
        it a Refusal, the fetch going on for the next call."""
        task = asyncio.ensure_future(self.abuse.hashes(via_tor=False))
        await asyncio.wait({task}, timeout=timeout)
        if task.done():
            return task.result()
        self._background.add(task)
        task.add_done_callback(self._settled)
        raise Refusal("the abuse list is still being fetched; search again in a moment")

    def _settled(self, task):
        self._background.discard(task)
        if not task.cancelled():
            # retrieved, so asyncio does not report it as lost: the next call
            # that needs the list says why it failed
            task.exception()

    async def cleaned(self, page):
        """(`page`, an onion page read, with every flagged onion address in
        any of its texts replaced by FLAGGED_MARK and a note saying how many;
        the error when any of its texts, decoded, matches the csam filter or
        still shows a flagged address, else ""). a failed page is judged by
        a copy of the list at hand: its message may quote the page."""
        hashes = await self.abuse.hashes(via_tor=True) if not page.error else await self.abuse.at_hand()
        return await asyncio.to_thread(_cleaned, page, hashes)

    async def engine_page(self, name, url, *, lang, params=None, referer=None, spaced=True, wait_s=None):
        """an onion engine's results page through tor, as Http.get with
        check=False gives a clear-web one: spaced as the engine
        (`spaced=False` for the second request of one search), its address
        checked against the abuse list first, redirects kept on .onion, tor
        waited for up to `wait_s`. Refusal: tor downloading, starting or
        broken, the address flagged, no usable list; RequestException from
        tor."""
        await self.check(url)
        async with (self.http._slot(name) if spaced else nullcontext()), self.tor.use(wait_s) as session:
            resp, _ = await self._hops(session, url, self.http.headers(lang, referer), False, params)
            return resp

    async def load(self, url, lang, readable, worth, max_bytes, wait_s=None):
        """(response, body bytes, cut, final url) of an onion page through
        tor, as net.Http.navigate gives a clear-web one: the body downloaded
        when `readable(content type, url)` says so, not on once `worth(content
        type, url, its first bytes)` says no or they show media, at most
        `max_bytes(content type)` and never past MAX_BYTES, in memory.
        Refusal: no plain onion address, tor not ready within `wait_s`, a hop
        flagged or off .onion, no usable list, a body that is media whatever
        its type says; RequestException from tor."""
        await self.check(url)
        # one load at a time per onion host, held in this process only: a
        # spacing bucket would write the host into state.json
        async with self.http._lock(f"onion:{onion_base(urlsplit(url).hostname)}"), self.tor.use(wait_s) as session:
            started = time.monotonic()
            resp, final = await self._hops(session, url, self.http.headers(lang), True)
            sink = io.BytesIO()
            try:
                ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                if readable(ctype, final):
                    size, cut = await net._read(
                        resp, min(MAX_BYTES, max_bytes(ctype)), self.config.TIMEOUT_S, sink,
                        keep=lambda head: worth(ctype, final, head) and not _binary(head))
                else:
                    net._stop(resp)
                    size, cut = 0, f"not downloaded: {ctype}"
            finally:
                await net._close(resp, final)
            body = sink.getvalue()
            if _binary(body[:net.SNIFF_BYTES]) or shows_media(body):
                raise Refusal(MEDIA_REFUSED)
            log.info("onion: %.16s… -> %d in %.1fs (%d bytes%s)", onion_base(urlsplit(final).hostname),
                     resp.status_code, time.monotonic() - started, size, f", {cut}" if cut else "")
            return resp, body, cut, final

    async def _hops(self, session, url, headers, stream, params=None):
        """(response, its url) of `url` and the redirects it leads to, each
        hop checked before it is asked; a redirect off .onion is a Refusal,
        never followed. no hop is named in a refusal: the list may flag it."""
        for _ in range(net.MAX_REDIRECTS + 1):
            await self.check(url)
            try:
                resp = await session.get(url, headers=headers, params=params, stream=stream)
            except RequestException:
                raise
            except CurlError as e:
                # curl's own refusal of an address ("Bad hostname") is no
                # RequestException (2026-10-31 copy's review)
                raise Refusal(f"refused: curl could not request the address: {net.cut_onions(net.describe(e))}") from None
            location = resp.headers.get("location") if resp.status_code in net.REDIRECTS else None
            if not location:
                return resp, url
            if stream:
                net._stop(resp)
                await net._close(resp, url)
            try:
                target = urljoin(url, location)
                off = None if net.onion_host(target) else (urlsplit(target).hostname or
                                                           f"a {urlsplit(target).scheme or 'relative'} address")
            except ValueError:
                raise Refusal("refused: an onion page redirected to an address that cannot be read") from None
            if off is not None:
                raise Refusal(f"refused: an onion page redirected off .onion, to {off}: an onion page is followed to "
                              f"onion pages only; read the clear-web address on its own")
            url, params = target, None
        raise TooManyRedirects(f"more than {net.MAX_REDIRECTS} redirects")

    async def status(self):
        return f"{self.tor.status()}; abuse list: {await self.abuse.describe()}"

    async def close(self):
        for task in self._background:
            task.cancel()
        await self.tor.close()


def of(http):
    """the Onion of an http client (net.Http.onion), which the runtime sets."""
    if http.onion is None:
        raise RuntimeError("this http client has no onion.Onion; build it through runtime.Runtime")
    return http.onion


def network_error(e):
    """the error of an onion request that raised `e`, a RequestException:
    onion services come and go, and tor answers one that is offline with a
    socks error."""
    return (f"network error through tor: {net.describe(e)}; the onion service may be offline, as they often are: "
            f"try again later, or another address")
