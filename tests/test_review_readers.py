"""regression checks for the review of 2026-11-25 on the readers: office
documents and csv, sitemaps and feeds, flights, maps, suggest, dork_search,
the walled-site routes, forums and pdfs. offline, with literal answers."""

import asyncio
import io
import json
import zipfile
from types import SimpleNamespace

import pytest
from curl_cffi.requests.exceptions import RequestException
from selectolax.parser import HTMLParser

from weltsuche import dorks, flights as fl, formats, forums, maps, pdftext, sites
from weltsuche import suggest as sg
from weltsuche.models import EngineStatus, Hit, SearchReply

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _docx(body):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")
    return buf


# -- formats --------------------------------------------------------------------------

def test_one_huge_text_node_is_cut_while_it_streams(monkeypatch):
    # the parser held a whole text node until it ended: 800 mib in one <w:t>
    monkeypatch.setattr(formats, "XML_MAX_NODE", 1000)
    monkeypatch.setattr(formats, "_CHUNK", 256)
    doc = _docx("<w:p><w:r><w:t>hello</w:t></w:r></w:p><w:p><w:r><w:t>" + "x" * 5000 + "</w:t></w:r></w:p>")
    text, _, notes = formats.office_text(doc, "docx", 100_000)
    assert text == "hello"
    assert notes == ["cut: word/document.xml: one xml node runs past 1,000 bytes"]


def test_a_csv_cell_past_the_field_limit_keeps_the_rows_before_it():
    body = b"a,b\n1,2\n3," + b"x" * 140_000 + b"\n5,6\n"
    text, _, notes = formats.office_text(io.BytesIO(body), "csv", 100_000)
    assert text == "|a|b|\n|---|---|\n|1|2|"
    assert notes == ["rows from line 3 on not read: field larger than field limit (131072)"]


def test_sitemap_and_feed_say_why_they_stopped():
    stopped = []
    cut = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://example.com/a</loc></url><url><loc>x'
    assert formats.sitemap(cut, stopped=stopped) == ("urlset", [("https://example.com/a", "")])
    assert stopped == ["broken xml (no element found: line 1, column 114)"]
    stopped = []
    broken = "<rss><channel><item><title>one</title><link>https://example.com/1</link></item><item>&nbsp;</item>"
    assert [i["url"] for i in formats.feed(broken, stopped=stopped)] == ["https://example.com/1"]
    assert stopped == ["broken xml (undefined entity: line 1, column 85)"]
    whole = []
    formats.sitemap('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>', stopped=whole)
    assert whole == []


# -- flights --------------------------------------------------------------------------

def _flights_rt(get, profiles=("chrome", "safari", "firefox", "edge", "chrome_android", "safari_ios")):
    async def nothing(*a):
        return None

    return SimpleNamespace(http=SimpleNamespace(profiles=lambda: list(profiles), get=get),
                           cache=SimpleNamespace(get=nothing, put=nothing), breakers=SimpleNamespace(open=nothing),
                           config=SimpleNamespace(BREAKER_RATE_LIMIT_S=600))


def test_flights_stops_after_two_network_faults():
    # six profiles of curl's 25 s each were 150 s
    asked = []

    async def get(session, url, **kw):
        asked.append(kw["impersonate"])
        raise RequestException("Timeout: curl: (28) Operation timed out")

    reply = asyncio.run(fl.flights(_flights_rt(get), "FRA", "LIS", "2030-05-01"))
    assert asked == ["chrome", "safari"]
    assert reply.error.endswith("no further profile tried after 2 network faults")


def test_flights_stops_at_its_deadline(monkeypatch):
    monkeypatch.setattr(fl, "DEADLINE_S", 0.3)
    monkeypatch.setattr(fl, "MIN_STEP_S", 0.1)
    asked = []

    async def get(session, url, **kw):
        asked.append(kw["impersonate"])
        await asyncio.sleep(10)

    reply = asyncio.run(fl.flights(_flights_rt(get), "FRA", "LIS", "2030-05-01"))
    assert asked == ["chrome"]
    assert reply.error.endswith("chrome: no answer within 0.3s; no further profile tried: the search's 0.3s were used up")


