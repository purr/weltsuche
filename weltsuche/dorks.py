"""search operators ("dorks"): read them, explain them, rewrite them into each
engine's own dialect, and build preset query sets for research.

every web engine reads its own subset of google's operators, and an operator
an engine does not know is not harmless. measured through weltsuche's own
search() on 2026-11-24 (the matrix is MATRIX below; method and table in
skills/weltsuche/dorks.md): duckduckgo and yahoo drop an `intitle:` or
`inbody:` term entirely, the word with it, and read `before:`/`after:` as
plain words; yahoo answers `ext:` and `inurl:` with an empty page, naver
answers `intitle:` and `|` with one, and so360 answers `inurl:` with a video
box. `translate` turns a google-style query into what one engine honours:

- an operator the engine knows under another name is renamed (yandex
  filetype:pdf -> mime:pdf, bing and brave intext: -> inbody:, ext: ->
  filetype: where only filetype: holds);
- an operator the engine loses or chokes on gives up its restriction but
  keeps its words (intitle:changelog -> changelog), with a note;
- site:, -site: and filetype: that an engine cannot take leave the query and
  come back as filters (`Rewrite.sites` ...), for the caller to enforce on
  the hits (search._filtered does);
- dates go into the engine's own syntax (google before:/after:, yandex
  date:, marginalia year>) or its freshness parameter, else they are dropped
  with a note;
- plain words are never changed, and nothing is dropped without a note.

`preset` builds query sets for one research purpose (files, papers, forums,
reviews ...). by the owner's policy none of them targets credentials,
secrets, configuration or backup files, login or admin pages, or vulnerable
systems, and every preset refuses queries that would.

everything is pure and without network except `dork_search` at the end, which
runs a preset's set through search() spread over the engines, within a
deadline.
"""

import asyncio
import logging
import re
import time as clock
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from pydantic import BaseModel, Field

from . import engines as engines_mod
from . import net
# search.py imports this module too; both use the other's names only when
# called, so either can be imported first
from . import search as search_mod
from .models import Hit
from .text import INVISIBLE_MARKS

log = logging.getLogger("weltsuche.dorks")

MEASURED = "2026-11-24"

# -- tokens ---------------------------------------------------------------------

WORD, PHRASE, OP, OR, AND, NOT, OPEN, CLOSE, AROUND, RANGE = (
    "word", "phrase", "op", "or", "and", "not", "open", "close", "around", "range")


@dataclass(frozen=True)
class Token:
    """one piece of a query. `sign` is a leading - or +; an OP has `name`
    (lowercase), `value` (without quotes), `quoted`, and `sep` ":" or "" for
    marginalia's comparisons (year>2005); `closed` is false for a quote the
    query never closed."""
    kind: str
    text: str = ""
    sign: str = ""
    name: str = ""
    value: str = ""
    quoted: bool = False
    sep: str = ":"
    closed: bool = True


# straight and typographic double quotes ("..." “...” „...“): autocorrect
# turns the one into the other, and every engine reads both as a phrase
QUOTES = "\"“”„‟"
# the colon after an operator's name: chinese and japanese input methods
# type the full-width one (site：zhihu.com), which hid the operator
COLONS = ":："


def _space(c):
    return c.isspace() or c in INVISIBLE_MARKS


def _squash(text):
    """`text` with its runs of spaces and invisible marks as one space."""
    return " ".join("".join(" " if c in INVISIBLE_MARKS else c for c in text).split())


def _as_text(value):
    """a query or a name as text, whatever the caller passed: None is "",
    bytes are read as utf-8, anything else is its str()."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return str(value)

# name -> (concept, kind of value). a name with a colon is an operator only
# when its value fits the kind: github's `language:python`, wikipedia's
# `Special:Export`, `std::vector` and `https://...` stay words
OPS = {
    "site": ("site", "domain"), "host": ("host", "domain"), "rhost": ("rhost", "rdomain"),
    "domain": ("zone", "zone"), "tld": ("zone", "zone"), "url": ("url", "url"),
    "filetype": ("filetype", "ext"), "ext": ("filetype", "ext"), "mime": ("filetype", "ext"),
    "intitle": ("intitle", "text"), "title": ("intitle", "text"), "allintitle": ("allintitle", "rest"),
    "inurl": ("inurl", "text"), "allinurl": ("allinurl", "rest"),
    "intext": ("intext", "text"), "inbody": ("intext", "text"), "allintext": ("allintext", "rest"),
    "inpage": ("inpage", "text"), "inanchor": ("inanchor", "text"), "allinanchor": ("allinanchor", "rest"),
    "before": ("before", "date"), "after": ("after", "date"), "date": ("date", "ydate"),
    "lang": ("lang", "langcode"), "language": ("lang", "langcode"),
    "loc": ("loc", "country"), "location": ("loc", "country"),
    "define": ("define", "text"), "related": ("related", "url"), "cache": ("cache", "url"),
    "info": ("info", "url"), "link": ("link", "url"),
    "contains": ("contains", "ext"), "ip": ("ip", "ip"), "feed": ("feed", "text"),
    "hasfeed": ("hasfeed", "text"), "prefer": ("prefer", "text"),
    "links": ("links", "url"), "browse": ("browse", "url"), "format": ("format", "format"),
    "generator": ("generator", "text"), "file": ("file", "ext"), "js": ("js", "bool"),
    "special": ("special", "special"),
    "insource": ("insource", "text"), "incategory": ("incategory", "text"), "prefix": ("prefix", "text"),
    "hastemplate": ("hastemplate", "text"), "linksto": ("linksto", "text"),
}
# marginalia's comparisons, written without a colon: year>2005, q<5, rank>50
COMPARE = {"year": "year", "q": "quality", "rank": "rank", "count": "count"}
# google's allin* operators take every word after them
ALLIN = {"allintitle": "intitle", "allinurl": "inurl", "allintext": "intext", "allinanchor": "inanchor"}

_VALID = {
    # an address with its scheme counts (site:https://docs.rs/ is how a url
    # gets pasted); _site_value takes the scheme off again
    "domain": re.compile(r"(?:https?://)?(?:\*\.|\.)?[\w-]+(?:\.[\w-]+)*\.?(?::\d+)?(?:/\S*)?", re.I).fullmatch,
    "rdomain": re.compile(r"[\w-]+(?:\.[\w-]+)*(?:\.\*)?").fullmatch,
    "zone": re.compile(r"\.?[\w-]+(?:\.[\w-]+)*").fullmatch,
    "url": lambda v: not any(c.isspace() for c in v) and ("." in v or "/" in v),
    "ext": re.compile(r"\.?[A-Za-z0-9]{1,10}").fullmatch,
    "date": re.compile(r"\d{4}(?:[-/.]\d{1,2}(?:[-/.]\d{1,2})?)?").fullmatch,
    "ydate": re.compile(r"(?:[<>]=?)?\d{4}(?:-?\d{2}(?:-?\d{2})?)?\*?|\d{4}-?\d{2}-?\d{2}\.\.\d{4}-?\d{2}-?\d{2}").fullmatch,
    "langcode": re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z]{2,4})?").fullmatch,
    "country": re.compile(r"[A-Za-z]{2}").fullmatch,
    "ip": re.compile(r"(?:\d{1,3}\.){3}\d{1,3}|[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}").fullmatch,
    "format": lambda v: v.lower() in ("html5", "xhtml", "html123", "html4", "plain"),
    "bool": lambda v: v.lower() in ("true", "false", "yes", "no"),
    "special": lambda v: v.lower() in ("academia", "ads", "affiliate", "media", "tracking", "cookies"),
    "text": lambda v: bool(v.strip()),
    "rest": lambda v: True,
}
_NAME = re.compile(r"[A-Za-z_]+")
_AROUND = re.compile(r"AROUND\((\d{1,3})\)")
_RANGE = re.compile(r"[$€£¥]?\d+(?:[.,]\d+)?\.\.[$€£¥]?\d+(?:[.,]\d+)?")
_CMP = re.compile(r"[<>]=?\d{1,4}|=\d{1,4}")


def _valid(name, value):
    return bool(value) and bool(_VALID[OPS[name][1]](value))


def _signable(ch):
    """whether a - or + in front of `ch` is a sign: not before a digit (-5,
    +49 are numbers), a space, another sign or a closing bracket."""
    return not _space(ch) and not ch.isdigit() and ch not in "-+|)"


def _quoted(s, i):
    """(text, end, closed) of the quote opening at s[i]."""
    j = i + 1
    while j < len(s) and s[j] not in QUOTES:
        j += 1
    return s[i + 1:j], (j + 1 if j < len(s) else j), j < len(s)


def _chunk_end(s, i):
    while i < len(s) and not _space(s[i]) and s[i] != "|":
        i += 1
    return i


def _strip_closes(raw, depth):
    """`raw` without the ")" that close open groups: only those beyond the
    chunk's own "(", so f(x) stays whole."""
    closes = 0
    while closes < depth and raw.endswith(")") and len(raw) > 1 and raw.count(")") > raw.count("("):
        raw, closes = raw[:-1], closes + 1
    return raw, closes


def _chunk(s, i, sign, depth):
    """(token, end, closes) of the chunk at s[i] that is not a quote or a
    bracket."""
    m = _AROUND.match(s, i)
    if m and not sign:
        return Token(AROUND, m.group(1)), m.end(), 0
    m = _NAME.match(s, i)
    if m and m.end() < len(s):
        name, j = m.group(0).lower(), m.end()
        if s[j] in COLONS and name in OPS:
            sep, k = s[j], j + 1
            if k < len(s) and s[k] in QUOTES:
                value, end, closed = _quoted(s, k)
                value = _squash(value)
                if _valid(name, value):
                    return Token(OP, name=name, value=value, quoted=True, sign=sign, closed=closed, sep=sep), end, 0
                return Token(WORD, s[i:end], sign=sign), end, 0
            end = _chunk_end(s, k)
            value, closes = _strip_closes(s[k:end], depth)
            if value.startswith("("):
                # site:(a OR b) is no engine's syntax: the name alone is a word
                return Token(WORD, s[i:k], sign=sign), k, 0
            if (name in ALLIN and not sign) or _valid(name, value):
                return Token(OP, name=name, value=value, sign=sign, sep=sep), end, closes
        elif name in COMPARE and s[j] in "<>=":
            end = _chunk_end(s, j)
            value, closes = _strip_closes(s[j:end], depth)
            if _CMP.fullmatch(value):
                return Token(OP, name=name, value=value, sep="", sign=sign), end, closes
    end = _chunk_end(s, i)
    word, closes = _strip_closes(s[i:end], depth)
    if not sign and word in ("OR", "AND", "NOT"):
        return Token({"OR": OR, "AND": AND, "NOT": NOT}[word], word), end, closes
    if _RANGE.fullmatch(word):
        return Token(RANGE, word, sign=sign), end, closes
    return Token(WORD, word, sign=sign), end, closes


def _gather_allin(tokens):
    """allintitle: and friends take the plain words and phrases after them."""
    out, i = [], 0
    while i < len(tokens):
        t = tokens[i]
        if t.kind == OP and t.name in ALLIN:
            words = ([f'"{t.value}"' if t.quoted else t.value] if t.value else [])
            j = i + 1
            while j < len(tokens) and tokens[j].kind in (WORD, PHRASE) and not tokens[j].sign:
                words.append(tokens[j].text if tokens[j].kind == WORD else f'"{tokens[j].text}"')
                j += 1
            out.append(replace(t, value=" ".join(words), quoted=False) if words else Token(WORD, f"{t.name}{t.sep}"))
            i = j
            continue
        out.append(t)
        i += 1
    return out


def tokenize(query):
    """the query as Tokens: words, "phrases", operator:value and
    operator:"quoted value", OR / | / AND / NOT, ( ), AROUND(n), 100..200
    ranges, each with its leading - or +. an unclosed quote runs to the end
    (closed=False); an unbalanced ")" stays part of its word; invisible
    direction marks count as spaces. never raises."""
    s = _as_text(query)
    out, i, depth = [], 0, 0
    while i < len(s):
        c = s[i]
        if _space(c):
            i += 1
            continue
        if c == ")" and depth:
            out.append(Token(CLOSE))
            depth, i = depth - 1, i + 1
            continue
        if c == "|":
            out.append(Token(OR, "|"))
            i += 1
            continue
        sign = ""
        if c in "-+" and i + 1 < len(s) and _signable(s[i + 1]):
            sign, i = c, i + 1
            c = s[i]
        if c in QUOTES:
            text, i, closed = _quoted(s, i)
            text = _squash(text)
            if text:
                out.append(Token(PHRASE, text, sign=sign, closed=closed))
            continue
        if c == "(":
            out.append(Token(OPEN, sign=sign))
            depth, i = depth + 1, i + 1
            continue
        token, i, closes = _chunk(s, i, sign, depth)
        out.append(token)
        out.extend([Token(CLOSE)] * closes)
        depth -= closes
    return _gather_allin(out)


def _text(t, or_word=None):
    if t.kind == WORD:
        return t.sign + t.text
    if t.kind == PHRASE:
        return f'{t.sign}"{t.text}"'
    if t.kind == OP:
        return f"{t.sign}{t.name}{t.sep}" + (f'"{t.value}"' if t.quoted else t.value)
    if t.kind == OR:
        return or_word or t.text or "OR"
    if t.kind == OPEN:
        return t.sign + "("
    if t.kind == CLOSE:
        return ")"
    if t.kind == AROUND:
        return f"AROUND({t.text})"
    if t.kind == RANGE:
        return t.sign + t.text
    return {AND: "AND", NOT: "NOT"}[t.kind]


def render(tokens, or_word=None):
    """tokens back to a query: one space between terms, none inside
    brackets; ORs as typed unless `or_word` says how ("OR", "|")."""
    out = []
    for i, t in enumerate(tokens):
        if i and tokens[i - 1].kind != OPEN and t.kind != CLOSE:
            out.append(" ")
        out.append(_text(t, or_word))
    return "".join(out)


# -- what operators mean -----------------------------------------------------------

