"""local search over a docs site's own index: sphinx, mkdocs, mdbook and static json indexes."""

import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import urljoin

from .. import jsonshape
from ..engines.common import query_tokens
from .feeds import _TEXT_KEYS, _TITLE_KEYS, _URL_KEYS, _date, _pick, _records, _strip_tags
from .htmlhits import _cut
from .models import SiteHit
from .opensearch import _arr, _int, _obj, _str

_VOWELS = "aeiou"


def _cons(w, i):
    c = w[i]
    if c in _VOWELS:
        return False
    if c == "y":
        return i == 0 or not _cons(w, i - 1)
    return True


def _measure(s):
    n, i, size = 0, 0, len(s)
    while i < size and _cons(s, i):
        i += 1
    while i < size:
        while i < size and not _cons(s, i):
            i += 1
        if i >= size:
            break
        while i < size and _cons(s, i):
            i += 1
        n += 1
    return n


def _has_vowel(s):
    return any(not _cons(s, i) for i in range(len(s)))


def _double_c(s):
    return len(s) >= 2 and s[-1] == s[-2] and _cons(s, len(s) - 1)


def _cvc(s):
    n = len(s)
    return n >= 3 and _cons(s, n - 1) and not _cons(s, n - 2) and _cons(s, n - 3) and s[-1] not in "wxy"


_STEP2 = (("ational", "ate"), ("tional", "tion"), ("enci", "ence"), ("anci", "ance"), ("izer", "ize"), ("bli", "ble"),
          ("alli", "al"), ("entli", "ent"), ("eli", "e"), ("ousli", "ous"), ("ization", "ize"), ("ation", "ate"),
          ("ator", "ate"), ("alism", "al"), ("iveness", "ive"), ("fulness", "ful"), ("ousness", "ous"), ("aliti", "al"),
          ("iviti", "ive"), ("biliti", "ble"), ("logi", "log"))
_STEP3 = (("icate", "ic"), ("ative", ""), ("alize", "al"), ("iciti", "ic"), ("ical", "ic"), ("ful", ""), ("ness", ""))
_STEP4 = ("al", "ance", "ence", "er", "ic", "able", "ible", "ant", "ement", "ment", "ent", "ion", "ou", "ism", "ate",
          "iti", "ous", "ive", "ize")


def stem(word):
    """martin porter's stemmer (1980, as his own ansi c release has it):
    sphinx stems the words of its english index with it, so a query word
    finds its index term only stemmed the same way."""
    w = word.lower()
    if len(w) <= 2:
        return w
    if w.endswith(("sses", "ies")):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    if w.endswith("eed"):
        if _measure(w[:-3]) > 0:
            w = w[:-1]
    else:
        for suffix in ("ed", "ing"):
            if w.endswith(suffix) and _has_vowel(w[:-len(suffix)]):
                w = w[:-len(suffix)]
                if w.endswith(("at", "bl", "iz")):
                    w += "e"
                elif _double_c(w) and w[-1] not in "lsz":
                    w = w[:-1]
                elif _measure(w) == 1 and _cvc(w):
                    w += "e"
                break
    if w.endswith("y") and _has_vowel(w[:-1]):
        w = w[:-1] + "i"
    for table in (_STEP2, _STEP3):
        for suffix, repl in table:
            if w.endswith(suffix):
                if _measure(w[:-len(suffix)]) > 0:
                    w = w[:-len(suffix)] + repl
                break
    for suffix in _STEP4:
        if w.endswith(suffix):
            s = w[:-len(suffix)]
            if _measure(s) > 1 and (suffix != "ion" or (s and s[-1] in "st")):
                w = s
            break
    if w.endswith("e"):
        s = w[:-1]
        if _measure(s) > 1 or (_measure(s) == 1 and not _cvc(s)):
            w = s
    if w.endswith("ll") and _measure(w) > 1:
        w = w[:-1]
    return w


# sphinx's english stopwords (sphinx/search/en.py): never index terms
_STOPWORDS = set("a and are as at be but by for if in into is it near no not of on or such that the their then there these "
                 "they this to was will with".split())


