"""dgidb, the drug-gene interaction database: drug-gene interactions
gathered from 24 interaction sources (chembl, the guide to pharmacology,
civic, oncokb, clinpgx, drugbank, the fda's pharmacogenomic labels and
more, as its api listed them on 2026-11-28), through its public graphql api
(https://dgidb.org/api/graphql, no key, no limit stated; checked
2026-11-28). one request asks for the drugs
and the genes named by the query and by each of its words ("erdafitinib
FGFR3"): a drug's hit names its genes, a gene's hit its drugs, approved
drugs first, each with the interaction type and how many sources and
papers back it. names are matched as dgidb normalises them, case aside;
brand names are not ("balversa" finds nothing, 2026-11-28)."""

from .common import ParseError, answer_shape, api_json, hits_of

NAME = "dgidb"
HOME = "https://dgidb.org/"
# an api serves no decoys: a hit names the one word of the query it was
# found by, where engines.run's decoy check wants two of a longer query's
HIDDEN_MATCHES = True
RECORDS = True
API = "https://dgidb.org/api/graphql"
DRUG_PAGE = "https://dgidb.org/drugs/"
GENE_PAGE = "https://dgidb.org/genes/"

# the names asked for: the whole query and its first words
NAMES = 4
# the interactions named in one hit
INTERACTIONS = 6

_INTERACTION = "interactionScore interactionTypes { type } publications { pmid } sources { sourceDbName }"
_QUERY = f"""
query Search($names: [String!]!) {{
  drugs(names: $names) {{ nodes {{ name conceptId approved
    interactions {{ gene {{ name longName }} {_INTERACTION} }} }} }}
  genes(names: $names) {{ nodes {{ name longName conceptId
    interactions {{ drug {{ name approved }} {_INTERACTION} }} }} }}
}}
"""


def names(query):
    """the names asked for a query: the whole query, then its words."""
    words = query.split()
    return list(dict.fromkeys([" ".join(words), *words]))[:NAMES] if words else []


def _evidence(ia):
    """an interaction's type, sources and papers: "inhibitor; 8 sources, 21 papers"."""
    types = "/".join(dict.fromkeys(t["type"] for t in ia["interactionTypes"] if t["type"]))
    sources, papers = len(ia["sources"]), len(ia["publications"])
    backing = f"{sources} source{'s' if sources != 1 else ''}" + (f", {papers} paper{'s' if papers != 1 else ''}"
                                                                   if papers else "")
    return f"{types}; {backing}" if types else backing


def _strongest(interactions, approved=lambda ia: False):
    """the interactions best backed first: approved drugs, then the most
    sources, then dgidb's score."""
    return sorted(interactions, key=lambda ia: (not approved(ia), -len(ia["sources"]), -(ia["interactionScore"] or 0)))


def drug_hit(drug):
    interactions = _strongest(drug["interactions"])
    named = "; ".join(f"{ia['gene']['name']} ({_evidence(ia)})" for ia in interactions[:INTERACTIONS])
    facts = ["drug", "approved" if drug["approved"] else "",
             f"{len(interactions)} gene{'s' if len(interactions) != 1 else ''}: {named}" if named else ""]
    return {"title": (drug["name"] or "").capitalize() or drug["conceptId"], "url": DRUG_PAGE + drug["conceptId"],
            "snippet": " · ".join(f for f in facts if f)}


def gene_hit(gene):
    interactions = _strongest(gene["interactions"], lambda ia: ia["drug"]["approved"])
    named = "; ".join(f"{(ia['drug']['name'] or '?').capitalize()}{' (approved)' if ia['drug']['approved'] else ''}: "
                      f"{_evidence(ia)}" for ia in interactions[:INTERACTIONS])
    count = f"{len(interactions)} drug{'s' if len(interactions) != 1 else ''}"
    facts = ["gene", gene["longName"] or "", f"{count}, approved first: {named}" if named else ""]
    title = gene["name"] or gene["conceptId"]
    return {"title": title, "url": GENE_PAGE + gene["conceptId"], "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    asked = names(query)
    if not asked:
        return []
    data = await api_json(http, NAME, API, query, method="POST",
                          json_body={"query": _QUERY, "variables": {"names": asked}})
    with answer_shape():
        if data.get("errors"):
            # graphql reports a query its schema refuses at http 200
            raise ParseError(f"dgidb: {str(data['errors'][0].get('message'))[:200]}")
        drugs, genes = data["data"]["drugs"]["nodes"], data["data"]["genes"]["nodes"]

    def order(kind_entity):
        # what the whole query names first, then each word's, in the query's order
        entity = kind_entity[1]
        name = str(entity.get("name") or "").casefold() if isinstance(entity, dict) else ""
        return next((i for i, a in enumerate(asked) if a.casefold() == name), len(asked))

    # sorted is stable: a drug before a gene of the same name's rank
    entities = sorted([("drug", d) for d in drugs] + [("gene", g) for g in genes], key=order)
    return hits_of(NAME, entities[:n], lambda e: drug_hit(e[1]) if e[0] == "drug" else gene_hit(e[1]))