MEANING = {
    "site": "only pages on {v} (its subdomains included; a path narrows it to that section)",
    "host": "only pages on the host {v} itself, no subdomains (yandex)",
    "rhost": "only hosts under the reversed name {v} (yandex)",
    "zone": "only pages in the domain zone .{v}",
    "url": "only this address, or every address under it with * at the end (yandex); bing: whether it is indexed",
    "filetype": "only files of type .{v}",
    "intitle": "{v} in the page title",
    "allintitle": "every one of these in the page title: {v}",
    "inurl": "{v} in the page address",
    "allinurl": "every one of these in the page address: {v}",
    "intext": "{v} in the page text",
    "allintext": "every one of these in the page text: {v}",
    "inpage": "{v} in the title or the text (brave)",
    "inanchor": "{v} in the text of links pointing to the page",
    "allinanchor": "every one of these in the text of links pointing to the page: {v}",
    "before": "pages dated before {v}",
    "after": "pages dated after {v}",
    "date": "pages dated {v} (yandex: yyyymmdd, >date, <date, a..b, 2025*)",
    "year": "pages published in the year {v} (marginalia, beta)",
    "lang": "pages in the language {v}",
    "loc": "pages from the country {v}",
    "define": "a definition of {v}",
    "related": "sites like {v}",
    "cache": "google's cached copy of {v}",
    "info": "what google knew about the address {v}",
    "link": "pages that link to {v}",
    "contains": "pages that link to .{v} files (bing)",
    "ip": "pages hosted at the ip address {v} (bing, marginalia)",
    "feed": "rss or atom feeds about {v} (bing)",
    "hasfeed": "pages that offer a feed about {v} (bing)",
    "prefer": "pages about {v} ranked higher (bing)",
    "links": "pages that link to {v} (marginalia)",
    "browse": "sites similar to {v} (marginalia)",
    "format": "pages written in {v} (marginalia: html5, xhtml, html123)",
    "generator": "pages made with {v} (marginalia)",
    "file": "pages that link to {v} files (marginalia)",
    "js": "pages with (true) or without (false) javascript (marginalia)",
    "special": "marginalia's '{v}' filter",
    "quality": "javascript and modern features {v} on marginalia's 0-25 scale",
    "rank": "site rank {v} on marginalia's 1-255 scale",
    "count": "the term in {v} results from the same domain (marginalia)",
    "insource": "{v} in the article's wikitext (wikipedia)",
    "incategory": "articles in the category {v} (wikipedia)",
    "prefix": "titles that start with {v} (wikipedia)",
    "hastemplate": "articles that use the template {v} (wikipedia)",
    "linksto": "articles that link to {v} (wikipedia)",
}

NEGATED = {
    "site": "no pages from {v}", "host": "no pages from the host {v}", "zone": "no pages in the zone .{v}",
    "url": "not this address or the ones under it", "filetype": "no .{v} files",
    "intitle": "{v} not in the page title", "inurl": "{v} not in the page address",
    "intext": "{v} not in the page text", "lang": "no pages in the language {v}", "loc": "no pages from {v}",
}

# operators no engine answers any more, and what to do instead
DEAD = {
    "related": "google retired related: in 2023 and no other engine has it: search the site's name with "
               "'alternative' or 'similar', or marginalia's browse:{v}",
    "cache": "google retired its cache in 2024: fetch the page with route=\"wayback\" for an archived copy",
    "info": "retired: search site:{v} instead",
    "link": "google retired link: in 2017: marginalia's links:{v} lists pages that link to a domain",
}

# concepts whose operator only narrows where words must appear: an engine
# without it keeps the words and loses the restriction
TEXTUAL = {"intitle", "inurl", "intext", "inpage", "inanchor", "define", "feed", "hasfeed", "prefer", "insource",
           "incategory", "generator"}
SITELIKE = {"site", "host", "rhost", "zone", "url"}
DATED = {"before", "after", "date", "year"}

# yandex's lang: knows these languages only (yandex.ru/support/search, 2026)
YANDEX_LANGS = ("ru", "uk", "be", "en", "fr", "de", "kk", "tt", "tr")


# -- the measured matrix -------------------------------------------------------------

# what each engine did with each operator through weltsuche's own search()
# on 2026-11-24, one query per operator, 20 to 150 s apart (method and
# queries: skills/weltsuche/dorks.md). works / partial: the hits held the
# restriction (share of them); ignored: the words came back, the restriction
# did not; breaks: an empty page, a video box, or the term vanished with its
# word; accepted: answered, the effect cannot be seen in results; unknown:
# the engine refused this client during the run. an operator not listed for
# an engine was not measured there; "*" is every other operator.
MATRIX = {
    "startpage": {"site:": "works 1.00", "-site:": "works 1.00", "filetype:": "works 0.90", "ext:": "partial 0.60",
                  "intitle:": "works 1.00 (control 0.20)",
                  "*": "unknown: its captcha after 7 operator queries 30 s apart; google's documented set applies"},
    # google through its search element, measured 2026-11-30, 5 s apart, no refusal
    "google": {"site:": "works 1.00", "-site:": "works 1.00", "filetype:": "works 1.00", "ext:": "works 1.00",
               "intitle:": "works 1.00 (control 0.60)", "inurl:": "ignored 0.30 (control 0.40)",
               "*": "unknown: not measured; google's documented set applies"},
    "duckduckgo": {"site:": "works 1.00", "-site:": "works 1.00", "filetype:": "works 1.00",
                   "ext:": "breaks: an empty page", "intitle:": "breaks: the term vanished (0.00, control 0.40)",
                   "inurl:": "ignored 0.30 (control 0.30)", "intext:": "accepted: the word stayed (0.90)",
                   "inbody:": "breaks: the term vanished", '"phrase"': "works: strict, no exact match gave no hit",
                   "-word": "works", "OR": "works 1.00", "|": "works 1.00",
                   "after:": "ignored: read as words (posts before the date among the hits)",
                   "before:": "ignored: read as words",
                   # the copy of 2026-10-30; rechecking it on 2026-11-24 drew
                   # ddg's anomaly page, so the dialect keeps its brackets
                   "(site:a OR site:b) -site:c": "breaks 2026-10-30: no hit, the same query without brackets "
                                                 "seven, all on the two sites; not rechecked"},
    "brave": {"site:": "works 1.00", "filetype:": "works 0.83", "ext:": "works 1.00",
              "*": "unknown: http 429 after two or three searches 45 to 90 s apart; brave's documented set applies"},
    "bing": {"*": "unknown: bing served this client decoys (one generic list for different operator queries); "
                  "bing's documented set applies"},
    "yahoo": {"site:": "works 1.00", "-site:": "works 1.00", "filetype:": "works 1.00", "ext:": "breaks: an empty page",
              "intitle:": "breaks: the term vanished (0.00, control 0.71)", "inurl:": "breaks: an empty page",
              "intext:": "accepted: the word stayed (0.86)", "inbody:": "breaks: the term vanished",
              '"phrase"': "partial: without an exact match it relaxed to the words", "-word": "works",
              "OR": "works 1.00", "after:": "ignored: read as words", "before:": "ignored: read as words"},
    "yandex": {"*": "unknown: its captcha on the first request; yandex's documented set applies"},
    "baidu": {"intitle:": "works 1.00 (control 0.43)",
              "*": "unknown: its captcha at the third query, 60 s apart; site: was captcha'd on 2026-10-03"},
    "so360": {"site:": "works 1.00", "-site:": "works 1.00", "intitle:": "works 1.00 (control 0.43)",
              "inurl:": "breaks: a video box, no web result", "filetype:": "ignored: no pdf among the hits",
              "*": "unknown: its captcha after 6 queries 20 s apart"},
    # naver -site:, daum and seznam OR, | and -site:, wikipedia incategory:
    # and yahoo's german site: the second pass of 2026-11-24, other queries
    # and languages (live_attack.py)
    "naver": {"site:": "works 1.00", "-site:": "works 0.00 on the excluded site (the query names it)",
              "-word": "partial 0.90", '"phrase"': "accepted",
              "intitle:": "breaks: an empty page", "filetype:": "ignored: no pdf among the hits",
              "|": "breaks: an empty page"},
    "daum": {"site:": "works 1.00", "-site:": "ignored: 0.50 of the hits on the excluded site", "-word": "works",
             '"phrase"': "accepted", "filetype:": "ignored: no pdf among the hits (0 of 6 for a korean manual query)",
             "OR": "breaks: an empty page for (site:a OR site:b)", "|": "breaks: an empty page for (site:a | site:b)"},
    "seznam": {"site:": "works 1.00", "-site:": "works 0.00 on the excluded site (the query names it)",
               "-word": "partial 0.80", '"phrase"': "accepted",
               "filetype:": "works 0.89 (0.80 for a czech manual query)",
               "OR": "breaks: an empty page for (site:a OR site:b)"},
    "marginalia": {"site:": "works 1.00", "-site:": "works", '"phrase"': "works 0.56 (the usual order 0.44)",
                   "-word": "works", "tld:": "works 1.00", "year>": "accepted",
                   "filetype:": "ignored: no pdf among the hits",
                   "*": "not measured; marginalia's search help applies (no OR, no brackets)"},
    "wikipedia": {"intitle:": "works (redirect titles count)", "incategory:": "works 1.00 (de.wikipedia)",
                  "-word": "works", "site:": "breaks: read as words, the hits turned to noise"},
}


def support(engine=None):
    """MATRIX for one engine (operator -> what it did, measured MEASURED),
    or all of it; {} for an engine that was not measured."""
    if engine is None:
        return {e: dict(row) for e, row in MATRIX.items()}
    return dict(MATRIX.get(_as_text(engine).strip().lower(), {}))


# -- dialects ----------------------------------------------------------------------

@dataclass(frozen=True)
class Dialect:
    """what one engine's query language reads. `ops`: concept -> the
    operator name it takes it as; concepts not in it are kept as words
    (TEXTUAL), filtered after the search (site and file type, `filters`
    names those left out on purpose), translated (dates, lang, loc) or
    dropped, each with a note. `why`: concept -> what was measured, for the
    notes."""
    ops: dict
    or_word: str | None = "OR"
    groups: bool = True
    minus: bool = True
    plus: str = "word"          # "keep": +word is read; "quotes": sent as "word"; "word": the + is dropped
    phrase: bool = True
    not_word: bool = False
    and_word: bool = False
    around: bool = False
    numrange: bool = False
    wildcard: bool = False
    dates: str | None = None    # "google", "yandex", "marginalia"; None: the freshness param or dropped
    time_param: tuple = ()      # the `time` values the engine module takes
    lang_op: str | None = None
    lang_codes: tuple = ()
    loc_op: str | None = None
    filetype_word: bool = True  # when the file type is filtered after the search, put its name in the query
    single_site: bool = False   # the engine searches one site only (wikipedia): site: has no meaning
    minus_site: bool = True     # it honours -site: (daum takes site: but ignores -site:, which is filtered after)
    native: frozenset = frozenset()  # further operator names it reads as typed (brave's ext: next to filetype:)
    why: dict = field(default_factory=dict)


_GOOGLE_OPS = {"site": "site", "filetype": "filetype", "intitle": "intitle", "allintitle": "allintitle",
               "inurl": "inurl", "allinurl": "allinurl", "intext": "intext", "allintext": "allintext",
               "inanchor": "inanchor", "allinanchor": "allinanchor", "define": "define"}
_TIME4 = ("day", "week", "month", "year")
_VANISHED = "measured 2026-11-24: the term vanished, its word with it"

