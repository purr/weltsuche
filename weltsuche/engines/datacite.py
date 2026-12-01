"""datacite, the doi registry of research data: datasets, software,
theses, preprints and reports that zenodo, figshare, dryad, pangaea, arxiv
and university repositories registered, through its rest api (json:api,
no key; 500 requests in 5 minutes per address without one,
support.datacite.org "api rate limits", read 2026-11-28). crossref holds
the journals' dois, datacite these.

only the attributes a hit is made of are asked for (`fields[dois]`), yet a
dataset can list a hundred creators: three records came to 78 kb
(2026-11-28)."""

from .common import answer_shape, api_json, hits_of, plain

NAME = "datacite"
HOME = "https://datacite.org/"
API = "https://api.datacite.org/dois"
FIELDS = "doi,titles,creators,publisher,publicationYear,types,descriptions,url,version"


def _creator(c):
    """datacite's "Family, Given" as "Given Family"; an organisation as it is."""
    if c.get("givenName") and c.get("familyName"):
        return f"{c['givenName']} {c['familyName']}"
    return c.get("name") or ""


def to_hit(record):
    a = record.get("attributes") or {}
    titles = [t.get("title") for t in a.get("titles") or [] if t.get("title")]
    names = [_creator(c) for c in a.get("creators") or []]
    abstract = next((d.get("description") for d in a.get("descriptions") or []
                     if d.get("description") and d.get("descriptionType") == "Abstract"), "")
    kind = (a.get("types") or {}).get("resourceTypeGeneral") or ""
    facts = [" ".join(plain(abstract).split())[:240], kind, a.get("publisher") or "",
             str(a.get("publicationYear") or ""), ", ".join(names[:3]) + (" et al." if len(names) > 3 else ""),
             f"version {a['version']}" if a.get("version") else ""]
    doi = a.get("doi") or record.get("id") or ""
    # the landing page the doi resolves to (a zenodo or pangaea record)
    url = a.get("url") or (f"https://doi.org/{doi}" if doi else "")
    return {"title": plain(titles[0]) if titles else "", "url": url, "snippet": " · ".join(f for f in facts if f),
            "doi": doi}


async def search(http, query, lang, region, n):
    data = await api_json(http, NAME, API, query, params={"query": query, "page[size]": n, "fields[dois]": FIELDS,
                                                          "disable-facets": "true"})
    with answer_shape():
        # read strictly: an empty answer has its data list too (seen
        # 2026-11-28), so one without it is drift, not "no results"
        hits = hits_of(NAME, data["data"], to_hit)
    # zenodo registers a doi for every version of a record and one for all
    # of them: the first two hits for "glacier mass balance alps" were one
    # dataset under two dois, alike in title and snippet (2026-11-28)
    seen, once = set(), []
    for h in hits:
        if (h["title"], h["snippet"]) not in seen:
            seen.add((h["title"], h["snippet"]))
            once.append(h)
    return once
