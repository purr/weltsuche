"""offline tests of the news, image and book engines gdelt, tagesschau,
openverse, wikicommons, openlibrary_inside, internetarchive and dnb. their
parsers read answers captured live on 2026-11-28 (tests/pages/<engine>/,
trimmed to the fields the parsers read), their requests are checked for what
they send, and engines.run for how it rests them. no network.
run: uv run --frozen pytest -q tests/test_engines_media.py"""

import json
from datetime import date

import pytest

from tests.helpers import PAGES, NullCache, QueueHttp, QuietBreakers, check_renamed_and_empty, config, json_resp, resp, run
from weltsuche import engines as engines_mod
from weltsuche import net
from weltsuche.engines import dnb, gdelt, internetarchive, openlibrary_inside, openverse, tagesschau, wikicommons
from weltsuche.engines.common import ParseError, QueryError


def page(path):
    return (PAGES / path).read_text(encoding="utf-8")


def answer(body):
    """an http 200 answer with `body`, as json when it is no string."""
    return json_resp(200, body if isinstance(body, str) else json.dumps(body))


# the answers the apis gave a query without a match (2026-11-28)
TAGESSCHAU_EMPTY = {"details": "https://www.tagesschau.de/api2u/search", "searchText": "x", "pageSize": 30,
                    "resultPage": 0, "totalItemCount": 0, "searchResults": [], "type": "search"}
OPENVERSE_EMPTY = {"result_count": 0, "page_count": 0, "page_size": 20, "page": 1, "results": []}
INSIDE_EMPTY = {"took": 38, "timed_out": False, "hits": {"total": 0, "max_score": None, "hits": []},
                "all_words_fallback": True}
ARCHIVE_EMPTY = {"responseHeader": {"status": 0, "QTime": 54}, "response": {"numFound": 0, "start": 0, "docs": []}}


@pytest.mark.parametrize("mod, renamed, empty", [
    (tagesschau, {"totalItemCount": 1, "results": [{"title": "x"}]}, TAGESSCHAU_EMPTY),
    (openverse, {"result_count": 1, "items": [{"title": "x"}]}, OPENVERSE_EMPTY),
    (wikicommons, {"batchcomplete": True, "query": {"results": [{"title": "File:x.jpg"}]}}, {"batchcomplete": True}),
    (openlibrary_inside, {"hits": {"total": 1, "docs": [{"fields": {}}]}}, INSIDE_EMPTY),
    (internetarchive, {"response": {"numFound": 1, "items": [{"identifier": "x"}]}}, ARCHIVE_EMPTY),
    (gdelt, {"items": [{"url": "https://example.com/a"}]}, {}),
], ids=lambda v: getattr(v, "NAME", ""))
def test_an_answer_under_another_key_is_drift_and_the_empty_one_no_results(mod, renamed, empty):
    check_renamed_and_empty(mod, renamed, empty)


@pytest.mark.parametrize("mod, body", [
    # the fuzz harness gave gdelt "articles": true, and the TypeError of
    # iterating it went out as a weltsuche bug (2026-11-28)
    (gdelt, {"articles": True}),
    (openlibrary_inside, {"hits": {"total": 1, "hits": 5}}),
    (internetarchive, {"response": {"numFound": 1, "docs": True}}),
    (tagesschau, {"searchResults": 3}),
    (openverse, {"results": True}),
    (wikicommons, {"batchcomplete": True, "query": {"pages": 7}}),
], ids=lambda v: getattr(v, "NAME", ""))
def test_a_result_list_that_is_no_list_is_drift(mod, body):
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(mod.search(QueueHttp(answer(body)), "x", "de", None, 5))