# the dialects follow MATRIX where it was measured, and each engine's own
# documentation where the engine refused this client while measuring
DIALECTS = {
    "startpage": Dialect(ops=_GOOGLE_OPS, plus="quotes", around=True, numrange=True, wildcard=True, dates="google",
                         why={"ext": "measured 2026-11-24: ext: found 0.6 pdfs, filetype: 0.9"}),
    "google": Dialect(ops=_GOOGLE_OPS, plus="quotes", around=True, numrange=True, wildcard=True, dates="google",
                      why={"ext": "measured on startpage 2026-11-24: ext: found 0.6 pdfs, filetype: 0.9"}),
    "duckduckgo": Dialect(ops={"site": "site", "filetype": "filetype"}, plus="keep", time_param=_TIME4,
                          why={"intitle": _VANISHED, "title": _VANISHED, "inbody": _VANISHED,
                               "inurl": "measured 2026-11-24: it ignored inurl:",
                               "ext": "measured 2026-11-24: ext: got an empty page, filetype: held"}),
    # ext:pdf 1.00 and filetype:pdf 0.83 pdf hits (2026-11-24); brave reads
    # ext: as the address's extension, filetype: as the detected type
    "brave": Dialect(ops={"site": "site", "filetype": "filetype", "intitle": "intitle", "intext": "inbody",
                          "inpage": "inpage"},
                     plus="keep", not_word=True, and_word=True, time_param=_TIME4, lang_op="lang", loc_op="loc",
                     native=frozenset({"ext"})),
    # bing served this client decoys on 2026-11-24: its row is bing's own
    # documentation, not a measurement
    "bing": Dialect(ops={"site": "site", "filetype": "filetype", "intitle": "intitle", "intext": "inbody",
                         "inanchor": "inanchor", "contains": "contains", "ip": "ip", "feed": "feed",
                         "hasfeed": "hasfeed", "prefer": "prefer"},
                    # no time_param: filters=ex1:"ez1" reaches this client
                    # unapplied (bing.UNAPPLIED, measured 2026-11-24)
                    plus="keep", not_word=True, and_word=True, lang_op="language", loc_op="loc",
                    native=frozenset({"ext", "location"})),
    # before:/after: on duckduckgo and yahoo read as words: after:2025-06-01
    # brought posts of 2025-01 to 2025-03, before:2017 one whose snippet
    # starts "before this release" (2026-11-24)
    "yahoo": Dialect(ops={"site": "site", "filetype": "filetype", "intext": "intext"},
                     time_param=("day", "week", "month"),
                     why={"intitle": _VANISHED, "title": _VANISHED,
                          "inbody": "measured 2026-11-24: an inbody: term vanished with its word, intext: kept it",
                          "inurl": "measured 2026-11-24: inurl: got an empty page",
                          "ext": "measured 2026-11-24: ext: got an empty page, filetype: held"}),
    # yandex captcha'd this ip on its first request of 2026-11-24: its row is
    # yandex's own documentation (yandex.ru/support/search/query-language)
    "yandex": Dialect(ops={"site": "site", "host": "host", "rhost": "rhost", "zone": "domain", "url": "url",
                           "filetype": "mime", "intitle": "title", "inurl": "inurl"},
                      or_word="|", plus="keep", wildcard=True, dates="yandex", lang_op="lang",
                      lang_codes=YANDEX_LANGS),
    "baidu": Dialect(ops={"intitle": "intitle", "inurl": "inurl", "filetype": "filetype"}, or_word="|",
                     time_param=_TIME4,
                     why={"site": "baidu answered site: with a captcha, 2026-10-03"}),
    "so360": Dialect(ops={"site": "site", "intitle": "intitle"}, or_word="|",
                     why={"inurl": "measured 2026-11-24: inurl: got a video box and no web result",
                          "filetype": "measured 2026-11-24: it ignored filetype:, no pdf among the hits"}),
    "naver": Dialect(ops={"site": "site"}, or_word=None, time_param=_TIME4,
                     why={"intitle": "measured 2026-11-24: intitle: got an empty page",
                          "or": "measured 2026-11-24: | got an empty page",
                          "filetype": "measured 2026-11-24: it ignored filetype:, no pdf among the hits"}),
    "daum": Dialect(ops={"site": "site"}, or_word=None, minus_site=False,
                    why={"filetype": "measured 2026-11-24: it ignored filetype:, no pdf among the hits",
                         "or": "measured 2026-11-24: OR and | got an empty page",
                         "-site": "measured 2026-11-24: it ignored -site:, half the hits were on the excluded site"}),
    "seznam": Dialect(ops={"site": "site", "filetype": "filetype"}, or_word=None,
                      why={"or": "measured 2026-11-24: (site:a OR site:b) got an empty page"}),
    # site:, -site:, quotes, -word and tld: measured 2026-11-24; the rest is
    # marginalia's own search help
    "marginalia": Dialect(ops={"site": "site", "zone": "tld", "ip": "ip", "links": "links", "browse": "browse",
                               "format": "format", "generator": "generator", "file": "file", "js": "js",
                               "special": "special", "quality": "q", "rank": "rank", "count": "count"},
                          or_word=None, groups=False, dates="marginalia", filetype_word=True,
                          why={"filetype": "measured 2026-11-24: it ignored filetype:, no pdf among the hits"}),
    "wikipedia": Dialect(ops={"intitle": "intitle", "insource": "insource", "incategory": "incategory",
                              "prefix": "prefix", "hastemplate": "hastemplate", "linksto": "linksto"},
                         not_word=True, and_word=True, wildcard=True, single_site=True, filetype_word=False,
                         why={"site": "wikipedia searches its own articles; site: turned the hits into noise, "
                                      "measured 2026-11-24"}),
}
DIALECTS["naver_blog"] = DIALECTS["naver"]
# google's results through ecosia: filetype: and quotes held, site: and -site: answered http 403 (2026-12-01)
DIALECTS["ecosia"] = Dialect(ops={"filetype": "filetype"}, minus_site=False,
                             why={"site": "measured 2026-12-01: site: and -site: answered http 403"})

# the web engines explain() reports on, in this order
WEB_ENGINES = ("startpage", "google", "ecosia", "duckduckgo", "brave", "bing", "yahoo", "yandex", "baidu", "so360", "naver",
               "daum", "seznam", "marginalia", "wikipedia")


# -- rewriting --------------------------------------------------------------------

class Rewrite(BaseModel):
    """a query as one engine gets it. `notes` say what changed and why;
    `params` are engine params the query asked for (a freshness window for
    an after: the engine cannot write in its query); `sites`,
    `exclude_sites` and `filetype` are restrictions left out of the query,
    for the caller to enforce on the hits."""
    engine: str
    query: str
    notes: list[str] = Field(default_factory=list)
    params: dict[str, str] = Field(default_factory=dict)
    sites: list[str] = Field(default_factory=list)
    exclude_sites: list[str] = Field(default_factory=list)
    filetype: str = ""
    changed: bool = False


def _site_value(t, concept):
    """the value of a site-like operator as a site: value (google's form):
    no scheme, no lone trailing slash (site:https://docs.rs/ is site:docs.rs)."""
    v = t.value.strip()
    if concept == "url":
        v = re.sub(r"^[a-z]+://", "", v, flags=re.I).rstrip("*").rstrip("/")
    elif concept == "rhost":
        v = ".".join(reversed(v.rstrip("*").rstrip(".").split(".")))
    elif concept == "zone":
        v = v.lstrip(".")
    else:
        v = re.sub(r"^https?://", "", v, flags=re.I)
        if v.endswith("/") and v.count("/") == 1:
            v = v[:-1]
    return v


def _host_of(v):
    """the host a site value names, as urlsplit gives it for a hit: lowercase,
    no path, no port (site:example.com:8080 kept no hit, a host never has
    the port in it), no trailing dot."""
    host = v.split("/", 1)[0].lstrip("*.").lower()
    return re.sub(r":\d*$", "", host).rstrip(".")


def _parse_day(v):
    m = re.fullmatch(r"(\d{4})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?", v)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1))
    except ValueError:
        return None


def _ydate(v):
    """(lo, hi) of a yandex date: value, lo inclusive, hi exclusive."""
    v = v.replace("-", "")
    m = re.fullmatch(r"(\d{8})\.\.(\d{8})", v)
    if m:
        a, b = _parse_day(f"{m[1][:4]}-{m[1][4:6]}-{m[1][6:]}"), _parse_day(f"{m[2][:4]}-{m[2][4:6]}-{m[2][6:]}")
        return (a, b + timedelta(days=1) if b else None) if a and b else (None, None)
    m = re.fullmatch(r"([<>]=?)?(\d{4})(\d{2})?(\d{2})?(\*)?", v)
    if not m:
        return None, None
    cmp_, y, mo, d = m[1] or "", int(m[2]), int(m[3] or 1), int(m[4] or 1)
    day = date(y, mo, d)  # an impossible day raises ValueError: _date_bounds reads it as no date
    if cmp_.startswith(">"):
        return day, None
    if cmp_.startswith("<"):
        return None, day
    if m[4]:
        return day, day + timedelta(days=1)
    if m[3]:
        return day, date(y + (mo == 12), mo % 12 + 1, 1)
    return day, date(y + 1, 1, 1)


def _date_bounds(t):
    """(lo, hi) of one date operator, lo inclusive, hi exclusive; (None,
    None) for one that names no real day (year 9999's end included)."""
    try:
        return _bounds(t)
    except (ValueError, OverflowError):
        return None, None


def _bounds(t):
    concept = OPS[t.name][0] if t.name in OPS else COMPARE.get(t.name)
    if concept == "after":
        return _parse_day(t.value), None
    if concept == "before":
        return None, _parse_day(t.value)
    if concept == "date":
        return _ydate(t.value)
    if concept == "year":
        m = re.fullmatch(r"([<>=])=?(\d{4})", t.value)
        if not m:
            return None, None
        y = int(m[2])
        return {">": (date(y, 1, 1), None), "<": (None, date(y + 1, 1, 1)),
                "=": (date(y, 1, 1), date(y + 1, 1, 1))}[m[1]]
    return None, None


def _window(lo, today, allowed):
    """the smallest freshness window in `allowed` that reaches back to `lo`."""
    age = (today - lo).days
    for name, days in (("day", 1), ("week", 7), ("month", 31), ("year", 366)):
        if name in allowed and age <= days:
            return name
    return None


def _day_before(day):
    """the day before `day`; the calendar's first day stays itself (before:0001-01-01 raised)."""
    return day - timedelta(days=1) if day > date.min else day


# the date operators each date syntax reads as typed
_OWN_DATES = {"google": ("before", "after"), "yandex": ("date",), "marginalia": ("year",)}


def _terms(tokens):
    """(start, end) spans of the top-level terms: a token, or a whole group."""
    spans, i = [], 0
    while i < len(tokens):
        if tokens[i].kind == OPEN:
            depth, j = 0, i
            while j < len(tokens):
                depth += {OPEN: 1, CLOSE: -1}.get(tokens[j].kind, 0)
                if depth == 0:
                    break
                j += 1
            spans.append((i, min(j, len(tokens) - 1) + 1))
            i = j + 1
        else:
            spans.append((i, i + 1))
            i += 1
    return spans


def _chains(tokens):
    """the top-level terms as chains of alternatives: a list of chains, each
    a list of (start, end) spans joined by OR; a term with no OR beside it
    is a chain of one."""
    chains, joined = [], False
    for a, b in _terms(tokens):
        if tokens[a].kind == OR:
            joined = True
            continue
        if joined and chains:
            chains[-1].append((a, b))
        else:
            chains.append([(a, b)])
        joined = False
    return chains


def _alternatives(tokens):
    """indexes of the tokens that stand in a top-level chain of alternatives
    (a OR b): what one of them restricts restricts only its side, so it is
    no filter on the hits (filetype:pdf OR filetype:doc kept only .doc hits
    on so360, found 2026-11-24)."""
    out = set()
    for chain in _chains(tokens):
        if len(chain) > 1:
            for a, b in chain:
                out.update(range(a, b))
    return out


def _site_alternatives(span, negated=False):
    """the hosts of a term that is one site restriction or a bracket of site
    alternatives, (site:a OR site:b), with the sign "-" when `negated` (De
    Morgan: -(site:a OR site:b) excludes both); None for any other term."""
    want = "-" if negated else ""

    def host(x):
        if x.kind == OP and OPS.get(x.name, ("",))[0] in SITELIKE:
            return _host_of(_site_value(x, OPS[x.name][0]))
        return None

    if len(span) == 1:
        h = host(span[0])
        return [h] if h and span[0].sign == want else None
    if span[0].kind != OPEN or span[-1].kind != CLOSE or span[0].sign != want:
        return None
    alts, joints = span[1:-1][0::2], span[1:-1][1::2]
    if not alts or any(j.kind != OR for j in joints) or any(x.sign for x in alts):
        return None
    hosts = [host(x) for x in alts]
    return hosts if all(hosts) else None


def _depth(tokens):
    """how deep the brackets nest."""
    deepest = depth = 0
    for t in tokens:
        depth += {OPEN: 1, CLOSE: -1}.get(t.kind, 0)
        deepest = max(deepest, depth)
    return deepest


def _negated_alternatives(inner):
    """the terms of a negated group of plain alternatives, -(a OR b OR c), as
    -a -b -c (De Morgan: neither a nor b nor c); None when the group is
    anything else."""
    alts, joints = inner[0::2], inner[1::2]
    if (len(alts) < 2 or any(j.kind != OR for j in joints)
            or any(x.kind not in (WORD, PHRASE, OP, RANGE) or x.sign for x in alts)):
        return None
    return [replace(x, sign="-") for x in alts]


def _first_alternatives(tokens, dropped, negated=None):
    """every `a OR b OR c` as `a`, for an engine without OR; what was left
    out goes to `dropped`. a negated group of alternatives, -(a OR b), needs
    no OR: it is sent as -a -b, and listed in `negated`."""
    spans = _terms(tokens)
    out, k = [], 0
    while k < len(spans):
        a, b = spans[k]
        if tokens[a].kind == OR:
            k += 1
            if out and k < len(spans):
                # an OR with a term before it: the term after it is the alternative
                dropped.append(render(tokens[spans[k][0]:spans[k][1]]))
                k += 1
            continue
        if tokens[a].kind == OPEN and b - a > 1:
            # a group the query never closed runs to the end: no ")" to keep
            close = tokens[b - 1:b] if tokens[b - 1].kind == CLOSE else []
            inner = tokens[a + 1:b - len(close)]
            excluded = _negated_alternatives(inner) if tokens[a].sign == "-" else None
            if excluded is not None:
                if negated is not None:
                    negated.append((render(tokens[a:b]), render(excluded)))
                out.extend(excluded)
            else:
                out.extend([tokens[a], *_first_alternatives(inner, dropped, negated), *close])
        else:
            out.extend(tokens[a:b])
        k += 1
    return out


def _tidy(tokens):
    """no OR, AND or NOT with nothing to join, no empty group, no group of
    one term."""
    while True:
        out = []
        for t in tokens:
            if t.kind in (OR, AND) and (not out or out[-1].kind in (OR, AND, NOT, OPEN)):
                continue
            if t.kind == CLOSE and out and out[-1].kind in (OR, AND, NOT):
                out.pop()
            if t.kind == CLOSE and out and out[-1].kind == OPEN:
                out.pop()
                continue
            out.append(t)
        while out and out[-1].kind in (OR, AND, NOT):
            out.pop()
        flat, i = [], 0
        while i < len(out):
            t = out[i]
            if (t.kind == OPEN and i + 2 < len(out) and out[i + 2].kind == CLOSE
                    and out[i + 1].kind in (WORD, PHRASE, OP, RANGE)
                    and not (t.sign and out[i + 1].sign)
                    # -(-5) flattened was --5, which reads back as another word
                    and not (t.sign and out[i + 1].kind == WORD and out[i + 1].text[:1] in "-+")):
                flat.append(replace(out[i + 1], sign=t.sign or out[i + 1].sign))
                i += 3
                continue
            flat.append(t)
            i += 1
        if flat == tokens:
            return flat
        tokens = flat


def _flatten_groups(tokens, note, engine):
    """brackets out, for an engine that does not read them; a negated group
    of several terms cannot be said without them and is dropped (one of a
    single term was already made -term by _tidy, one of alternatives -a -b
    by _first_alternatives)."""
    out, i, said = [], 0, False
    while i < len(tokens):
        t = tokens[i]
        if t.kind == OPEN and t.sign == "-":
            depth, j = 0, i
            while j < len(tokens):
                depth += {OPEN: 1, CLOSE: -1}.get(tokens[j].kind, 0)
                if depth == 0:
                    break
                j += 1
            note(f"{engine} reads no brackets: {render(tokens[i:j + 1])} left out")
            i = j + 1
            continue
        if t.kind in (OPEN, CLOSE):
            said = True
            i += 1
            continue
        out.append(t)
        i += 1
    if said:
        note(f"{engine} reads no brackets: sent without them")
    return out


