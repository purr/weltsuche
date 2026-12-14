"""html and bytes to readable text: charset detection the way a browser does
it, the visible text of a page, and small helpers the page reader and the site
readers share."""

import codecs
import re

import charset_normalizer
from selectolax.lexbor import LexborHTMLParser

# never shown by a browser that runs scripts. <noframes> is dropped too, but
# only outside a frameset document (see visible_text): market.yandex.ru keeps
# its page state as json in <noframes data-apiary="patch">, and that json
# was 221,778 of the page's "visible" characters (2026-10-05)
_JUNK = ["script", "style", "noscript", "noembed", "svg", "nav", "footer", "header", "iframe", "template"]
_BLOCK_SET = frozenset(("p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "section",
                        "article", "main", "aside", "table", "dd", "dt", "br", "hr", "figcaption", "caption", "form"))

# inline elements: a word can run across their edges, so they add no space
# of their own and the source's own whitespace decides. serde's readme on
# crates.io marks "*ser*ializing and *de*serializing", which came out as
# "ser ializing" while every tag edge got a space (2026-11-24); a link
# followed by a full stop came out as "the docs ." the same way
_INLINE = ("a", "abbr", "acronym", "b", "bdi", "bdo", "big", "cite", "code", "data", "del", "dfn", "em", "font",
           "i", "ins", "kbd", "mark", "nobr", "q", "s", "samp", "small", "span", "strike", "strong", "sub", "sup",
           "time", "tt", "u", "var", "wbr")
_INLINE_SET = frozenset(_INLINE)

# stand-ins for <pre> blocks while whitespace is folded; private-use code
# points are rare in real text, and a page's own are left as written
_PRE_OPEN, _PRE_CLOSE = chr(0xE000), chr(0xE001)
_PRE = re.compile(f"{_PRE_OPEN}(\\d+){_PRE_CLOSE}")

# han, kana, hangul, cjk punctuation and fullwidth forms: about a token each
_DENSE = re.compile("[\u1100-\u11ff\u3000-\u30ff\u3130-\u318f\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
                    "\uf900-\ufaff\uff00-\uffef\U00020000-\U0003134f]")

# the control characters xml 1.0 forbids: the c0 range but tab, line feed and
# carriage return. fetch leaves them out of a feed before it parses it
XML_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# those and DEL, which xml allows, so a feed keeps it: what text taken from an
# answer loses (projects._s), and a site search's query
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# invisible marks that copy-pasted arabic or hebrew text and some editors
# carry: direction marks, embeddings and isolates, the zero-width space, the
# word joiner, the bom. no engine indexes them, and in front of an operator
# they hid it ("\u200fsite:aljazeera.net" was one word, found 2026-11-24), so
# the dork tokenizer reads them as spaces; the titles and snippets of engines
# and site searches lose them (5 of 6 daum snippets held runs of U+200B, a
# so360 title one between two words, 2026-11-28). the zero-width (non-)joiners
# are no marks: persian and indic words and emoji sequences are spelled with
# them (projects._asked made two words of a persian one, found 2026-11-28)
INVISIBLE_MARKS = frozenset(map(chr, [0x200B, 0x200E, 0x200F, *range(0x202A, 0x202F), 0x2060,
                                      *range(0x2066, 0x206A), 0xFEFF]))
# str.translate's table that takes the marks out of a title or snippet
NO_MARKS = dict.fromkeys(map(ord, INVISIBLE_MARKS))
# what a pasted query loses (projects._asked): the marks, the soft hyphen and
# the invisible operators, which sit inside a word where no engine finds it
INVISIBLE_CHARS = re.compile("[" + "".join(sorted(INVISIBLE_MARKS | {chr(0xAD), *map(chr, range(0x2061, 0x2065))})) + "]")

_HEADER_CHARSET = re.compile(r"charset\s*=\s*[\"']?\s*([\w.:-]+)", re.I)
_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w.:-]+)", re.I)