@pytest.mark.parametrize("mod, status, headers, breaker, seconds", [
    # "rest it on 504": openverse answered 504 with retry-after 120 (sweep 4)
    (openverse, 504, {"Retry-After": "120"}, "openverse", 120),
    # search inside shares open library's limit, and its 429 rests both
    (openlibrary_inside, 429, {"Retry-After": "30"}, "openlibrary", 30),
    # gdelt's 429 has no retry-after (2026-11-28): BREAKER_RATE_LIMIT_S, 700 here
    (gdelt, 429, {}, "gdelt", 700),
], ids=lambda v: getattr(v, "NAME", None))
def test_a_refusal_rests_the_engines_breaker_as_long_as_asked(monkeypatch, mod, status, headers, breaker, seconds):
    monkeypatch.setitem(engines_mod.MODULES, mod.NAME, mod)
    breakers = QuietBreakers()
    hits, status_ = run(engines_mod.run(mod.NAME, QueueHttp(resp(status, "busy", headers=headers)), breakers,
                                        NullCache(), config(BREAKER_RATE_LIMIT_S=700), "eiffel tower", "en", "us", 5))
    assert hits == [] and not status_.ok
    assert [(name, s) for name, s, _ in breakers.opened] == [(breaker, seconds)]
    assert f"resting {seconds}s" in status_.note


# -- news: gdelt ------------------------------------------------------------------------------

GDELT_HITS = [
    {"title": "50 Zentimeter hoch – Hochwasser - Mauer soll Rannersdorf künftig schützen",
     "url": "https://www.heute.at/s/hochwasser-mauer-soll-rannersdorf-kuenftig-schuetzen-120283608",
     "snippet": "heute.at · German, Austria · 2026-11-21 14:30 UTC"},
    # gdelt's spaces before punctuation taken out
    {"title": "Unwetter: Erst Feuer mit 31 Toten, jetzt Hochwasser",
     "url": "https://www.bild.de/news/ausland/unwetter-erst-feuer-mit-31-toten-jetzt-hochwasser-6b000edfb237b5b41c9a21d0",
     "snippet": "bild.de · German, Germany · 2026-11-21 13:30 UTC"},
    {"title": "Sturmwellen und Fluten in Kalifornien - Pier bricht ein",
     "url": "https://www.onvista.de/news/2026/11-25-sturmwellen-und-fluten-in-kalifornien-pier-bricht-ein-0-10-26580603",
     "snippet": "onvista.de · German, Germany · 2026-11-26 02:15 UTC"},
]


def test_gdelt_reads_its_articles_and_sends_the_time_as_its_timespan():
    http = QueueHttp(answer(page("gdelt/artlist.json")), answer({}))
    assert run(gdelt.search(http, "flood sourcelang:german", "en", "us", 5, {"time": "week"})) == GDELT_HITS
    # a year is its whole window: no timespan
    assert run(gdelt.search(http, "flood", "en", "us", 300, {"time": "year"})) == []
    assert http.sent == [
        ("https://api.gdeltproject.org/api/v2/doc/doc", {"query": "flood sourcelang:german", "mode": "artlist",
                                                         "format": "json", "maxrecords": 5, "sort": "hybridrel",
                                                         "timespan": "7d"}),
        ("https://api.gdeltproject.org/api/v2/doc/doc", {"query": "flood", "mode": "artlist", "format": "json",
                                                         "maxrecords": 250, "sort": "hybridrel"}),
    ]


def test_gdelts_message_about_a_query_is_a_query_error():
    # its answer to "ab", seen live 2026-11-28: http 200, text/html, no markup
    said = resp(200, "Your search contained a keyword that was too short.\n",
                headers={"Content-Type": "text/html; charset=utf-8"})
    with pytest.raises(QueryError, match=r"^gdelt: Your search contained a keyword that was too short\.$"):
        run(gdelt.search(QueueHttp(said), "ab", "en", "us", 5))


def test_an_english_query_answered_in_german_is_no_decoy(monkeypatch):
    # none of the german titles holds "flood": judged as a results page, the
    # answer was a decoy and the engine failed
    monkeypatch.setitem(engines_mod.MODULES, "gdelt", gdelt)
    hits, status = run(engines_mod.run("gdelt", QueueHttp(answer(page("gdelt/artlist.json"))), QuietBreakers(),
                                       NullCache(), config(), "flood", "en", "us", 5))
    assert status.ok and [h.url for h in hits] == [h["url"] for h in GDELT_HITS]