def _value_tokens(t, d):
    """an operator's value as plain query terms (its restriction given up)."""
    if t.quoted and " " in t.value:
        return [Token(PHRASE, t.value, sign=t.sign)] if d.phrase else [Token(WORD, w, sign=t.sign) for w in t.value.split()]
    inner = [x for x in tokenize(t.value) if x.kind in (WORD, PHRASE, RANGE)]
    return [replace(x, sign=t.sign or x.sign) for x in inner] if t.sign else inner


# notes one rewrite keeps; the rest are counted in a last note. a query of
# 2000 site: operators gave baidu 2001 notes, one status line of 300 kB
MAX_NOTES = 16


class _Pass:
    """one rewrite of a token list for one engine."""

    def __init__(self, engine, d, today):
        self.engine, self.d, self.today = engine, d, today
        self.notes, self.params = [], {}
        self.sites, self.exclude, self.filetype = [], [], ""
        self._said = set()
        self.cut = 0
        self.negated = False  # run() is inside an odd number of -( ... )

    def note(self, text):
        if text not in self._said:
            self._said.add(text)
            if len(self.notes) < MAX_NOTES:
                self.notes.append(text)
            else:
                self.cut += 1

    def finish_notes(self):
        if self.cut:
            self.notes.append(f"{self.cut} more notes of the same kinds left out (only the first {MAX_NOTES} are "
                              f"listed)")
            self.cut = 0

    def why(self, *keys):
        """the measured reason for the first of `keys` (an operator name or
        a concept) the dialect has one for, in brackets."""
        reason = next((self.d.why[k] for k in keys if k in self.d.why), "")
        return f" ({reason})" if reason else ""

    def run(self, tokens):
        d, out = self.d, []
        dates, depth, negate_next = [], 0, False
        # what stands in a top-level chain of alternatives (a OR b) restricts
        # only its side, the way anything inside brackets does
        alternatives = _alternatives(tokens)
        # the signs of the open brackets: a site: inside -( ... ) excludes
        # (read as site: it came out as a literal -site: once the group shrank
        # to one term, which daum ignores, found by fuzzing 2026-11-24)
        signs = []
        self.negated = False
        for i, t in enumerate(tokens):
            if negate_next and t.kind in (WORD, PHRASE, OP, OPEN, RANGE):
                negate_next = False
                if not d.minus:
                    self.note(f"{self.engine} cannot exclude: NOT {_text(t)} left out")
                    continue
                if t.kind == WORD and t.text[:1] in "-+":
                    # NOT -5 as --5 reads back as another word: -"-5"
                    t = Token(PHRASE, t.text)
                t = replace(t, sign="-")
            if t.kind == OPEN:
                depth += 1
                signs.append(t.sign)
            elif t.kind == CLOSE:
                depth -= 1
                if signs:
                    signs.pop()
            self.negated = signs.count("-") % 2 == 1
            if t.kind == NOT and not d.not_word:
                negate_next = True
                if d.minus:
                    self.note(f"{self.engine} reads no NOT: sent as -term")
                continue
            if t.kind == AND and not d.and_word:
                continue  # every engine joins terms with AND anyway: nothing is lost, no note

            if t.kind == AROUND and not d.around:
                self.note(f"AROUND({t.text}) is google's only: left out for {self.engine}, the words stay")
                continue
            if t.kind == RANGE and not d.numrange:
                self.note(f"{self.engine} reads no number ranges: {t.text} left out")
                continue
            if t.kind == WORD and t.text == "*" and not d.wildcard:
                self.note(f"{self.engine} reads no * wildcard: left out")
                continue
            if t.kind in (WORD, PHRASE, RANGE):
                out.extend(self.term(t))
                continue
            if t.kind == OP:
                if t.sep == "：":
                    t = replace(t, sep=":")
                    self.note(f"read {t.name}： with its full-width colon as {t.name}:")
                if t.quoted and not t.closed:
                    t = replace(t, closed=True)
                    self.note(f'closed the quote opened at {t.name}:"{t.value[:30]}')
                concept = OPS[t.name][0] if t.name in OPS else COMPARE.get(t.name, t.name)
                inside = depth > 0 or i in alternatives
                if concept in DATED:
                    if t.sign or inside:
                        out.extend(self.odd_date(t))
                        continue
                    dates.append((len(out), t))
                    continue
                out.extend(self.operator(t, concept, inside))
                continue
            out.append(t)
        if dates:
            done = self.dated([t for _, t in dates])
            if all(any(x is t for _, t in dates) for x in done):
                # the engine's own date syntax, as typed: each where it stood
                # (gathered in front, a second rewrite moved them again)
                for at, t in reversed(dates):
                    if any(x is t for x in done):
                        out.insert(at, t)
            else:
                at = dates[0][0]
                out[at:at] = done
        return out

    def odd_date(self, t):
        """a negated date, or one inside an alternative: the engine's own date
        syntax keeps it as typed; nothing else can say it (-after: read as
        after:2025 turned "not after" into "after" on yandex and marginalia,
        found 2026-11-24)."""
        if t.name in _OWN_DATES.get(self.d.dates, ()):
            return [t]
        what = "a negated date" if t.sign else "a date that is one side of an alternative"
        self.note(f"{_text(t)} left out for {self.engine}: {what} has no form in "
                  f"{'its date syntax' if self.d.dates else 'its freshness filter'}")
        return []

    def term(self, t):
        d = self.d
        if t.sign == "-" and not d.minus:
            self.note(f"{self.engine} cannot exclude: {_text(t)} left out")
            return []
        if t.kind == PHRASE and not t.closed:
            self.note(f'closed the quote opened at "{t.text[:30]}')
            t = replace(t, closed=True)
        if t.kind == PHRASE and not d.phrase:
            self.note(f"{self.engine} reads no quotes: {_text(t)} sent as words")
            return [Token(WORD, w, sign=t.sign) for w in t.text.split()]
        if t.sign == "+" and d.plus != "keep":
            if d.plus == "quotes" and t.kind == WORD:
                self.note(f'{self.engine} ignores +: +{t.text} sent as "{t.text}", which it reads as required')
                return [Token(PHRASE, t.text)]
            self.note(f"{self.engine} reads no +: {_text(t)} sent without it (it looks for every word anyway)")
            return [replace(t, sign="")]
        return [t]

    def operator(self, t, concept, inside):
        """`inside`: the operator is in brackets or one side of an OR, so what
        it restricts is no restriction of the whole query."""
        d, e = self.d, self.engine
        typed = _text(t)
        if concept in DEAD and concept not in d.ops:
            self.note(f"{typed} left out: " + DEAD[concept].format(v=t.value))
            return []
        if t.name in d.native:
            return [t]
        if concept in ("lang", "loc"):
            code = t.value.lower()
            op = d.lang_op if concept == "lang" else d.loc_op
            if op and (concept == "loc" or not d.lang_codes or code.split("-")[0] in d.lang_codes):
                new = replace(t, name=op, value=code)
                if new.name != t.name:
                    self.note(f"{typed} sent as {_text(new)} for {e}")
                return [new]
            what, arg = ("language", "lang") if concept == "lang" else ("country", "region")
            self.note(f"{e} has no {what} operator{' for ' + code if op else ''}: {typed} left out; "
                      f"pass {arg}=\"{code}\" to the search instead")
            return []
        if concept in SITELIKE:
            return self.site(t, concept, inside)
        if concept == "filetype":
            return self.file(t, inside)
        if concept in d.ops:
            new = replace(t, name=d.ops[concept])
            if new.name != t.name:
                self.note(f"{typed} sent as {_text(new)} for {e}{self.why(t.name, concept)}")
            return [new]
        if concept in ALLIN:
            single = ALLIN[concept]
            if single in d.ops:
                parts = [x for x in tokenize(t.value) if x.kind in (WORD, PHRASE)]
                out = [Token(OP, name=d.ops[single], value=x.text, quoted=x.kind == PHRASE, sign=t.sign)
                       for x in parts]
                self.note(f"{typed} sent as {render(out)} for {e} (it has {d.ops[single]}: per word, "
                          f"no {t.name}:)")
                return out
            concept = single
        if concept in TEXTUAL:
            if t.sign == "-":
                self.note(f"{t.name}: is not read by {e}{self.why(t.name, concept)}: {typed} left out")
                return []
            self.note(f"{t.name}: is not read by {e}{self.why(t.name, concept)}: searched as the plain word"
                      f"{'s' if ' ' in t.value else ''} {t.value}")
            # each word as the engine takes words: allintitle:a b * gave the
            # bare * to engines without wildcards, a second rewrite took it out
            out = []
            for x in _value_tokens(replace(t, sign=""), d):
                if x.kind == WORD and x.text == "*" and not d.wildcard:
                    self.note(f"{e} reads no * wildcard: left out")
                    continue
                out.extend(self.term(x))
            return out
        self.note(f"{typed} is not an operator {e} reads: left out")
        return []

    def site(self, t, concept, inside):
        d, e = self.d, self.engine
        value = _site_value(t, concept)
        typed = _text(t)
        if d.single_site:
            self.note(f"{typed} left out{self.why('site')}")
            return []
        if not d.minus_site and (t.sign == "-" or self.negated):
            # daum ignores -site:, and a site: inside -( ... ) is one
            return self.site_filter(t, value, inside, "-site")
        if concept == "site" and "/" in value and "url" in d.ops:
            # yandex documents a section of a site as a url prefix with *
            new = replace(t, name=d.ops["url"], value=value.rstrip("/") + "/*", quoted=False)
            self.note(f"{typed} sent as {_text(new)} for {e}")
            return [new]
        if concept in d.ops:
            new = replace(t, name=d.ops[concept])
            if concept in ("site", "host") and value != t.value:
                # the scheme or a lone trailing slash of a pasted address
                new = replace(new, value=value, quoted=False)
        elif "site" in d.ops:
            new = replace(t, name=d.ops["site"], value=value, quoted=False)
        else:
            return self.site_filter(t, value, inside, "site")
        if _text(new) != typed:
            # yandex tld: -> domain:, marginalia domain: -> tld: were silent
            self.note(f"{typed} sent as {_text(new)} for {e}")
        return [new]

    def site_filter(self, t, value, inside, why):
        """a site restriction the engine cannot take: out of the query, onto
        the hits; one that is only one side of an alternative cannot be."""
        e, typed, host = self.engine, _text(t), _host_of(value)
        if inside:
            self.note(f"{e} cannot take {typed}{self.why(why, t.name, 'site')}: left out; as one side of an OR or "
                      f"inside brackets it cannot be enforced on the hits either")
            return []
        if t.sign == "-":
            self.exclude.append(host)
            self.note(f"{typed} left out for {e}{self.why(why, t.name, 'site')}: hits on {host} are dropped "
                      f"afterwards instead")
        else:
            self.sites.append(host)
            self.note(f"{typed} left out for {e}{self.why(why, t.name, 'site')}: only hits on {host} are kept "
                      f"instead")
        return []

    def site_groups(self, tokens):
        """top-level site alternatives, (site:a OR site:b) or site:a OR
        site:b, for an engine that cannot take site: at all: left out and
        kept as a filter on the hits (any of the sites). -(site:a OR site:b)
        excludes both."""
        drop = set()
        for chain in _chains(tokens):
            spans = [tokens[a:b] for a, b in chain]
            if len(spans) == 1 and len(spans[0]) == 1:
                continue  # one site: alone is site()'s
            if len(spans) == 1 and (hosts := _site_alternatives(spans[0], negated=True)):
                self.exclude.extend(hosts)
                kept = f"hits on {' and '.join(hosts)} are dropped afterwards"
            else:
                found = [_site_alternatives(s) for s in spans]
                if not all(found):
                    continue
                hosts = [h for f in found for h in f]
                self.sites.extend(hosts)
                kept = f"only hits on {' or '.join(hosts)} are kept"
            lo, hi = chain[0][0], chain[-1][1]
            drop.update(range(lo, hi))
            self.note(f"{render(tokens[lo:hi])} left out for {self.engine}{self.why('site')}: {kept} instead")
        return [t for i, t in enumerate(tokens) if i not in drop]

    def file(self, t, inside):
        d, e = self.d, self.engine
        ext = t.value.lower().lstrip(".")
        typed = _text(t)
        if t.name in d.native:
            return [replace(t, value=ext)]
        if "filetype" in d.ops:
            new = replace(t, name=d.ops["filetype"], value=ext)
            if _text(new).lower() != typed.lower():
                self.note(f"{typed} sent as {_text(new)} for {e}{self.why(t.name, 'filetype')}")
            return [new]
        why = self.why(t.name, "filetype")
        if d.single_site:
            self.note(f"{typed} left out: {e} holds no files of that type")
            return []
        if t.sign == "-":
            self.note(f"{e} has no file type operator{why}: {typed} left out")
            return []
        if inside:
            # one side of an alternative filters nothing: filetype:pdf OR
            # filetype:doc kept only the .doc hits on so360 before 2026-11-24
            if d.filetype_word:
                self.note(f"{e} has no file type operator{why}: {typed} searched as the word {ext}; as one side of "
                          f"an OR or inside brackets it filters no hits")
                return [Token(WORD, ext, sign=t.sign)]
            self.note(f"{e} has no file type operator{why}: {typed} left out")
            return []
        if self.filetype and self.filetype != ext:
            self.note(f"{typed} left out for {e}: only .{self.filetype} hits are kept already, and a file has one "
                      f"type")
            return []
        self.filetype = ext
        if d.filetype_word:
            self.note(f"{e} has no file type operator{why}: searched with the word {ext}, only .{ext} hits are kept")
            return [Token(WORD, ext)]
        self.note(f"{typed} left out for {e}{why}: only .{ext} hits are kept")
        return []

    def dated(self, dates):
        """the date operators as the engine writes dates: one range."""
        d, e = self.d, self.engine
        lo = hi = None
        readable = []
        for t in dates:
            a, b = _date_bounds(t)
            if a is None and b is None:
                # left out for every engine: sent as typed, an impossible
                # after:2025-13-45 went to google while the note said "left out"
                self.note(f"{_text(t)} is not a date weltsuche can read: left out")
                continue
            readable.append(t)
            lo = max(lo, a) if lo and a else (lo or a)
            hi = min(hi, b) if hi and b else (hi or b)
        if not readable:
            return []
        typed = " ".join(_text(t) for t in readable)
        if all(t.name in _OWN_DATES.get(d.dates, ()) for t in readable):
            return readable  # the engine's own date syntax: as typed
        if lo and hi and lo >= hi:
            self.note(f"{typed} left out for {e}: no day is on or after {lo} and before {hi}")
            return []
        if d.dates == "google":
            out = ([Token(OP, name="after", value=lo.isoformat())] if lo else []) + \
                  ([Token(OP, name="before", value=hi.isoformat())] if hi else [])
        elif d.dates == "yandex":
            if lo and hi:
                out = [Token(OP, name="date", value=f"{lo:%Y%m%d}..{_day_before(hi):%Y%m%d}")]
            else:
                out = [Token(OP, name="date", value=f">{lo:%Y%m%d}" if lo else f"<{hi:%Y%m%d}")]
        elif d.dates == "marginalia":
            last = _day_before(hi).year if hi else None
            if lo and last == lo.year:
                out = [Token(OP, name="year", value=f"={lo.year}", sep="")]
            else:
                out = ([Token(OP, name="year", value=f">{lo.year}", sep="")] if lo else []) + \
                      ([Token(OP, name="year", value=f"<{last}", sep="")] if hi else [])
            self.note(f"{typed} sent as {render(out)} for {e} (it dates by year only, a beta filter)")
            return out
        else:
            if lo and lo > self.today:
                # a window reaching back from today holds nothing dated after
                # a day still to come (after:2030-01-01 became time=day)
                self.note(f"{e} has no date operator: {typed} left out; {lo} is still to come, so its freshness "
                          f"filter cannot say it")
                return []
            window = _window(lo, self.today, d.time_param) if lo and not hi else None
            if window:
                self.params["time"] = window
                self.note(f"{e} has no date operator: {typed} sent as its freshness filter time={window}, which "
                          f"reaches back a little further than asked")
            else:
                reach = (f"; its freshness filter reaches back a {d.time_param[-1]} at most, so the date cannot "
                         f"be approximated" if d.time_param else "")
                self.note(f"{e} has no date operator: {typed} left out{reach}")
            return []
        rendered = render(out)
        if rendered != typed:
            self.note(f"{typed} sent as {rendered} for {e}")
        return out