# the whatwg encoding standard maps these labels to a superset, and every
# browser decodes with the superset; python's strict codec of the same name
# rejects bytes real pages contain
_CHARSET_ALIASES = {
    "shift_jis": "cp932", "shift-jis": "cp932", "sjis": "cp932", "x-sjis": "cp932",
    "ms_kanji": "cp932", "windows-31j": "cp932", "csshiftjis": "cp932",
    "gb2312": "gb18030", "gbk": "gb18030", "x-gbk": "gb18030", "gb_2312-80": "gb18030",
    "chinese": "gb18030", "csgb2312": "gb18030",
    "euc-kr": "cp949", "ks_c_5601-1987": "cp949", "big5": "big5hkscs",
    "iso-8859-1": "cp1252", "latin1": "cp1252", "ascii": "cp1252", "us-ascii": "cp1252",
    "iso-8859-9": "cp1254", "tis-620": "cp874",
}


def _codec(label):
    """the python text codec for a charset label, or None for a label that is
    unknown or not a text encoding ("hex", "base64" are bytes-to-bytes codecs
    in python and would raise on decode). a browser skips such a label too."""
    label = (label or "").strip().lower()
    if not label:
        return None
    try:
        info = codecs.lookup(_CHARSET_ALIASES.get(label, label))
    except LookupError:
        return None
    return info.name if getattr(info, "_is_text_encoding", True) else None


def decode_html(body, content_type):
    """bytes to text, picking the charset the way a browser does: byte order
    mark, then the http header, then a <meta> declaration in the first 4 kb,
    then utf-8 if the bytes are valid utf-8, then a statistical guess."""
    if body.startswith(codecs.BOM_UTF8):
        return body[len(codecs.BOM_UTF8):].decode("utf-8", "replace")
    if body.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return body.decode("utf-16", "replace")
    header = _HEADER_CHARSET.search(content_type or "")
    meta = _META_CHARSET.search(body[:4096])
    for label in (header and header.group(1), meta and meta.group(1).decode("ascii", "replace")):
        codec = _codec(label)
        if codec:
            return body.decode(codec, "replace")
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        pass  # undeclared and not utf-8: the guess below decides
    best = charset_normalizer.from_bytes(body[:200_000]).best()
    return body.decode(best.encoding if best else "utf-8", "replace")


def is_html(ctype, body):
    if "html" in ctype or "xml" in ctype:
        return True
    return not ctype and body.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html"))


def is_text(ctype):
    return not ctype or ctype.startswith("text/") or ctype.endswith(("json", "javascript"))


def _inside_pre(node):
    parent = node.parent
    while parent is not None:
        if parent.tag == "pre":
            return True
        parent = parent.parent
    return False


def _spaced(ch):
    """a letter or digit of a script that puts spaces between its words;
    chinese, japanese and korean text runs on without them."""
    return ch.isalnum() and ord(ch) < 0x2E80


def _touching(node, last, first):
    """whether the inline element `node` touches a following inline element
    with no whitespace between them where letters or digits meet:
    "<a>Home</a><a>About</a>" in minified markup is two words that css keeps
    apart, not "HomeAbout". cjk never counts. `last` and `first` are each
    node's last and first character (_ends)."""
    nxt = node.next
    # lexbor names a comment "-comment" where modest said "_comment" (2026-11-24)
    while nxt is not None and nxt.is_comment_node:
        nxt = nxt.next
    if nxt is None or nxt.tag not in _INLINE_SET:
        return False
    left, right = last.get(node.mem_id, ""), first.get(nxt.mem_id, "")
    return bool(left and right) and _spaced(left) and _spaced(right)