# -- news: tagesschau -------------------------------------------------------------------------

TAGESSCHAU_HITS = [
    {"title": "L170 ist teilweise wieder befahrbar",
     "url": "https://www.sr.de/sr/home/nachrichten/panorama/hangrutsch_L170_teiloeffnung_100.html",
     "snippet": "Saarland · Die L170 zwischen Wallerfangen und Dillingen war seit dem Pfingsthochwasser vor über zwei "
                "Jahren gesperrt. · 2026-11-26 09:22 UTC"},
    {"title": "L170 nach Hangrutsch Ende der Woche teilweise wieder befahrbar",
     "url": "https://www.sr.de/sr/sr3/themen/hangrutsch_L170_Teiloeffnung_100.html",
     "snippet": "Saarland · Die L170 zwischen Wallerfangen und Dillingen ist seit dem Pfingsthochwasser vor über zwei "
                "Jahren gesperrt. · 2026-11-24 16:55 UTC"},
    {"title": "Wind drückt Meerwasser in die Oder - erhöhte Wasserstände",
     "url": "https://www.rbb24.de/panorama/beitrag/2026/11/hochwasser-warnung-ostsee-wind-oder-fluss-brandenburg-"
            "uckermark-wetter-katwarn.html",
     "snippet": "Brandenburg · 2026-11-23 13:00 UTC"},
    # the videos after the stories, though the api listed the first one second
    {"title": "Nach Hangrutsch: L170 Ende der Woche teilweise wieder befahrbar",
     "url": "https://www.tagesschau.de/multimedia/video/sr-teil-der-l170-wieder-teilweise-befahrbar-100.html",
     "snippet": "video · 2026-11-25 08:08 UTC · stream https://srod-vh.akamaihd.net/i/media/FS/BE/"
                "BE_SRDE-261124-173805_nosubs_,M,N,L,P,H,.mp4.csmil/master.m3u8"},
    {"title": "Länder und Kommunen müssen sich auf mehr Extremwetterlagen einstellen",
     "url": "https://www.tagesschau.de/multimedia/video/video-1687600.html",
     "snippet": "video · 2026-11-21 16:18 UTC · mp4 https://tagesschau-progressive.ard-mcdn.de/video/2026/1121/"
                "TV-20261121-1705-5400.webs.h264.mp4"},
]


def test_tagesschau_puts_the_stories_before_the_videos():
    assert tagesschau.parse(json.loads(page("tagesschau/search.json"))) == TAGESSCHAU_HITS


def test_tagesschau_keeps_the_hits_of_the_time_asked_for_by_their_utc_date():
    kept = tagesschau.parse(json.loads(page("tagesschau/search.json")), since=date(2026, 11, 24))
    assert [h["title"] for h in kept] == [TAGESSCHAU_HITS[i]["title"] for i in (0, 1, 3)]
    # 00:30 in germany is the day before in utc
    late = {"title": "x", "date": "2026-11-24T00:30:00.000+01:00", "type": "story", "shareURL": "https://example.com/x"}
    assert tagesschau.to_hit(late, since=date(2026, 11, 24)) is None
    assert tagesschau.to_hit(late)["snippet"] == "2026-11-23 23:30 UTC"


def test_tagesschau_asks_for_one_full_page_and_gives_n_hits():
    http = QueueHttp(answer(page("tagesschau/search.json")))
    hits = run(tagesschau.search(http, "Hochwasser", "de", "de", 2, {"time": "month"}))
    assert hits == TAGESSCHAU_HITS[:2]
    assert http.sent == [("https://www.tagesschau.de/api2u/search/",
                          {"searchText": "Hochwasser", "pageSize": 30, "resultPage": 0})]


# -- images: openverse ------------------------------------------------------------------------