def _docs_of(value):
    return [value] if isinstance(value, int) else [v for v in value if isinstance(v, int)] if isinstance(value, list) else []


def _object_entries(entries):
    if isinstance(entries, dict):  # sphinx before 5: name -> [doc, type, prio, anchor]
        for name, row in entries.items():
            if isinstance(row, list) and len(row) >= 4:
                yield [*row[:4], name]
    else:
        for row in _arr(entries):
            if isinstance(row, list) and len(row) >= 5:
                yield row[:5]


def sphinx_references(index):
    """document numbers reachable from a term, a section title or a named object."""
    for field in ("terms", "titleterms"):
        for term, docs in _obj(index.get(field)).items():
            if (term == term.lower() and re.fullmatch(r"\w+", term) and term.strip("_")
                    and not term.isdigit() and term not in _STOPWORDS):
                yield from _docs_of(docs)
    for title, entries in _obj(index.get("alltitles")).items():
        if re.search(r"[^\W_]", title):
            for entry in _arr(entries):
                if isinstance(entry, list) and entry:
                    yield entry[0]
    for entries in _obj(index.get("objects")).values():
        for doc, _, _, _, name in _object_entries(entries):
            if isinstance(name, str) and re.search(r"[^\W_]", name):
                yield doc


def _sphinx_url(root, docname, suffix, builder):
    if builder == "dirhtml":
        path = "" if docname == "index" else (docname[:-6] + "/" if docname.endswith("/index") else docname + "/")
        return root + path
    return root + docname + suffix


def sphinx_search(index, query, n, root, suffix=".html", builder="html", *, accept=None):
    """(hits, total) of a query in a sphinx searchindex.js, scored the way
    sphinx's own searchtools.js scores: objects (functions, classes,
    modules) by name, then section titles, then pages holding every query
    term (stemmed), title terms counting more."""
    docnames, titles = _arr(index.get("docnames")), _arr(index.get("titles"))
    q = " ".join(query.lower().split())
    words = [w for w in re.split(r"[^\w]+", q) if w]
    found = {}

    def doc_ok(doc):
        return isinstance(doc, int) and not isinstance(doc, bool) and 0 <= doc < len(docnames)

    def title_of(doc):
        return unescape(_str(titles[doc])) if doc_ok(doc) and doc < len(titles) else ""

    def add(doc, anchor, score, title, about):
        if not doc_ok(doc):
            return
        key = (doc, anchor or "")
        if key not in found or score > found[key][0]:
            found[key] = (score, title, about)

    objnames = _obj(index.get("objnames"))
    prio = {0: 15, 1: 5, 2: -5}
    for prefix, entries in _obj(index.get("objects")).items():
        for doc, typ, p, anchor, name in _object_entries(entries):
            if not doc_ok(doc):
                continue
            full = f"{prefix}.{_str(name)}" if prefix else _str(name)
            low = full.lower()
            last = low.rsplit(".", 1)[-1]
            if low == q or last == q:
                # asyncio.timeout before asyncio.Timeout when that is what was typed
                score = 100 + (5 if query.strip() in (full, full.rsplit(".", 1)[-1]) else 0)
            elif words and all(w in low for w in words):
                score = 60 if last in words else 30
            else:
                continue
            kind = [_str(k) for k in _arr(objnames.get(_str(typ)))] + ["", "", ""]
            anchor = _str(anchor) if isinstance(anchor, str) else ""
            if anchor == "":
                anchor = full
            elif anchor == "-":
                anchor = f"{kind[1]}-{full}"
            doc_title = title_of(doc)
            add(doc, anchor, score + (prio.get(p, 0) if isinstance(p, int) else 0), full,
                f"{kind[2] or 'object'} in “{doc_title}”" if doc_title else kind[2])
    for title, entries in _obj(index.get("alltitles")).items():
        tl = title.lower()
        if q and q in tl and len(q) >= len(tl) / 2:
            score = 40 + round(20 * len(q) / max(1, len(tl)))
        elif words and all(w in tl for w in words):
            score = 25
        else:
            continue
        for e in _arr(entries):
            if isinstance(e, list) and e:
                doc = e[0]
                page = title_of(doc)
                add(doc, _str(e[1]) if len(e) > 1 and isinstance(e[1], str) else "", score, unescape(title),
                    f"section in “{page}”" if page and page != unescape(title) else "page")
    terms, titleterms = _obj(index.get("terms")), _obj(index.get("titleterms"))
    stems = []
    for w in words:
        if w in _STOPWORDS or w.isdigit():
            continue
        s = stem(w)
        if s not in terms and s not in titleterms:
            # a stem this stemmer cut otherwise: the longest index term the
            # word starts with, if it is most of the word
            s = max((t for t in (*terms, *titleterms) if len(t) >= 3 and w.startswith(t) and len(t) >= 0.6 * len(w)),
                    key=len, default=s)
        stems.append(s)
    if stems:
        per_doc = {}
        for s in dict.fromkeys(stems):
            in_text, in_title = set(_docs_of(terms.get(s))), set(_docs_of(titleterms.get(s)))
            for doc in in_text | in_title:
                per_doc.setdefault(doc, {})[s] = 15 if doc in in_title else 5
        wanted = set(stems)
        for doc, matched in per_doc.items():
            if set(matched) >= wanted:
                add(doc, "", sum(matched.values()), title_of(doc), "page with " + ", ".join(sorted(wanted)))
    ranked = sorted(found.items(), key=lambda kv: (-kv[1][0], kv[0][0], kv[0][1]))
    hits = []
    for (doc, anchor), (score, title, about) in ranked:
        if len(hits) >= n:
            break
        if accept and (not isinstance(docnames[doc], str) or not docnames[doc]):
            continue
        url = _sphinx_url(root, _str(docnames[doc]), suffix, builder) + (f"#{anchor}" if anchor else "")
        if accept and not accept(url):
            continue
        hits.append(SiteHit(title=title or _str(docnames[doc]), url=url, snippet=about))
    return hits, len(found)


