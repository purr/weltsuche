"""grep.app: exact code search across a million public github repositories,
no login. best for literal strings (a function name, an error message), not
for natural-language questions."""

from urllib.parse import quote

from selectolax.parser import HTMLParser

from .common import answer_shape, api_json, hits_of

NAME = "grepapp"
HOME = "https://grep.app/"
GITHUB = "https://github.com/"


def site(region):
    """github.com, where its hits are, for a failed search's next step: by
    HOME it named site:grep.app, a search front end with no code pages of
    its own in a web index (review 2026-10-31: bing had no grep.app page for
    asyncio.TaskGroup)."""
    return GITHUB


def code_lines(snippet):
    """the matched lines of a snippet table as "L88 code; L89 code". the code
    is syntax-highlighted token by token, so it is read without separators."""
    lines = []
    for row in HTMLParser(snippet or "").css("tr"):
        pre = row.css_first("pre")
        if pre is not None:
            lines.append(f"L{row.attributes.get('data-line', '?')} " + " ".join(pre.text(separator="").split()))
    return "; ".join(lines)


def to_hit(hit):
    repo, branch, path = hit.get("repo", ""), hit.get("branch", ""), hit.get("path", "")
    # escaped: a "#" or "?" in a path (src/C#/Foo.cs) cut the link short
    # at a fragment or a query (review 2026-10-31)
    return {"title": f"{repo}: {path}", "url": f"{GITHUB}{repo}/blob/{quote(branch)}/{quote(path)}",
            "snippet": code_lines((hit.get("content") or {}).get("snippet"))}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, "https://grep.app/api/search", query, params={"q": query, "page": 1})
    with answer_shape():
        return hits_of(NAME, ((data.get("hits") or {}).get("hits") or [])[:n], to_hit)