def test_openverse_hits_carry_the_image_its_licence_and_creator():
    data = json.loads(page("openverse/images.json"))
    assert run(openverse.search(QueueHttp(answer(data)), "eiffel tower", "en", "us", 5)) == [
        {"title": "Eiffel Tower at dusk 2", "url": "https://www.flickr.com/photos/29314071@N00/761420786",
         "snippet": "image https://live.staticflickr.com/1427/761420786_e41d675604_b.jpg · 1024x937 · CC BY-NC-SA 2.0 "
                    "· by franz88 · flickr"},
        {"title": "Eiffel Tower at dusk", "url": "https://www.flickr.com/photos/29314071@N00/761420734",
         "snippet": "image https://live.staticflickr.com/1077/761420734_e7e90e7f09_b.jpg · 685x1024 · CC BY-NC-SA 2.0 "
                    "· by franz88 · flickr"},
        {"title": "Eiffel Tower", "url": "https://www.flickr.com/photos/25509772@N00/15399104561",
         "snippet": "image https://live.staticflickr.com/3889/15399104561_78609f1f23_b.jpg · 681x1024 · CC BY-NC-SA 2.0 "
                    "· by Eustaquio Santimano · flickr"},
    ]


@pytest.mark.parametrize("item, name", [
    ({"license": "by-sa", "license_version": "4.0"}, "CC BY-SA 4.0"),
    ({"license": "cc0", "license_version": "1.0"}, "CC0 1.0"),
    ({"license": "pdm", "license_version": "1.0"}, "public domain mark 1.0"),
    ({"license": "by", "license_version": None}, "CC BY"),
    ({}, ""),
])
def test_openverse_names_a_licence_as_people_do(item, name):
    assert openverse.licence(item) == name


def test_openverse_asks_at_most_twenty_and_for_sensitive_images_only_with_safe_search_off():
    http = QueueHttp(answer(OPENVERSE_EMPTY), answer(OPENVERSE_EMPTY))
    run(openverse.search(http, "eiffel tower", "en", "us", 50, {"safe": "off"}))
    run(openverse.search(http, "eiffel tower", "en", "us", 10, {"safe": "strict"}))
    assert [params for _, params in http.sent] == [{"q": "eiffel tower", "page_size": 20, "mature": "true"},
                                                   {"q": "eiffel tower", "page_size": 10}]


# -- images: wikimedia commons ----------------------------------------------------------------

def test_wikicommons_hits_in_the_searchs_order_with_licence_and_author():
    http = QueueHttp(answer(page("wikicommons/search.json")))
    assert run(wikicommons.search(http, "Kölner Dom", "de", "de", 5)) == [
        {"title": "Kölner Dom nachts 2013", "url": "https://commons.wikimedia.org/wiki/File:K%C3%B6lner_Dom_nachts_2013.jpg",
         # the file's address without its utm_ parameters
         "snippet": "image https://upload.wikimedia.org/wikipedia/commons/a/a1/K%C3%B6lner_Dom_nachts_2013.jpg · 7316x6823 "
                    "· CC BY-SA 3.0 de · by Thomas Wolf, www.foto-tw.de · Der Kölner Dom nachts."},
        {"title": "Kranhäuser Cologne, April 2018 -01",
         "url": "https://commons.wikimedia.org/wiki/File:Kranh%C3%A4user_Cologne,_April_2018_-01.jpg",
         "snippet": "image https://upload.wikimedia.org/wikipedia/commons/5/5f/Kranh%C3%A4user_Cologne%2C_April_2018_-01.jpg"
                    " · 5078x2804 · CC BY-SA 4.0 · by Martin Falbisoner · Panoramaansicht des Kölner Rheinufers mit den "
                    "Kranhäusern, dem Dom und Groß St. Martin."},
        {"title": "Dom (Deutzer Brücke)", "url": "https://commons.wikimedia.org/wiki/File:Dom_(Deutzer_Br%C3%BCcke).jpg",
         "snippet": "image https://upload.wikimedia.org/wikipedia/commons/9/9f/Dom_%28Deutzer_Br%C3%BCcke%29.jpg · 10000x5390"
                    " · CC BY-SA 4.0 · by Jörg Braukmann · Blick von der Deutzer Brücke zu Groß St. Martin und Dom"},
    ]
    assert http.sent == [("https://commons.wikimedia.org/w/api.php", {
        "action": "query", "format": "json", "formatversion": 2, "generator": "search",
        "gsrsearch": "filetype:bitmap|drawing Kölner Dom", "gsrnamespace": 6, "gsrlimit": 5, "prop": "imageinfo",
        "iiprop": "url|size|extmetadata", "iiextmetadatafilter": "ObjectName|ImageDescription|Artist|LicenseShortName",
        "iiextmetadatalanguage": "de"})]


