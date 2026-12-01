"""crossref, the registry behind doi: every journal article, conference
paper, book chapter and report a publisher registered, with its doi link.
json api, no login. without an email address a client is in its public
pool: one list request a second, one at a time (crossref's blog,
"announcing changes to rest api rate limits", in force since 2025-12-01,
read 2026-11-28); ENGINE_GAP_S keeps well under it.

crossref matches any word of a query and ranks loosely: a work that names
several words of the kind of study asked for comes before one that names
the subject. so ROWS_PER_HIT times the hits wanted are fetched and a hit
must name half of the query's words and half of its subject words
(`on_topic`)."""

import logging
import re

from .common import answer_shape, api_json, hits_of, plain, query_tokens, since_date

log = logging.getLogger("weltsuche.engines.crossref")

NAME = "crossref"
HOME = "https://search.crossref.org/"
API = "https://api.crossref.org/works"

# `time` as the filter from-pub-date:yyyy-mm-dd
PARAMS = {"time": ("day", "week", "month", "year")}

_TAGS = re.compile(r"<[^>]+>")
# a jats abstract opens with a heading of its own ("Abstract", "Zusammenfassung")
_HEADING = re.compile(r"<jats:title>.*?</jats:title>", re.S)
_FIELDS = ("DOI,title,original-title,subtitle,author,issued,container-title,abstract,is-referenced-by-count,type,"
           "URL")

# a table or figure of a paper has a doi of its own (peerj registers each);
# 2 of the 5 hits for "crispr off-target" were one (2026-10-30). so has a
# peer review or a decision letter, titled after the paper it judges: 6 of
# the 10 hits for "erdafitinib clinical trial efficacy safety outcomes"
# were reviews of one dulaglutide paper (2026-11-28)
_PARTS = ("component", "peer-review")

# for that query the first 10 rows held no erdafitinib paper, 20 rows two
# and 40 rows five (2026-11-28); 40 rows came in 0.7 s
ROWS_PER_HIT = 4

# words that say what kind of study or measure a query asks for, not what it
# is about; a hit must name half of the query's other words. on 8 queries
# of 20 rows each (a drug, a gene, physics, computer science, german,
# japanese, an exact title, one word; labelled by hand, 2026-11-28) the
# share of hits on topic rose from 0.14 to 1.00 for the drug, 0.78 to 1.00
# for the gene, 0.71 to 1.00 for physics, 0.25 to 0.80 for german, and no
# relevant hit was lost. crossref's own score kept the off-topic ones (they
# score within 0.72 to 1.0 of the top) and query.bibliographic ranked as
# query does
GENERIC = frozenset("""
clinical trial trials randomized randomised controlled placebo efficacy effectiveness safety tolerability outcome
outcomes result results finding findings study studies review reviews systematic meta analysis analyses cohort case
cases report reports evidence guideline guidelines recommendation recommendations consensus comparison comparative
evaluation assessment overview survey tutorial introduction update advances progress recent current future
perspective perspectives challenges opportunities trends effect effects impact impacts influence role association
associations relationship risk risks factor factors mechanism mechanisms patients patient treatment treatments
therapy therapies therapeutic management diagnosis diagnostic prognosis prognostic mortality survival incidence
prevalence measurement determination estimation method methods approach approaches application applications
performance data use using based new novel between among versus via into after before during under over its their
which than has have were been also about against without within through other more most all any
auswirkung auswirkungen wirkung wirkungen wirksamkeit sicherheit verträglichkeit einfluss einflüsse effekt effekte
studie studien untersuchung untersuchungen analyse analysen übersicht überblick behandlung therapie therapien
ergebnis ergebnisse risiko risiken faktor faktoren folgen bedeutung rolle vergleich bewertung methode methoden ansatz
ansätze anwendung einsatz neue neuen aktuelle aktuellen stand diagnose diagnostik prognose patienten patientinnen
klinische klinischen ursachen prävalenz inzidenz mortalität auf aus bei beim dem den des nach über unter vom zum zur
sich oder auch als durch gegen ohne sowie zwischen sind wird werden nicht einer eines einem einen
étude études analyse analyses effet effets impact traitement traitements évaluation résultats revue rôle risque
risques facteurs efficacité sécurité méthode méthodes approche nouvelle nouveau sur dans par aux est sont entre chez
estudio estudios análisis efecto efectos impacto tratamiento evaluación resultados revisión papel riesgo factores
eficacia seguridad pacientes método métodos nuevo nueva sobre para como
estudo estudos análise efeito efeitos tratamento avaliação revisão risco fatores eficácia segurança novo nova uma
studio studi analisi effetto effetti impatto trattamento valutazione risultati revisione rischio fattori sicurezza
pazienti metodo metodi della delle degli nella sul sulla per
исследование исследования эффективность безопасность лечение анализ влияние результаты обзор оценка пациентов
больных факторы риск распространенность частота метод методы применение
効果 研究 治療 影響 分析 方法 評価 検討 比較 有効 安全 臨床 患者 治疗 影响 评价 效果 比较 临床 효과 연구 치료 영향 분석 평가 방법 환자 임상
""".split())

