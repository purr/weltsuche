"""fan a query out to several engines, merge and rank what comes back."""

import asyncio
import contextlib
import contextvars
import difflib
import functools
import logging
import re
import unicodedata
import weakref
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import dorks as dorks_mod
from . import browser, engines, net, nextcalls, searxng
from .engines.common import hit_shows, plain, query_tokens, tokens_shown, wanted_tokens, word_count
from .models import MAX_QUERIES, EngineStatus, SearchReply, bare_doi

log = logging.getLogger("weltsuche.search")

# a query key that is one of these or starts with one and "_" (spm_id_from, _ga_ABC), never _gallery
_TRACKING = ("utm", "fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "_ga", "ref_src", "spm", "srsltid")

# host labels that only pick a variant of the same page (www., the mobile
# site). dropped anywhere left of the registrable name, so post.m.smzdm.com
# and post.smzdm.com, which both engines listed for one article, merge.
_VARIANT_LABELS = ("www", "m", "mobile")

# binary documents drop their blank keys (cache busters): one research call
# read x.pdf and x.pdf?s as two pages. a key with a value can pick a model.
_STATIC_FILES = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".rtf",
                 ".epub", ".djvu", ".zip", ".7z", ".rar", ".jpg", ".jpeg", ".png", ".gif", ".webp")

# one upstream vote even when its results arrive through different engines or a browser
SERVES_INDEX_OF = {"startpage": "google", "ecosia": "google", "duckduckgo": "bing", "yahoo": "bing"}


def index_of(name):
    engine = name.removeprefix("browser:")
    return SERVES_INDEX_OF.get(engine, engine)


# a private searxng repeats google's and bing's hits: as its own index it gave every hit it repeated the bonus
REPEATS_INDEXES = frozenset({"searxng_local"})


def _agreed_score(votes):
    """one result's score from its best vote per index (`votes`): their sum
    with the bonus for each independent index past the first. a vote of
    REPEATS_INDEXES counts as the best other index's, or alone."""
    own = {index: score for index, score in votes.items() if index not in REPEATS_INDEXES}
    repeated = max((score for index, score in votes.items() if index in REPEATS_INDEXES), default=0.0)
    if own:
        top = max(own, key=own.get)
        own[top] = max(own[top], repeated)
    else:
        own = {"": repeated}
    return sum(own.values()) * (1.0 + 0.5 * (len(own) - 1))


# every search of a call at once: each engine keeps its own queue and gap
# whatever the number of searches, and three at a time left the last of
# research's eight searches "not started" within its 45 s (2026-11-30)
SEARCH_MANY_CONCURRENCY = MAX_QUERIES

# the time a tool's reply takes to build: its work stops this much before
# config.py's CALL_DEADLINE_S (server, sitesearch, projects share it)
CALL_REPLY_S = 5.0


def call_work_s(config):
    """the seconds a tool's own work may take: CALL_DEADLINE_S less CALL_REPLY_S."""
    return float(config.CALL_DEADLINE_S) - CALL_REPLY_S


# what a tool call has finished so far, for the server to answer with when it
# cuts the call at its deadline: a cut answered with an error alone and lost
# the searches the call had done (2026-12-01)
_PARTIAL = contextvars.ContextVar("weltsuche_partial", default=None)


@contextlib.contextmanager
def partial_scope():
    """the dict a tool call's finished parts go into (keep_partial)."""
    held = {}
    token = _PARTIAL.set(held)
    try:
        yield held
    finally:
        _PARTIAL.reset(token)


def keep_partial(**parts):
    """keep finished parts of the running call, when the server asked for them."""
    held = _PARTIAL.get()
    if held is not None:
        held.update(parts)
# a search_many call ends within this many SEARCH_ENGINE_DEADLINE_S, and a
# search with less than SEARCH_START_MIN_S left of it is not started
SEARCH_MANY_WAVES = 2
SEARCH_START_MIN_S = 10

# site engines asked by one search: each is a site: query on a carrier that
# also serves plain searches, and one batch of forum searches rested all
# three carriers (2026-10-30)
SITE_ENGINES_PER_SEARCH = 3

# runs of one engine running or waiting in this process, 2 x the 8 queries
# one call may carry: past it a new run is refused at once, since runs that
# outlive their deadline (below) would otherwise pile up behind its spacing
ENGINE_QUEUED = 16
# beyond that, one batch of lookups may still hit the local cache
CACHE_LOOKUP_S = 0.25

# the steps SEARCH_ESCALATION can name, in their default order: what a web
# search does when every web engine it asked failed, or every engine of the
# global index did while others answered (_escalation). each is begun only
# with its STEP_MIN_S left of the search's SEARCH_ENGINE_DEADLINE_S, and ends
# ESCALATION_MARGIN_S before it
ESCALATION = ("browser", "deep", "searxng")
STEP_MIN_S = {"deep": SEARCH_START_MIN_S, "browser": engines.BROWSER_MIN_S, "searxng": searxng.MIN_LEFT_S}
ESCALATION_MARGIN_S = 2

# how often a search looks at its engines' runs while it waits for them
# (_await_runs): the grace for runs still queued starts within this
RUN_POLL_S = 0.25

# after the fast cut the discussion lane gets this long, not its whole engine
# limit: a slow redlib held every default search up to SEARCH_ENGINE_DEADLINE_S
LANE_GRACE_S = 3.0

# engine runs going on now, by (id(runtime), engine, lang, region, n, query,
# params), with "cache" appended for a cache-only lookup. a run past
# SEARCH_ENGINE_DEADLINE_S is shielded, not cancelled:
# wait_for cancelled it and its answer was lost, so the same search asked
# again started from nothing (2026-10-30). it lands in engines.run's cache,
# and the same run asked meanwhile joins it. Runtime.close cancels its own.
_INFLIGHT = {}
# the net.Progress of each run in _INFLIGHT (task -> progress): whether it
# still waits for its turn (search's grace) or was sent
_PROGRESS = weakref.WeakKeyDictionary()


def normalize_url(url):
    """the same page under two spellings is one hit."""
    try:
        p = urlsplit(url)
    except ValueError:
        return url
    labels = p.netloc.lower().split(".")
    if p.hostname and "@" not in p.netloc and any(label in _VARIANT_LABELS for label in labels[:-2]):
        # m.co.uk and m.github.io are registrable names in their own right.
        prefix = p.hostname.rstrip(".").count(".") - browser.site_of(url, strict=True).count(".")
        labels[:prefix] = [label for label in labels[:prefix] if label not in _VARIANT_LABELS]
    host = ".".join(labels)
    # the sites package imports fetch, which imports this module: imported on first use
    from .sites.stack_exchange import stackexchange_target
    question = stackexchange_target(url)
    if question:
        # a question with its slug, without it and as /q/<id> is one page: the
        # stackexchange engine and duckduckgo listed one question both ways, and
        # research read it twice (eval case dev-so-err-0308010c, 2026-11-28)
        return f"{host}/questions/{question[1]}"
    path = p.path.rstrip("/") or "/"
    # even a PDF's query can choose a model, language or version
    static = path.lower().endswith(_STATIC_FILES)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not _tracking(k) and not (static and not v)]
    return host + path + ("?" + urlencode(sorted(query)) if query else "")


def _tracking(key):
    """whether query key `key` only tracks the click (_TRACKING)."""
    key = key.lower()
    # matched by family: an exact match let spm_id_from and _ga_ABC split one page in two
    return any(key == name or key.startswith(name + "_") for name in _TRACKING)


def pick_engines(config, lang, engines_arg):
    """the engines of one search: the caller's names, where a set name
    (ENGINE_SETS) stands for its engines in `lang`; without names, the
    language's defaults. order kept, repeats dropped."""
    out = []
    for given in engines_arg or []:
        name = (given or "").strip().lower()
        members = None if name == "searxng_local" else config.ENGINE_SETS.get(name)
        for engine in (members.get(lang) or members["*"]) if members is not None else [name]:
            if engine and engine not in out:
                out.append(engine)
    # no names, or only empty ones: the language's defaults
    return out or list(config.ENGINES_BY_LANG.get(lang) or config.ENGINES_BY_LANG["*"])


# language names a model passes for `lang` as readily as codes, english and
# native, and the country codes it mistakes for language codes ("jp"), each
# to the tag parse_lang reads. 'chinese' cut to three letters was 'chi'.
# norwegian is nb, the code REGION_BY_LANG and startpage know
LANGUAGE_NAMES = {
    "english": "en", "chinese": "zh", "mandarin": "zh", "中文": "zh", "汉语": "zh", "simplified chinese": "zh-cn",
    "traditional chinese": "zh-tw", "繁體中文": "zh-tw", "cantonese": "zh-hk", "japanese": "ja", "日本語": "ja",
    "korean": "ko", "한국어": "ko", "russian": "ru", "русский": "ru", "ukrainian": "uk", "українська": "uk",
    "german": "de", "deutsch": "de", "french": "fr", "français": "fr", "francais": "fr", "spanish": "es",
    "español": "es", "espanol": "es", "portuguese": "pt", "português": "pt", "portugues": "pt",
    "brazilian portuguese": "pt-br", "italian": "it", "italiano": "it", "dutch": "nl", "nederlands": "nl",
    "polish": "pl", "polski": "pl", "turkish": "tr", "türkçe": "tr", "czech": "cs", "čeština": "cs",
    "swedish": "sv", "svenska": "sv", "danish": "da", "dansk": "da", "norwegian": "nb", "norsk": "nb",
    "finnish": "fi", "suomi": "fi", "hungarian": "hu", "magyar": "hu", "greek": "el", "ελληνικά": "el",
    "hebrew": "he", "עברית": "he", "arabic": "ar", "العربية": "ar", "persian": "fa", "farsi": "fa",
    "فارسی": "fa", "hindi": "hi", "हिन्दी": "hi", "thai": "th", "ไทย": "th", "vietnamese": "vi",
    "tiếng việt": "vi", "indonesian": "id", "bahasa indonesia": "id",
    "jp": "ja", "cn": "zh", "kr": "ko", "tw": "zh-tw", "hk": "zh-hk", "gr": "el", "ua": "uk", "cz": "cs",
    "il": "he", "br": "pt-br", "dk": "da",
}

# the language a query's script gives away, checked in this order: kana
# before han, since japanese writes both; at least two letters of the script,
# so a symbol (π, μ) in an english query does not make it greek
_SCRIPTS = (
    ("ja", re.compile("[぀-ヿ]")),
    ("ko", re.compile("[ᄀ-ᇿ㄰-㆏가-힯]")),
    ("zh", re.compile("[㐀-䶿一-鿿豈-﫿]")),
    ("ru", re.compile("[Ѐ-ӿ]")),
    ("he", re.compile("[֐-׿]")),
    ("ar", re.compile("[؀-ۿ]")),
    ("el", re.compile("[Ͱ-Ͽ]")),
    ("th", re.compile("[฀-๿]")),
)


