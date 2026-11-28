"""quora: the answers its question page pushes as json."""

import asyncio
import json
import re
from urllib.parse import urlsplit

from ..text import head_meta
from .common import ApiError, _find, _html, _int, _iso, _n, data_page


_JS_PUSH = re.compile(r'\.push\(("(?:[^"\\]|\\.)*")\)')


def _quora_rich(blob):
    """the text of quora's rich text: a json document of sections of spans."""
    try:
        doc = json.loads(blob) if isinstance(blob, str) else blob
    except (ValueError, RecursionError):
        return blob if isinstance(blob, str) else ""
    if not isinstance(doc, dict):
        return str(doc)
    paragraphs = []
    for section in doc.get("sections") or []:
        text = "".join(s.get("text", "") for s in section.get("spans") or [] if isinstance(s, dict))
        if text.strip():
            # an indent of "x" raised, one of 10**9 would build 2 gb of spaces
            indent = min(max(_int(section.get("indent")) or 0, 0), 10)
            paragraphs.append(("> " if section.get("quoted") else "") + ("  " * indent) + text)
    return "\n".join(paragraphs)


def quora_answers(html, slug):
    """(question, answers) a quora question page pushes into its relay store:
    the answers to the question at `slug` (the page also carries answers to
    related questions; those are left out), each a dict."""
    question, answers, seen = "", [], set()
    for m in _JS_PUSH.finditer(html):
        try:
            data = json.loads(json.loads(m.group(1)))
        except (ValueError, RecursionError):
            continue  # a push of something that is not json data
        if not question:
            for q in _find(data, lambda d: d.get("__typename") == "Question" and isinstance(d.get("title"), str)
                           and str(d.get("slug") or "").lower() == slug.lower(), limit=1):
                question = _quora_rich(q["title"])
        for a in _find(data, lambda d: d.get("__typename") == "Answer" and isinstance(d.get("content"), str)):
            if a.get("aid") in seen or a.get("isDeleted"):
                continue
            # an answer's link is /<slug>/answer/<author> or /<slug>/answers/<id>
            # (the one answer to Which-programming-language-should-I-start-
            # learning-with, which the filter dropped, 2026-11-24)
            if not str(a.get("permaUrl") or "").lower().startswith((f"/{slug.lower()}/answer/", f"/{slug.lower()}/answers/")):
                continue
            seen.add(a.get("aid"))
            names = ((a.get("author") or {}).get("names") or [{}])[0] or {}
            answers.append({"author": " ".join(n for n in (names.get("givenName"), names.get("familyName")) if n) or "anonymous",
                            "upvotes": a.get("numUpvotes"), "views": a.get("numViews"),
                            "date": _iso((a.get("creationTime") or 0) / 1e6), "text": _quora_rich(a["content"]),
                            "url": f"https://www.quora.com{a.get('permaUrl')}"})
    return question, answers


async def quora_page(rt, url, lang):
    """a quora question and its answers from the data the page pushes into
    its relay store for its scripts (the visible page is a javascript shell
    that says "something went wrong")."""
    parts = urlsplit(url)
    host = parts.hostname or "www.quora.com"
    target = f"https://{host}{parts.path}"
    status, final, html = await _html(rt, target, lang, params={"share": "1"})
    if status != 200:
        raise ApiError(f"http {status}", status)
    slug = urlsplit(final).path.strip("/").split("/")[0]
    question, answers = await asyncio.to_thread(quora_answers, html, slug)
    if not answers:
        raise ApiError("the page carries no answers to this question (a question without answers, a login wall, "
                       "or the page changed)", 404)
    question = question or head_meta(html).get("title") or slug.replace("-", " ")
    lines = [question, ""]
    for a in answers:
        lines += [f"answer by {a['author']} ({_n(a['upvotes'])} upvotes, {_n(a['views'])} views, {a['date']}) {a['url']}",
                  a["text"], ""]
    moved = "" if urlsplit(final).path.rstrip("/") == parts.path.rstrip("/") else f"quora sent the url to {final.split('?')[0]}"
    return data_page(url, final, "\n".join(lines).strip(),
                     [f"read from the data quora's question page carries: {len(answers)} "
                      f"answer{'' if len(answers) == 1 else 's'}, as many as the page loads first", moved],
                     title=question, sitename="quora")
