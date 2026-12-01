"""v2ex, the chinese forum where developers show what they built, through
sov2ex, the public search engine the community runs for it (no login). a
topic's text comes as its markdown source; the snippet shows it without the
marks."""

import re

from .. import net
from .common import answer_shape, api_json, hits_of

NAME = "v2ex"
HOME = "https://www.v2ex.com/"
# a resolver that misses www.sov2ex.com asks dns.google: the system's resolver
# timed out on it after 11 s while dns.google answered in 0.5 s (2026-11-30)
net.DOH_NAMES.add("sov2ex.com")

# the markdown sov2ex gives as written (2026-11-28): images, their address
# often blanked ("![](  )"), links written "[text]( url)", bold, struck and
# starred words, inline code, and the heading, quote, list, rule and fence
# marks at a line's start. underscores stay: snake_case and __init__ are
# code far more often than emphasis there. an emphasis holds at most
# _SPAN characters: unbounded, "*a " 8,000 times took 16 s (measured 2026-11-28)
_SPAN = 300
_IMAGE = re.compile(r"!\[[^\[\]]*\]\([^()]*\)")
_LINK = re.compile(r"\[([^\[\]]*)\]\(\s*[^()\s]*\s*\)")
_RULE = re.compile(r"^[ \t]*(?:[-*_][ \t]*){3,}$", re.M)
_LINE_MARK = re.compile(r"^[ \t]*(?:#{1,6}(?=\s|$)|>+|[-*+](?=\s)|(?:```|~~~).*$)", re.M)
_BOLD = re.compile(rf"\*\*(?=\S)([^*\n]{{1,{_SPAN}}}?)(?<=\S)\*\*")
_STRUCK = re.compile(rf"~~(?=\S)([^~\n]{{1,{_SPAN}}}?)(?<=\S)~~")
_STARRED = re.compile(rf"(?<![\w*])\*(?=[^\s*])([^*\n]{{1,{_SPAN}}}?)(?<=[^\s*])\*(?![\w*])")
_CODE = re.compile(r"`([^`\n]+)`")


def unmarked(source):
    """a topic's markdown as the words it shows, on one line."""
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    text = _LINK.sub(r"\1", _IMAGE.sub(" ", text))
    text = _LINE_MARK.sub("", _RULE.sub("", text))
    for marks in (_BOLD, _STRUCK, _STARRED, _CODE):
        text = marks.sub(r"\1", text)
    return " ".join(text.split())


def to_hit(hit):
    topic = hit["_source"]
    facts = [unmarked(topic.get("content") or "")[:200], f"{topic.get('replies', 0)} replies",
             (topic.get("created") or "")[:10]]
    # the topic and its id read strictly: a hit without them linked t/None (test 2026-11-28)
    return {"title": topic.get("title") or "", "url": f"https://www.v2ex.com/t/{topic['id']}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, "https://www.sov2ex.com/api/search", query, lang="zh",
                          params={"q": query, "size": n})
    with answer_shape():
        # read strictly: an empty answer has its hits list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, data["hits"], to_hit)