def lang_code(lang):
    """`lang` as a tag parse_lang reads: a language name ("chinese",
    "deutsch") or a country code taken for a language ("jp") becomes its
    code; anything else is passed on as given."""
    text = (lang or "").strip()
    return LANGUAGE_NAMES.get(text.lower(), text)


def script_lang(query):
    """the language a query's script gives away, or "" for latin and other
    scripts. any cyrillic reads as ru and arabic script as ar: the reply's
    note names the guess so a caller can correct it."""
    return next((lang for lang, script in _SCRIPTS if len(script.findall(query)) >= 2), "")


def parse_lang(config, lang, region):
    """(lang, region) from what the caller passed. a tag like "zh-TW",
    "zh-Hant-HK" or "pt_BR" gives both: the language, and the region when
    none was passed, so traditional-chinese sources are not searched from
    mainland china; "zh-Hant" alone means taiwan. three-letter languages
    ("fil", "haw") stay whole: cut to two letters they named another
    language. a language REGION_BY_LANG does not know, or a region that is
    no country code ("all"), gives no region (""), which the engines read as
    "any country"."""
    subtags = (lang or config.DEFAULT_LANG).strip().lower().replace("_", "-").split("-")
    # letters only: the code reaches Accept-Language, wikipedia's host and
    # google's user agent, and 'e\nx' went into them as it was (review 2026-10-30)
    code = re.sub(r"[^a-z]", "", subtags[0])[:3] or config.DEFAULT_LANG
    if not region:
        region = next((s for s in subtags[1:] if len(s) == 2 and s.isalpha()), "")
        if not region and "hant" in subtags[1:]:
            region = "tw"
    region = (region or config.REGION_BY_LANG.get(code) or "").strip().lower()
    return code, region if len(region) == 2 and region.isalpha() else ""


def _doi(hit):
    """the hit's doi: its own, or the one its doi.org address names."""
    return hit.doi or bare_doi(hit.url)


def _key(doi, url):
    return f"doi:{doi}" if doi else normalize_url(url)


def hit_key(hit):
    """what one result is counted as across searches, and in the merge
    first: its doi (_doi), so a paper that pubmed, europe pmc, crossref and
    semantic scholar list at four addresses is one result; else its address
    (normalize_url). the merge also counts a paper's hits by their title
    (merge)."""
    return _key(_doi(hit), hit.url)


# the fewest words of a title that joins one paper's hits (paper_title):
# "Introduction", "Editorial" and "Book review" head many papers
TITLE_MIN_WORDS = 6
# arxiv's doi of a preprint, beside the doi of record of the paper it became:
# dblp and openalex listed "Demystifying Oversmoothing in Attention-Based Graph
# Neural Networks" under 10.48550/arxiv.2305.16102 and under its proceedings'
# 10.52202/075280-1524 (2026-11-29)
ARXIV_DOI = "10.48550/arxiv."
# the least a record that shows none of a query's tokens counts for (merge),
# as a share of them: the records of a query none shows (one in cjk) keep
# their engines' order
RECORD_FLOOR = 0.1


def paper_title(title):
    """`title` as the merge compares papers by it, or "" under
    TITLE_MIN_WORDS words: tags and html entities decoded (plain), nfkc,
    case folded, invisible marks out, punctuation and symbols as blank
    space."""
    text = unicodedata.normalize("NFKC", plain(title) if "<" in title or "&" in title else title).casefold()
    # a format character (a zero-width mark, a soft hyphen) sits inside a word
    text = "".join("" if (kind := unicodedata.category(ch)) == "Cf" else ch if kind[0] in "LMN" else " "
                   for ch in text)
    words = " ".join(text.split())
    return words if word_count(words) >= TITLE_MIN_WORDS else ""


# a paper engine's year among the facts its snippet joins by " · ": a year alone (dblp, europe pmc), or a date
# that starts with one (openalex's 2020-03-18, crossref's 2013-11, pubmed's 2019 Mar-Apr)
# "1834 citations" is a count, not a year (review 2026-12-01)
_YEAR_FACT = re.compile(r"((?:1[5-9]|20)\d\d)(?! citation)(?:[- ][\w ,./-]{0,16})?")


def paper_year(hit):
    """the year a paper engine's `hit` gives as one of its snippet's facts,
    None when none is one."""
    for fact in hit.snippet.split(" · "):
        if found := _YEAR_FACT.fullmatch(fact.strip()):
            return int(found.group(1))
    return None


def _years_agree(year, years):
    """whether a hit of `year` can be the paper of a title whose hits with a
    doi give `years`: within one of any (a preprint, its journal issue), or
    either unknown."""
    return year is None or not years or any(abs(year - y) <= 1 for y in years)


def _titles(listed):
    """(paper_title -> the doi its hits carry, "" for none, None for two dois
    of record; arxiv doi -> the one doi of record of its title; paper_title
    -> the years its hits with a doi give, paper_year) over `listed`,
    [(engine, [(hit, doi, paper_title)])]. crossref holds Cell Reports' paper
    10.1016/j.celrep.2013.10.007 and its erratum 10.1016/j.celrep.2013.11.036
    under one title (read 2026-11-29): a hit without a doi may be either."""
    found, dated = {}, {}
    for _, rows in listed:
        for hit, doi, title in rows:
            if title:
                found.setdefault(title, set()).update([doi] if doi else [])
                if doi and (year := paper_year(hit)) is not None:
                    dated.setdefault(title, set()).add(year)
    of_title, moved = {}, {}
    for title, dois in found.items():
        records = {d for d in dois if not d.startswith(ARXIV_DOI)}
        named = records or dois
        if len(named) == 1:
            of_title[title] = next(iter(named))
        else:
            of_title[title] = None if named else ""
        if len(records) == 1:
            moved.update(dict.fromkeys(dois - records, next(iter(records))))
    return of_title, moved, dated


def title_keys(lists, papers):
    """{id(hit): "title:<paper_title>"} of the merged hits in `lists` (one
    list a search) that the merge's title rule (_titles) would join across
    them: a hit an engine of `papers` listed, of a title no two dois of
    record carry; one without a doi only when its year agrees with theirs
    (_years_agree). none of a title one list holds twice: its merge kept
    those apart."""
    listed = [("", [(h, _doi(h), paper_title(h.title) if papers & set(h.engines) else "") for h in hits])
              for hits in lists]
    of_title, _, dated = _titles(listed)
    keys = {}
    for _, rows in listed:
        seen = [title for _, _, title in rows if title]
        for hit, doi, title in rows:
            if (title and seen.count(title) == 1 and of_title[title] is not None
                    and (doi or not of_title[title] or _years_agree(paper_year(hit), dated.get(title, ())))):
                keys[id(hit)] = f"title:{title}"
    return keys


def merge(per_engine, max_results, weights=None, query="", papers=(), *, early=()):
    """per_engine: list of (engine_name, [Hit]). reciprocal-rank fusion with a
    bonus for agreement between independent indexes. Only the strongest
    weighted vote from each upstream counts, retaining all engine names.
    the hits of one hit_key are one result, and so is a hit without a doi at
    the address of one with a doi. so are the hits of one paper_title of the
    engines in `papers` (_titles): one without a doi takes the doi the others
    carry when its year agrees with theirs (_years_agree), or joins those
    that carry none; a title two dois of record carry joins none, nor does an
    engine's second hit of a title, unless the engine's hits of it before
    were its preprint (an arxiv doi); an arxiv doi is the one doi of record
    of its title. for a `query` of two tokens or more
    (query_tokens), a hit of an engine whose hits are records (RECORDS)
    counts by the share of them it shows (tokens_shown), at least
    RECORD_FLOOR. a tie goes to the hit that shows more of the query
    (hit_shows). a result names every engine that listed it and keeps the
    title and url of its best-ranked entry, the longest snippet and the doi.
    returns new Hit objects, best first."""
    weights = weights or {}
    # merged by address before the doi was a key, and still: a web engine's
    # hit on a pubmed page is the paper pubmed lists there with its doi
    dois = {normalize_url(h.url): doi for _, hits in per_engine for h in hits if (doi := _doi(h))}
    listed = [(name, [(h, _doi(h) or dois.get(normalize_url(h.url), ""), paper_title(h.title) if name in papers else "")
                      for h in hits]) for name, hits in per_engine]
    of_title, moved, dated = _titles(listed)
    # a -word counted as a term put the hits about what the query excludes first in a tie (review 2026-12-09)
    tokens = wanted_tokens(query)
    merged, scores, best = {}, {}, {}
    # (engine, paper_title) of the hits read so far -> whether each carried an
    # arxiv doi: one engine's two hits of a title may be two papers, and under
    # one key the second goes unlisted
    titled = {}
    for name, rows in listed:
        weight = weights.get(name, 1.0)
        # a record api matches fields its hits do not show, and its first
        # records led a question in words: openfda's Mekinist, ema's Quintanrix
        # and uniprot's Complement C3 for "type 2 diabetes first line
        # treatment" (benchmark of 2026-11-28)
        records = len(tokens) >= 2 and _is_record(name)
        scored = set()
        late = early and name not in early
        for rank, (hit, own, title) in enumerate(rows):
            # Skip unqualified late votes without renumbering the provider's other hits.
            if late and not _relevant_link(hit, tokens):
                continue
            doi = moved.get(own, own)
            key = _key(doi, hit.url)
            # an engine that listed a title's preprint lists its proceedings copy beside it: openalex's arxiv and
            # neurips copies of Scattering GCN stayed two results (cached 2026-11-29, fixed 2026-11-30)
            if title and not doi and titled.get((name, title), True):
                # one paper at arxiv's, dblp's and its doi's addresses was
                # three results (benchmark of 2026-11-28)
                joined = of_title[title]
                # a generic title's only doi can be another paper's or an erratum's: the years tell them apart
                # (review 2026-11-29, fixed 2026-11-30)
                if joined and _years_agree(paper_year(hit), dated.get(title, ())):
                    doi, key = joined, _key(joined, hit.url)
                elif joined == "":
                    key = f"title:{title}"
            if title:
                titled[(name, title)] = titled.get((name, title), True) and own.startswith(ARXIV_DOI)
            if key in scored:
                # one engine listing a page twice (www. and bare, a tracking
                # query) scored it twice and outranked pages two engines agreed on (review 2026-11-25)
                continue
            scored.add(key)
            score = weight / (rank + 1)
            if records:
                score *= max(RECORD_FLOOR, tokens_shown(tokens, f"{hit.title} {hit.snippet}".lower()) / len(tokens))
            entry = merged.get(key)
            if entry is None:
                entry = merged[key] = hit.model_copy(update={"engines": [], "doi": doi})
                scores[key], best[key] = {}, score
            elif score > best[key]:
                # a doi joins different addresses: the one shown is where the
                # paper ranked best, not where the first engine listed it
                best[key] = score
                entry.url, entry.title = hit.url, hit.title or entry.title
            index = index_of(hit._carrier or name)
            scores[key][index] = max(score, scores[key].get(index, 0.0))
            if name not in entry.engines:
                entry.engines.append(name)
            if len(hit.snippet) > len(entry.snippet):
                entry.snippet = hit.snippet
            if not entry.title and hit.title:
                entry.title = hit.title
    # a tie (each engine's own first hit scores the same) goes to the hit that shows more of the query: it went
    # to whichever engine came first in the list, an off-topic one too (penny.de, 2026-12-09)
    order = sorted(merged, key=lambda k: (_agreed_score(scores[k]), hit_shows(tokens, merged[k])), reverse=True)
    return [merged[k] for k in order[:max_results]]