def _positive(tokens):
    """whether anything is left to search for, not only to exclude: a term
    inside -( ... ) excludes too."""
    signs = []
    for t in tokens:
        if t.kind == OPEN:
            signs.append(t.sign)
        elif t.kind == CLOSE:
            if signs:
                signs.pop()
        elif t.kind in (WORD, PHRASE, OP, RANGE) and (t.sign == "-") == (signs.count("-") % 2 == 1):
            return True
    return False


def _allin_split(tokens, split):
    """allintitle: and its kind read every plain word after them. one that
    now stands before a plain word, because the operators in between were
    rewritten away, would take that word for a title word (found by fuzzing
    2026-11-24): it goes as one intitle: per word, which says the same and
    takes nothing after it. what was split goes to `split`."""
    out = []
    for k, t in enumerate(tokens):
        nxt = tokens[k + 1] if k + 1 < len(tokens) else None
        if (t.kind == OP and t.name in ALLIN and nxt is not None and nxt.kind in (WORD, PHRASE)
                and not nxt.sign):
            parts = [Token(OP, name=ALLIN[t.name], value=x.text, quoted=x.kind == PHRASE, sign=t.sign)
                     for x in tokenize(t.value) if x.kind in (WORD, PHRASE)]
            if parts:
                split.append((_text(t), render(parts)))
                out.extend(parts)
                continue
        out.append(t)
    return out


# brackets nested deeper than this go as typed: _first_alternatives recurses
# once per level, and 1500 levels hit python's recursion limit (2026-11-24)
MAX_DEPTH = 32


def rewrite(query, engine, today=None):
    """`query` as `engine` reads it, as a Rewrite. an engine without a
    dialect here (the code, paper and shop engines, with their own syntax)
    gets the query unchanged. `query` is "" when nothing is left for the
    engine to search for (a query that only excludes, -site:x.com, on
    baidu): skip the engine for it, the note says why. never raises: on an
    internal fault the query goes as typed, and the note says so."""
    query, engine = _as_text(query), _as_text(engine).strip().lower()
    if not isinstance(today, date):
        today = None
    d = DIALECTS.get(engine)
    if d is None or not query.strip():
        return Rewrite(engine=engine, query=query)
    try:
        return _rewrite(query, engine, d, today)
    except Exception as e:  # a rewrite fault must not cost the search; the query goes as typed
        log.warning("dorks: the rewrite for %s failed", engine, exc_info=True)
        return Rewrite(engine=engine, query=query,
                       notes=[f"operators sent as typed: the rewrite for {engine} failed: {net.bug(e)}"])


def _without_and(tokens, d):
    """every engine joins terms with AND anyway: for one that does not read
    AND it goes, without a note, before anything else (so "a AND OR b" keeps
    its OR, the way the typed form does)."""
    return tokens if d.and_word else [t for t in tokens if t.kind != AND]


def _rewrite(query, engine, d, today):
    tokens = tokenize(query)
    deepest = _depth(tokens)
    if deepest > MAX_DEPTH:
        return Rewrite(engine=engine, query=query.strip(),
                       notes=[f"brackets nested {deepest} deep, weltsuche rewrites up to {MAX_DEPTH}: sent as typed"])
    # what the query says before any rewrite, written the way render writes
    # it: spacing, a dangling OR, (x) for x, or an AND the engine joins by
    # itself are no change worth a note
    typed = render(_tidy(_without_and(tokens, d)))
    p = _Pass(engine, d, today or date.today())
    q, source = typed, tokens
    for _ in range(3):
        # again over its own output while that changes: a group the pass
        # shrank to one term is flattened after it, and -(site:x) became a
        # literal -site:x, which daum ignores; allintitle: moved behind words.
        # a second rewrite then changed the query again (found by fuzzing
        # 2026-11-24); after these passes a rewrite of the rewrite is the same
        new = _one_pass(source, engine, d, p)
        if new == q or not new:
            q = new
            break
        q, source = new, tokenize(new)
    if not q.strip():
        # -site:pinterest.com alone left baidu an empty query, sent as one
        # (found 2026-11-24): an engine asked nothing answers nothing useful
        p.note(f"nothing is left for {engine} to search for (the query only excludes, or holds only what {engine} "
               f"cannot read): skip {engine} for this query")
        q = ""
    p.finish_notes()
    return Rewrite(engine=engine, query=q, notes=p.notes, params=p.params, sites=p.sites, exclude_sites=p.exclude,
                   filetype=p.filetype, changed=q.lower() != typed.lower())


def _one_pass(tokens, engine, d, p):
    """one rewrite of `tokens` for the engine, its notes and filters into `p`;
    the query it gives ("" when nothing is left)."""
    tokens = _without_and(tokens, d)
    if "site" not in d.ops and not d.single_site:
        tokens = p.site_groups(tokens)
    if d.or_word is None and any(t.kind == OR for t in tokens):
        dropped, negated = [], []
        tokens = _first_alternatives(tokens, dropped, negated)
        for group, terms in negated:
            p.note(f"{engine} reads no OR{p.why('or')}: {group} sent as {terms}, the same exclusion")
        if dropped:
            p.note(f"{engine} reads no OR{p.why('or')}: kept the first alternative; "
                   f"left out {', '.join(dropped)} (ask again with those)")
        elif not negated:
            p.note(f"{engine} reads no OR: an OR with nothing to join left out")
    # (x) is x before the pass, so the depth it counts is the real one
    tokens = _tidy(tokens)
    out = p.run(tokens)
    if not d.groups:
        out = _flatten_groups(_tidy(out), p.note, engine)
    split = []
    out = _allin_split(_tidy(out), split)
    for whole, parts in split:
        p.note(f"{whole} sent as {parts} for {engine}: words now behind it would have been read as its own")
    ors = sorted({t.text for t in out if t.kind == OR and t.text != d.or_word})
    if ors and d.or_word:
        p.note(f"{' and '.join(ors)} sent as {d.or_word} for {engine}")
    q = render(out, d.or_word)
    if _positive(tokens) and not _positive(out):
        # nothing positive left to search for (a query of operators the
        # engine cannot take): the restriction's own words carry it, else the
        # engine is skipped (sent as typed, naver got the | and marginalia the
        # brackets it breaks on, found by fuzzing 2026-11-24)
        fallback = [Token(WORD, w) for w in [*p.sites, p.filetype] if w]
        if fallback:
            out = _tidy(fallback + out)
            q = render(out, d.or_word)
            p.note(f"nothing else was left to search: searched for {', '.join(w.text for w in fallback)}")
        else:
            q = ""
    return q.strip()


def translate(query, engine, today=None):
    """(the query as `engine` reads it, notes on what changed and why).
    google-style operators become the engine's own; what it cannot take is
    left out with a note, its words kept; plain words never change. see
    `rewrite` for the filters and params that come with it."""
    r = rewrite(query, engine, today)
    return r.query, r.notes


def filters(query):
    """the restrictions in `query` that weltsuche can enforce on any
    engine's hits: {"sites": [...], "exclude_sites": [...], "filetype": str}.
    only top-level ones (a site: or filetype: that is one side of an OR with
    words is not a restriction); site: alternatives, bracketed or not, are
    several sites, and -(site:a OR site:b) excludes both."""
    tokens = tokenize(query)
    if _depth(tokens) <= MAX_DEPTH:
        tokens = _tidy(tokens)  # one pass per level of (((x)))
    sites, exclude, filetype = [], [], ""
    for chain in _chains(tokens):
        spans = [tokens[a:b] for a, b in chain]
        found = [_site_alternatives(s) for s in spans]
        if all(found):
            sites.extend(h for f in found for h in f)
            continue
        if len(spans) > 1:
            continue  # alternatives restrict nothing
        span = spans[0]
        if len(span) > 1:
            exclude.extend(_site_alternatives(span, negated=True) or [])
            continue
        t = span[0]
        concept = OPS.get(t.name, ("",))[0] if t.kind == OP else ""
        if concept in SITELIKE and t.sign == "-":
            exclude.append(_host_of(_site_value(t, concept)))
        elif concept == "filetype" and not t.sign and not filetype:
            filetype = t.value.lower().lstrip(".")
    return {"sites": sites, "exclude_sites": exclude, "filetype": filetype}


# -- explaining --------------------------------------------------------------------

def _support(probe_query, probe, engines=WEB_ENGINES):
    """how each engine takes the operator `probe` (as typed) inside
    `probe_query`, grouped: kept, sent as ..., searched as words, filtered
    after the search, as a freshness window, left out."""
    groups = {}
    for engine in engines:
        if engine not in DIALECTS:
            continue
        r = rewrite(probe_query, engine)
        if probe in r.query and not r.notes:
            how = "kept"
        elif r.sites or r.exclude_sites or r.filetype:
            how = "left out and filtered after the search"
        elif r.params:
            how = f"as time={r.params.get('time')}"
        elif any("plain word" in n or "as words" in n for n in r.notes):
            how = "searched as plain words"
        else:
            m = next((re.search(r" sent as (.+?) for ", n) for n in r.notes if " sent as " in n), None)
            how = f"sent as {m.group(1)}" if m else ("left out" if r.notes else "kept")
        groups.setdefault(how, []).append(engine)
    return "; ".join(f"{how}: {', '.join(names)}" for how, names in groups.items())


def _or_support(engines=WEB_ENGINES):
    groups = {}
    for engine in engines:
        d = DIALECTS.get(engine)
        if d is not None:
            how = "kept" if d.or_word == "OR" else (f"sent as {d.or_word}" if d.or_word else "first alternative only")
            groups.setdefault(how, []).append(engine)
    return "; ".join(f"{how}: {', '.join(names)}" for how, names in groups.items())


def _names(engines):
    """engine names from what the caller passed: a list, or one string of
    names split by commas or spaces (engines="yandex" was read letter by
    letter); each lowercased, empty ones dropped."""
    if engines is None:
        return []
    if isinstance(engines, (str, bytes, bytearray)):
        engines = re.split(r"[\s,;]+", _as_text(engines))
    try:
        items = list(engines)
    except TypeError:
        items = [engines]
    return [n for n in (_as_text(e).strip().lower() for e in items) if n]


def _neighbour(tokens, i, step):
    """the whole term next to tokens[i] (step -1 before it, +1 after it): a
    token, or a bracket group."""
    j = i + step
    if not 0 <= j < len(tokens):
        return ""
    near, far = (CLOSE, OPEN) if step < 0 else (OPEN, CLOSE)
    if tokens[j].kind != near:
        return _text(tokens[j])
    depth, k = 0, j
    while 0 <= k < len(tokens):
        depth += {near: 1, far: -1}.get(tokens[k].kind, 0)
        if depth == 0:
            break
        k += step
    lo, hi = sorted((j, max(0, min(k, len(tokens) - 1))))
    return render(tokens[lo:hi + 1])


def _explained(tokens):
    """how many rows explain() gives for `tokens`, without working them out."""
    return sum(bool(t.kind in (OP, PHRASE, OR, NOT, AND, AROUND, RANGE) or (t.kind == WORD and (t.sign or t.text == "*")))
               for t in tokens)


