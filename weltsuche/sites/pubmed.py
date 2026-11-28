"""pubmed: ncbi's e-utilities for the citation and abstract."""

import re
from urllib.parse import urlsplit

from .common import _text, api_page


_PUBMED_ID = re.compile(r"^/(\d+)/?$")


async def pubmed_abstract(rt, url, lang):
    """a pubmed record as text through ncbi's e-utilities: citation, title,
    authors, abstract."""
    pmid = _PUBMED_ID.match(urlsplit(url).path).group(1)
    api = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    text = (await _text(rt, api, {"db": "pubmed", "id": pmid, "rettype": "abstract", "retmode": "text"})).strip()
    # the record opens with its citation, then the title, each a paragraph
    paragraphs = [" ".join(p.split()) for p in text.split("\n\n")]
    return api_page(url, f"{api}?db=pubmed&id={pmid}&rettype=abstract", text,
                    ["read through ncbi's e-utilities: the citation and abstract, not the full paper"],
                    title=paragraphs[1] if len(paragraphs) > 1 else "", sitename="pubmed")