@pytest.mark.parametrize("error, raised", [
    ({"code": "ratelimited", "info": "You've exceeded your rate limit."}, net.RateLimited),
    ({"code": "maxlag", "info": "Waiting for a database server."}, net.Unavailable),
    ({"code": "badvalue", "info": "Unrecognized value for parameter \"prop\"."}, QueryError),
])
def test_wikicommons_api_errors(error, raised):
    with pytest.raises(raised, match=f"commons api error {error['code']}"):
        run(wikicommons.search(QueueHttp(answer({"error": error})), "x", "en", None, 5))


def test_wikicommons_an_answer_without_its_query_or_batchcomplete_is_drift():
    with pytest.raises(ParseError):
        run(wikicommons.search(QueueHttp(answer({"warnings": {"main": {"*": "x"}}})), "x", "en", None, 5))


# -- books: open library search inside --------------------------------------------------------

def test_openlibrary_inside_hits_open_the_scan_at_the_phrase():
    http = QueueHttp(answer(page("openlibrary_inside/inside.json")))
    assert run(openlibrary_inside.search(http, "Hans Castorp", "de", None, 5)) == [
        {"title": "Thomas Mann's novel", "url": "https://archive.org/details/thomasmannsnovel0000weig?q=%22Hans%20Castorp%22",
         "snippet": "Hermann J. Weigand · 1933 · borrowable on archive.org · are analyzed as follows: ‘Hans Castorp konnte "
                    "sich, wenn er “Hans Castorp, when he rose from von einer … each other, each covet- ing the mastery "
                    "over Hans Castorp, like God and the Devil in the medieval mysteries"},
        # a scan without an open library edition, whose creator is archive.org's "n/a"
        {"title": "Thomas Mann und der deutsche Bildungsroman",
         "url": "https://archive.org/details/thomasmannundder0000na?q=%22Hans%20Castorp%22",
         "snippet": "1967 · werden in und durch Hans Castorp als Mittel des Erzahlers geleistet. Indem Hans Castorp an "
                    "fast allen auf … sichtbar macht, ist neben dem Er- zahler Hans Castorp. Wenn Hans Castorp in seinem "
                    "Gedankentraum iiber Set-"},
        {"title": "The magic mountain", "url": "https://archive.org/details/magicmountainde00mann?q=%22Hans%20Castorp%22",
         "snippet": "Thomas Mann · scan for print-disabled readers · all. H. T. L.-P. Foreword The story of Hans "
                    "Castorp, which we would here set forth, not on … grimly onward into the Alps themselves. Hans "
                    "Castorp — such was the young man's name — sat"},
        {"title": "the magic mountain", "url": "https://archive.org/details/bwb_S0-BBE-416?q=%22Hans%20Castorp%22",
         "snippet": "thomas mann h. t. lowe-porter e& gonzalo fonseca · 1924 · full text on archive.org · —capital!’” "
                    "Hans Castorp laughed. “Her Christian name is Adriatica.” ““Adriatica!”’ shouted Hans Castorp. "
                    "‘‘Priceless … : os as 7 i bre H “FORE W ORDF< The story of Hans Castorp, which we would here set "
                    "forth, not on his own"},
    ]
    assert http.sent == [("https://openlibrary.org/search/inside.json", {"q": "Hans Castorp", "limit": 5, "facets": "false"})]