# a reply of up to 100 results (models.MAX_RESULTS_CAP) keeps the snippets of
# its first SNIPPETS_FULL whole and cuts the rest to SNIPPET_SHORT_CHARS, so a
# deep pool stays a reply a model reads
SNIPPETS_FULL = 30
SNIPPET_SHORT_CHARS = 160


def _shortened(hits):
    """the summary's note when `hits` past SNIPPETS_FULL had their snippets cut, else ""."""
    cut = [h for h in hits[SNIPPETS_FULL:] if len(h.snippet) > SNIPPET_SHORT_CHARS]
    for h in cut:
        h.snippet = h.snippet[:SNIPPET_SHORT_CHARS - 3] + "..."
    return (f"snippets past the {SNIPPETS_FULL}th result cut to {SNIPPET_SHORT_CHARS} characters" if cut else "")


# a search's first max_results keep at least this many discussions when its
# discussion lane (DISCUSSION_ENGINES) found any: for "semax oxytocin nasal
# spray" the default engines gave shops and vendor guides, and the reddit
# thread that tested ten such sprays came 4th on reddit's own search and in
# none of their first ten (2026-12-01). a quota, not a boost of every thread
DISCUSSION_QUOTA = 2
# and at least this share of a longer cut: two of a hundred results buried the forum threads
DISCUSSION_SHARE = 0.25


@functools.cache
def _forum_hosts():
    """the hosts of forums and q&a sites the dork presets know, any page of
    them a discussion. read on first use: dorks imports this module, and
    importing dorks first left this one reading its half-loaded tables."""
    return sorted({h for table in (dorks_mod.FORUMS, dorks_mod.DISCUSSIONS) for hosts in table.values()
                   for h in hosts} - {"reddit.com", "news.ycombinator.com"})


# a forum thread's address: phpbb, vbulletin, xenforo, discourse, and a page below a forum's own folder
# (/forum/forum/medications/..., the forum angle's hits on google, 2026-12-01); a forum's index is none
_THREAD_PATH = re.compile(r"/(?:viewtopic\.php|showthread\.php|threads?/|forums?/[^/?#]+/|t/[^/]+/\d+)", re.I)
# a forum's own host: forum.slowtwitch.com, forums.tomsguide.com, community.peptidecritic.com (nodebb's
# /topic/489/...); a news site's /topic/ pages are none
_FORUM_HOST = re.compile(r"^(?:forums?|community|board|bbs|discuss)\.", re.I)


def discussion_url(url):
    """whether `url` is a thread or a question: a reddit post, a hacker news
    item, a stack exchange question, a page of a forum or q&a site of the
    dork presets (dorks.FORUMS, dorks.DISCUSSIONS), or a forum thread's
    address (_THREAD_PATH). a subreddit's listing is none."""
    # the sites package imports fetch, which imports this module: imported on first use
    from .sites.hn import _hn_item
    from .sites.reddit import _reddit_post
    from .sites.stack_exchange import stackexchange_target
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if _on(url, ["reddit.com"]):
        return _reddit_post(parts) is not None
    if host == "news.ycombinator.com":
        return _hn_item(parts) is not None
    # xenforo without friendly urls: /forums/index.php?threads/semax.161793/
    return (bool(stackexchange_target(url)) or _on(url, _forum_hosts()) or bool(_THREAD_PATH.search(parts.path))
            or parts.query.startswith("threads/") or bool(_FORUM_HOST.match(host) and parts.path.strip("/")))


DISCUSSION_QUOTA_LANGS = ("en",)


def discussion_quota(max_results):
    """the discussions the first `max_results` of a search keep at least."""
    return max(DISCUSSION_QUOTA, int(max_results * DISCUSSION_SHARE))


def with_discussions(hits, max_results):
    """(the first `max_results` of `hits`, ranked best first, with at least
    discussion_quota discussions (discussion_url) among them when `hits`
    holds them, how many came up from past the cut): the best-ranked ones
    past it take the places of the last other hits. the discussions within
    the cut keep their ranks."""
    top = hits[:max_results]
    wanted = discussion_quota(max_results) - sum(discussion_url(h.url) for h in top)
    later = [h for h in hits[max_results:] if discussion_url(h.url)][:max(0, wanted)]
    if not later:
        return top, 0
    dropped = [i for i in range(len(top) - 1, -1, -1) if not discussion_url(top[i].url)][:len(later)]
    later = later[:len(dropped)]
    return [h for i, h in enumerate(top) if i not in dropped] + later, len(later)


def discussion_engines(config, lang):
    """the discussion lane's engines for `lang` (DISCUSSION_ENGINES): its
    row, else the "*" row; an empty row turns the lane off."""
    table = config.DISCUSSION_ENGINES
    return list(table.get(lang, table["*"]))


def _on_sites(name, region, sites):
    """whether every hit of engine `name` (its fallback_domain) lies on one
    of `sites`, so a sites filter keeps them."""
    domain_of = getattr(engines.MODULES.get(name), "fallback_domain", None)
    if domain_of is None:
        return False
    domains = domain_of(region)
    domains = [domains] if isinstance(domains, str) else domains
    return all(any(d == s or d.endswith("." + s) or s.endswith("." + d) for s in sites) for d in domains)


def _lane(config, lang, region, names, query, sites, filetype):
    """the discussion lane's engines of a search of the default engines
    `names`, those not among them; none for a search limited to a file type,
    and for one limited to sites only those whose own site is among them, in
    its arguments or typed: the filters would leave out every other thread."""
    typed = dorks_mod.filters(query)
    if filetype or typed["filetype"]:
        return []
    within = [*sites, *typed["sites"]]
    # sites=["reddit.com"] turned the reddit lane off, and the web engines alone
    # found no thread of a product a month old (fresh-agent trial 2026-12-06)
    return [e for e in discussion_engines(config, lang)
            if e not in names and (not within or _on_sites(e, region, within))]


_QUEUE_NOTES = ("not sent", "still queued", "timed out")


def _lane_note(lane, per_engine, merged, moved, max_results):
    """the summary's line on the discussion lane `lane`."""
    if not any(hits for name, hits in per_engine if name in lane):
        return f"discussion lane: {', '.join(lane)} asked too, and found nothing"
    shown = sum(discussion_url(h.url) for h in merged)
    return (f"discussion lane: {', '.join(lane)} asked too; {shown} of the results are discussions"
            + (f", {moved} of them kept in the first {max_results} by the quota of {discussion_quota(max_results)}"
               if moved else ""))


# engines whose query language takes google-style operators (site:,
# -site:, filetype:, quotes, OR); the others get the bare query and their
# results are filtered here instead
DORK_ENGINES = {"startpage", "google", "ecosia", "duckduckgo", "brave", "bing", "yahoo", "yandex", "so360", "marginalia",
                "naver", "seznam", "daum", "baidu"}
TIMES = ("day", "week", "month", "year")


def _domain(d):
    """the host a domain filter names, or "": without scheme, 'site:', path,
    port, a leading 'www.' or '*.' and trailing dots. 'site:github.com' was
    matched as a host and every hit dropped (2026-10-30). never raises;
    _not_bare says whether the entry was more than a host."""
    d = (d or "").strip().lower().removeprefix("site:")
    # a query or fragment ends the host too: 'reddit.com?x=1' was kept whole
    # and matched no hit (review 2026-11-24)
    d = re.split(r"[/?#]", d.split("://", 1)[-1], maxsplit=1)[0].rsplit("@", 1)[-1]
    d = d.split("]", 1)[0].lstrip("[") if d.startswith("[") else d.split(":", 1)[0]
    return d.rstrip(".").removeprefix("*.").removeprefix("www.")


# one label of a host name: letters (any script), digits, '_' and inner '-'
_LABEL = re.compile(r"(?!-)[\w-]+(?<!-)")


def _not_bare(entry):
    """why a domain filter entry is no bare host, or "". a path had widened
    'reddit.com/r/x' to all of reddit without a word (2026-10-30)."""
    text = (entry or "").strip()
    host = _domain(text)
    if any(c.isspace() for c in text):
        return "has blank space in it"
    if not host:
        return "names no host"
    parts = re.split(r"[/?#]", text.split("://", 1)[-1], maxsplit=1)
    if len(parts) > 1 and parts[1].strip("/?#"):
        return "is not a bare domain"
    # 'a.com,b.com', '"github.com"', '*' and '-site:x.com' passed as hosts
    # and every hit was dropped by a filter nothing could match (review 2026-11-24)
    if ":" not in host and not all(_LABEL.fullmatch(label) for label in host.split(".")):
        return "is no host name"
    return ""


def _ascii_name(name):
    try:
        return name if name.isascii() else name.encode("idna").decode("ascii")
    except UnicodeError:
        # a name idna refuses (an empty or over-long label) can match only its own spelling
        return name


def _on(url, domains):
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        # 'http://[::1' raised out of the whole query (2026-10-30): no host, on no domain
        return False
    # both in idna's ascii: google and brave list a hit they resolved as its
    # location header spells it, which carries a non-ascii host in punycode,
    # and sites=['bücher.example'] dropped every such hit as off the site
    # (review 2026-11-27)
    host = _ascii_name(host)
    return any(host == d or host.endswith("." + d) for d in map(_ascii_name, domains))


# engines' own redirect links, host -> path prefix: google's /url?, brave's
# /go/v1/. a hit still at one has no known host
REDIRECTS = {"search.brave.com": "/go/", "www.google.com": "/url", "google.com": "/url", "www.baidu.com": "/link",
             "baidu.com": "/link", "r.search.yahoo.com": "/", "duckduckgo.com": "/l/", "www.bing.com": "/ck/",
             "yandex.ru": "/clck", "yandex.com": "/clck", "www.so.com": "/link", "so.com": "/link"}


