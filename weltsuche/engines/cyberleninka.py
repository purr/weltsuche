"""cyberleninka, the russian open-access library of scholarly articles,
through the json api its own search page posts to (no key; a plain post
was answered with json on 2026-11-28). a hit is an article with its
abstract, journal, year, authors and the lists its journal is on (ВАК,
Scopus); its page holds the full text."""

from .common import answer_shape, api_json, hits_of, plain

NAME = "cyberleninka"
HOME = "https://cyberleninka.ru/"
API = "https://cyberleninka.ru/api/search"
# it matches the article text, keywords and a query's russian spelling, which
# a hit does not show: 4 of 10 hits for "Kolmogorov Arnold networks" were
# titled "сети Колмогорова–Арнольда" (2026-11-30)
HIDDEN_MATCHES = True


def to_hit(a):
    names = a.get("authors") or []
    lists = ", ".join(c.get("acronym") or "" for c in a.get("catalogs") or [] if c.get("acronym"))
    facts = [" ".join(plain(a.get("annotation") or "").split())[:240], a.get("journal") or "",
             str(a.get("year") or ""), ", ".join(names[:3]) + (" et al." if len(names) > 3 else ""), lists]
    link = a.get("link") or ""
    return {"title": plain(a.get("name") or ""), "url": f"{HOME.rstrip('/')}{link}" if link.startswith("/") else "",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, lang="ru", method="POST",
                          json_body={"mode": "articles", "q": query, "size": n, "from": 0})
    with answer_shape():
        # read strictly: an answer without a match has no articles at all
        # and says found 0 (seen 2026-11-28); one that found some without
        # them is drift
        return hits_of(NAME, data["articles"] if data["found"] else [], to_hit)