def test_openlibrary_inside_leaves_out_the_books_that_hold_the_words_but_not_the_phrase():
    # open library's answer when the phrase is in no book: books with all of
    # its words anywhere, which buried a books search (2026-11-28)
    data = json.loads(page("openlibrary_inside/inside.json"))
    data["all_words_fallback"] = True
    assert run(openlibrary_inside.search(QueueHttp(answer(data)), "maschinelles Lernen Medizin", "de", None, 5)) == []


@pytest.mark.parametrize("query, sent", [
    ("es  war einmal", '"es war einmal"'),
    ('"Hans Castorp" Settembrini', '"Hans Castorp" Settembrini'),
    ("Castorp", "Castorp"),
])
def test_openlibrary_inside_gives_the_scan_the_phrase_open_library_searched(query, sent):
    assert openlibrary_inside.reader_query(query) == sent


def test_openlibrary_inside_leaves_out_a_hit_whose_identifier_is_no_list():
    # read as a list, the string's first letter made the scan's address
    good = json.loads(page("openlibrary_inside/inside.json"))["hits"]["hits"][3]
    odd = {**good, "fields": {**good["fields"], "identifier": "bwb_S0-BBE-416"}}
    hits = run(openlibrary_inside.search(QueueHttp(answer({"hits": {"total": 2, "hits": [odd, good]}})), "Hans Castorp",
                                         "de", None, 5))
    assert [h["url"] for h in hits] == ["https://archive.org/details/bwb_S0-BBE-416?q=%22Hans%20Castorp%22"]


# -- books: internet archive ------------------------------------------------------------------

def test_internetarchive_searches_texts_and_reads_strings_and_lists():
    http = QueueHttp(answer(page("internetarchive/search.json")))
    assert run(internetarchive.search(http, "thomas mann zauberberg", "de", None, 5)) == [
        {"title": "Der Zauberberg", "url": "https://archive.org/details/derzauberberg0000roma",
         "snippet": "Thomas Mann · 1930 · German"},
        # "für" composed, the description's notes joined and cut at a word
        {"title": "Gedenkschrift für Thomas Mann, 1875-1975", "url": "https://archive.org/details/isbn_8798039415",
         "snippet": "1975 · ger · 288 pages ; 21 cm; Includes bibliographical references and index; Ebel, U. "
                    "Welthaftigkeit als Welthaltigkeit.--Koopmann, H. Hanno Buddenbrook, Tonio Kröger und "
                    "Tadzio.--Reiss, G. …"},
        {"title": "Die Entwicklung des intellektualen Romans bei Thomas Mann; Untersuchungen zur Struktur von "
                  "Buddenbrooks, Königliche Hoheit und Der Zauberberg",
         "url": "https://archive.org/details/dieentwicklungde0000koop_v6d4",
         "snippet": "Koopmann, Helmut · 1971 · ger · 187 p. 23 cm; Bibliography: p. 170-174"},
        {"title": "The magic mountain = Der Zauberberg", "url": "https://archive.org/details/magicmountain00thom",
         "snippet": "Mann, Thomas, 1875-1955; Lowe-Porter, H. T. (Helen Tracy), 1876-1963 · 1969"},
    ]
    assert http.sent == [("https://archive.org/advancedsearch.php", {
        "q": "(thomas mann zauberberg) AND mediatype:texts", "rows": 5, "output": "json",
        "fl[]": ["identifier", "title", "creator", "year", "language", "mediatype", "description"]})]


def test_internetarchive_keeps_a_mediatype_the_query_names_and_says_it():
    http = QueueHttp(answer({"response": {"numFound": 1, "docs": [
        {"identifier": "der-zauberberg-1982", "mediatype": "movies", "title": "Der Zauberberg (1982) complete",
         "creator": "Hans W. Geißendörfer", "year": 1982}]}}))
    hits = run(internetarchive.search(http, "zauberberg mediatype:movies", "de", None, 5))
    assert hits == [{"title": "Der Zauberberg (1982) complete", "url": "https://archive.org/details/der-zauberberg-1982",
                     "snippet": "Hans W. Geißendörfer · 1982 · movies"}]
    assert http.sent[0][1]["q"] == "zauberberg mediatype:movies"