def _ends(body):
    """the last and the first character of each node's text, by mem_id, in
    one walk from the leaves up. _touching read text(deep=True) of both
    neighbours, which made deeply nested inline tags quadratic (20,000 nested
    spans took 31 s, 2026-11-24); its characters, not its letters, decide:
    "foo.bar" across two links stays one word (2026-11-28)."""
    last, first = {}, {}
    stack = [(body, False)]
    while stack:
        node, below_done = stack.pop()
        if not below_done:
            stack.append((node, True))
            child = node.last_child
            while child is not None:
                stack.append((child, False))
                child = child.prev
        elif node.is_text_node:
            text = node.text_content or ""
            if text:
                last[node.mem_id], first[node.mem_id] = text[-1], text[0]
        else:
            child = node.last_child
            while child is not None and child.mem_id not in last:
                child = child.prev
            if child is not None:
                last[node.mem_id] = last[child.mem_id]
            child = node.child
            while child is not None and child.mem_id not in first:
                child = child.next
            if child is not None:
                first[node.mem_id] = first[child.mem_id]
    return last, first


def outermost(nodes, scope):
    """the nodes of `nodes`, all under `scope`, that no other of them holds.
    selectolax hands out a new python object per access, so nodes compare
    by mem_id; and its css_matches is true for a node that merely contains a
    match, which took every quote for a nested one. each ancestor is walked
    once: a walk per node took 51 s for 2,000 matches 20,000 levels deep."""
    # lexbor's node.css matches the node itself too: a scope that matches
    # its own selector came back, and strip() decomposed it (2026-11-24)
    unique = {n.mem_id: n for n in nodes if n.mem_id != scope.mem_id}
    # mem_id -> whether that node lies inside one of `nodes`
    inside = dict.fromkeys(unique, True)
    inside[scope.mem_id] = False
    outer = []
    for node in unique.values():
        path, parent = [], node.parent
        while parent is not None and parent.mem_id not in inside:
            path.append(parent.mem_id)
            parent = parent.parent
        held = parent is not None and inside[parent.mem_id]
        inside.update(dict.fromkeys(path, held))
        if not held:
            outer.append(node)
    return outer


def strip(scope, selector):
    """remove the elements under `scope` that match `selector`, each with
    all it holds. only the outermost are decomposed, picked before the first
    is: decomposing a match frees the matches inside it, and decomposing one
    of those again (selectolax's strip_tags does that) is a double free in
    the modest backend. two new nodes then shared one slot: text went
    missing, or the tree looped and text() grew a list without end, with the
    gil held (2026-10-20: a server at 52 gb, a <nav> inside a <nav> on
    rpcfast.com)."""
    for node in outermost(scope.css(selector), scope):
        node.decompose()


def visible_text(html, _nested=False):
    """the text a reader sees, one line per block element, without scripts,
    navigation and page chrome. <pre> blocks (code in an answer, an rfc's
    diagrams) keep their own line breaks and indentation; inline markup
    inside a word leaves the word whole."""
    tree = LexborHTMLParser(html)
    if tree.css_first("frameset") is not None:
        # a frameset document shows its frames (other documents); its own
        # text is what <noframes> holds for a reader without frames, kept by
        # the parser as raw markup
        inner = "\n".join(n.text(deep=True) for n in tree.css("noframes"))
        return visible_text(inner, True) if inner.strip() and not _nested else ""
    body = tree.body or tree.root
    if body is None:
        return ""
    strip(body, ", ".join([*_JUNK, "noframes"]))
    pres = []
    for node in [n for n in body.css("pre") if not _inside_pre(n)]:
        pres.append(node.text(deep=True, separator="", strip=False).strip("\n"))
        node.replace_with(f"{_PRE_OPEN}{len(pres) - 1}{_PRE_CLOSE}")
    # read before the pass below inserts its spaces, as text() read them
    last, first = _ends(body)
    # one pass, no separator in the text below: a block is a line of its own
    # (before and after it: "intro<div>..." is two lines, as a browser shows
    # it), every other element that is not inline (a table cell, a button,
    # an element this list does not know) stands apart by a space, and an
    # inline one only from a touching inline one. unwrapping the inline
    # elements and merging their text nodes would do the same in selectolax,
    # but its merge is quadratic: 6 s for 4,000 paragraphs (2026-11-24)
    for node in body.css("*"):
        tag = node.tag
        if tag in _INLINE_SET:
            if _touching(node, last, first):
                node.insert_after(" ")
        elif tag in _BLOCK_SET:
            node.insert_before("\n")
            node.insert_after("\n")
        else:
            node.insert_before(" ")
            node.insert_after(" ")
    lines = (" ".join(line.split()) for line in body.text(separator="").split("\n"))
    text = "\n".join(line for line in lines if line)
    # a page can write the stand-in marks itself (&#xE000;7&#xE001;): one with
    # no <pre> behind it stays as written, it raised IndexError (2026-11-24)
    return _PRE.sub(lambda m: "\n" + pres[int(m.group(1))] + "\n" if int(m.group(1)) < len(pres) else m.group(0),
                    text) if pres else text


