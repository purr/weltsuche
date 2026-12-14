"""research's second round for a short topical query: the category its
first round's results name, asked as "best <category> <year>", "<category>
forum" and "<category> review", the query with "forum", and the category
with "experience" asked of the discussion lane, fused into the first round's
results.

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

from . import dorks
from .engines.common import hit_shows, wanted_tokens
from .search import hit_key

# shortcut: english only, as the stop list is; another language gets its forum
# and review words of the dork presets (dorks.FORUM_WORDS, dorks.REVIEW_WORDS)
# and no category. add its words and stop list when its queries need more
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
learn explained explore made home diy available work works while during after before like just
""".split())
# the words a query's head noun stops before ("nasal spray for sleep" -> spray)
_BEFORE = frozenset("for with in on to of from by without vs versus about".split())
# a category is named by this many of the first round's results at least
MIN_HITS = 3
# a category of the query's own words leaves out this many of them at least
DROP_MIN = 2
_SEGMENT = re.compile(r"\s[-–—|·:]\s|[.,;:!?()\[\]{}\"“”|·…/]")
_TOKEN = re.compile(r"[^\W_][\w'’-]*")
_STEREO = re.compile(r"^[dl]-(?=\w\w)")


def _words(text):
    """the lowercase words of `text`, a d- or l- prefix taken off: "l-threonate" is "threonate", or
    "magnesium l-threonate gummies" passed as a category new to "magnesium glycinate threonate gummies" and
    its angles left glycinate out (2026-12-01). no other letter: x-ray, e-bike and t-shirt are words."""
    return [_STEREO.sub("", t.strip("'’-")) for t in _TOKEN.findall(text.lower())]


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
    words = _head_words(query)
    return _singular(words[-1]) if words else ""


def _head_words(query):
    """the query's words up to the first preposition after a word, numbers aside."""
    words = []
    for word in _words(query):
        if word in _BEFORE and words:
            break
        words.append(word)
    return [w for w in words if not any(c.isdigit() for c in w)]


def category_phrase(query, hits):
    """the category the first round's `hits` name for `query`, in the plural
    ("peptide nasal sprays"), or "": the phrase of two or three words that
    ends in the query's head noun (head_noun, either number), holds no stop
    word and no number, and that the most of `hits` (their titles and
    snippets) name, MIN_HITS at least; a hit counts only when it names a
    word of the query before its head noun (_modifiers), when the query has
    one. first a phrase that carries a word the query lacks and keeps one of
    those words; then a phrase of the query's own words that leaves out
    DROP_MIN of them at least (the brand names of "force factor legion
    creatine gummies" give "creatine gummies"); then any phrase with a word
    the query lacks ("noise cancelling headphones" for "bose quietcomfort
    ultra headphones"). a longer one wins a tie, then one with more of the
    query's words. when the last word finds none and is an -ing word after a
    plural ("bone conduction headphones swimming"), the plural is the head
    noun asked again."""
    words = _head_words(query)
    found = _category(query, head_noun(query), hits)
    if not found and len(words) >= 2 and words[-1].endswith("ing") and words[-2] != _singular(words[-2]):
        found = _category(query, _singular(words[-2]), hits)
    return found


def _category(query, head, hits):
    """category_phrase for the head noun `head`."""
    if not head:
        return ""
    asked = [_singular(w) for w in _words(query)]
    modifiers = _modifiers(asked, head)
    # a hit counts when it names a modifier of the query: the tail of a search's pool held instant coffee
    # guides for "lions mane cordyceps mushroom coffee" and allergy sprays for "semax oxytocin nasal spray",
    # which named "instant coffees" and "nasal sprays" (2026-12-01)
    hits = [h for h in hits if not modifiers or modifiers & {_singular(w) for w in _words(f"{h.title} {h.snippet}")}]
    counts = _phrases(head, hits, set(asked))
    new = [key for key in counts if not set(key) <= set(asked)]
    # a new phrase that keeps a modifier first: "instant coffees", "monohydrate gummies" and "l-threonate
    # gummies" were kinds of the thing asked, and "mushroom coffees" its category (2026-12-01)
    kept = [key for key in new if not modifiers or modifiers & set(key)]
    own = [key for key in counts if set(key) <= set(asked) and len(asked) - len(key) >= DROP_MIN]
    for keys in (kept, own, new):
        ranked = sorted(((counts[key], len(key), len(set(key) & set(asked)), key) for key in keys
                         if counts[key] >= MIN_HITS), reverse=True)
        if ranked:
            *words, _ = ranked[0][3]
            return " ".join([*words, _plural(head)])
    return ""


def _modifiers(asked, head):
    """the words of `asked` (singular) before its head noun, stop words and
    numbers aside: "semax oxytocin nasal spray" -> {semax, oxytocin, nasal}."""
    if head not in asked:
        return set()
    before = asked[:len(asked) - asked[::-1].index(head) - 1]
    return {w for w in before if w not in STOP and not any(c.isdigit() for c in w)}