def explain(query, engines=WEB_ENGINES, limit=None):
    """(operator, value, meaning) for every operator in `query`, the meaning
    with how each web engine takes it (from the dialects, measured
    2026-11-24); the first `limit` of them when it is given. plain words are
    not listed; an empty list means none."""
    out = []
    engines = _names(engines)
    tokens = tokenize(query)
    for i, t in enumerate(tokens):
        if limit is not None and len(out) >= limit:
            break
        if t.kind == OP:
            if t.sep == "：":
                t = replace(t, sep=":")  # the probe below asks with the colon the rewrite sends
            concept = OPS[t.name][0] if t.name in OPS else COMPARE.get(t.name, t.name)
            meaning = MEANING.get(concept, t.name).format(v=t.value)
            if t.sign == "-":
                meaning = NEGATED.get(concept, "excluded: " + meaning).format(v=t.value)
            if concept in DEAD:
                meaning += ". retired: " + DEAD[concept].format(v=t.value)
            else:
                meaning += ". " + _support(f"probe {_text(t)}", _text(t), engines)
            out.append((t.sign + t.name + (":" if t.sep else ""), t.value, meaning))
        elif t.kind == PHRASE:
            what = "pages without this exact phrase" if t.sign == "-" else "this exact phrase"
            note = "" if t.closed else " (the closing quote was missing)"
            out.append((t.sign + '"..."', t.text, f"{what}{note}. " + _support(f'probe {_text(t)}', _text(t), engines)))
        elif t.kind == WORD and t.sign == "-":
            out.append(("-", t.text, "pages without this word. " + _support(f"probe {_text(t)}", _text(t), engines)))
        elif t.kind == WORD and t.sign == "+":
            out.append(("+", t.text, "this word exactly, required (brave, bing, duckduckgo, yandex read +; google "
                                     "ignores it, weltsuche sends \"word\" there)"))
        elif t.kind == WORD and t.text == "*":
            out.append(("*", "", "any word, inside a quoted phrase (google, yandex)"))
        elif t.kind == OR:
            left, right = _neighbour(tokens, i, -1), _neighbour(tokens, i, 1)
            out.append((t.text or "OR", f"{left} / {right}", "either side. " + _or_support(engines)))
        elif t.kind == NOT:
            nxt = _text(tokens[i + 1]) if i + 1 < len(tokens) else ""
            out.append(("NOT", nxt, "pages without the next term (brave, bing, wikipedia; weltsuche sends -term to "
                                    "the others)"))
        elif t.kind == AND:
            out.append(("AND", "", "both sides (every engine's default anyway; brave, bing and wikipedia read it)"))
        elif t.kind == AROUND:
            out.append(("AROUND", t.text, f"the terms either side within {t.text} words of each other (google only; "
                                          f"left out elsewhere)"))
        elif t.kind == RANGE:
            out.append(("..", t.text, "a number in this range (google only; left out elsewhere)"))
    return out


# -- replies for the tools ------------------------------------------------------------

class OperatorInfo(BaseModel):
    operator: str
    value: str = ""
    meaning: str


class EngineQuery(BaseModel):
    """how one engine gets the query."""
    engine: str
    query: str
    notes: list[str] = Field(default_factory=list)
    params: dict[str, str] = Field(default_factory=dict)
    sites: list[str] = Field(default_factory=list)
    exclude_sites: list[str] = Field(default_factory=list)
    filetype: str = ""


