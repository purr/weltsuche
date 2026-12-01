"""pubchem, the nih's open chemistry database, through pug rest (json, no
key: 5 requests a second). pug rest looks compounds up by name, not by
free text: the whole query is tried as a name first, then its longer words
one by one ("erdafitinib FGFR3" finds erdafitinib), at most NAME_TRIES
names. a hit is one compound: cid, formula, weight, iupac name, inchikey
and smiles."""

import re
from urllib.parse import quote

from .. import net
from .common import answer_shape, decode_json, hits_of

NAME = "pubchem"
HOME = "https://pubchem.ncbi.nlm.nih.gov/"
# a name is found by its synonyms ("paracetamol" is the record titled
# Acetaminophen), so engines.run judges no decoy (review 2026-11-27)
HIDDEN_MATCHES = True
RECORDS = True
API ="https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/{}/property/{}/JSON"
_PROPS = "Title,MolecularFormula,MolecularWeight,IUPACName,CanonicalSMILES,InChIKey"
NAME_TRIES = 3
_WORD = re.compile(r"[\w,()'-]{4,}")


def names(query):
    """the names tried for a query, in order."""
    out = [" ".join(query.split())]
    out += [w for w in _WORD.findall(query) if w.lower() != out[0].lower()]
    return list(dict.fromkeys(out))[:NAME_TRIES]


def to_hit(p, name=""):
    """one compound as a hit; `name`, the name pug rest found it by, is shown
    when the title is another (a synonym, a brand)."""
    cid = p.get("CID")
    title = p.get("Title") or f"CID {cid}"
    # pubchem answers CanonicalSMILES as ConnectivitySMILES since 2025
    smiles = p.get("CanonicalSMILES") or p.get("ConnectivitySMILES") or ""
    # the merge counts a record by the words of a query it shows (search.merge, RECORDS): "paracetamol
    # overdose" sank the record titled Acetaminophen from 4th to 31st without them (review 2026-11-29)
    facts = [f"found as {name}" if name and name.casefold() != title.casefold() else "", f"CID {cid}",
             p.get("MolecularFormula") or "",
             f"{p['MolecularWeight']} g/mol" if p.get("MolecularWeight") else "", p.get("IUPACName") or "",
             f"InChIKey {p['InChIKey']}" if p.get("InChIKey") else "", f"SMILES {smiles}" if smiles else ""]
    return {"title": title, "url": f"{HOME}compound/{cid}" if cid else "",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    for i, name in enumerate(names(query)):
        resp = await http.request(NAME, "GET", API.format(quote(name, safe=""), _PROPS), lang="en", document=False,
                                  check=False, spaced=i == 0)
        if resp.status_code == 404 and "PUGREST.NotFound" in resp.text:
            # no compound by this name; the next word may be one
            continue
        net.classify(resp, query, markers=False)
        with answer_shape():
            props = (decode_json(resp, query).get("PropertyTable") or {}).get("Properties") or []
            return hits_of(NAME, props[:n], lambda p: to_hit(p, name))
    return []
