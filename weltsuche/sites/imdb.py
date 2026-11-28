"""imdb: its public graphql api for titles and names."""

import re
from urllib.parse import urlsplit

from ..engines.common import answer_shape
from .common import ApiError, _json, _line, _n, api_page


_IMDB_TITLE = re.compile(r"^/(?:[a-z]{2}/)?title/(tt\d{7,})")
_IMDB_NAME = re.compile(r"^/(?:[a-z]{2}/)?name/(nm\d{7,})")
IMDB_API = "https://api.graphql.imdb.com/"
_IMDB_HEADERS = {"Content-Type": "application/json", "x-imdb-client-name": "imdb-web-next-localized",
                 "Origin": "https://www.imdb.com", "Referer": "https://www.imdb.com/"}
_IMDB_TITLE_QUERY = """query ($id: ID!) { title(id: $id) {
  titleText { text } originalTitleText { text } titleType { text } releaseYear { year endYear }
  runtime { seconds } certificate { rating } ratingsSummary { aggregateRating voteCount }
  metacritic { metascore { score } } plot { plotText { plainText } } genres { genres { text } }
  countriesOfOrigin { countries { text } } spokenLanguages { spokenLanguages { text } }
  directors: credits(first: 5, filter: { categories: ["director"] }) { edges { node { name { nameText { text } } } } }
  writers: credits(first: 5, filter: { categories: ["writer"] }) { edges { node { name { nameText { text } } } } }
  cast: credits(first: 15, filter: { categories: ["actor", "actress"] }) { edges { node { name { nameText { text } }
    ... on Cast { characters { name } } } } } } }"""
_IMDB_NAME_QUERY = """query ($id: ID!) { name(id: $id) {
  nameText { text } bio { text { plainText } } primaryProfessions { category { text } }
  knownFor(first: 8) { edges { node { title { id titleText { text } releaseYear { year } } } } } } }"""


def _imdb_names(credits):
    out = []
    for edge in (credits or {}).get("edges") or []:
        node = edge.get("node") or {}
        name = ((node.get("name") or {}).get("nameText") or {}).get("text") or ""
        roles = ", ".join(c.get("name", "") for c in node.get("characters") or [] if isinstance(c, dict))
        out.append(f"{name} ({roles})" if roles else name)
    return [n for n in out if n]


# an answer of another shape than the api documents is the route's ApiError
# (tests/test_fuzz.py, 2026-11-25)
@answer_shape(ApiError)
def imdb_title_text(t):
    """the text of an imdb title from its graphql answer."""
    year = t.get("releaseYear") or {}
    years = f"{year.get('year') or ''}" + (f"–{year['endYear']}" if year.get("endYear") else "")
    rating = t.get("ratingsSummary") or {}
    runtime = (t.get("runtime") or {}).get("seconds")
    facts = [(t.get("titleType") or {}).get("text") or "", years, f"{runtime // 60} min" if runtime else "",
             (t.get("certificate") or {}).get("rating") or "",
             f"imdb {rating['aggregateRating']}/10 ({_n(rating.get('voteCount'))} votes)" if rating.get("aggregateRating") else "",
             f"metascore {((t.get('metacritic') or {}).get('metascore') or {}).get('score')}" if (t.get("metacritic") or {}).get("metascore") else ""]
    original = (t.get("originalTitleText") or {}).get("text")
    title = (t.get("titleText") or {}).get("text") or ""
    lines = [title + (f" ({original})" if original and original != title else ""), " · ".join(f for f in facts if f)]
    genres = [g.get("text") for g in ((t.get("genres") or {}).get("genres") or []) if isinstance(g, dict) and g.get("text")]
    countries = [c.get("text") for c in ((t.get("countriesOfOrigin") or {}).get("countries") or [])
                 if isinstance(c, dict) and c.get("text")]
    languages = [s.get("text") for s in ((t.get("spokenLanguages") or {}).get("spokenLanguages") or [])
                 if isinstance(s, dict) and s.get("text")]
    for label, items in (("genres", genres), ("countries", countries), ("languages", languages),
                         ("directors", _imdb_names(t.get("directors"))), ("writers", _imdb_names(t.get("writers"))),
                         ("cast", _imdb_names(t.get("cast")))):
        if items:
            lines.append(f"{label}: {', '.join(items)}")
    plot = ((t.get("plot") or {}).get("plotText") or {}).get("plainText")
    if plot:
        lines += ["", plot]
    return title, "\n".join(lines)


# an answer of another shape than the api documents is the route's ApiError
# (tests/test_fuzz.py, 2026-11-25)
@answer_shape(ApiError)
def imdb_name_text(n):
    name = (n.get("nameText") or {}).get("text") or ""
    # imdb sends null for a missing category, node, title or year: each raised
    # AttributeError or printed "None" (review 2026-11-25)
    lines = [name, ", ".join((p.get("category") or {}).get("text") or "" for p in n.get("primaryProfessions") or []
                             if isinstance(p, dict))]
    known = []
    for edge in ((n.get("knownFor") or {}).get("edges") or []):
        title = ((edge.get("node") or {}).get("title") or {}) if isinstance(edge, dict) else {}
        if not title.get("id"):
            continue
        known.append(f"{(title.get('titleText') or {}).get('text') or ''} ({(title.get('releaseYear') or {}).get('year') or ''}) "
                     f"https://www.imdb.com/title/{title.get('id')}/")
    if known:
        lines += ["known for:"] + [f"- {k}" for k in known]
    bio = ((n.get("bio") or {}).get("text") or {}).get("plainText")
    if bio:
        lines += ["", bio]
    return name, "\n".join(line for line in lines if line)


async def imdb_page(rt, url, lang):
    """an imdb title or person through imdb's public graphql api, the one its
    own pages load from (the pages themselves sit behind aws waf)."""
    path = urlsplit(url).path
    title_id = _IMDB_TITLE.match(path)
    name_id = None if title_id else _IMDB_NAME.match(path)
    query, key, ident = (_IMDB_TITLE_QUERY, "title", title_id.group(1)) if title_id else (_IMDB_NAME_QUERY, "name", name_id.group(1))
    data = await _json(rt, IMDB_API, method="POST", json_body={"query": query, "variables": {"id": ident}},
                       headers=_IMDB_HEADERS)
    item = (data.get("data") or {}).get(key)
    if not item:
        said = "; ".join(_line(e.get("message")) for e in data.get("errors") or [] if isinstance(e, dict))[:300]
        raise ApiError(f"imdb has no {key} {ident}" + (f" ({said})" if said else ""), 404)
    title, text = (imdb_title_text if key == "title" else imdb_name_text)(item)
    return api_page(url, f"{IMDB_API} ({key} {ident})", text, ["read through imdb's public graphql api"],
                    title=title, sitename="imdb")
