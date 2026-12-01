"""research's second round for a short topical query: the category its
first round's results name, asked as "best <category> <year>" and
"<category> review", and the category with "experience" asked of the
discussion lane, fused into the first round's results.

the literal query of a product or supplement finds shops: "semax oxytocin
nasal spray" gave compounding pharmacies and vendor guides on every default
engine, while the reddit thread that tested ten peptide nasal sprays and the
roundup of them came only for "best peptide nasal sprays" and "peptide nasal
sprays review" (measured 2026-12-01). the first round's own titles and
snippets name that category ("peptide" 19 times on page one): pseudo-relevance
feedback finds it without a second guess of the model.
"""

import re
from collections import Counter

from .search import hit_key

# shortcut: english only, as the stop list and the angle words are; add a
# language's words and stop list when its queries need angles
ANGLE_WORDS = {"en": ("best", "review", "experience")}

# words no category is named by: function words, and the shop and generic
# words of the results pages a product query gets
STOP = frozenset("""
a an the and or of for with in on to from by at as is are be was it its this that these those your you our we
how what why which who when where vs versus without about into over under per not no more most less than
buy buying price prices pricing sale sales shop shops shopping store stores online order cheap deal deals
discount coupon shipping free official best top new review reviews rated rating guide guides amazon ebay
walmart mg ml mcg iu kg oz lb pack bottle bottles product products brand brands quality pharmacy compounding
compounded prescription research use uses using benefits dosage dose dosing side effects safety legality
learn explained explore made home diy available work works
""".split())
# the words a query's head noun stops before ("nasal spray for sleep" -> spray)
_BEFORE = frozenset("for with in on to of from by without vs versus about".split())
# a category is named by this many of the first round's results at least
MIN_HITS = 3
# a category of the query's own words leaves out this many of them at least
DROP_MIN = 2
_SEGMENT = re.compile(r"\s[-–—|·:]\s|[.,;:!?()\[\]{}\"“”|·…/]")
_TOKEN = re.compile(r"[^\W_][\w'’-]*")


def _words(text):
    return [t.strip("'’-") for t in _TOKEN.findall(text.lower())]


def _singular(word):
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "sses", "xes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _plural(word):
    if word != _singular(word):
        return word
    if word.endswith(("s", "x", "ch", "sh")):
        return word + "es"
    if word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def head_noun(query):
    """the query's head noun, singular: its last word before a preposition
    ("semax oxytocin nasal spray" -> spray), or "" for none."""
    words = []
    for word in _words(query):
        if word in _BEFORE and words:
            break
        words.append(word)
    words = [w for w in words if not any(c.isdigit() for c in w)]
    return _singular(words[-1]) if words else ""


def category_phrase(query, hits):
    """the category the first round's `hits` name for `query`, in the plural
    ("peptide nasal sprays"), or "": the phrase of two or three words that
    ends in the query's head noun (head_noun, either number), carries a word
    the query lacks, holds no stop word and no number, and that the most of
    `hits` (their titles and snippets) name, MIN_HITS at least. a longer one
    wins a tie, then one with more of the query's words. without one, a
    phrase of the query's own words that leaves out DROP_MIN of them at least
    (the brand names of "force factor legion creatine gummies" give "creatine
    gummies"): eight shop and thread results of that query named no other
    category, as research's first round sees only the search's first results
    (2026-12-01)."""
    head = head_noun(query)
    asked = [_singular(w) for w in _words(query)]
    counts = _phrases(head, hits) if head else Counter()
    new = [key for key in counts if not set(key) <= set(asked)]
    own = [key for key in counts if set(key) <= set(asked) and len(asked) - len(key) >= DROP_MIN]
    for keys in (new, own):
        ranked = sorted(((counts[key], len(key), len(set(key) & set(asked)), key) for key in keys
                         if counts[key] >= MIN_HITS), reverse=True)
        if ranked:
            *modifiers, _ = ranked[0][3]
            return " ".join([*modifiers, _plural(head)])
    return ""


def _phrases(head, hits):
    """{phrase (its words singular): the number of `hits` that name it} of
    the phrases category_phrase picks from."""
    counts = Counter()
    for hit in hits:
        found = set()
        for segment in _SEGMENT.split(f"{hit.title}\n{hit.snippet}"):
            words = _words(segment)
            for end, word in enumerate(words):
                if _singular(word) != head:
                    continue
                for n in (2, 3):
                    gram = words[max(0, end - n + 1):end + 1]
                    if len(gram) < n or any(w in STOP or any(c.isdigit() for c in w) for w in gram):
                        continue
                    found.add((*map(_singular, gram),))
        counts.update(found)
    return counts


def variants(query, phrase, year, lang="en"):
    """[(the query to ask, where)] for a query whose category is `phrase`:
    "best <phrase> <year>" and "<phrase> review" go to the web ("web"),
    "<phrase> experience" to the discussion lane ("discussion"), or
    "<query> experience" without a category; [] for a language ANGLE_WORDS
    lacks. reddit's search ranked the thread that tested ten peptide nasal
    sprays first for "peptide nasal sprays experience" and not among ten for
    "semax oxytocin nasal spray experience" (2026-12-01)."""
    words = ANGLE_WORDS.get(lang)
    if not words:
        return []
    best, review, experience = words
    if not phrase:
        return [(f"{query} {experience}", "discussion")]
    return [(f"{best} {phrase} {year}", "web"), (f"{phrase} {review}", "web"), (f"{phrase} {experience}", "discussion")]


# reciprocal rank fusion's constant (cormack et al. 2009): a rank's share is 1 / (K + rank)
RRF_K = 60


def fuse(lists, max_results=None, k=RRF_K):
    """the hits of `lists` (each ranked, the original search's first) fused
    by reciprocal rank: a hit scores the sum of 1 / (k + rank) over the lists
    that hold it, and a tie keeps the order in which the lists name them, so
    the original list's hits come first. one result per search.hit_key, with
    every engine that listed it and the longest snippet; new Hit objects,
    best first, at most `max_results`."""
    scores, merged, first = {}, {}, {}
    for hits in lists:
        seen = set()
        for rank, hit in enumerate(hits, 1):
            key = hit_key(hit)
            if key in seen:
                continue
            seen.add(key)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            entry = merged.get(key)
            if entry is None:
                merged[key] = hit.model_copy(update={"engines": list(hit.engines)})
                first[key] = len(first)
                continue
            entry.engines.extend(e for e in hit.engines if e not in entry.engines)
            if len(hit.snippet) > len(entry.snippet):
                entry.snippet = hit.snippet
    order = sorted(merged, key=lambda key: (-scores[key], first[key]))
    return [merged[key] for key in order][:max_results]