@dataclass
class Doc:
    title: str
    url: str
    text: str
    date: str = ""


def _docs(kind, data):
    """an index as a list of Doc (title, url relative to the docs root,
    plain text), whatever generator wrote it."""
    out = []
    if kind == "mkdocs":
        rows = data.get("docs") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError("no docs list (not a mkdocs search index)")
        for d in rows:
            location = _obj(d).get("location")
            # only the explicit empty string names the home page.
            if isinstance(location, str) and not location.isspace():
                out.append(Doc(_strip_tags(d.get("title")), location, _strip_tags(d.get("text"))))
    elif kind == "mdbook":
        urls = _arr(data.get("doc_urls")) if isinstance(data, dict) else []
        store = _obj(_obj(_obj(data.get("index")).get("documentStore")).get("docs")) if isinstance(data, dict) else {}
        if not urls or not store:
            raise ValueError("no doc_urls and documentStore (not an mdbook search index)")
        for key, d in store.items():
            i = _int(key)
            if isinstance(d, dict) and i is not None and 0 <= i < len(urls) and _str(urls[i]):
                out.append(Doc(_strip_tags(_str(d.get("breadcrumbs")) or _str(d.get("title"))), _str(urls[i]),
                               _strip_tags(d.get("body"))))
    elif kind == "ghost":
        rows = data.get("posts") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError("no posts list (not a ghost content api answer)")
        for p in rows:
            if isinstance(p, dict) and _str(p.get("url")):
                out.append(Doc(_strip_tags(p.get("title")), _str(p["url"]), _strip_tags(p.get("excerpt")),
                               _str(p.get("published_at"))[:10]))
    else:
        for r in _records(data):
            url = _pick(r, _URL_KEYS)
            if url:
                text = " ".join(_strip_tags(r.get(k)) for k in _TEXT_KEYS if isinstance(r.get(k), str))
                out.append(Doc(_strip_tags(_pick(r, _TITLE_KEYS)), url, text, _date(_str(r.get("date")))))
        if not out:
            raise ValueError("no list of pages with urls in the json")
    return out