def script_chars(html):
    """characters of script code a browser would run in the page, not data
    blocks (json-ld, a framework's json state)."""
    tree = LexborHTMLParser(html)
    return sum(len(node.text(deep=True)) for node in tree.css("script")
               if (node.attributes.get("type") or "text/javascript").lower()
               in ("text/javascript", "application/javascript", "module"))


# the characters an excerpt keeps, its closing " …" aside, of a page nothing
# usable came from (EngineStatus.raw, Page.raw_excerpt)
EXCERPT_CHARS = 300


def excerpt(text, limit=EXCERPT_CHARS):
    """the start of `text` on one line, at most `limit` characters, cut at a
    space when one is near the end and followed by " …" when cut; "" for
    blank text."""
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    head = flat[:limit]
    space = head.rfind(" ")
    return (head[:space] if space > limit * 2 // 3 else head) + " …"


def tokens(text):
    """about the tokens `text` costs a model: one per han, kana or hangul
    character, one per four characters of anything else. a budget in
    characters gave chinese, japanese and korean pages four times the room
    of english ones."""
    dense = len(_DENSE.findall(text))
    return dense + (len(text) - dense + 3) // 4


def cut(text, start, limit, budget=None):
    """where the slice of `text` from `start` ends that holds at most `limit`
    characters and, given a `budget`, costs at most that many tokens: the
    end of the text when the rest fits, else the last paragraph end in the
    slice's second half, else its last line end, else its last space, else
    the limit itself; one character at least while text remains."""
    end = min(len(text), start + limit)
    if budget is not None:
        # no text costs less than a token per four characters
        end = min(end, start + 4 * budget)
        if tokens(text[start:end]) > budget:
            low, high = start, end
            while low < high:
                mid = (low + high + 1) // 2
                if tokens(text[start:mid]) <= budget:
                    low = mid
                else:
                    high = mid - 1
            end = low
    if end >= len(text):
        return len(text)
    half = start + (end - start) // 2
    for sep in ("\n\n", "\n", " "):
        at = text.rfind(sep, half, end)
        if at > start:
            return at + len(sep)
    return max(end, start + 1)


def chars_for(text, budget):
    """about how many characters of `text` cost `budget` tokens, judged by
    its first 20,000 characters: a character budget written for english
    then gives a chinese page the same token cost, not four times it."""
    sample = text[:20000]
    return max(1, budget * len(sample) // max(1, tokens(sample)))


def tidy(text):
    """trailing spaces off each line, runs of blank lines down to one."""
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in text.splitlines())).strip("\n")


def head_meta(html):
    """title and description straight from <head>, for pages the extractor
    gave up on."""
    tree = LexborHTMLParser(html[:200_000])
    title = tree.css_first("title")
    desc = tree.css_first('meta[name="description"]') or tree.css_first('meta[property="og:description"]')
    return {
        "title": " ".join(title.text().split()) if title else "",
        "description": (desc.attributes.get("content") or "").strip() if desc else "",
    }


def human_size(n):
    """a byte count the way a person reads it: 1.2 MB, 340 KB, 812 B."""
    if n is None:
        return ""
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.0f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"