class DorkReply(BaseModel):
    """what a query's operators mean and how each engine would get it.
    `filters` are the restrictions weltsuche can enforce on every engine's
    hits."""
    query: str
    operators: list[OperatorInfo] = Field(default_factory=list)
    engines: list[EngineQuery] = Field(default_factory=list)
    filters: dict[str, list[str] | str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    error: str = ""


# describe's bounds: a query longer than any engine reads (google takes 32
# words, the others about 2000 characters) is refused with that reason, and
# at most MAX_EXPLAINED operators are explained, each costing a rewrite per
# engine (20000 -word terms took 13 s and a reply of megabytes, 2026-11-24)
MAX_QUERY_CHARS = 4096
MAX_EXPLAINED = 40


def describe(query, engines=None):
    """DorkReply for `query`: the operators explained and the query as each
    engine in `engines` (default: the web engines; a list, or one string of
    names) would get it. never raises: a failure is the reply's `error`."""
    text = _as_text(query)
    try:
        if not text.strip():
            return DorkReply(query=text, notes=["empty query: give the query with its operators, "
                                                "e.g. lm358 datasheet filetype:pdf site:ti.com"])
        if len(text) > MAX_QUERY_CHARS:
            return DorkReply(query=text[:200] + " ...", error=(
                f"the query is {len(text)} characters long; weltsuche explains queries up to {MAX_QUERY_CHARS} "
                f"(google reads 32 words, the others about 2000 characters): shorten it"))
        names = _names(engines) or list(WEB_ENGINES)
        unknown = [e for e in names if e not in DIALECTS]
        rows = explain(text, names, limit=MAX_EXPLAINED)
        infos = [OperatorInfo(operator=o, value=v, meaning=m) for o, v, m in rows]
        per = []
        for e in names:
            if e in DIALECTS:
                r = rewrite(text, e)
                per.append(EngineQuery(engine=e, query=r.query, notes=r.notes, params=r.params, sites=r.sites,
                                       exclude_sites=r.exclude_sites, filetype=r.filetype))
        notes = []
        if unknown:
            notes.append(f"no operator dialect for {', '.join(unknown)}: those engines get the query as typed "
                         f"(code, paper and shop engines have their own syntax; a set name like deep stands for "
                         f"its engines, name them to see each)")
        if len(rows) >= MAX_EXPLAINED:
            total = _explained(tokenize(text))
            if total > len(rows):
                notes.append(f"{total} operators: the first {len(rows)} are explained, the other {total - len(rows)} "
                             f"left out of this list (the engines' queries below have all of them)")
        if not infos:
            notes.append("no search operators in the query")
        f = filters(text)
        return DorkReply(query=text, operators=infos, engines=per,
                         filters={k: v for k, v in f.items() if v}, notes=notes)
    except Exception as e:  # a tool answer never raises; the cause goes to the model
        log.warning("dorks failed", exc_info=True)
        return DorkReply(query=text, error=net.bug(e, "internal error,"))


# -- presets ----------------------------------------------------------------------------

# {L} and {R} in the patterns below: not after / not before a letter. \b
# counted _ and digits as part of a word, so wifi_passwords, password_list,
# db_backup_2024 and error_log_2024 passed every guard (found 2026-11-24)
_L, _R = r"(?<![^\W\d_])", r"(?![^\W\d_])"


def _words(pattern):
    return re.compile(pattern.replace("{L}", _L).replace("{R}", _R), re.I | re.X)


# by the owner's policy no preset targets these, and the file, directory and
# manual presets refuse a query that would: credentials and secrets, in the
# languages weltsuche searches in (the password words wherever they stand
# in a word: dbpassword, Passwortliste, p@ssw0rd) ...
_SECRETS = _words(r"""
    p[a@4][s$5]{2}(?:w[oö0]r[dt]|wd|phrase|code) | kennw[oö0]rt | creden(?:tial|cial|zial) | zugangsdaten |
    anmeldedaten | {L}identifiants?\s+de\s+connexion | {L}(?:pwd|ssn|cvv\d?){R} |
    {L}(?:api|access|auth|bearer|secret|refresh|session|client|app|jwt|oauth)[\s_-]?(?:keys?|tokens?|secrets?){R} |
    {L}(?:secret|private)[\s_-]?keys?{R} | id_(?:rsa|dsa|ecdsa|ed25519) | htpasswd | htaccess | wp-config |
    authorized_keys | known_hosts | keystore | {L}social[\s_-]?security[\s_-]?numbers?{R} |
    {L}credit[\s_-]?card[\s_-]?(?:numbers?|dumps?|lists?){R} | {L}default[\s_-]?(?:logins?|pins?){R} |
    contrase[ñn]a | {L}mots?[\s_-]+de[\s_-]+passe | wachtwoord | l[öo]senord | {L}has[łl](?:o|a|em){R} |
    {L}hesl(?:o|a|em){R} | {L}senhas?{R} | {L}[şs]ifre | парол | уч[её]тн\w*\s+данн | {L}adgangskode |
    {L}passord | salasana | jelsz(?:ó|o|av) | {L}parolă | {L}lozink[aeiu]{R} | {L}geslo{R} | slaptažod | {L}parool |
    κωδικ[οό]ς\s+πρόσβασης | συνθηματικ | סיסמ[האו] | كلم(?:ة|ات)\s*(?:ال)?(?:مرور|سر) | رمز\s*عبور | گذرواژه |
    पासवर्ड | รหัสผ่าน | {L}m[ậa]t\s+kh[ẩa]u{R} | {L}kata\s+(?:sandi|laluan){R} |
    密码(?!学) | 密碼(?!學) | 口令 | 密钥 | 密鑰 | 私钥 | 私鑰 | パスワード | 暗証番号 | 秘密鍵 | 비밀번호 | 암호(?![학화])
    | etc/(?:passwd|shadow) | wallet\.dat | \.kdbx | \.(?:pem|ppk|p12|pfx|env|envrc|netrc|pgpass|npmrc|dockercfg|s3cfg){R} |
    \.git-credentials | \.aws/ | \.ssh/ | \.docker/config | secrets\.(?:ya?ml|json|txt|toml)
""")
# ... and exposed systems: dumps, logs, configuration files, admin and login
# pages, vulnerable software
_EXPOSURE = _words(r"""
    {L}(?:sql|db|database|mysql|postgres|pg|mongo(?:db)?|redis|site|server|wordpress|wp)[\s_-]?(?:dumps?|backups?){R} |
    mysqldump | pg_dump | mongodump | {L}(?:error|access|debug|server|apache|nginx|iis)[\s_.-]?logs?{R} |
    {L}logfiles?{R} | phpmyadmin | cpanel | webmail | wp-admin | wp-login |
    {L}(?:admin|login|signin|sign-in|log-in)[\s_-]?(?:pages?|panels?|portals?){R} |
    {L}vulnerable[\s_-]?(?:servers?|hosts?|sites?|systems?|versions?|devices?){R} |
    {L}(?:exploits?|exploit-db|0-?days?|sqli|xss|rce|webshells?|backdoors?|leaked|combolists?){R} |
    {L}cve[\s_-]?\d{4}[\s_-]?\d+ | {L}sql[\s_-]?injection |
    {L}(?:data|db|database|password|credential)[\s_-]?(?:leaks?|breach(?:es)?){R} |
    \.(?:bak|old|swp|sql|sqlite3?|db|log|ini|conf|cfg|cnf|ovpn|rdp|mdb|accdb){R} | dump\.sql
""")
# ... and, for open directory listings, what such listings expose
_DIRECTORY = _words(r"""
    {L}(?:backups?|admin\w*|logins?|private|confidential|intranet|uploads?|config\w*|database|db|cgi-bin|
       wp-content|wp-includes){R} | \.git{R} | \.svn{R} | /(?:etc|var|root|home|users?){R}
""")
# ... and, in every preset, operators aimed at such pages or files: the
# values of intitle:, inurl: and the like are checked against the patterns
# above, an address operator's (inurl:, allinurl:, url:) against these paths
# too, and a file type no preset needs is refused
_TARGETING = _words(r"""
    {L}(?:admin\w*|wp-admin|wp-login|logins?|log-?in|sign-?in|signon|phpmyadmin|cpanel|webmail|config\w*|
       setup\.php|install\.php|server-status|server-info|phpinfo|cgi-bin){R} |
    \.git{R} | \.svn{R} | \.env{R} | \.htaccess | \.htpasswd
""")
_EXPOSED_TYPES = frozenset({
    "sql", "env", "log", "bak", "old", "swp", "ini", "conf", "cfg", "cnf", "pem", "key", "ppk", "p12", "pfx", "kdbx",
    "ovpn", "rdp", "sqlite", "sqlite3", "db", "dump", "htpasswd", "passwd", "shadow", "npmrc", "netrc", "pgpass",
    "keystore", "jks", "mdb", "accdb"})
_FIELD_CONCEPTS = {"intitle", "allintitle", "inurl", "allinurl", "intext", "allintext", "inanchor", "allinanchor",
                   "inpage", "url"}
_ADDRESS_CONCEPTS = {"inurl", "allinurl", "url"}
# a title names a subject: intitle:"password manager" is a review's title,
# while intext:password and inurl:passwd look for the secret itself
_TITLE_CONCEPTS = {"intitle", "allintitle"}

# file types the file and directory presets search: documents, data, maps and
# drawings, never configuration, keys, dumps or logs
FILE_TYPES = ("pdf", "doc", "docx", "odt", "rtf", "txt", "md", "tex", "epub", "djvu", "ps",
              "xls", "xlsx", "ods", "csv", "tsv", "ppt", "pptx", "odp", "kml", "kmz", "gpx",
              "dwg", "dxf", "stl", "step", "stp", "svg")
_FILE_GROUPS = (("pdf",), ("doc", "docx", "odt", "rtf"), ("xls", "xlsx", "ods", "csv", "tsv"),
                ("ppt", "pptx", "odp"), ("txt", "md", "tex"), ("epub", "djvu", "ps"), ("kml", "kmz", "gpx"),
                ("dwg", "dxf", "stl", "step", "stp", "svg"))
DEFAULT_FILE_TYPES = ("pdf", "doc", "docx", "xls", "xlsx", "csv", "ppt", "pptx", "txt")

# words for a manual or datasheet, per language
DOCS_WORDS = {
    "en": ["manual", '"user guide"', "datasheet", "handbook"],
    "de": ["Bedienungsanleitung", "Handbuch", "Datenblatt", "Anleitung"],
    "fr": ["manuel", '"mode d\'emploi"', "notice", '"fiche technique"'],
    "es": ['"manual de usuario"', '"manual de instrucciones"', '"hoja de datos"'],
    "it": ['"manuale d\'uso"', "manuale", '"scheda tecnica"'],
    "pt": ['"manual do usuário"', '"manual de instruções"', '"folha de dados"'],
    "nl": ["handleiding", "gebruiksaanwijzing", "datasheet"],
    "pl": ['"instrukcja obsługi"', "instrukcja", '"karta katalogowa"'],
    "cs": ['"návod k obsluze"', "manuál", '"katalogový list"'],
    "sv": ["bruksanvisning", "manual", "datablad"],
    "ru": ["руководство", "инструкция", '"руководство пользователя"', "даташит"],
    "uk": ["інструкція", "посібник", '"інструкція з експлуатації"'],
    "zh": ["说明书", "使用手册", "数据手册", "规格书"],
    "zh-tw": ["說明書", "使用手冊", "規格書"],
    "ja": ["取扱説明書", "マニュアル", "データシート", "仕様書"],
    "ko": ["사용설명서", "매뉴얼", "데이터시트"],
    "tr": ['"kullanım kılavuzu"', "kılavuz", '"teknik özellikler"'],
}
REVIEW_WORDS = {
    "en": ["review", "test", "comparison", "vs"],
    "de": ["Test", "Testbericht", "Erfahrungen", "Vergleich"],
    "fr": ["test", "avis", "comparatif"],
    "es": ["análisis", "opiniones", "reseña", "comparativa"],
    "it": ["recensione", "prova", "opinioni", "confronto"],
    "pt": ["análise", "review", "opinião", "comparativo"],
    "nl": ["review", "test", "ervaringen", "vergelijking"],
    "pl": ["recenzja", "test", "opinie", "porównanie"],
    "cs": ["recenze", "test", "zkušenosti", "srovnání"],
    "sv": ["recension", "test", "jämförelse"],
    "ru": ["обзор", "отзывы", "тест", "сравнение"],
    "uk": ["огляд", "відгуки", "тест"],
    "zh": ["评测", "测评", "体验", "对比"],
    "zh-tw": ["評測", "開箱", "心得", "比較"],
    "ja": ["レビュー", "評価", "比較", "口コミ"],
    "ko": ["리뷰", "후기", "비교"],
    "tr": ["inceleme", "yorumlar", "karşılaştırma"],
}
# big general forums per language (threads, not shops or news)
FORUMS = {
    "en": ["reddit.com", "xdaforums.com", "forums.tomshardware.com", "forums.anandtech.com"],
    "de": ["computerbase.de", "hardwareluxx.de", "motor-talk.de", "gutefrage.net"],
    "fr": ["forum.hardware.fr", "jeuxvideo.com", "commentcamarche.net", "forum.doctissimo.fr"],
    "es": ["forocoches.com", "mediavida.com", "forosdelweb.com"],
    "it": ["forum.hwupgrade.it", "forum.tomshw.it"],
    "pt": ["clubedohardware.com.br", "reddit.com"],
    "nl": ["gathering.tweakers.net", "forum.fok.nl"],
    "pl": ["elektroda.pl", "wykop.pl"],
    "cs": ["okoun.cz", "root.cz"],
    "sv": ["flashback.org", "sweclockers.com"],
    "ru": ["forum.ixbt.com", "4pda.to", "forum.ru-board.com", "pikabu.ru"],
    "zh": ["tieba.baidu.com", "bbs.nga.cn", "chiphell.com", "v2ex.com"],
    "zh-tw": ["ptt.cc", "mobile01.com", "dcard.tw"],
    "ja": ["5ch.net", "bbs.kakaku.com", "detail.chiebukuro.yahoo.co.jp"],
    "ko": ["dcinside.com", "clien.net", "ppomppu.co.kr", "ruliweb.com"],
    "tr": ["technopat.net", "forum.donanimhaber.com", "eksisozluk.com"],
}
# where people discuss and answer, per language
DISCUSSIONS = {
    "en": ["reddit.com", "news.ycombinator.com", "quora.com"],
    "de": ["reddit.com", "gutefrage.net", "computerbase.de"],
    "fr": ["reddit.com", "forum.hardware.fr", "commentcamarche.net"],
    "es": ["reddit.com", "forocoches.com"],
    "ru": ["pikabu.ru", "qna.habr.com", "habr.com"],
    "zh": ["zhihu.com", "tieba.baidu.com", "v2ex.com"],
    "zh-tw": ["ptt.cc", "dcard.tw", "mobile01.com"],
    "ja": ["detail.chiebukuro.yahoo.co.jp", "5ch.net"],
    "ko": ["kin.naver.com", "dcinside.com", "clien.net"],
}
STACK_SITES = ["stackoverflow.com", "stackexchange.com", "superuser.com", "serverfault.com", "askubuntu.com"]
# repositories of papers per language, next to the international ones
PAPER_SITES = {
    "*": ["arxiv.org", "researchgate.net", "academia.edu"],
    "*2": ["semanticscholar.org", "ncbi.nlm.nih.gov", "europepmc.org"],
    "ru": ["cyberleninka.ru", "elibrary.ru"],
    "zh": ["cnki.net", "cnki.com.cn", "wanfangdata.com.cn"],
    "ja": ["jstage.jst.go.jp", "cir.nii.ac.jp"],
    "ko": ["dbpia.co.kr", "kci.go.kr", "riss.kr"],
    "fr": ["hal.science", "theses.fr", "persee.fr", "cairn.info"],
    "es": ["scielo.org", "redalyc.org", "dialnet.unirioja.es"],
    "pt": ["scielo.br", "scielo.org", "repositorio.usp.br"],
    "de": ["econstor.eu", "ssoar.info"],
    "cs": ["theses.cz", "dspace.cuni.cz"],
    "tr": ["dergipark.org.tr"],
}
THESIS_WORDS = {"en": ["thesis", "dissertation"], "de": ["Dissertation", "Masterarbeit"], "fr": ["thèse", "mémoire"],
                "es": ["tesis", "tesina"], "it": ["tesi"], "pt": ["tese", "dissertação"], "ru": ["диссертация"],
                "zh": ["论文", "学位论文"], "ja": ["論文", "博士論文"], "ko": ["논문", "학위논문"],
                "pl": ["praca magisterska", "rozprawa"], "cs": ["diplomová práce", "disertace"]}
NEWS_SITES = {
    "en": ["reuters.com", "apnews.com", "bbc.com", "theguardian.com", "npr.org"],
    "de": ["tagesschau.de", "spiegel.de", "zeit.de", "sueddeutsche.de", "faz.net"],
    "fr": ["lemonde.fr", "francetvinfo.fr", "lefigaro.fr", "liberation.fr"],
    "es": ["elpais.com", "elmundo.es", "rtve.es", "eldiario.es"],
    "it": ["corriere.it", "repubblica.it", "ansa.it"],
    "pt": ["g1.globo.com", "folha.uol.com.br", "publico.pt"],
    "nl": ["nos.nl", "nu.nl", "nrc.nl"],
    "pl": ["tvn24.pl", "wyborcza.pl", "rp.pl"],
    "cs": ["idnes.cz", "novinky.cz", "irozhlas.cz"],
    "sv": ["svt.se", "dn.se"],
    "ru": ["ria.ru", "tass.ru", "kommersant.ru", "meduza.io"],
    "uk": ["pravda.com.ua", "ukrinform.ua", "suspilne.media"],
    "zh": ["thepaper.cn", "xinhuanet.com", "caixin.com", "bbc.com/zhongwen"],
    "zh-tw": ["cna.com.tw", "udn.com", "ltn.com.tw"],
    "ja": ["nhk.or.jp", "asahi.com", "nikkei.com", "yomiuri.co.jp"],
    "ko": ["yna.co.kr", "hani.co.kr", "chosun.com"],
    "tr": ["aa.com.tr", "hurriyet.com.tr", "bbc.com/turkce"],
    "ar": ["aljazeera.net", "bbc.com/arabic"],
    "he": ["haaretz.co.il", "ynet.co.il"],
}

PRESETS = {
    "files": "documents and data files about the query: pdf, word, spreadsheets, slides, text, open directory listings",
    "directories": "open directory listings (index of) that hold files about the query",
    "forums": "forum threads: thread and topic urls, the big forums of the language",
    "docs": "manuals, user guides and datasheets as pdf, in the language's own words",
    "papers": "papers and theses: pdfs, arxiv, researchgate, academia.edu and the language's own repositories",
    "reviews": "reviews, tests and comparisons in the language's own words, and owners' threads",
    "discussions": "what people say: reddit, hacker news, stack exchange and the language's q&a sites",
    "news": "reporting from the language's big newsrooms and news urls (pair with time=week or month)",
}


class PresetError(ValueError):
    """a preset cannot be built: an unknown name or type, or a query the
    preset refuses by policy. the message says what to do instead."""


def _lang_key(lang):
    if lang is not None and not isinstance(lang, str):
        raise PresetError(f"lang is an iso 639-1 code such as \"de\" or \"zh-TW\", not {lang!r}")
    tag = (lang or "en").strip().lower().replace("_", "-")
    base = tag.split("-")[0] or "en"
    if base == "zh" and any(p in ("tw", "hk", "mo", "hant") for p in tag.split("-")[1:]):
        return "zh-tw", "zh"
    return base, base


def _pick(table, lang):
    key, base = _lang_key(lang)
    return table.get(key) or table.get(base) or []


def _any(items, op=None):
    """(a OR b OR c), or the item itself when it is one."""
    parts = [f"{op}:{x}" if op else x for x in items]
    return parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"


def _types(types, name):
    """the file types asked for, checked against FILE_TYPES. one string is
    read as a list ("pdf", "xlsx, csv"): types="pdf" was read letter by
    letter, and refused as 'p'."""
    if isinstance(types, (str, bytes, bytearray)):
        types = [x for x in re.split(r"[\s,;]+", _as_text(types)) if x]
    if not types:
        return list(DEFAULT_FILE_TYPES)
    try:
        items = list(types)
    except TypeError:
        raise PresetError(f"{name}: types is a list of file types such as [\"pdf\", \"xlsx\"], not {types!r}") from None
    out = []
    for t in items:
        ext = _as_text(t).strip().lower().lstrip(".")
        if ext not in FILE_TYPES:
            raise PresetError(f"{name}: file type {t!r} is not one this preset searches; it takes "
                              f"{', '.join(FILE_TYPES)} (documents, data, maps, drawings; never configuration, "
                              f"keys, dumps or logs)")
        if ext not in out:
            out.append(ext)
    return out


def _refuse(name, query, patterns):
    for pattern in patterns:
        m = pattern.search(query)
        if m:
            raise PresetError(
                f"the {name} preset is not built for searches that target passwords, keys or other secrets, "
                f"configuration, backup or log files, login or admin pages, or vulnerable systems "
                f"({m.group(0)!r} matched). for research about such software (reviews, papers, discussions) use "
                f"those presets or a plain search")


def _guard(name, q):
    """PresetError for a query the owner's policy keeps out of `name`. the
    file, directory and manual presets check every word; every preset
    checks the query's own operators, which went into its queries
    unchecked: "wordpress filetype:sql" built files queries for sql dumps,
    and inurl:wp-login.php went into any preset (found 2026-11-24)."""
    for pattern in _GUARDS.get(name, ()):
        _refuse(name, q, [pattern])
    for t in tokenize(q):
        if t.kind != OP:
            continue
        concept = OPS.get(t.name, ("",))[0]
        if concept == "filetype":
            ext = t.value.lower().lstrip(".")
            if ext in _EXPOSED_TYPES or (name in _GUARDS and ext not in FILE_TYPES):
                raise PresetError(
                    f"the {name} preset does not search .{ext} files: "
                    + (f"it takes {', '.join(FILE_TYPES)} (documents, data, maps, drawings)" if name in _GUARDS
                       else "no preset searches configuration, key, dump or log files")
                    + "; give the file type in `types`, the query without operators")
        elif concept in _FIELD_CONCEPTS:
            patterns = ([_SECRETS] if concept not in _TITLE_CONCEPTS or name in _GUARDS else []) + [_EXPOSURE] + \
                       ([_TARGETING] if concept in _ADDRESS_CONCEPTS else [])
            _refuse(name, t.value, patterns)


def _files(q, lang, types):
    types = _types(types, "files")
    out = []
    for group in _FILE_GROUPS:
        chosen = [t for t in group if t in types]
        if chosen:
            out.append(f"{q} {_any(chosen, 'filetype')}")
    first = types[0]
    out.append(f"{q} inurl:{first}")
    out.append(f'{q} "index of" {first}')
    return out


def _directories(q, lang, types):
    types = _types(types, "directories") if types else ["pdf"]
    out = [f'intitle:"index of" "parent directory" {q}', f'intitle:"index of" "last modified" {q}']
    out.extend(f'intitle:"index of" {q} {t}' for t in types[:4])
    if len(types) > 1:
        # every type in some query, six to an OR: types past the sixth were
        # in none before 2026-11-24, and nothing said so
        out.extend(f'intitle:"index of" {q} {_any(types[k:k + 6])}' for k in range(0, len(types), 6))
    out.append(f'intitle:"index of /" {q}')
    return out


# the word for a forum per language: the english "forum" beside a chinese,
# korean or arabic query matched pages in neither language well
FORUM_WORDS = {"en": "forum", "de": "Forum", "fr": "forum", "es": "foro", "it": "forum", "pt": "fórum", "nl": "forum",
               "pl": "forum", "cs": "fórum", "sv": "forum", "ru": "форум", "uk": "форум", "zh": "论坛", "zh-tw": "論壇",
               "ja": "掲示板", "ko": "게시판", "tr": "forum", "ar": "منتدى", "he": "פורום"}


def _forums(q, lang, types):
    out = [f"{q} (inurl:forum OR inurl:thread OR inurl:topic OR inurl:viewtopic)",
           f"{q} (inurl:showthread OR inurl:viewtopic OR inurl:board)"]
    big = _pick(FORUMS, lang)
    if big:
        out.append(f"{q} {_any(big, 'site')}")
    if "reddit.com" not in big:
        out.append(f"{q} site:reddit.com")
    out.append(f"{q} {_pick(FORUM_WORDS, lang) or 'forum'}")
    return out


def _docs(q, lang, types):
    words = _pick(DOCS_WORDS, lang) or DOCS_WORDS["en"]
    out = [f"{q} {words[0]} filetype:pdf", f"{q} {_any(words)} filetype:pdf"]
    if words is not DOCS_WORDS["en"]:
        out.append(f"{q} (manual OR datasheet) filetype:pdf")
    out.append(f"{q} {words[0]} inurl:pdf")
    if _lang_key(lang)[0] == "en":
        out.append(f"{q} manual site:manualslib.com")
    return out


def _papers(q, lang, types):
    key, base = _lang_key(lang)
    out = [f"{q} filetype:pdf", f"{q} {_any(PAPER_SITES['*'], 'site')}", f"{q} {_any(PAPER_SITES['*2'], 'site')}"]
    own = PAPER_SITES.get(key) or PAPER_SITES.get(base)
    if own:
        out.append(f"{q} {_any(own, 'site')}")
    thesis = THESIS_WORDS.get(base) or THESIS_WORDS["en"]
    out.append(f"{q} {_any([_phrase(w) for w in thesis])} filetype:pdf")
    return out


def _phrase(words):
    """a term of several words in quotes, one word as it is."""
    return f'"{words}"' if " " in words else words


def _reviews(q, lang, types):
    words = _pick(REVIEW_WORDS, lang) or REVIEW_WORDS["en"]
    out = [f"intitle:{words[0]} {q}", f"{q} {_any(words[:3])}"]
    if words is not REVIEW_WORDS["en"]:
        out.append(f"{q} (review OR comparison)")
    out.append(f"{q} {words[0]} site:reddit.com")
    return out


def _discussions(q, lang, types):
    out = [f"{q} site:reddit.com", f"{q} site:news.ycombinator.com", f"{q} {_any(STACK_SITES, 'site')}",
           f"{q} (inurl:forum OR inurl:thread OR inurl:discussion OR inurl:community)"]
    own = [s for s in _pick(DISCUSSIONS, lang) if s not in ("reddit.com", "news.ycombinator.com")]
    if own:
        out.append(f"{q} {_any(own, 'site')}")
    return out


def _news(q, lang, types):
    sites = _pick(NEWS_SITES, lang) or NEWS_SITES["en"]
    out = [f"{q} {_any(sites, 'site')}", f"{q} (inurl:news OR inurl:article OR inurl:story)"]
    if sites is not NEWS_SITES["en"]:
        out.append(f"{q} {_any(NEWS_SITES['en'][:3], 'site')}")
    return out


_BUILDERS = {"files": _files, "directories": _directories, "forums": _forums, "docs": _docs, "papers": _papers,
             "reviews": _reviews, "discussions": _discussions, "news": _news}
# the presets whose queries would find exposed files, and what each refuses
_GUARDS = {"files": (_SECRETS, _EXPOSURE), "directories": (_SECRETS, _EXPOSURE, _DIRECTORY), "docs": (_SECRETS,)}


def _limit(limit):
    """`limit` as a count of queries; None keeps them all (so does a count
    below 1)."""
    if limit is None:
        return None
    try:
        n = int(limit)
    except (TypeError, ValueError):
        raise PresetError(f"limit is a number of queries such as 3, not {limit!r}; leave it out for all of "
                          f"them") from None
    return n if n >= 1 else None


def _build(name, query, lang, types):
    """(the preset's key, its queries, best first) or PresetError."""
    key = _as_text(name).strip().lower()
    if key not in _BUILDERS:
        raise PresetError(f"unknown preset {_as_text(name)!r}; one of {', '.join(PRESETS)}")
    q = " ".join(_as_text(query).split())
    if not q:
        raise PresetError(f"the {key} preset needs a query: what the files, threads or pages are about")
    _lang_key(lang)  # a lang that is no language tag is refused here, with the reason
    _guard(key, q)
    queries = []
    for item in _BUILDERS[key](q, lang, types):
        item = " ".join(item.split())
        if item not in queries:
            queries.append(item)
    return key, queries


def preset(name, query, *, lang=None, types=None, limit=None):
    """the query strings of one research preset (PRESETS names them) for
    `query`, best first: `lang` picks the language's own words and sites,
    `types` the file types (files, directories: a list, or one string such
    as "xlsx, csv"), `limit` keeps the first few. raises PresetError for an
    unknown preset or type, an empty query, a limit or lang that is none,
    or a query the preset refuses by policy; `plan` is the never-raising
    form with notes."""
    n = _limit(limit)
    _key, queries = _build(name, query, lang, types)
    return queries[:n] if n else queries


class DorkPlan(BaseModel):
    """a preset's queries, ready for search_many. `notes` say what was cut;
    `error` why there are none."""
    preset: str
    query: str
    lang: str = ""
    queries: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    error: str = ""


def plan(name, query, lang=None, types=None, limit=None):
    """`preset` as a DorkPlan; never raises (plan(5, "x") and plan("files",
    123) raised from their own error reply before 2026-11-24)."""
    try:
        n = _limit(limit)
        key, full = _build(name, query, lang, types)
        kept = full[:n] if n else full
        notes = [f"{len(full)} queries, the first {len(kept)} kept (limit={limit}): left out "
                 + "; ".join(full[len(kept):])] if len(kept) < len(full) else []
        if limit is not None and n is None:
            notes.append(f"limit={limit!r} is no count of queries: all {len(full)} kept")
        own = [_text(t) for t in tokenize(query) if t.kind == OP]
        if own:
            notes.append(f"the query's own operators ({' '.join(own)}) are in every query of the set, next to the "
                         f"ones the preset adds")
        notes.append(f"{PRESETS[key]}; operators are rewritten per engine")
        return DorkPlan(preset=key, query=" ".join(_as_text(query).split()), lang=_lang_key(lang)[0], queries=kept,
                        notes=notes)
    except PresetError as e:
        return DorkPlan(preset=_as_text(name), query=_as_text(query), error=str(e))
    except Exception as e:  # a tool answer never raises; the cause goes to the model
        log.warning("dork plan failed", exc_info=True)
        return DorkPlan(preset=_as_text(name), query=_as_text(query), error=net.bug(e, "internal error,"))


# -- running a preset -----------------------------------------------------------------

# a set sent whole to every engine is a burst no engine takes: the measuring
# run of 2026-11-24 got startpage's captcha after 7 operator queries 30 s
# apart, so360's after 6 at 20 s and brave's 429 after 2 or 3, and a files
# set holds 7, which search_many would have sent to each default engine 5 s
# apart. so each query goes to PER_QUERY engines, the least asked first and,
# among those, the one whose dialect keeps most of it; and the whole set
# answers within DEADLINE_S, under the 120 s a tool call may take (search_many
# runs 3 searches at a time, each up to SEARCH_ENGINE_DEADLINE_S: 3 x 60 s
# for 7 queries).
PER_QUERY = 1
DEADLINE_S = 100.0
MIN_DEADLINE_S = 10.0
# merged results a set returns unless max_results says otherwise (one query
# finds 10; a set of 7 finds up to 140 before the merge), and at most
MAX_SET_RESULTS = 20
MAX_SET_RESULTS_CAP = 50


def _fit(query, engine):
    """how much of `query` the engine loses: the notes of its rewrite that
    give something up (a rename, "OR sent as |", loses nothing), 0 when it
    reads every operator; an engine left nothing to search for comes last."""
    r = rewrite(query, engine)
    if not r.query:
        return 10 ** 6
    return sum(1 for n in r.notes if " sent as " not in n or "left out" in n)


def assign(queries, engines, per_query=PER_QUERY):
    """the engines for each query, in order: `per_query` of them (all there
    are when fewer), the least asked so far first and, among those, the one
    whose dialect keeps most of the query. no engine gets the whole set
    unless it is the only one. pure; dork_search runs it."""
    names = [e for e in dict.fromkeys(_names(engines))]
    if not names:
        return [[] for _ in queries]
    try:
        k = max(1, min(int(per_query or 1), len(names)))
    except (TypeError, ValueError):
        k = min(PER_QUERY, len(names))
    load = dict.fromkeys(names, 0)
    out = []
    for q in queries:
        chosen = sorted(names, key=lambda e: (load[e], _fit(q, e), names.index(e)))[:k]
        for e in chosen:
            load[e] += 1
        out.append(chosen)
    return out


class DorkRun(BaseModel):
    """one query of the set on one engine: what the engine got (`sent`),
    whether it answered, the hits its filters kept, and every note."""
    query: str
    engine: str
    sent: str = ""
    ok: bool = False
    count: int = 0
    note: str = ""


class DorkSearchReply(BaseModel):
    """a preset's set run over the engines. `results` are merged over every
    run, best first; `runs` say what each engine got and did; `notes` what
    was cut or left out; `error` why nothing ran."""
    preset: str
    query: str
    lang: str = ""
    queries: list[str] = Field(default_factory=list)
    results: list[Hit] = Field(default_factory=list)
    runs: list[DorkRun] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    error: str = ""


async def dork_search(rt, name, query, lang=None, types=None, limit=None, region=None, max_results=None,
                      time=None, engines=None, per_query=PER_QUERY, deadline_s=DEADLINE_S):
    """run preset `name` for `query` (plan's arguments) through search(),
    each query on `per_query` engines (assign), every engine getting its own
    dialect and its hits filtered by what its rewrite left out. `engines`
    picks the engines (names or set names; the language's defaults when
    omitted, without wikipedia, where site:, filetype: and inurl: mean
    nothing); resting engines are left out while others are free. the set
    answers within `deadline_s` (at most DEADLINE_S): what did not answer by
    then is a run that says so. never raises."""
    started = clock.monotonic()
    try:
        p = plan(name, query, lang, types, limit)
        if p.error:
            return DorkSearchReply(preset=p.preset, query=p.query, lang=p.lang, error=p.error)
        config = rt.config
        code, searched_region = search_mod.parse_lang(config, lang, region)
        notes = list(p.notes)
        picked = search_mod.pick_engines(config, code, _names(engines) or None)
        usable = [e for e in picked if e in DIALECTS]
        if len(usable) < len(picked):
            notes.append(f"{', '.join(e for e in picked if e not in DIALECTS)} left out of the set: no operator "
                         f"dialect (code, paper, shop and site engines have their own syntax or add site: of their "
                         f"own); search them with a plain query")
        if not engines and "wikipedia" in usable and len(usable) > 1:
            usable.remove("wikipedia")
            notes.append("wikipedia left out: it searches its own articles, where site:, filetype: and inurl: mean "
                         "nothing; name it in engines to ask it anyway")
        free = []
        for e in usable:
            # the breaker of a search in this region, one per store for amazon: amazon's own
            # breaker, which no rest opens, read as up while the store rested (2026-11-28)
            breaker = engines_mod.breaker_of(engines_mod.MODULES.get(e), e, searched_region)
            is_open, reason, left = await rt.breakers.status(breaker)
            if is_open:
                notes.append(f"{e} left out of the set: resting {left}s ({str(reason)[:120]})")
            else:
                free.append(e)
        if free:
            usable = free
        elif usable:
            notes.append("every engine of the set is resting: asked anyway, their own rescue may still answer")
        if not usable:
            return DorkSearchReply(preset=p.preset, query=p.query, lang=p.lang, queries=p.queries, notes=notes,
                                   error="no web engine to run the set on: name some in engines (startpage, "
                                         "duckduckgo, brave, yahoo, bing, yandex, baidu, naver, seznam ...)")
        try:
            budget = float(deadline_s) if deadline_s is not None else DEADLINE_S
        except (TypeError, ValueError):
            budget = DEADLINE_S
        budget = min(max(budget, MIN_DEADLINE_S), DEADLINE_S)
        try:
            n_results = min(max(int(max_results), 1), MAX_SET_RESULTS_CAP) if max_results else MAX_SET_RESULTS
        except (TypeError, ValueError):
            n_results = MAX_SET_RESULTS
        pairs = [(q, e) for q, chosen in zip(p.queries, assign(p.queries, usable, per_query)) for e in chosen]

        async def one(q, e):
            rw = rewrite(q, e)
            if not rw.query:
                return DorkRun(query=q, engine=e, note="; ".join(rw.notes)), []
            reply = await search_mod.search(rt, rw.query, lang=lang, region=region, engines_arg=[e],
                                            time=time or rw.params.get("time"))
            st = reply.engines[0] if reply.engines else None
            # search's own filter: a copy here missed arxiv.org/pdf/... and
            # ?format=pdf and raised on http://[::1 (review 2026-11-25)
            hits = search_mod._filtered(reply.results, rw.sites, rw.exclude_sites, rw.filetype)
            cut = len(reply.results) - len(hits)
            parts = [*rw.notes, (st.note if st else reply.summary),
                     f"{cut} of {len(reply.results)} hits dropped by the filters above" if cut else ""]
            return DorkRun(query=q, engine=e, sent=rw.query, ok=bool(st and st.ok), count=len(hits),
                           note="; ".join(x for x in parts if x)), hits

        tasks = [asyncio.ensure_future(one(q, e)) for q, e in pairs]
        left_s = budget - (clock.monotonic() - started)
        _done, pending = await asyncio.wait(tasks, timeout=max(1.0, left_s)) if tasks else (set(), set())
        for t in pending:
            t.cancel()
        if pending:
            # a cancelled search lets go at its next await; it gets a few
            # seconds, not a wait without end
            await asyncio.wait(pending, timeout=5)
        runs, per_engine = [], []
        for t, (q, e) in zip(tasks, pairs):
            if t in pending or t.cancelled():
                runs.append(DorkRun(query=q, engine=e, sent=rewrite(q, e).query,
                                    note=f"no answer within the set's {budget:.0f} s: left out, worth a retry later"))
                continue
            if t.exception() is not None:
                log.warning("dork_search: %s on %s failed", q, e, exc_info=t.exception())
                runs.append(DorkRun(query=q, engine=e, note=net.bug(t.exception(), "internal error,")))
                continue
            run, hits = t.result()
            runs.append(run)
            per_engine.append((e, hits))
        weights = {n: getattr(mod, "WEIGHT", 1.0) for n, mod in engines_mod.MODULES.items()}
        # counted as merge joins them: by address, doi.org and dx.doi.org links of one doi read as
        # two hits, and a set with one paper said "2 distinct hits, the best 1 returned" (2026-11-28)
        found = search_mod.merge(per_engine, sum(len(hits) for _, hits in per_engine), weights)
        merged = found[:n_results]
        if len(found) > len(merged):
            notes.append(f"{len(found)} distinct hits, the best {len(merged)} returned (max_results={n_results})")
        if pending:
            notes.append(f"{len(pending)} of {len(pairs)} runs did not answer within {budget:.0f} s")
        return DorkSearchReply(preset=p.preset, query=p.query, lang=p.lang, queries=p.queries, results=merged,
                               runs=runs, notes=notes)
    except Exception as e:  # a tool answer never raises; the cause goes to the model
        log.warning("dork_search failed", exc_info=True)
        return DorkSearchReply(preset=_as_text(name), query=_as_text(query), error=net.bug(e, "internal error,"))
