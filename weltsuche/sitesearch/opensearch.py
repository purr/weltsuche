"""opensearch descriptors, and the defensive readers of a site's json and html every part uses."""

import re
import xml.etree.ElementTree as ET
from html import unescape
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from ..engines.common import plain
from .models import Method
from .site import _host, _same_registrable

def opensearch_links(html, base):
    """the opensearch descriptors a page announces (<link rel="search"
    type="application/opensearchdescription+xml">)."""
    tree = HTMLParser(html[:600_000])
    out = []
    for link in tree.css("link"):
        a = link.attributes
        rel = (a.get("rel") or "").lower().split()
        if "search" in rel and "opensearchdescription" in (a.get("type") or "").lower() and a.get("href"):
            out.append(urljoin(base, a["href"].strip()))
    return list(dict.fromkeys(out))


def _local(tag):
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


_PROLOG_PART = re.compile(r"\s+|<\?.*?\?>|<!--.*?-->", re.S)


def has_dtd(body):
    """whether an xml document declares a doctype (and with it entities):
    looked for where one can stand, after the prolog's comments and
    processing instructions, however long they are. the first 20,000
    characters were looked at before, and a longer comment hid a doctype
    from the check (expat's own limits stopped that entity bomb, 2026-11-24)."""
    pos = 0
    while True:
        m = _PROLOG_PART.match(body, pos)
        if m is None or m.end() == pos:
            break
        pos = m.end()
    return body[pos:pos + 9].upper() == "<!DOCTYPE" or bool(re.search(r"<!ENTITY", body[pos:pos + 20000], re.I))


def parse_opensearch(text, base):
    """{"name", "encoding", "urls": [{"type", "method", "rel", "template",
    "offsets"}]} of an opensearch descriptor. a document with a doctype or
    entities is read by the html parser, never expanded."""
    out = {"name": "", "encoding": "", "urls": []}
    body = re.sub(r"^\s*<\?xml[^>]*\?>", "", (text or "").lstrip("﻿"), count=1)
    root = None
    if not has_dtd(body):
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            root = None
    if root is not None:
        elements = [(_local(el.tag), dict(el.attrib), (el.text or "").strip(),
                     [(_local(c.tag), dict(c.attrib)) for c in el]) for el in root.iter()]
    else:
        tree = HTMLParser(body)
        elements = [(node.tag.split(":")[-1].lower(), {k.lower(): v or "" for k, v in node.attributes.items()},
                     (node.text() or "").strip(), [(c.tag.split(":")[-1].lower(), dict(c.attributes)) for c in node.iter()])
                    for node in tree.root.traverse()] if tree.root is not None else []
    for tag, attrs, text_, children in elements:
        attrs = {k.rsplit("}", 1)[-1].lower(): v for k, v in attrs.items()}
        if tag == "shortname" and not out["name"]:
            out["name"] = text_
        elif tag == "inputencoding" and not out["encoding"]:
            out["encoding"] = text_
        elif tag == "url":
            template = (attrs.get("template") or "").strip()
            params = [(c.get("name"), c.get("value")) for t, c in children if t == "param" and c.get("name")]
            if params:
                template += ("&" if "?" in template else "?") + "&".join(f"{k}={v or ''}" for k, v in params)
            if not template:
                continue
            out["urls"].append({
                "type": (attrs.get("type") or "").strip().lower(),
                "method": (attrs.get("method") or "get").strip().lower(),
                "rel": (attrs.get("rel") or "results").strip().lower(),
                "template": urljoin(base, unescape(template)),
                "offsets": [_int(attrs.get("indexoffset"), 1), _int(attrs.get("pageoffset"), 1)],
            })
    return out


def _int(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


# a site's json, read defensively: an api of another version, a proxy's
# error object or a hostile server can put anything anywhere, and a reader
# that met a number where it expected a list answered "internal TypeError
# (a weltsuche bug)" (a fuzz of the readers, 2026-11-24: 87 such crashes)
def _obj(value):
    """`value` when it is a json object, else {}."""
    return value if isinstance(value, dict) else {}


def _arr(value):
    """`value` when it is a json array, else []."""
    return value if isinstance(value, list) else []


def _str(value):
    """the text of a json string or number; "" for null, true/false,
    objects and arrays."""
    if value is None or isinstance(value, (bool, dict, list)):
        return ""
    return str(value)


_BLOCK_OPEN = re.compile(r"<(script|style|template|noscript)\b", re.I | re.A)
_BLOCK_CLOSE = {name: re.compile(rf"</{name}\s*>", re.I | re.A) for name in ("script", "style", "template", "noscript")}


def _drop_scripts(html):
    """html with its script, style, template and noscript blocks as spaces,
    each found by its start tag, then its end tag; an unclosed one stays.
    the regex this replaces (<(script|...)\\b.*?</\\1\\s*>) was quadratic, and
    64 kb of "<script" held the event loop for 6 s (2026-11-25)."""
    out, i, unclosed = [], 0, set()
    while (m := _BLOCK_OPEN.search(html, i)) is not None:
        name = m.group(1).lower()
        end = None if name in unclosed else _BLOCK_CLOSE[name].search(html, m.end())
        if end is None:
            unclosed.add(name)  # no later block of this name has an end tag either
            out.append(html[i:m.end()])
            i = m.end()
            continue
        out += [html[i:m.start()], " "]
        i = end.end()
    out.append(html[i:])
    return "".join(out)


def _visible(html):
    """the text of an html fragment as a reader sees it: scripts and styles
    left out (flarum's contentHtml carries the code highlighter's loader,
    which became the snippet, 2026-11-24)."""
    return plain(_drop_scripts(_str(html)))


def opensearch_methods(osd, origin):
    """(methods, the suggestions template, notes on templates not used) of a
    parsed descriptor. templates off the site are not followed: a search
    hosted elsewhere (a google custom search) would send our traffic there."""
    methods, suggest, skipped = [], "", []
    for u in osd["urls"]:
        template, typ = u["template"], u["type"]
        if "{searchTerms" not in template:
            continue
        if not _same_registrable(template, origin):
            skipped.append(f"opensearch template on another site ({_host(template)}): not followed")
            continue
        if u["method"] != "get":
            skipped.append(f"opensearch {typ or 'html'} template uses {u['method'].upper()}: not followed")
            continue
        if "suggestions" in typ:
            if "json" in typ and not suggest:
                suggest = template
            continue
        if u["rel"] not in ("results", ""):
            continue
        extra = {"offsets": u["offsets"], "name": osd.get("name", "")}
        if "html" in typ or not typ:
            methods.append(Method("html", "opensearch", "opensearch template (html results page)", template, 40,
                                  osd.get("encoding", ""), template, extra))
        elif "rss" in typ or "atom" in typ:
            methods.append(Method("rss", "opensearch", "opensearch template (rss/atom results feed)", template, 30,
                                  osd.get("encoding", ""), "", extra))
        elif "json" in typ:
            methods.append(Method("json", "opensearch", "opensearch template (json results)", template, 30,
                                  osd.get("encoding", ""), "", extra))
    return methods, suggest, skipped