def docs_search(docs, query, n, root, *, accept=None):
    """(hits, total) of a query over a list of Doc: pages that hold every
    query word first, words in the title counting more than in the text,
    the whole query as a phrase most of all."""
    tokens = sorted(query_tokens(query)) or [w for w in query.lower().split() if w]
    phrase = " ".join(query.lower().split())
    scored = []
    for i, d in enumerate(docs):
        title, text = d.title.lower(), d.text.lower()
        in_title = [t for t in tokens if t in title]
        in_text = [t for t in tokens if t in text]
        matched = set(in_title) | set(in_text)
        if not matched:
            continue
        score = 10 * len(in_title) + sum(min(text.count(t), 5) for t in in_text) \
            + (25 if phrase and phrase in title else 0) + (8 if phrase and phrase in text else 0)
        scored.append((len(matched) / len(tokens), score, -i, d))
    scored.sort(key=lambda s: (s[0], s[1], s[2]), reverse=True)
    hits = []
    for _, _, _, d in scored:
        if len(hits) >= n:
            break
        url = urljoin(root, d.url)
        if accept and not accept(url):
            continue
        hits.append(SiteHit(title=d.title or d.url or root, url=url, snippet=_cut(d.text, tokens=tokens),
                            date=d.date))
    return hits, len(scored)


_JS_ESCAPE = re.compile(r"\\(u\{[0-9a-fA-F]{1,6}\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|\r\n|.)", re.S)
_JS_SIMPLE = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0", "\n": "", "\r": "", "\r\n": ""}


def _js_char(m):
    s = m.group(1)
    if s[0] == "u" and len(s) > 1 and s[1] in "{0123456789abcdefABCDEF":
        code = int(s[2:-1] if s[1] == "{" else s[1:], 16)
        return chr(code) if code <= 0x10FFFF else "\ufffd"
    if s[0] == "x" and len(s) == 3:
        return chr(int(s[1:], 16))
    return _JS_SIMPLE.get(s, s)


def js_parsed_json(text):
    """the json text inside JSON.parse('...') with the string's javascript
    escapes undone, None when the script has no JSON.parse. mdbook 0.4.4x
    writes its index so: window.search = Object.assign(window.search,
    JSON.parse('{...}')), quotes and backslashes escaped for the string;
    read as plain json it failed at the first \\\\ (doc.rust-lang.org/book,
    2026-11-24)."""
    m = re.search(r"JSON\.parse\(\s*(['\"])", text[:2000])
    if m is None:
        return None
    end = text.rfind(m.group(1) + ")")
    if end <= m.end():
        raise ValueError("JSON.parse( without its closing quote")
    literal = text[m.end():end]
    out = _JS_ESCAPE.sub(_js_char, literal)
    if "\\u" in literal:
        # a character outside the bmp came as a surrogate pair: one again
        out = out.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return out


def _parse_index(kind, text):
    """the parsed index a docs generator wrote. cpu-bound, run in a thread."""
    text = text.strip().lstrip("﻿")
    if kind == "sphinx":
        start, end = text.find("("), text.rfind(")")
        if not text.startswith("Search.setIndex") or start < 0 or end <= start:
            raise ValueError("not a sphinx search index (no Search.setIndex)")
        body = text[start + 1:end]
        try:
            data = jsonshape.loads(body)
        except ValueError:
            # sphinx before 6 wrote a javascript literal: object keys unquoted
            data = jsonshape.loads(re.sub(r'([{,])\s*([A-Za-z_$][\w$]*|\d+)\s*:', r'\1"\2":', body))
        if not isinstance(data, dict) or "docnames" not in data:
            raise ValueError("no docnames in the sphinx index")
        return data
    if kind == "mdbook" and not text.startswith("{"):
        inner = js_parsed_json(text)
        if inner is not None:
            text = inner
        else:
            # searchindex.js before 0.4.4x: Object.assign(window.search, {...});
            start, end = text.find("{"), text.rfind("}")
            if start < 0 or end <= start:
                raise ValueError("no json in the mdbook searchindex.js")
            text = text[start:end + 1]
    return _docs(kind, jsonshape.loads(text))