_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")


def _date(item):
    parts = ((item.get("issued") or {}).get("date-parts") or [[]])[0] or []
    return "-".join(f"{p:02d}" for p in parts if isinstance(p, int))


def _author(a):
    # an organisation as author has a name and no given or family name
    return a.get("name") or " ".join(p for p in (a.get("given"), a.get("family")) if p)


def _abstract(item):
    return " ".join(_TAGS.sub(" ", _HEADING.sub(" ", item.get("abstract") or "")).split())


def _title(item):
    """the title with its subtitle, and the original title after it when the
    work has one in another language. a japanese work keeps its japanese
    title in original-title and leaves title empty or english (j-stage
    works, 2026-11-28); titles carry markup such as <i>."""
    titles = []
    for t in [*(item.get("title") or []), *(item.get("original-title") or [])]:
        t = plain(t)
        if t and t.lower() not in (s.lower() for s in titles):
            titles.append(t)
    subtitle = plain(" ".join(item.get("subtitle") or []))
    first = f"{titles[0]}: {subtitle}" if titles and subtitle else (titles[0] if titles else subtitle)
    return f"{first} ({titles[1]})" if len(titles) > 1 else first


def _named(token, words, text):
    if _CJK.search(token):
        return token in text
    # a plural or a case ending on either side: "insulators" names insulator,
    # "magnetically" names magnetic, "klimawandels" names klimawandel
    return any(w.startswith(token) or (len(w) >= 5 and token.startswith(w) and len(token) - len(w) <= 2)
               for w in words)


def on_topic(tokens, item):
    """whether an item names at least half of the query's `tokens`
    (common.query_tokens) and half of those not in GENERIC, in its titles,
    venue, abstract, authors' family names or year."""
    if not tokens:
        return True
    # people's family names only: an organisation as author ("National Cancer
    # Institute") named "cancer" for a definition of the fgfr3 gene (2026-11-28)
    text = " ".join([_title(item), *(item.get("container-title") or []), _abstract(item), _date(item)[:4],
                     *(a.get("family") or "" for a in item.get("author") or [])]).lower()
    words = query_tokens(text)
    named = {t for t in tokens if _named(t, words, text)}
    subject = tokens - GENERIC or tokens
    return 2 * len(named) >= len(tokens) and 2 * len(named & subject) >= len(subject)


def to_hit(item):
    if item.get("type") in _PARTS:
        return None
    authors = [_author(a) for a in item.get("author") or []]
    cited = item.get("is-referenced-by-count")
    facts = [_abstract(item)[:240].rstrip(), _date(item),
             ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
             plain(" ".join((item.get("container-title") or [""])[:1])), item.get("type") or "",
             f"{cited} citations" if isinstance(cited, int) else ""]
    doi = (item.get("DOI") or "").strip()
    return {"title": _title(item), "url": f"https://doi.org/{doi}" if doi else item.get("URL") or "",
            "snippet": " · ".join(f for f in facts if f), "doi": doi}


async def search(http, query, lang, region, n, params=None):
    args = {"query": query, "rows": n * ROWS_PER_HIT, "select": _FIELDS}
    if (params or {}).get("time"):
        args["filter"] = f"from-pub-date:{since_date(params['time']).isoformat()}"
    data = await api_json(http, NAME, API, query, params=args)
    tokens = query_tokens(query)
    with answer_shape():
        # read strictly: an empty answer has its message.items too (seen
        # 2026-11-28), so one without them is drift, not "no results"
        items = data["message"]["items"]
        hits = hits_of(NAME, items, lambda item: to_hit(item) if on_topic(tokens, item) else None)
    if len(hits) < len(items):
        log.info("crossref: %d of %d rows left out, parts of a work or off the topic of %r",
                 len(items) - len(hits), len(items), query)
    return hits[:n]