def _flight(price, best=False):
    return fl.Flight(price=price, currency="EUR", airlines=["X"], stops=0, departure="d", arrival="a",
                     duration="1h", is_best=best)


def test_cheapest_is_of_every_flight_found():
    found = [_flight(300, best=True), _flight(200), _flight(100)]
    assert fl._cheapest(found, found[:2]) == ("100 EUR: X, nonstop, d -> a, 1h (not among the flights shown; "
                                              "raise max_results to see it)")
    assert fl._cheapest(found, found).endswith("(flights[2])")


def test_flights_refuses_a_negative_price_and_odd_airline_codes():
    async def get(session, url, **kw):
        raise AssertionError("nothing is searched")

    rt = _flights_rt(get)
    assert asyncio.run(fl.flights(rt, "FRA", "LIS", "2030-05-01", max_price=-5)).error == \
        "not searched: max_price -5 is below 0"
    assert asyncio.run(fl.flights(rt, "FRA", "LIS", "2030-05-01", airlines=["LH", "lufthansa"])).error == \
        "not searched: airlines: LUFTHANSA is not a two-character iata airline code (LH, U2) or one of " \
        "STAR_ALLIANCE, ONEWORLD, SKYTEAM"


# -- maps -----------------------------------------------------------------------------

def test_a_small_search_answer_without_either_place_list_is_drift():
    with pytest.raises(maps.MapsError, match="neither place list"):
        maps.parse_search([None, "x"], 500)
    # google found nothing: its reading of the query is still there
    assert maps.parse_search([["q", [], None, 1]], 500) == []


@pytest.mark.parametrize("query, what", [
    ("Kaffee in der Nähe", "Kaffee"), ("cafe near me now", "cafe"), ("pizza in my area", "pizza"),
    ("cafe nearby", "cafe"),
])
def test_near_me_phrases(query, what):
    assert maps.split_near(query) == (what, "") and maps.near_me(query)


def test_near_a_place_is_still_a_place():
    assert maps.split_near("restaurant near Times Square now") == ("restaurant", "Times Square now")
    assert not maps.near_me("restaurant near Times Square now")


def test_car_park_is_parking():
    assert maps.category_of("car park")[1] == "parking"


def test_matrix_cells_name_the_table_error(monkeypatch):
    async def located(rt, texts, lang, notes, what):
        return [maps.Spot(t, t, 45.5, -73.56, "test") for t in texts]

    async def down(rt, service, url, params, lang, **kw):
        raise maps.MapsError(f"{service}: http 503")

    monkeypatch.setattr(maps, "_locate_all", located)
    monkeypatch.setattr(maps, "_open_get", down)
    reply = asyncio.run(maps._matrix(SimpleNamespace(), ["a"], ["b"], "driving", "en", True))
    assert reply.error == "no table: osrm: http 503; fossgis: http 503"
    assert reply.rows[0].cells[0].note == "no table: osrm: http 503; fossgis: http 503"


# -- suggest --------------------------------------------------------------------------

def test_baidu_su_reads_a_suggestion_with_a_bracket():
    # the pattern stopped at the first ] before a comma: '["a],'
    text = 'window.baidu.sug({q:"a",p:false,s:["a],b","c"]});'
    assert sg.parse_baidu_su(text).items == ["a],b", "c"]


# -- dork_search ----------------------------------------------------------------------

def test_dork_search_filters_hits_by_search_s_rule(monkeypatch):
    urls = ["https://arxiv.org/pdf/2310.06825", "https://example.com/a.html"]

    async def search(rt, query, lang=None, region=None, engines_arg=None, **kw):
        return SearchReply(query=query, lang="en", region="", summary="",
                           results=[Hit(title="t", url=u, engines=["bing"]) for u in urls],
                           engines=[EngineStatus(engine="bing", ok=True, count=len(urls))])

    monkeypatch.setattr("weltsuche.search.search", search)
    from weltsuche import settings
    rt = SimpleNamespace(config=SimpleNamespace(**settings._keys(settings.EXAMPLE)),
                         breakers=SimpleNamespace(status=lambda name: _not_resting()))
    # naver takes no filetype:, so its hits are filtered by the type
    reply = asyncio.run(dorks.dork_search(rt, "papers", "mistral 7b", engines=["naver"], limit=1))
    assert not reply.error and dorks.rewrite(reply.runs[0].query, "naver").filetype == "pdf"
    assert [h.url for h in reply.results] == ["https://arxiv.org/pdf/2310.06825"]