def engine_redirect(url):
    """whether `url` is one of an engine's own redirect links (REDIRECTS),
    its target not resolved. never raises."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        # 'http://[::1' raised "Invalid IPv6 URL", as in _on: no host, no redirect of an engine
        return False
    prefix = REDIRECTS.get(host)
    return prefix is not None and parts.path.startswith(prefix)


def dorked(query, sites, exclude, filetype):
    """the query with the operators for `sites`, `exclude` and `filetype`
    added, as google, bing and duckduckgo read them."""
    q = query
    if sites:
        q += " " + (f"site:{sites[0]}" if len(sites) == 1 else "(" + " OR ".join(f"site:{s}" for s in sites) + ")")
    for s in exclude:
        q += f" -site:{s}"
    if filetype:
        q += f" filetype:{filetype}"
    return q


def _of_type(url, filetype):
    """whether a hit's url names the file type: its extension, a path segment
    (arxiv.org/pdf/2310.06825, plone's x.pdf/view) or a query value
    (?format=pdf), the extensionless pdf links engines return for filetype:."""
    try:
        parts = urlsplit(url)
    except ValueError:
        # 'http://[::1/x.pdf' raised "Invalid IPv6 URL" out of the whole query
        # under a filetype filter (review 2026-11-25), as in _on
        return False
    path = parts.path.lower()
    if path.endswith("." + filetype) or f".{filetype}/" in path or filetype in path.split("/"):
        return True
    return any(v.lower() == filetype or v.lower().endswith("." + filetype) for _, v in parse_qsl(parts.query))


def _filtered(hits, sites, exclude, filetype):
    out = []
    for h in hits:
        if sites and not _on(h.url, sites):
            continue
        if exclude and _on(h.url, exclude):
            continue
        if filetype and not _of_type(h.url, filetype):
            continue
        out.append(h)
    return out


def _enforced(hits, status, rw, sent_args, args, typed):
    """(the hits that hold the search's filters, its status with a note on
    those left out and on the site operators it ignored, counted in its
    left_out, ignored and off_sites). `rw`: the rewrite of its query
    (dorks.rewrite), whose leftovers hold, or None for an engine without a
    dialect (a searxng instance); `sent_args`: the argument filters `args`
    (sites, exclude, filetype) went out in its query; `typed`: the query's
    own operators (dorks.filters)."""
    # what its dialect could not take and what it was not sent hold on every
    # hit: an engine without a dialect got the typed operators as typed and
    # the arguments not at all. file types hold everywhere: filetype:pdf
    # brought 10 to 17% other pages on startpage and brave (measured 2026-11-24)
    sites, exclude, filetype = args
    dialect = dorks_mod.DIALECTS.get(rw.engine) if rw is not None else None
    only = list(dict.fromkeys([*(rw.sites if rw else []), *([] if sent_args else sites),
                               *([] if dialect else typed["sites"])]))
    out = list(dict.fromkeys([*(rw.exclude_sites if rw else []), *([] if sent_args else exclude),
                              *([] if dialect else typed["exclude_sites"])]))
    kind = filetype or typed["filetype"] or (rw.filetype if rw else None) or None
    kept = _filtered(hits, only, out, kind) if (only or out or kind) else hits
    # the sites and exclusions it was sent, as arguments or typed, hold on
    # every hit whose host is known: google's basic page ignored
    # site:mhlw.go.jp and listed a pdf on nta.go.jp (eval run 2026-11-27). an
    # unresolved redirect is left to the engine, its page unknown (brave's,
    # review 2026-11-24). wikipedia's dialect leaves a typed site: out of its
    # query and off its hits, which it would all drop
    took = dialect is not None and "site" in dialect.ops
    sent = [s for s in [*(sites if sent_args else []), *(typed["sites"] if took else [])] if s not in only]
    barred = [s for s in [*(exclude if sent_args else []), *(typed["exclude_sites"] if took else [])] if s not in out]

    def broke(url):
        # the operator sent that the hit breaks ("site:", "-site:"), or ""
        if engine_redirect(url):
            return ""
        return "site:" if sent and not _on(url, sent) else "-site:" if barred and _on(url, barred) else ""

    # judged on every hit, those of another file type left out above too, so
    # an engine counted off_sites below is also named as ignoring the operator
    ignored = [why for why in (broke(h.url) for h in hits) if why]
    kept = [h for h in kept if not broke(h.url)]
    if len(kept) < len(hits):
        ops = [op for op in ("site:", "-site:") if op in ignored]
        note = f"{len(hits) - len(kept)} of {len(hits)} hits left out by the site and file type filters"
        if ignored:
            note += f"; {status.engine} ignored {' and '.join(ops)} for {len(ignored)} of them"
        # _escalation counts an engine off_sites as failed
        resolved = sum(not engine_redirect(h.url) for h in hits)
        status = status.model_copy(update={"note": "; ".join(n for n in (status.note, note) if n),
                                           "left_out": len(hits) - len(kept), "ignored": ops,
                                           "off_sites": 0 < resolved == len(ignored)})
    return kept, status


def _filter_notes(statuses):
    """the summary's notes on what _enforced did, over every engine and
    escalation step in `statuses`: the hits left out, then each site
    operator with the engines that ignored it."""
    cut = sum(s.left_out for s in statuses)
    if not cut:
        return []
    return [f"{cut} hits left out by the site and file type filters (see engines)",
            *(f"{op} ignored by {', '.join(names)}" for op in ("site:", "-site:")
              if (names := [s.engine for s in statuses if op in s.ignored]))]


async def _screened(rt, held):
    """`held`, [(hits, EngineStatus)], with the onion hits of the clear-web
    engines' lists passed through the abuse list and the csam filter, each
    screen's note added to its status; an onion engine's passed them in
    engines.run. all at once: one after another, each could wait
    onion.SCREEN_WAIT_S for the list (review 2026-11-25)."""
    held = list(held)
    due = [i for i, (hits, status) in enumerate(held)
           if not engines.is_onion(status.engine) and any(net.holds_onion(h.url) for h in hits)]
    for i, (kept, screened) in zip(due, await asyncio.gather(
            *(rt.onion.screen(held[i][0], onion_engine=False) for i in due))):
        status = held[i][1]
        if screened:
            status = status.model_copy(update={"note": "; ".join(n for n in (status.note, screened) if n)})
        held[i] = (kept, status)
    return held


async def search(rt, query, lang=None, region=None, engines_arg=None, max_results=None, params=None,
                 sites=None, exclude_sites=None, filetype=None, time=None, escalate=False, discuss=False, discover=False):
    """one query over its engines, merged. `discuss`: a search of the
    default engines asks the discussion lane too (_lane), and its first
    max_results keep discussion_quota of its discussions (with_discussions);
    the search tools' own searches do, as they escalate. `escalate`: when every web engine
    asked failed, or every engine of the global index did while others
    answered, the SEARCH_ESCALATION steps follow (_escalation, _escalate).
    mixed failures and empty answers from the defaults can try one more index. only
    the search tool's own searches escalate (search_many, which it runs): a tool
    that plans its engines (dork_search, find_files) had each of its one-engine
    runs ask the whole deep set, a browser page and searxng (review 2026-11-27)."""
    config = rt.config
    started = asyncio.get_running_loop().time()
    asked_args = dict(sites=sites, exclude_sites=exclude_sites, filetype=filetype, time=time)
    asked_params = params
    notes = []
    if not lang:
        # without a lang every query was searched as english
        lang = script_lang(query)
        if lang:
            notes.append(f"lang {lang}: from the query's script")
    lang, region = parse_lang(config, lang_code(lang), region)

    def refused(summary, statuses=()):
        return SearchReply(query=query, lang=lang, region=region, results=[], engines=list(statuses), summary=summary)

    if not query.strip():
        # sent on, an empty query came back from the engines as drift or as
        # their errors
        return refused("empty query: nothing was searched")
    for label, entries in (("sites", sites), ("exclude_sites", exclude_sites)):
        for entry in entries or []:
            why = _not_bare(entry) if (entry or "").strip() else ""
            if why:
                like = _domain(entry) if why == "is not a bare domain" else "example.com"
                return refused(f"{label}: {entry!r} {why}; give the host only, like {like}; nothing was searched")
    known = {*engines.names(config), *config.ENGINE_SETS, "searxng_local"}
    given = list(dict.fromkeys(n for n in ((g or "").strip().lower() for g in engines_arg or []) if n))
    asked_max = max_results
    max_results = max(1, int(max_results or config.MAX_RESULTS))
    automatic = (discover or (escalate and discuss)) and not given and getattr(rt, "corpus", None) is not None
    if {"docs", "local"}.intersection(given):
        from . import discovery
        if len(given) > 1:
            why = "use docs or local alone. Nothing was searched"
            return refused(why, [EngineStatus(engine=g, count=0, ok=False, note=why) for g in given])
        return await discovery.lookup(rt, query, lang, region, given[0], max_results,
                                      params, sites, exclude_sites, filetype, time)
    unknown = [_unknown(config, n) for n in given if n not in known]
    asked_for = [n for n in given if n in known]
    if given and not asked_for:
        # the defaults in their place would answer another question than the
        # one asked (code, papers, shops) without a word
        reply = refused(f"nothing was searched: no engine or set named {', '.join(map(repr, given))} (see engines)",
                        unknown)
        # the search without the unknown names is the lead: it came back with none
        reply.next = nextcalls.for_search(reply, searched=False, unknown_only=True)
        return reply
    names, skipped = _left_out(config, pick_engines(config, lang, asked_for),
                               {n for n in asked_for if n not in config.ENGINE_SETS}, query)
    n_each = max(1, int(config.PER_ENGINE_RESULTS))
    weights = {name: getattr(mod, "WEIGHT", 1.0) for name, mod in engines.MODULES.items()}
    sites = [d for d in map(_domain, sites or []) if d]
    exclude = [d for d in map(_domain, exclude_sites or []) if d]
    if automatic and not any(map(engines.is_onion, names)):
        from .discovery import CATALOGS
        if config.LOCAL_SEARXNG_PORT and "searxng_local" not in names:
            names.append("searxng_local")
        if len(sites) == 1 and not (params or time) and not _on("https://" + sites[0], exclude):
            catalog = CATALOGS.get(sites[0])
            if catalog and catalog not in names:
                names.append(catalog)
    filetype = (filetype or "").strip().lower().lstrip(".") or None
    params = dict(params or {})
    if time:
        t = str(time).strip().lower()
        if t in TIMES:
            params["time"] = t
        else:
            notes.append(f"time={time!r} ignored: one of {', '.join(TIMES)}")
    dork = dorked(query, sites, exclude, filetype)
    lane = _lane(config, lang, region, names, query, sites, filetype) if discuss and not asked_for else []
    names = [*names, *lane]

    def takes_time(name):
        if name == "searxng_local":
            return True
        # a site engine has no module: its carrier's PARAMS are its own, and
        # time=week never reached reddit's carrier, when reddit was a site engine (review 2026-11-25)
        carrier = (config.SITE_ENGINES.get(name) or (name, None))[0]
        return "time" in (getattr(engines.MODULES.get(carrier), "PARAMS", None) or {})

    def engine_params(name):
        # the freshness filter is only sent to the engines that take it: for
        # the others it would be listed as "not used" on every status line
        timed = takes_time(name)
        return {k: v for k, v in params.items() if k != "time" or timed} or None

    deadline = float(config.SEARCH_ENGINE_DEADLINE_S)
    try_deep = (escalate and not given and config.SEARCH_ESCALATION_GLOBAL_INDEX
                and "deep" in config.SEARCH_ESCALATION and not any(map(engines.is_onion, names)))
    spares = [e for e in _deep_engines(config, lang, query) if e not in names] if try_deep else []
    # leave time for one more independent index inside the original deadline.
    reserve = STEP_MIN_S["deep"] + ESCALATION_MARGIN_S
    available = max(.01, deadline - (asyncio.get_running_loop().time() - started)) if automatic else deadline
    primary_s = available - reserve if spares and available >= 2 * reserve else available
    primary_rt = with_limits(rt, SEARCH_ENGINE_DEADLINE_S=primary_s) if primary_s < deadline else rt

    def n_of(name):
        # an engine that pages cheaply (PAGED: google's element, a request a
        # page) is asked for all the results a caller wants past its first
        # page; the others stay on page 1, whose captchas count requests
        return max(n_each, max_results) if getattr(engines.MODULES.get(name), "PAGED", False) else n_each

    def start(name):
        """(the engine's run, (its time limit, the setting), its query's
        rewrite), or ((hits, status), None, rw) for an engine not asked."""
        # the query's operators in the engine's own dialect; what it cannot
        # take comes back as filters on its hits (dorks.py)
        carrier = (config.SITE_ENGINES.get(name) or (name, None))[0]
        rw = dorks_mod.rewrite(dork if name in DORK_ENGINES else query, carrier)
        if not rw.query:
            return ([], EngineStatus(engine=name, ok=False, count=0, note="; ".join(rw.notes))), None, rw
        asked = engine_params(name)
        if rw.params.get("time") and takes_time(name) and not (asked or {}).get("time"):
            asked = {**(asked or {}), "time": rw.params["time"]}
        # an automatic catalog lookup must not borrow a user's GitHub login.
        anonymous = not given and carrier in ("github", "github_code")
        source_rt = with_limits(primary_rt, GITHUB_AUTH="none") if anonymous else primary_rt
        task = _flight(source_rt, name, rw.query, lang, region, n_of(name), asked)
        if task is None:
            return _queue_full(name), None, rw
        # tor is slower: an onion engine's two hops of circuits, and on first
        # use tor's download and bootstrap
        limit = ((float(config.ONION_SEARCH_DEADLINE_S), "ONION_SEARCH_DEADLINE_S") if engines.is_onion(name)
                 else (primary_s, "SEARCH_ENGINE_DEADLINE_S"))
        return task, limit, rw

    papers = _paper_engines(config)
    checked = None
    # the engines that had answered when the ranked page ended the wait
    early = set()

    def ranked(lists):
        """(the first max_results, how many the discussion quota moved up, every hit ranked)."""
        candidates = merge(lists, sum(len(hits) for _, hits in lists), weights, query, papers, early=early)
        # the quota holds for english only: reddit answers a german or other query with english threads
        # mostly, and two of them took places of the language's own results (2026-12-01)
        page, moved = candidates[:max_results], 0
        if lang in DISCUSSION_QUOTA_LANGS and any(hits for name, hits in lists if name in lane):
            page, moved = with_discussions(candidates, max_results)
        # A merge may keep a longer, less relevant snippet for a duplicate.
        if checked and not qualifies(page):
            return checked
        return page, moved, candidates

    def qualifies(page):
        tokens = query_tokens(query)
        return len(page) == max_results and all(_relevant_link(hit, tokens) for hit in page)

    def ready(answers):
        nonlocal checked
        # Check the page the caller would see, including arrivals during the grace.
        # Onion screening can change that page, so leave those searches on the normal path.
        if any(net.holds_onion(h.url) for hits, _ in answers for h in hits):
            return False
        result = ranked([(status.engine, hits) for hits, status in answers])
        if qualifies(result[0]):
            checked = result
            early.update(status.engine for _, status in answers)
            return True
        return False

    started_runs = [start(name) for name in names]
    if started_runs and all(not rw.query for _, _, rw in started_runs):
        omitted = [answer[1] for answer, _, _ in started_runs]
        return refused("nothing was searched: no engine could use the query", [*omitted, *unknown, *skipped])
    enough = None
    fast_grace = float(config.SEARCH_FAST_GRACE_S) if automatic else 0
    if (fast_grace and max_results <= (10 if asked_max is None else 8) and not params and not any(asked_args.values())
            and not any(map(engines.is_onion, names))):
        enough = _web_coverage(config, set(names) - set(lane), query, max_results)
    answers = await _await_runs([(run, limit) for run, limit, _ in started_runs], float(config.SEARCH_QUEUE_GRACE_S),
                                enough=enough, fast_grace=fast_grace, ready=ready,
                                keep={i for i, name in enumerate(names) if name in lane})
    results = []
    pending = []
    for name, (_, limit, rw), answer in zip(names, started_runs, answers):
        if answer is _PENDING:
            pending.append(name)
            hits, status = [], EngineStatus(engine=name, ok=False, count=0, note=(
                "still running: independent indexes filled this search (SEARCH_FAST_GRACE_S)"
                + (f" and the discussion lane had {LANE_GRACE_S:.0f}s more" if name in lane else "")))
        elif answer is _UNSENT:
            hits, status = [], EngineStatus(engine=name, ok=False, count=0, note=(
                f"not sent: its turn behind other searches of {name} did not come within {limit[0]:.0f}s "
                f"({limit[1]})"))
        elif name == "searxng_local" and (answer is _QUEUED or answer is _TIMED_OUT):
            reason = "still queued" if answer is _QUEUED else "timed out"
            hits, status = [], EngineStatus(engine=name, ok=False, count=0, note=(
                f'{reason}: after a pause, retry the local server alone with engines=["searxng_local"]'))
        elif answer is _TIMED_OUT:
            log.warning("engine %s: no answer within %.0fs for %r", name, limit[0],
                        "(an onion search)" if engines.is_onion(name) else query)
            hits, status = [], EngineStatus(engine=name, ok=False, count=0, note=(
                f"timed out after {limit[0]:.0f}s ({limit[1]}): the engine or its queue was too slow; its run "
                f"goes on: the same search asked again gets its answer from the cache"))
        elif answer is _QUEUED:
            log.info("engine %s: still queued for %r when the others were done", name, query)
            # engines._unsent_cut gives back a turn that has not come by the deadline: "its run goes on"
            # promised a cached answer such runs never sent (review 2026-11-30)
            hits, status = [], EngineStatus(engine=name, ok=False, count=0, note=(
                f"still queued: its turn behind other searches of {name} had not come "
                f"{config.SEARCH_QUEUE_GRACE_S}s after the other engines answered (SEARCH_QUEUE_GRACE_S); if it "
                f"comes within SEARCH_ENGINE_DEADLINE_S, the same search asked again answers from the cache"))
        else:
            hits, status = answer
            if limit is not None and rw.notes:
                status = status.model_copy(update={"note": "; ".join(n for n in (status.note, *rw.notes) if n)})
        results.append((hits, status, rw))
    typed = dorks_mod.filters(query)
    args = (sites, exclude, filetype)
    held = [_enforced(hits, status, rw, status.engine in DORK_ENGINES, args, typed) for hits, status, rw in results]
    # a clear-web engine's onion results pass the abuse list and the csam filter too
    held = await _screened(rt, held)
    per_engine = [(status.engine, kept) for kept, status in held]
    statuses = [status for _, status in held]
    if params.get("time"):
        # takes_time, which reads a site engine's carrier: by its own module,
        # which it has none of, reddit was named as not applying time=week (review 2026-11-25)
        undated = [n for n in names if not takes_time(n)]
        if undated:
            notes.append(f"time={params['time']} not applied by {', '.join(undated)} (no date filter there)")
    merged, moved, pool = ranked(per_engine)

    # the hint reads only the engines the caller asked, so it is taken before
    # the escalation adds its own. the discussion lane is none of them either:
    # counted, its failure would name site:reddit.com as the next step, and its
    # answer would keep a search whose every web engine failed from escalating
    asked_statuses = [s for s in statuses if s.engine not in lane]
    hint = (_site_hint(config, lang, region, asked_statuses) if not merged and not any(s.ok for s in statuses)
            else "")
    why, targets = (_escalation(config, asked_statuses, [(n, h) for n, h in per_engine if n not in lane],
                                [n for n in names if n not in lane])
                    if escalate and config.SEARCH_ESCALATION and "searxng_local" not in given else ("", None))
    partial = False
    if try_deep and not merged and not why:
        web = _web_engines(config)
        attempted = [s for s in asked_statuses if s.engine in web]
        answered_by = {index_of(s.engine) for s in attempted if s.ok and not s.off_sites}
        if answered_by and any(not s.ok or s.off_sites for s in attempted):
            independent = {e for e in spares if index_of(e) not in answered_by}
            if not independent:
                notes.append("partial coverage: no other independent index in the deep set")
            else:
                why, targets = "partial coverage: some web engines failed, the others found nothing", independent
                partial = True
    lists, steps = [], []
    if why:
        lists, more, steps = await _escalate(
            rt, why, targets, query, dork, lang, region, names, statuses, max_results, n_each, asked_params, params,
            asked_args, args, typed, started + deadline, deep_only=partial)
        # merged with the search's own hits: a chinese search whose global
        # index failed keeps baidu's hits next to google's
        merged, moved, pool = ranked([*per_engine, *lists])
        statuses = [*statuses, *more]
    # counted over the escalation's steps too: the salt eval's nta.go.jp pdf
    # off site:mhlw.go.jp was left out in the deep step, and the summary
    # counted the search's own engines only (review 2026-11-28)
    notes.extend([*_filter_notes(statuses), *steps])
    finished_lane = [name for name in lane if name not in pending]
    if finished_lane:
        notes.append(_lane_note(finished_lane, per_engine, merged, moved, max_results))
    if short := _shortened(merged):
        notes.append(short)
    if hint and not merged:
        notes.append(hint)
    if off := _records_off_topic(config, query, names, merged):
        notes.append(off)

    # by the hits the filters kept: by its count, an engine whose every hit
    # was off the sites was named among those the results came from (review 2026-11-28)
    kept = {name for name, hits in [*per_engine, *lists] if hits}
    answered = [s.engine for s in statuses if s.ok and s.engine in kept]
    # names only: why each engine did not answer is in its status already
    empty = [s.engine for s in statuses if s.ok and s.engine not in kept]
    failed = [s.engine for s in statuses if not s.ok and s.engine not in pending]
    # the advice once, not in every engine's note: an eight-search call
    # repeated it per engine and per search (fresh-agent trial 2026-12-06)
    queued = [s.engine for s in statuses if not s.ok and s.note.startswith(_QUEUE_NOTES)]
    left = [s.engine for s in (*unknown, *skipped) if not s.note.startswith(_WORD_LIMIT)]
    reply = SearchReply(
        query=query, lang=lang, region=region, results=merged, engines=[*statuses, *unknown, *skipped],
        summary=f"{len(merged)} results from {', '.join(answered) or 'no engine'}"
                + (f"; nothing found by {', '.join(empty)}" if empty else "")
                + (f"; no answer from {', '.join(failed)} (see engines)" if failed else "")
                + (f"; still running: {', '.join(pending)}" if pending else "")
                + (f"; {', '.join(queued)} had no turn in time (spacing): the others carried the query; ask "
                   f"again later or with fewer searches" if queued else "")
                + (f"; left out: {', '.join(left)} (see engines)" if left else "")
                + (f"; searched as {dork!r} on the web engines" if dork != query else "")
                + "".join(f"; {n}" for n in notes),
    )
    reply._pool = pool

    def empty_next():
        # the engines a search of the deep set asks: wikipedia skips a long
        # query, and the deep set asked again was the call just made (review 2026-11-27)
        asked = {s.engine for s in statuses}
        retry_time = str(params.get("time", "")).strip().lower()
        return nextcalls.for_search(reply, deep_asked=set(_deep_engines(config, lang, query)) <= asked,
                                    sites=sites, exclude_sites=exclude, filetype=filetype,
                                    time=retry_time if retry_time in TIMES else None,
                                    params=asked_params, max_results=asked_max)

    if automatic and not merged and not any(map(engines.is_onion, names)):
        from . import discovery
        loop = asyncio.get_running_loop()
        remaining = min(started + deadline - loop.time(), 8)
        if remaining > 0:
            saved = await discovery.lookup(rt, query, lang, region, "docs", max_results, asked_params,
                                           sites, exclude, filetype, time, automatic=True, budget=remaining)
            if saved and saved.results:
                # only a docs catalog answer is final: saved pages alone kept research
                # from widening and lost the deep retry
                saved._direct = any(e.startswith("docs:") for h in saved.results for e in h.engines)
                if not saved._direct:
                    saved.next = empty_next()
                saved.engines.extend(reply.engines)
                saved.summary += ("; web coverage incomplete: " if failed else "; web search empty: ") + reply.summary
                return saved
            if saved:
                reply.engines.extend(saved.engines)
                reply.summary += "; " + saved.summary
    # none for an onion search: its next calls sent its query to the clear
    # web engines and google's autocomplete from this address, a query the
    # csam filter refused included (review 2026-11-27)
    # explicit engines get their leads too: an empty search of them had none
    if not merged and not any(map(engines.is_onion, names)):
        reply.next = empty_next()
    return reply


# what _await_runs gives for a run it stopped waiting for: past its time
# limit, still queued past the grace, or pending after enough results
_TIMED_OUT = object()
_QUEUED = object()
_PENDING = object()
# still queued at its own limit: engines._unsent_cut gives its turn back, it is not sent
_UNSENT = object()


def _relevant_link(hit, tokens):
    try:
        address = urlsplit(hit.url)
    except ValueError:
        return False
    return (address.scheme in ("http", "https") and address.hostname and not engine_redirect(hit.url)
            and not net.holds_onion(hit.url) and hit_shows(tokens, hit) * 2 > len(tokens))


def _web_coverage(config, names, query, max_results):
    """Track only topical results from independent web indexes for a plain query."""
    if word_count(query) > 8 or any(t.kind != dorks_mod.WORD or t.sign for t in dorks_mod.tokenize(query)):
        return None
    tokens = query_tokens(query)
    providers = DORK_ENGINES.intersection(names).difference(config.SITE_ENGINES, {"searxng_local"})
    if not tokens or len({index_of(n) for n in providers}) < 2:
        return None
    # Do not cut off all global engines while only the regional ones have answered.
    global_indexes = {index_of(n) for n in _index_engines(config) & providers}
    indexes, pages, hosts = set(), set(), set()

    def enough(hits, status):
        if not status.ok or status.off_sites or status.engine not in providers:
            return False
        for hit in hits:
            if not _relevant_link(hit, tokens):
                continue
            indexes.add(index_of(status.engine))
            pages.add(hit_key(hit))
            hosts.add(_domain(hit.url))
        return (len(indexes) >= 2 and len(hosts) >= 2 and len(pages) >= max(3, max_results)
                and (not global_indexes or bool(indexes & global_indexes)))

    return enough


async def _await_runs(started, grace, *, enough=None, fast_grace=0, ready=None, keep=()):
    """the answer of each of `started`, [(run, (limit, setting))], in order:
    its (hits, status); _TIMED_OUT for a run not done within its limit
    (seconds from now); _QUEUED for a run still waiting for its turn
    (net.Progress "queued") `grace` seconds after the moment every run still
    out was queued while another one was done. an entry whose limit is None
    is an answer already. _PENDING marks runs still out fast_grace seconds
    after enough useful results arrived, if the ranked page is ready; the
    runs at the indexes in `keep` get LANE_GRACE_S more before they are.
    one engine's queue (spacing behind sibling
    searches), toll or slow answer never holds the whole search, and a run is
    never cancelled here: it goes on into the cache, and the same search
    asked again joins it (_flight)."""
    loop = asyncio.get_running_loop()
    begun = loop.time()
    out = [run if limit is None else None for run, limit in started]
    waiting = {i: (run, begun + limit[0]) for i, (run, limit) in enumerate(started) if limit is not None}
    grace_ends = None
    fast_ends = None
    capped = set()
    while waiting:
        for i, (run, ends) in list(waiting.items()):
            if run.done():
                out[i] = run.result()
                del waiting[i]
                if enough and fast_ends is None and enough(*out[i]):
                    fast_ends = loop.time() + fast_grace
            elif loop.time() >= ends:
                queued_then = getattr(_PROGRESS.get(run), "phase", "") == "queued"
                out[i] = _PENDING if i in capped else _UNSENT if queued_then else _TIMED_OUT
                del waiting[i]
        if not waiting:
            break
        queued = [i for i, (run, _) in waiting.items() if getattr(_PROGRESS.get(run), "phase", "") == "queued"]
        # counted over the runs alone: an engine the rewrite left nothing to
        # search is an answer at once, and with it the grace began while no
        # run had answered (review 2026-12-01)
        if len(queued) == len(waiting) < sum(limit is not None for _, limit in started):
            # started once, the grace is not started again: a run sent meanwhile
            # is waited for, and those still queued answer when it is done
            grace_ends = loop.time() + grace if grace_ends is None else grace_ends
            if loop.time() >= grace_ends:
                for i in queued:
                    out[i] = _QUEUED
                break
        ends = min(e for _, e in waiting.values())
        if fast_ends is not None:
            if loop.time() >= fast_ends:
                if ready is None or ready([answer for answer in out if isinstance(answer, tuple)]):
                    # the lane is waited for: cut, a reddit answer after the web engines lost every thread
                    lane_ends = loop.time() + LANE_GRACE_S
                    for i, (run, ends) in list(waiting.items()):
                        if i not in keep:
                            out[i] = _PENDING
                            del waiting[i]
                        elif lane_ends < ends:
                            waiting[i] = (run, lane_ends)
                            capped.add(i)
                    fast_ends = enough = None
                    if not waiting:
                        break
                    continue
                fast_ends = enough = None
            else:
                ends = min(ends, fast_ends)
        # an engine sent during the grace keeps its own deadline. a past queue deadline spins wait(0).
        if grace_ends is not None and len(queued) == len(waiting):
            ends = min(ends, grace_ends)
        runs = [run for run, _ in waiting.values()]
        timeout = max(0.0, min(RUN_POLL_S, ends - loop.time()))
        if enough and fast_ends is None:
            await asyncio.wait(runs, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        else:
            await asyncio.wait(runs, timeout=timeout)
    # web engines can finish while the discussion lane uses its extra time.
    for i, answer in enumerate(out):
        if answer is _PENDING and (run := started[i][0]).done():
            out[i] = run.result()
    return out


def _is_record(name):
    return getattr(engines.MODULES.get(name), "RECORDS", False)


def _records_off_topic(config, query, names, merged):
    """a note for a question in words whose results are records (RECORDS)
    and none of which shows half of its tokens (query_tokens), when the
    search asked none of the medical set's engines of papers and trials; ""
    otherwise."""
    tokens = query_tokens(query)
    records = [h for h in merged if h.engines and all(map(_is_record, h.engines))]
    medical = [e for e in (config.ENGINE_SETS.get("medical") or {}).get("*") or [] if not _is_record(e)]
    if (len(tokens) < 2 or not records or not medical or set(medical) & set(names)
            or any(tokens_shown(tokens, f"{h.title} {h.snippet}".lower()) * 2 >= len(tokens) for h in records)):
        return ""
    # the record apis match a drug's or a gene's name: "first line treatment of hypertension in older adults" got
    # only off-topic records from the pharmacology set (2026-11-29, note added 2026-11-30)
    apis = ", ".join(dict.fromkeys(e for h in records for e in h.engines))
    return (f"no record shows half of the query's words: the record apis ({apis}) match a drug's, gene's or "
            f"compound's name, which a question rarely holds; for a question, engines=[\"medical\"] adds "
            f"{', '.join(medical)}")


def _web_engines(config):
    """the web engines: every member of the deep set, in any language, and
    the web engines of dorks.py, which names google and marginalia too: out
    of the deep set since 2026-11-30, a search of google alone that failed
    did not escalate, and its hint named site:google.com."""
    return {e for members in (config.ENGINE_SETS.get("deep") or {}).values() for e in members} | set(
        dorks_mod.WEB_ENGINES)


def _paper_engines(config):
    """the engines whose hits are papers (merge's `papers`): every member of
    the science set, in any language."""
    return {e for members in (config.ENGINE_SETS.get("science") or {}).values() for e in members}


def _index_engines(config):
    """the engines of the global index: the web engines the deep set names
    for every language ("*"), wikipedia aside, which searches its own
    articles only (dorks.Dialect.single_site). the deep set's other members
    are the languages' own engines (baidu and so360 for zh, yandex for ru)."""
    every = (config.ENGINE_SETS.get("deep") or {}).get("*") or []
    return {e for e in every if not getattr(dorks_mod.DIALECTS.get(e), "single_site", False)}


def _deep_engines(config, lang, query):
    """the engines a search of the deep set asks for `query`: its members in
    `lang` without those _left_out leaves out (wikipedia for a longer query)."""
    return _left_out(config, pick_engines(config, lang, ["deep"]), set(), query)[0]


def _escalation(config, statuses, per_engine, names):
    """(why a search goes on to SEARCH_ESCALATION, or "", the engines its deep
    and browser steps may ask, None for any web engine): every web engine
    asked failed and nothing came back, or every engine of the global index
    asked failed while other web engines answered, judged by the hits they
    kept when any kept one (SEARCH_ESCALATION_GLOBAL_INDEX), and then only
    the global index is asked. an engine that ignored the site operators it
    was sent on every hit whose address is known (EngineStatus.off_sites)
    counts as failed. `per_engine`: [(engine, the hits it kept)]; `names`:
    the engines the search asked."""
    web_names = _web_engines(config)
    web = [s for s in statuses if s.engine in web_names]
    # an onion search's query stays off the clear web, as its next calls do:
    # one with a clear-web engine beside it escalated there (2026-11-27)
    if not web or any(map(engines.is_onion, names)):
        return "", None
    # an engine that ignored the site operators on every hit answered another
    # query: counted as an answer, a search only it answered ended empty
    # without the deep step, and its next calls named the deep set (review
    # 2026-11-28). a site engine's carrier that does so raises SiteIgnored
    ignoring = [s.engine for s in web if s.off_sites]
    answered = [s.engine for s in web if s.ok and s.engine not in ignoring]
    if not answered:
        if any(hits for name, hits in per_engine if name not in ignoring):
            return "", None
        return "every web engine asked failed" + (
            f" or ignored the site operators ({', '.join(ignoring)})" if ignoring else ""), None
    if not config.SEARCH_ESCALATION_GLOBAL_INDEX:
        return "", None
    index = _index_engines(config)
    in_index = [s.engine for s in web if s.engine in index]
    # baidu and so360 answered a chinese search without the official page
    # that only the walled startpage and duckduckgo list (eval run 2026-11-27).
    # judged by the hits kept when a web engine kept one: duckduckgo's empty
    # page, or startpage's hits all off the site, passed for the global
    # index's answer and the search stopped at baidu (review 2026-11-27).
    # a search of baidu alone asked no engine of the global index
    kept = {name for name, hits in per_engine if hits and name in web_names and name not in ignoring}
    if in_index and not index & (kept or set(answered)):
        others = ", ".join(e for e in answered if e not in index)
        return (f"every engine of the global index failed or found nothing ({', '.join(in_index)}) while {others} "
                f"answered"), index
    return "", None


async def _escalate(rt, why, targets, query, dork, lang, region, asked, statuses, max_results, n, asked_params, params,
                    asked_args, args, typed, end, *, deep_only=False):
    """([(engine, hits)], [EngineStatus], notes) of the SEARCH_ESCALATION
    steps of a search that goes on (`why`, from _escalation), in order until
    one gives hits, each within what is left of the search's deadline (`end`,
    loop time), as SEARCH_ESCALATION orders them: one engine's results page
    in the real browser, the deep set's engines not asked yet (passed over
    when they all rest), public searxng instances.
    `targets`: the engines the deep and browser steps may ask, None for any.
    `args` and `typed` are the search's filters, as _enforced takes them."""
    loop = asyncio.get_running_loop()
    found, more, notes = [], [], [f"escalation: {why}"]
    for step in ("deep",) if deep_only else rt.config.SEARCH_ESCALATION:
        left = end - loop.time()
        if left < STEP_MIN_S[step]:
            notes.append(f"escalation {step}: not tried, {max(0.0, left):.0f}s were left of SEARCH_ENGINE_DEADLINE_S")
            continue
        budget = left - ESCALATION_MARGIN_S
        # stopped at the search's end whatever it waits for: a sibling
        # search's render of the same page, the browser's slots and
        # searx.space's list had no bound, and a search with 7 s left answered
        # after 11.8 s (review 2026-11-27)
        bound = asyncio.timeout_at(end)
        try:
            async with bound:
                if step == "deep":
                    found, got, note = await _deep_step(rt, query, lang, region, asked, targets, n, max_results,
                                                        asked_params, asked_args, budget, one=deep_only)
                elif step == "browser":
                    found, got, note = await _browser_step(rt, query, dork, lang, region, [*statuses, *more],
                                                           targets, n, params, args, typed, max_results, budget)
                else:
                    found, got, note = await _searxng_step(rt, dork, lang, region, n, params, args, typed,
                                                           max_results, budget)
        except Exception as e:  # one step's bug must not lose the search's answer; logged with its traceback
            if isinstance(e, TimeoutError) and bound.expired():
                found, got, note = [], [], f"escalation {step}: stopped at the end of SEARCH_ENGINE_DEADLINE_S"
            else:
                log.exception("search: escalation step %s for %r", step, query)
                found, got, note = [], [], f"escalation {step}: {net.bug(e, 'internal error,')}"
        more.extend(got)
        notes.append(note)
        if any(hits for _, hits in found):
            break
    return found, more, notes


async def _deep_step(rt, query, lang, region, asked, targets, n, max_results, params, args, budget, *, one=False):
    # the engines a search of the set asks: searched by name below, each one
    # counted as named, and wikipedia was sent a query too long for it (review 2026-11-28)
    names = [e for e in _deep_engines(rt.config, lang, query) if e not in asked and (targets is None or e in targets)]
    if not names:
        return [], [], "escalation deep: every engine of the deep set was asked already"
    # resting, each answers from its rest at once, and the step spent its
    # budget on their fallbacks (2026-11-30)
    def bucket(name):
        if name == "searxng_local":
            from . import local_searxng
            return local_searxng.bucket(rt.config.LOCAL_SEARXNG_PORT)
        return engines.breaker_of(engines.MODULES.get(name), name, region)

    rests = [(name, await rt.breakers.status(bucket(name))) for name in names]
    if all(is_open for _, (is_open, _, _) in rests):
        return [], [], ("escalation deep: passed over, every engine of the deep set not asked yet rests ("
                        + ", ".join(f"{name} {left}s" for name, (_, _, left) in rests) + ")")
    if one:
        names = [next(name for name, (is_open, _, _) in rests if not is_open)]
    bounded = with_limits(rt, SEARCH_ENGINE_DEADLINE_S=budget, GITHUB_AUTH="none")
    # a search per engine: each list comes back as its engine ranked it, for
    # the merge with the search's own hits (one search of all gave one merged list)
    subs = await asyncio.gather(*(search(bounded, query, lang, region or "all", [name], n, params, escalate=False, **args)
                                  for name in names))
    lists = [(name, sub.results) for name, sub in zip(names, subs)]
    return lists, [s for sub in subs for s in sub.engines], (
        f"escalation deep: the deep set's {', '.join(names)} were asked: {len(merge(lists, max_results))} results")


def _browser_tried(status):
    return "browser:" in status.note or "real browser" in status.note


async def _browser_step(rt, query, dork, lang, region, statuses, targets, n, params, args, typed, max_results,
                        budget):
    """one engine's results page in the real browser: the first web engine
    of the language's defaults, then of its deep set, that is one of
    `targets` (None: any), has a page for the browser, whose own run did not
    try the browser already, and whose renders neither rest nor go on for
    another search now. its hits pass the filters and the onion screen an
    engine's own run does: the abuse list was skipped on this path, and so
    was a -site: baidu could not take (review 2026-11-27)."""
    config = rt.config
    done = {s.engine for s in statuses if _browser_tried(s)}
    passed = []
    for name in dict.fromkeys([*pick_engines(config, lang, None), *pick_engines(config, lang, ["deep"])]):
        mod = engines.MODULES.get(name)
        # for a search whose own engines answered, a page of the global index:
        # baidu's and so360's came first for a chinese one
        if targets is not None and name not in targets:
            continue
        if name in done or getattr(mod, "browser_url", None) is None or engines.is_onion(name):
            continue
        rw = dorks_mod.rewrite(dork if name in DORK_ENGINES else query, name)
        if not rw.query:
            continue
        # a resting one answered at once and ended the step there, and one a
        # sibling search renders held this search until that render was done (review 2026-11-27)
        bucket = engines.browser_bucket(mod, name, region)
        resting, _, rest_s = await rt.breakers.status(bucket)
        if resting or rt.http._lock(bucket).locked():
            passed.append(f"{name} ({f'resting {rest_s}s' if resting else 'rendered for another search now'})")
            continue
        hits, status = await engines.browser_run(name, rt.http, rt.breakers, config, rw.query, lang, region, n,
                                                 params or None, budget)
        ((kept, status),) = await _screened(rt, [_enforced(hits, status, rw, name in DORK_ENGINES, args, typed)])
        hits = merge([(status.engine, kept)], max_results)
        return [(status.engine, hits)], [status], (
            f"escalation browser: {name}'s results page in the real browser: {len(hits)} results"
            + (f"; passed over: {', '.join(passed)}" if passed else ""))
    return [], [], ("escalation browser: no web engine with a results page for the browser was left to try"
                    + (f"; passed over: {', '.join(passed)}" if passed else ""))


async def _searxng_step(rt, dork, lang, region, n, params, args, typed, max_results, budget):
    found, statuses, notes = await searxng.search(rt, dork, lang, region, n, params.get("time"), budget)
    # an instance is an engine without a dialect: the query's own operators
    # hold on its hits too, and the screen's note is its status's (review 2026-11-27)
    at = {s.engine: i for i, s in enumerate(statuses)}
    held = await _screened(rt, [_enforced(hits, statuses[at[label]], None, False, args, typed) for label, hits in found])
    for kept, status in held:
        statuses[at[status.engine]] = status
    lists = [(status.engine, kept) for kept, status in held]
    hits = merge(lists, max_results)
    asked = ", ".join(s.engine for s in statuses) or "none"
    what = f"{len(hits)} results from {held[0][1].engine}" if hits else f"no instance answered (asked: {asked})"
    return lists, statuses, "; ".join([f"escalation searxng: {what}", *notes])


def _unknown(config, name):
    """the status of an engine name that is neither an engine nor a set:
    the nearest names (a typo), else the set names. engines.run answered it
    with the whole catalog of names (2026-10-30)."""
    close = difflib.get_close_matches(name, [*engines.names(config), *config.ENGINE_SETS], n=3, cutoff=0.6)
    hint = f"did you mean {' or '.join(close)}?" if close else f"sets: {', '.join(config.ENGINE_SETS)};"
    return EngineStatus(engine=name, ok=False, count=0,
                        note=f"no engine or set named {name!r}; {hint} engines_status lists them all")


# no count of the query's words in the note: chinese counts a word per two
# characters, and "6 words" for five terms read as a miscount (trial 2026-10-30)
_WORD_LIMIT = "not asked: it finds only pages holding every word, so only queries of at most"


def _left_out(config, names, named, query):
    """(the engines to ask, [EngineStatus] of those left out): the site
    engines past SITE_ENGINES_PER_SEARCH, and an engine with MAX_WORDS
    (wikipedia, which finds only pages holding every word) for a longer
    query unless the caller named it itself (`named`; a set does not count)."""
    site_engines = [e for e in names if e in config.SITE_ENGINES]
    skipped = [EngineStatus(engine=e, ok=False, count=0, note=(
        f"a search runs at most {SITE_ENGINES_PER_SEARCH} site engines; name it in another query"))
        for e in site_engines[SITE_ENGINES_PER_SEARCH:]]
    words = word_count(query)
    for e in names:
        limit = getattr(engines.MODULES.get(e), "MAX_WORDS", None)
        if limit and words > limit and e not in named:
            # short, and kept out of the summary (_WORD_LIMIT): its longer note came with nearly
            # every query of a call and read as noise (fresh-agent trial 2026-12-06)
            skipped.append(EngineStatus(engine=e, ok=False, count=0, note=f"{_WORD_LIMIT} {limit} words"))
    out = {s.engine for s in skipped}
    return [e for e in names if e not in out], skipped


def flight_owner(rt):
    """the id runtime.close cancels a flight by. a wrapper with limits of its
    own (_Bounded, made by with_limits) counts as the runtime it wraps: keyed by the
    wrapper, its runs outlived close, and a later wrapper at the same
    address joined them (review 2026-11-25)."""
    return id(getattr(rt, "_rt", rt))


def _queue_full(name):
    return [], EngineStatus(engine=name, ok=False, count=0, note=(
        f"rate limited here: {ENGINE_QUEUED} runs of {name} are running or waiting in this process; "
        f"use other engines meanwhile, or call again later with fewer queries"))


async def _run_engine(rt, name, query, lang, region, n, params, cache_only):
    try:
        args = (name, rt.http, rt.breakers, rt.cache, rt.config, query, lang, region, n, params)
        if cache_only:
            try:
                async with asyncio.timeout(CACHE_LOOKUP_S):
                    hits, status = await engines.cached_run(*args) or _queue_full(name)
            except TimeoutError:
                return _queue_full(name)
        else:
            hits, status = await engines.run(*args)
        if site := rt.config.SITE_ENGINES.get(name):
            for hit in hits:
                hit._carrier = hit._carrier or site[0]
        return hits, status
    except Exception as e:
        # a provider or its cache can fail before the handler in engines.run. preserve the other results.
        log.exception("engine %s: run failed", name)
        return [], EngineStatus(engine=name, ok=False, count=0, note=net.bug(e, "internal error,"))


def _flight(rt, name, query, lang, region, n, params):
    """join a shared run or start one. above the engine cap only bounded local cache reads may start."""
    loop = asyncio.get_running_loop()
    key = (flight_owner(rt), name, lang, region, n, query, tuple(sorted((k, str(v)) for k, v in (params or {}).items())))
    login = None
    if (rt.config.SITE_ENGINES.get(name) or (name,))[0] in ("github", "github_code"):
        # keep CLI discovery inside the engine deadline. until it resolves, a run has no shareable identity.
        login = engines.github.current(rt.config)
        key = (*key, engines.github.cache_scope(login) if login is not None else object())
    task = _INFLIGHT.get(key)
    if task is not None and task.get_loop() is loop:
        return task
    active = [k for k, t in _INFLIGHT.items() if k[:2] == key[:2] and t.get_loop() is loop]
    probes = sum(k[-1] == "cache" for k in active)
    cache_only = len(active) - probes >= ENGINE_QUEUED
    if cache_only:
        # keep probes separate from real runs. a cache miss must never start network work.
        key = (*key, "cache")
        task = _INFLIGHT.get(key)
        if task is not None and task.get_loop() is loop:
            return task
        if rt.cache is None or probes >= MAX_QUERIES:
            return None
    # the run's own Progress, set in its context before the task copies it
    progress = net.Progress()
    token = net.PROGRESS.set(progress)
    try:
        with engines.github.pinned(login) if login is not None else contextlib.nullcontext():
            task = asyncio.ensure_future(_run_engine(rt, name, query, lang, region, n, params, cache_only))
    finally:
        net.PROGRESS.reset(token)
    _INFLIGHT[key] = task
    _PROGRESS[task] = progress

    def landed(t):
        if _INFLIGHT.get(key) is t:
            del _INFLIGHT[key]
        if not t.cancelled() and t.exception() is not None:
            # retrieved here, or a run nobody waits for any more fails unlogged
            log.warning("engine %s: run for %r failed: %s", name, query, net.describe(t.exception()))
    task.add_done_callback(landed)
    return task


def _site_hint(config, lang, region, statuses):
    """the next step of a search no engine answered: a web search of the
    site of the first failed engine that is no default of the language. its
    site for the region before HOME: by HOME a german ebay search named
    site:ebay.com and grepapp site:grep.app (review 2026-10-31). not for an
    engine that timed out, which is slow, not walled: 'site:bing.com' for a
    slow engine sent the model elsewhere (live check 2026-10-31). not for an
    onion engine either: the web engines do not index its site, and the hint
    named site:<its .onion address> (seen live 2026-11-25). nor for one whose
    hits are on other sites (_home)."""
    defaults = set(config.ENGINES_BY_LANG.get(lang) or config.ENGINES_BY_LANG["*"])
    for s in statuses:
        if s.ok or s.engine in defaults or s.note.startswith("timed out") or engines.is_onion(s.engine):
            continue
        host = _home(config, s.engine, region)
        if host:
            return f"search with no engines named and site:{host} in the query"
    return ""


# engines whose hits are pages of other sites than their own: news outlets
# (gdelt, google_news, bing_news), the publishers behind doi.org (crossref,
# openalex, datacite), image hosts (bing_images, openverse), dailymed
# (openfda), the api's own counts (faers), d-nb.info (dnb), archived copies
# (iuphar, openlibrary_inside on archive.org) and scielo's country sites. a
# site: search of their host finds none of their hits: gdelt's failed search
# named site:gdeltproject.org (2026-11-28)
HITS_ELSEWHERE = frozenset({"gdelt", "google_news", "bing_news", "crossref", "openalex", "datacite", "bing_images",
                            "openverse", "openfda", "faers", "dnb", "iuphar", "openlibrary_inside", "scielo"})


def _home(config, name, region):
    """the site a failed engine's hits are on, for a site: search in its
    place: a site engine's first domain, a shop's site for the region, the
    module's site() (grepapp's hits are on github.com), else its HOME's.
    "" for a web engine, whose site is a search page, and for the engines
    of HITS_ELSEWHERE."""
    if name in config.SITE_ENGINES:
        # site_engine reads both shapes: [1][0] of ("startpage", "x.org")
        # was its first letter (review 2026-11-24)
        domains = engines.site_engine(config.SITE_ENGINES[name])[1]
        return domains[0] if domains else ""
    mod = engines.MODULES.get(name)
    if mod is None or name in HITS_ELSEWHERE or name in _web_engines(config):
        return ""
    if hasattr(mod, "fallback_domain"):
        return mod.fallback_domain(region)
    url = mod.site(region) if hasattr(mod, "site") else getattr(mod, "HOME", "")
    return (urlsplit(url).hostname or "").removeprefix("www.") if url else ""


class _Bounded:
    """the runtime with some of its config's time limits lowered for one
    call's work; the rest (sessions, cache, breakers) is the runtime's own.
    flight_owner and runtime.close see the runtime it wraps."""

    def __init__(self, rt, config):
        self._rt = rt
        self.config = config

    def __getattr__(self, name):
        return getattr(self._rt, name)


def with_limits(rt, *, why=None, **limits):
    """`rt` with the config values in `limits` (FETCH_MANY_DEADLINE_S,
    SEARCH_ENGINE_DEADLINE_S, ...) in place of its own. `why`, a few words
    on what set them ("what was left of research's FETCH_MANY_DEADLINE_S"),
    goes into the config's `limited_by` (setting -> words) for each value
    this changes, and fetch's messages name it in place of the setting
    (fetch.limit_name): a read research gave 40 s timed out "within 40s
    (FETCH_DEADLINE_S)" while FETCH_DEADLINE_S was 120 (2026-11-28). a value
    changed without a why is named by its setting again, one left as it was
    keeps the name it had."""
    config = vars(rt.config)
    named = dict(config.get("limited_by") or {})
    for name, value in limits.items():
        if value != config.get(name):
            if why:
                named[name] = why
            else:
                named.pop(name, None)
    return _Bounded(getattr(rt, "_rt", rt), SimpleNamespace(**{**config, **limits, "limited_by": named}))


async def search_many(rt, queries, concurrency=SEARCH_MANY_CONCURRENCY, deadline=None):
    """queries: server.Query objects. run `concurrency` at a time; engines
    within one query run in parallel anyway. the whole call ends within
    `deadline` seconds (SEARCH_MANY_WAVES x SEARCH_ENGINE_DEADLINE_S when
    None): a search started late gets what is left for its engines, and one
    with less than SEARCH_START_MIN_S left is not started and says so."""
    config = rt.config
    engine_s = float(config.SEARCH_ENGINE_DEADLINE_S)
    limit = float(deadline) if deadline is not None else SEARCH_MANY_WAVES * engine_s
    loop = asyncio.get_running_loop()
    end = loop.time() + limit
    sem = asyncio.Semaphore(concurrency)

    def failed(q, summary):
        # the search itself on its own, its arguments as given
        again = {k: getattr(q, k) for k in ("query", "lang", "region", "engines", "max_results", "params", "sites",
                                             "exclude_sites", "filetype", "time") if getattr(q, k, None)}
        return SearchReply(query=q.query, lang=q.lang or "", region=q.region or "", results=[], engines=[],
                           summary=summary, next=nextcalls.calls(("search", again)))

    done = {}

    async def one(i, q):
        reply = await one_search(q)
        done[i] = reply
        keep_partial(searches=[done[k] for k in sorted(done)])
        return reply

    async def one_search(q):
        # the wait for a turn counts too: eight queries three at a time took
        # three waves of SEARCH_ENGINE_DEADLINE_S, unbounded (review 2026-11-25)
        try:
            await asyncio.wait_for(sem.acquire(), max(0.0, end - loop.time() - SEARCH_START_MIN_S))
        except TimeoutError:
            return failed(q, f"not started within {limit:.0f}s: this call's {len(queries)} searches run {concurrency} "
                             f"at a time and the others took the time; ask it again on its own or with fewer queries")
        try:
            left = end - loop.time()
            run_rt = rt if left >= max(engine_s, float(config.ONION_SEARCH_DEADLINE_S)) else with_limits(
                rt, SEARCH_ENGINE_DEADLINE_S=min(engine_s, left),
                ONION_SEARCH_DEADLINE_S=min(float(config.ONION_SEARCH_DEADLINE_S), left))
            return await search(run_rt, q.query, q.lang, q.region, q.engines, q.max_results, q.params,
                                q.sites, q.exclude_sites, q.filetype, q.time, escalate=True, discuss=True)
        except Exception as e:  # one query's failure must not lose the others' answers; logged with its traceback
            log.exception("search_many: %r", q.query)
            return failed(q, net.bug(e, "internal error,"))
        finally:
            sem.release()

    return await asyncio.gather(*(one(i, q) for i, q in enumerate(queries)))