def _phrases(head, hits, asked):
    """{phrase (its words singular): the number of `hits` that name it} of
    the phrases category_phrase picks from. a place where the head noun is
    followed by another word of the query (`asked`) is passed over: in
    "bone conduction swimming headphones" swimming is no head noun."""
    counts = Counter()
    for hit in hits:
        found = set()
        for segment in _SEGMENT.split(f"{hit.title}\n{hit.snippet}"):
            words = _words(segment)
            for end, word in enumerate(words):
                if _singular(word) != head or (end + 1 < len(words) and _singular(words[end + 1]) in asked):
                    continue
                for n in (2, 3):
                    gram = words[max(0, end - n + 1):end + 1]
                    if len(gram) < n or any(w in STOP or any(c.isdigit() for c in w) for w in gram):
                        continue
                    found.add((*map(_singular, gram),))
        counts.update(found)
    return counts


def variants(query, phrase, year, lang="en"):
    """[(the query to ask, where)] for a query whose category is `phrase`,
    best first: "best <phrase> <year>", "<phrase> forum", "<phrase> review"
    and "<query> forum" go to the web ("web"), "<phrase> experience" to the
    discussion lane ("discussion"); without a category "<query> forum" and
    "<query> experience". a language other than english gets "<query>" with
    its own forum word and review word (the dork presets'; `lang` may be a
    tag: zh-TW takes the traditional ones), [] when it has neither or no
    language is known. reddit's search ranked the thread that tested ten peptide nasal
    sprays first for "peptide nasal sprays experience" and not among ten for
    "semax oxytocin nasal spray experience"; google answered "peptide nasal
    sprays forum" with eight threads of forums no engine's own query showed
    (theironden, evolutionary.org, peptidecritic) and "semax oxytocin nasal
    spray forum" with glp1forum and uk-muscle threads (2026-12-01)."""
    if not lang:
        return []
    words = ANGLE_WORDS.get(lang.split("-")[0].lower())
    if not words:
        own = [w for w in (dorks._pick(dorks.FORUM_WORDS, lang), (dorks._pick(dorks.REVIEW_WORDS, lang) or [""])[0])
               if w]
        return [(f"{query} {w}", "web") for w in own]
    best, review, experience = words
    forum = dorks.FORUM_WORDS["en"]
    if not phrase:
        return [(f"{query} {forum}", "web"), (f"{query} {experience}", "discussion")]
    return [(f"{best} {phrase} {year}", "web"), (f"{phrase} {forum}", "web"), (f"{phrase} {experience}", "discussion"),
            (f"{phrase} {review}", "web"), (f"{query} {forum}", "web")]


def _squeezed(text):
    """`text` in lowercase without spaces, hyphens, apostrophes or other marks: "GX 160" and "gx160" alike."""
    return "".join(re.findall(r"[^\W_]+", text.lower()))


# languages that join a word into a compound ("Werkstatthandbuch") or write without spaces: a docs word
# counts anywhere in the query there
_COMPOUNDING = ("de", "nl", "sv", "da", "no", "nb", "fi", "zh", "ja", "ko", "th")


def _docs_word_in(query, word, lang):
    """whether the docs `word` stands in `query`: anywhere in a compounding
    language; elsewhere as a whole word, in english with a plural s
    ("manuals", never "manually"), in another language with its last letter
    inflected ("инструкцию", "manuali")."""
    if lang in _COMPOUNDING:
        return _squeezed(word) in _squeezed(query)
    parts = re.findall(r"[^\W_]+", word.lower())
    if not parts:
        return False
    last = re.escape(parts[-1]) + "s?" if lang == "en" else re.escape(parts[-1][:-1]) + r"[^\W_]{0,3}"
    body = r"[\W_]+".join([*map(re.escape, parts[:-1]), last])
    return re.search(rf"(?<![^\W_]){body}(?![^\W_])", query.lower()) is not None


def names_document(query, lang):
    """whether `query` asks for a manual or a datasheet: a word of
    dorks.DOCS_WORDS in its language or in english (_docs_word_in)."""
    key = dorks._lang_key(lang)[1] if lang else "en"
    own = dorks._pick(dorks.DOCS_WORDS, lang) if lang and key != "en" else []
    return (any(_docs_word_in(query, w, key) for w in own)
            or any(_docs_word_in(query, w, "en") for w in dorks.DOCS_WORDS["en"]))


# reciprocal rank fusion's constant (cormack et al. 2009): a rank's share is 1 / (K + rank)
RRF_K = 60


def fuse(lists, max_results=None, k=RRF_K, query=""):
    """the hits of `lists` (each ranked, the original search's first) fused
    by reciprocal rank: a hit scores the sum of 1 / (k + rank) over the lists
    that hold it. a tie goes to the hit that shows more of `query`'s words,
    then to the order in which the lists name them, so the original list's
    hits come first. one result per search.hit_key, with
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
    # an off-topic first hit of the own list tied with an angle's reddit thread and won (penny.de, 2026-12-09)
    # a -word counted as a term put an angle's hit about what the query excludes first (review 2026-12-09)
    tokens = wanted_tokens(query)
    order = sorted(merged, key=lambda key: (-scores[key], -hit_shows(tokens, merged[key]), first[key]))
    return [merged[key] for key in order][:max_results]