async def _not_resting():
    return False, "", 0


# -- sites ----------------------------------------------------------------------------

def test_json_nested_past_the_reader_is_no_route_bug():
    deep = "[" * 200_000
    assert sites.json_scripts(f'<script type="application/json">{deep}</script>') == []
    assert sites._js_value(f"var x = {deep};", "var x") is None
    assert sites.tiktok_scope(f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{deep}</script>') == {}
    assert sites.tiktok_scope('<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">[1]</script>') == {}


def test_json_scripts_is_linear_on_unclosed_tags():
    import time
    page = '<script type="application/json">{"a": 1}</script>' + '<script type="application/json">' * 4000
    started = time.monotonic()
    assert sites.json_scripts(page) == [{"a": 1}]
    assert time.monotonic() - started < 0.5


def test_caption_url_loses_fmt_wherever_it_stands():
    assert sites._without_fmt("https://www.youtube.com/api/timedtext?fmt=srv3&v=x&lang=en") == \
        "https://www.youtube.com/api/timedtext?v=x&lang=en"
    assert sites._without_fmt("https://www.youtube.com/api/timedtext?v=x&fmt=json3") == \
        "https://www.youtube.com/api/timedtext?v=x"


def test_transcript_reads_odd_starts_and_names_a_changed_format():
    xml = '<transcript><text start="0">one</text><text start="inf">two</text><text start="31">three</text></transcript>'
    assert sites._transcript(xml) == "[0:00] one two\n[0:31] three"
    with pytest.raises(ValueError, match="youtube's format changed"):
        sites._transcript('<timedtext format="3"><body><p t="0">one</p></body></timedtext>')


def test_counts_and_numbers_that_are_none():
    assert sites._n(float("inf")) == "inf"
    assert sites._n("12K") == "12K"
    assert sites._int("3:20") is None and sites._int("nan") is None and sites._int("42.7") == 42


def test_frontends_get_only_the_keys_they_need():
    parts = sites.urlsplit("https://www.reddit.com/r/x/top/?t=week&share_id=abc&utm_source=share")
    assert sites._path_with("sort", "t", "q", "restrict_sr", "type")(parts) == "/r/x/top/?t=week"
    assert sites._path_with()(sites.urlsplit("https://www.instagram.com/p/x/?igsh=abc")) == "/p/x/"
    assert sites._nitter_path(sites.urlsplit("https://x.com/jack/status/20?s=20&t=abc")) == "/jack/status/20"


def test_bluesky_replies_that_are_gone_say_so():
    thread = {"post": {"author": {"handle": "a"}, "record": {"text": "hi", "createdAt": "2026-11-25"}},
              "replies": [{"$type": "app.bsky.feed.defs#notFoundPost", "uri": "at://x", "notFound": True},
                          {"$type": "app.bsky.feed.defs#blockedPost", "uri": "at://y", "blocked": True}]}
    out = []
    sites._bluesky_lines(thread, 0, out)
    assert out[1:] == ["  - [deleted post]", "  - [blocked post]"]
    feed = {"feed": [{"post": {"author": {"handle": "a"}, "record": {"text": "x"}}, "reason": {"$type": None}}]}
    assert "repost of" not in sites.bluesky_profile_text({"handle": "a"}, feed)


def test_hn_counts_the_comments_it_does_not_show():
    leaf = {"text": "deep", "author": "z", "children": [{"text": "deeper", "author": "y", "children": []}]}
    node = leaf
    for depth in range(sites.HN_COMMENT_DEPTH + 1):
        node = {"text": f"c{depth}", "author": "x", "children": [node]}
    text, count = sites.hn_text({"title": "t", "children": [node]})
    assert count == sites.HN_COMMENT_DEPTH + 1
    assert text.endswith(f"(2 replies nested past {sites.HN_COMMENT_DEPTH + 1} levels not shown)")


@pytest.mark.parametrize("css, html, why", [
    (".tgme_widget_message_error", '<div class="tgme_widget_message_error" dir="auto">Post not found</div>',
     "Post not found"),
    (".ebmMessage", '<div class="ebmMessage">Entweder funktioniert der Link nicht oder der Beitrag wurde entfernt.</div>',
     "Entweder funktioniert der Link nicht oder der Beitrag wurde entfernt."),
    (".EmbedError", '<div class="EmbedError"><svg></svg><span class="ErrorText">Thread not available</span></div>',
     "Thread not available"),
])
def test_an_embed_of_a_deleted_post_is_gone(css, html, why):
    by_label = {r.label: r for s in sites.SITES for r in s.routes if isinstance(r, sites.Load)}
    route = next(r for r in by_label.values() if r.gone is not None and r.gone(html))
    assert route.gone(html) == why
    assert route.gone('<div class="tgme_widget_message_text">a post</div><div class="ebmMessageX"></div>') == ""
    assert {by_label[k].gone is not None for k in ("telegram embed", "instagram embed", "threads embed")} == {True}


def test_a_null_here_and_there_is_read_as_missing():
    assert sites.imdb_name_text({"nameText": {"text": "A"}, "primaryProfessions": [{"category": None}],
                                 "knownFor": {"edges": [None, {"node": None},
                                                        {"node": {"title": {"id": "tt1", "titleText": {"text": None},
                                                                            "releaseYear": None}}}]}}) == \
        ("A", "A\nknown for:\n-  () https://www.imdb.com/title/tt1/")
    with pytest.raises(sites.ApiError, match="no post in the answer"):
        sites.x_conversation_text({"status": "gone"})


def test_a_host_under_a_sites_own_is_no_mastodon_server():
    assert sites.match("https://alice.medium.com/@alice") is None
    assert sites.match("https://mastodon.example/@alice").name == "mastodon"


def test_quora_indent_of_odd_values():
    doc = json.dumps({"sections": [{"indent": "x", "spans": [{"text": "a"}]}, {"indent": 10 ** 9, "spans": [{"text": "b"}]}]})
    assert sites._quora_rich(doc) == "a\n" + "  " * 10 + "b"


def test_bilibili_and_fxtwitter_durations_that_are_no_number():
    text = sites.bilibili_text({"title": "t", "duration": "3:20"}, [])
    assert "0:00" in text
    lines = sites._fx_status_lines({"text": "x", "author": {}, "media": {"all": [{"type": "video", "duration": "n/a"}]}})
    assert not any(line.startswith("[video") for line in lines)


# -- forums and pdfs ------------------------------------------------------------------

def test_forum_reaction_counts_with_a_unit():
    assert forums._count("1.2K") == 1200 and forums._count("1,234") == 1234 and forums._count("3M") == 3_000_000
    post = HTMLParser('<article><div class="reactionsBar"><bdi>alice</bdi> and 1.2K others</div></article>').css_first("article")
    assert forums._xf_reactions(post) == "1201 reactions"


def test_a_pdf_whose_info_breaks_keeps_its_text(monkeypatch):
    class Page:
        def extract_text(self):
            return "page one"

    class Reader:
        is_encrypted, pages, resolved_objects = False, [Page()], {}

        def __init__(self, source):
            pass

        @property
        def metadata(self):
            raise KeyError("/Info")

    monkeypatch.setattr(pdftext, "PdfReader", Reader)
    assert pdftext.pdf_text(b"%PDF", 10) == ("page one", "", ["the pdf's title could not be read (KeyError)"], True)


@pytest.mark.parametrize("ts", [float("inf"), "nan", 1e20, 1e12, "soon"])
def test_a_timestamp_past_any_calendar_is_no_date(ts):
    assert sites._iso(ts) == ""


def test_a_timestamp_is_its_day():
    assert sites._iso(1700000000) == "2023-11-14"