def test_internetarchive_a_query_it_cannot_parse_is_a_query_error():
    # what archive.org answered an unbalanced quote (2026-11-28)
    said = {"error": "a structure was opened but not closed (group open at position 1)"}
    with pytest.raises(QueryError, match="could not run the query: a structure was opened but not closed"):
        run(internetarchive.search(QueueHttp(answer(said)), '"unbalanced', "en", None, 5))


# -- books: german national library -----------------------------------------------------------

DNB_HITS = [
    {"title": "Der Zauberberg : Penguin Klassiker - Mit Übersetzung der französischen Textstellen und der "
              "autobiografischen Erzählung »Wallfahrt« von Susan Sontag",
     "url": "https://d-nb.info/1395279225",
     "snippet": "Mann, Thomas; Sontag, Susan [Verfasser eines Nachworts] · München : Penguin · 2027 · ger · 1184 Seiten "
                "· isbn 978-3-328-11545-8"},
    {"title": "A Case for Adaptive Knowledge Discovery: Concept Drift, Aggregated Measurements, and Integrating Domain "
              "Knowledge : Towards Novel Data-Efficient Learning Tasks under Uncertainty",
     "url": "https://d-nb.info/139962721X",
     "snippet": "Böhnke, Béla Hraban; Klein, Nadja [Akademischer Betreuer]; Granitzer, Michael [Akademischer Betreuer] "
                "et al. · Karlsruhe : KIT-Bibliothek · 2026 · eng · Online-Ressource · Dissertation, Karlsruhe, "
                "Karlsruher Institut für Technologie (KIT), 2026 · online: http://d-nb.info/139962721X/34 (lizenzfrei)"},
]


def test_dnb_records_with_their_creators_isbn_and_online_copy():
    http = QueueHttp(answer(page("dnb/search.xml")))
    assert run(dnb.search(http, "zauberberg", "de", "at", 5)) == DNB_HITS
    assert http.sent == [("https://services.dnb.de/sru/dnb", {
        "version": "1.1", "operation": "searchRetrieve", "query": 'woe all "zauberberg"', "recordSchema": "oai_dc",
        "maximumRecords": 5})]


@pytest.mark.parametrize("query, sent", [
    # bare words found nothing for three words that woe all found 750 records for (2026-11-28)
    ("thomas  mann zauberberg", 'woe all "thomas mann zauberberg"'),
    ('Mann "Zauberberg" \\ 1924', 'woe all "Mann \\"Zauberberg\\" \\\\ 1924"'),
    ("tit=Zauberberg and jhr>2020", "tit=Zauberberg and jhr>2020"),
])
def test_dnb_sends_plain_words_as_one_all_words_term_and_its_own_cql_as_it_is(query, sent):
    assert dnb.cql(query) == sent


def test_dnb_answers_without_records():
    assert dnb.parse(page("dnb/empty.xml")) == []
    # what the catalogue answered "tit=" (2026-11-28)
    diagnostic = ('<?xml version="1.0" encoding="UTF-8"?>\n<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">'
                  '<version>1.1</version><diagnostics><diag:diagnostic xmlns:diag="http://www.loc.gov/zing/srw/diagnostic/">'
                  "<diag:uri>info:srw/diagnostic/1/10</diag:uri><diag:details>Query syntax error</diag:details>"
                  "<diag:message>expected index or term, got EOF</diag:message></diag:diagnostic></diagnostics>"
                  "</searchRetrieveResponse>")
    with pytest.raises(QueryError, match="dnb: Query syntax error: expected index or term, got EOF"):
        dnb.parse(diagnostic)
    with pytest.raises(ParseError, match="without sru records"):
        dnb.parse('<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/"><version>1.1</version>'
                  "</searchRetrieveResponse>")
    with pytest.raises(ParseError, match="not an sru answer"):
        dnb.parse("<html><body>maintenance")
