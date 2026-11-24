"""openalex, the open catalogue of scholarly works: 250 million papers,
books and datasets from every field and language, with citation counts and
open-access links. json api, no login."""

from .common import api_json

NAME = "openalex"
HOME = "https://openalex.org/"
API = "https://api.openalex.org/works"


def abstract(inverted):
    """openalex ships abstracts as {word: [positions]}; back to text."""
    if not isinstance(inverted, dict):
        return ""
    words = {}
    for word, positions in inverted.items():
        for p in positions or []:
            words[p] = word
    return " ".join(words[i] for i in sorted(words))


def to_hit(w):
    loc = w.get("primary_location") or {}
    oa = (w.get("open_access") or {}).get("oa_url")
    url = oa or w.get("doi") or loc.get("landing_page_url") or w.get("id") or ""
    authors = [(a.get("author") or {}).get("display_name") or "" for a in w.get("authorships") or []]
    venue = (loc.get("source") or {}).get("display_name") or ""
    facts = [abstract(w.get("abstract_inverted_index"))[:240], str(w.get("publication_year") or ""),
             ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""), venue,
             f"{w.get('cited_by_count', 0)} citations", "open access" if oa else ""]
    return {"title": w.get("display_name") or w.get("title") or "", "url": url,
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, params={"search": query, "per-page": n})
    return [to_hit(w) for w in data.get("results") or []]
