"""the shop engines offline: parsers against small captured pages
(tests/pages/<engine>/, cut to a few items, nothing of the visitor in them),
their url parameters, and the route through the real browser's cookies.
run: uv run --frozen pytest -q tests/test_engines_shops.py"""

import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from curl_cffi.requests.exceptions import RequestException
from selectolax.parser import HTMLParser

from tests.helpers import HANDOFF, PAGES, PUBLIC_IP, Http, JsonResp, PageResp, config, resp, run
from weltsuche import browser, net
from weltsuche import engines as engines_mod
from weltsuche.engines import airbnb, amazon, common, ebay, geizhals, idealo, kleinanzeigen


def page(engine, name="search.html"):
    return (PAGES / engine / name).read_text(encoding="utf-8")


# -- geizhals ----------------------------------------------------------------------

def test_geizhals_reads_products_and_skips_uncategorised_offers():
    # captured 2026-11-25: two products of geizhals.de, one without offers
    # from geizhals.at, and an uncategorised merchant offer (geizhals.de/<n>)
    assert geizhals.parse(page("geizhals")) == [
        {"title": "Samsung SSD 990 PRO, M.2", "url": "https://geizhals.de/samsung-ssd-990-pro-v109712.html",
         "snippet": "ab € 219,99 · 457 Angebote · 4.9/5 (395 Bewertungen)"},
        {"title": "Samsung SSD 990 PRO 2TB, M.2 2280 / M-Key / PCIe 4.0 x4",
         "url": "https://geizhals.de/samsung-ssd-990-pro-2tb-mz-v9p2t0bw-a2795958.html",
         "snippet": "ab € 424,96 · 73 Angebote · 4.9/5 (126 Bewertungen) · (€ 212,48 / TB) · MZ-V9P2T0BW"},
        {"title": "Lenovo ThinkPad T14s G4 (AMD), Deep Black, Ryzen 5 PRO 7540U, 32GB RAM, 512GB SSD, LTE, DE",
         "url": "https://geizhals.at/lenovo-thinkpad-t14s-g4-amd-21f80086ge-a3823779.html",
         "snippet": "keine Angebote · 21F80086GE"},
    ]


def test_geizhals_parameters():
    assert geizhals.site("at") == "https://geizhals.at/" and geizhals.site("fr") == "https://geizhals.de/"
    assert geizhals.query_params("ssd", "de", {"sort": "price_asc", "price_min": 100.0, "price_max": 399.5}) == {
        "fs": "ssd", "sort": "p", "bpmin": "100", "bpmax": "399.5"}
    # outside germany and austria: offers of merchants anywhere in the eu
    assert geizhals.query_params("ssd", "fr", {"sort": "relevance"}) == {"fs": "ssd", "hloc": "eu"}
    assert geizhals.browser_url("a b", "de", "at", {"sort": "price_desc"}) == "https://geizhals.at/?fs=a+b&sort=-p"


# -- idealo ------------------------------------------------------------------------

def test_idealo_reads_products_and_skips_shop_offers_and_tiles():
    # captured 2026-11-25: two products, one shop offer behind a POST form,
    # one "new products" tile
    hits = idealo.parse(page("idealo"))
    assert [(h["title"], h["url"]) for h in hits] == [
        ("Samsung 990 Pro 2TB", "https://www.idealo.de/preisvergleich/OffersOfProduct/202132324_-990-pro-2tb-samsung.html"),
        ("Samsung 990 Pro Heatsink 2TB (MZ-V9P2T0GW)",
         "https://www.idealo.de/preisvergleich/OffersOfProduct/202898999_-990-pro-heatsink-2tb-mz-v9p2t0gw-samsung.html")]
    assert hits[0]["snippet"].startswith("ab 390,25 € · 50 Angebote · (0,20 €/GB) · Note ∅ 1,6 · 1.350 ratings · "
                                         "interne SSD-Festplatte")
    assert hits[1]["snippet"].startswith("ab 399,99 € · 29 Angebote · (0,20 €/GB) · 1.350 ratings · interne")


def test_idealo_reads_a_product_of_another_country():
    # idealo.fr links a product to /prix/<id>/, idealo.de to /OffersOfProduct/. the summary is cut at 200
    # characters, here right after a space, which clean_hits takes off
    assert idealo.parse(page("idealo", "search-fr.html")) == [
        {"title": "Samsung 990 Pro 2 To", "url": "https://www.idealo.fr/prix/202132324/samsung-990-pro-2-to.html",
         "snippet": "à partir de 381,52 € · 20 offres · (0,19 €/Go) · Note ∅ 17/20 · 1 350 ratings · Disque dur interne "
                    "SSD, Vitesse de transfert (lecture) 7 450 Mo/s, Vitesse de transfert (écriture) 6 900 Mo/s, 1 200 "
                    "TBW, Vitesse de lecture 4K IOPS 1 400 000, Vitesse d'écriture 4K IOPS 1 550 000, 2 "}]


def test_idealo_parameters():
    assert idealo.search_url("fr") == "https://www.idealo.fr/prechcat.html"
    assert idealo.search_url("us") == "https://www.idealo.de/preisvergleich/MainSearchProductCategory.html"
    assert idealo.query_params("ssd", {"sort": "price_desc", "price_min": 300.0}) == {
        "q": "ssd", "sortKey": "maxPrice", "p": "300.0-"}
    assert idealo.query_params("ssd", {"price_min": 300, "price_max": 400}) == {"q": "ssd", "p": "300.0-400.0"}
    # p=-400.0 was answered with http 404
    assert idealo.query_params("ssd", {"price_max": 400.0}) == {"q": "ssd", "p": "0.0-400.0"}


def test_idealo_full_page_without_results_is_drift():
    with pytest.raises(common.ParseError):
        idealo.parse("<html><body>" + "<p>x</p>" * 5000 + "</body></html>")


# -- ebay --------------------------------------------------------------------------

def test_ebay_challenge_is_a_block_not_an_empty_search():
    class Http:
        async def get(self, name, url, **kw):
            return resp(200, "<html>checking your browser</html>",
                        "https://www.ebay.com/splashui/challenge?ap=1&appName=orch")

    with pytest.raises(net.Blocked, match="splashui challenge"):
        asyncio.run(ebay.search(Http(), "thinkpad", "en", "us", 5))
    assert ebay.wall(resp(403, "", "https://www.ebay.de/sch/i.html", {"server": "AkamaiGHost"})) == "akamai http 403"
    assert ebay.wall(resp(403, "", "https://www.ebay.de/sch/i.html", {"server": "nginx"})) is None


# -- the real browser's cookies ----------------------------------------------------

class CookieHttp:
    """answers each get with the next of `answers`; holds the browser
    session's cookie once `held` or after a harvest."""

    def __init__(self, answers, held=False):
        self.config, self.cookie_dir = SimpleNamespace(), Path(".")
        self.answers, self.held, self.sent, self.imported = list(answers), held, [], []

    async def import_cookies(self, name, cookies):
        self.imported.append((name, [(c["name"], c["value"], c["domain"]) for c in cookies]))
        return len(cookies)

    def session_name(self, name, impersonate=None):
        return f"{name}@{impersonate}"

    async def has_cookie(self, name, cookie, domain=None):
        return self.held and (name, cookie, domain) == ("shop-browser@firefox", "sid", "shop.example")

    async def get(self, name, url, **kw):
        self.sent.append((name, url, kw))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def harvests(monkeypatch):
    done = []

    async def harvest(rt, url, session, lang=None, **kw):
        done.append((url, session))
        rt.http.held = True
        return 3

    async def user_agent(rt):
        return "Mozilla/5.0 (test) Firefox/158.0" if rt.http.held else ""

    monkeypatch.setattr(browser, "harvest", harvest)
    monkeypatch.setattr(browser, "user_agent", user_agent)
    return done


def _wall(r):
    return "a wall" if r.status_code == 403 else None


def _get(http):
    return asyncio.run(common.browser_session_get(http, "shop", "https://www.shop.example/", "https://www.shop.example/s",
                                                  lang="de", wall=_wall, cookie="sid", params={"k": "x"}))


def test_browser_session_harvests_first_and_sends_the_browsers_identity(harvests):
    http = CookieHttp([resp(200, "page")])
    assert _get(http).text == "page"
    assert harvests == [("https://www.shop.example/", "shop-browser@firefox")]
    name, url, kw = http.sent[0]
    assert (name, url, kw["impersonate"], kw["bucket"], kw["params"]) == (
        "shop-browser@firefox", "https://www.shop.example/s", "firefox", "shop", {"k": "x"})
    assert kw["extra_headers"] == {"User-Agent": "Mozilla/5.0 (test) Firefox/158.0"}


def test_browser_session_harvests_again_once_when_its_cookies_stop_passing(harvests):
    http = CookieHttp([resp(403), resp(200, "page")], held=True)
    assert _get(http).text == "page"
    assert len(harvests) == 1 and len(http.sent) == 2
    http = CookieHttp([resp(403), resp(403)], held=True)
    with pytest.raises(net.Blocked, match="a wall"):
        _get(http)
    assert len(harvests) == 2 and len(http.sent) == 2
    # net raises a clear wall itself, check=False or not
    http = CookieHttp([net.Blocked("aws waf javascript challenge"), resp(200, "page")], held=True)
    assert _get(http).text == "page"
    assert len(harvests) == 3


def test_amazon_uses_the_browser_session_once_it_holds_cookies(harvests):
    page_html = '<div data-component-type="s-search-result" data-asin="B0X"><h2>Samsung 990 Pro</h2></div>'

    class Http(CookieHttp):
        async def has_cookie(self, name, cookie, domain=None):
            return name == "amazon-browser@firefox" and domain == "amazon.de"

    http = Http([resp(200, page_html, "https://www.amazon.de/s?k=samsung")], held=True)
    assert asyncio.run(amazon.search(http, "samsung", "de", "de", 5)) == [
        {"title": "Samsung 990 Pro", "url": "https://www.amazon.de/dp/B0X", "snippet": ""}]
    assert [name for name, _, _ in http.sent] == ["amazon-browser@firefox"]
    # the store's currency and language over what the harvest left, spaced
    # and rested as amazon.de alone
    assert http.imported == [("amazon-browser@firefox", [("i18n-prefs", "EUR", ".amazon.de"),
                                                         ("lc-acbde", "de_DE", ".amazon.de")])]
    assert http.sent[0][2]["bucket"] == "amazon:amazon.de"


def test_a_block_on_one_amazon_store_leaves_the_others_asked(monkeypatch):
    class Breakers:
        async def status(self, name):
            return (True, "blocked: aws waf", 900) if name == "amazon:amazon.de" else (False, "", 0)

        async def reserve(self, name, gap, limit=None):
            return 0.0

    class Cache:
        async def get(self, key, ttl):
            return None

        async def put(self, key, value):
            pass

    async def search(http, query, lang, region, n, params=None):
        return [{"title": "ThinkPad T14", "url": f"{amazon.store(region)}dp/B0Y", "snippet": ""}]

    monkeypatch.setattr(amazon, "search", search)
    cfg = config()
    hits, status = asyncio.run(engines_mod.run("amazon", None, Breakers(), Cache(), cfg, "thinkpad", "en", "us", 5))
    assert status.ok and [h.url for h in hits] == ["https://www.amazon.com/dp/B0Y"]
    _, status = asyncio.run(engines_mod.run("amazon", None, Breakers(), Cache(), cfg, "thinkpad", "de", "de", 5))
    assert not status.ok and "resting" in status.note


def test_amazon_goes_on_with_the_browsers_cookies_when_its_client_is_walled(harvests):
    page_html = '<div data-component-type="s-search-result" data-asin="B0Y"><h2>ThinkPad T14</h2></div>'

    class Http(CookieHttp):
        async def has_cookie(self, name, cookie, domain=None):
            return self.held and name == "amazon-browser@firefox"

        async def get(self, name, url, **kw):
            if name == "amazon":
                raise net.Blocked("chrome: aws waf javascript challenge at https://www.amazon.de")
            return await super().get(name, url, **kw)

    http = Http([resp(200, page_html, "https://www.amazon.de/s?k=thinkpad")])
    assert [h["url"] for h in asyncio.run(amazon.search(http, "thinkpad", "de", "de", 5))] == [
        "https://www.amazon.de/dp/B0Y"]
    assert harvests == [("https://www.amazon.de/", "amazon-browser@firefox")]


# -- ebay, kleinanzeigen -----------------------------------------------------------------

def test_ebay_null_search_box_is_no_results():
    page = '<html><body><div class="srp-save-null-search">Aucun objet</div>' + "<p>x</p>" * 5000 + "</body></html>"
    assert ebay.parse(page) == []


def test_ebay_titles_lose_the_screen_reader_tail():
    # the s-card markup ebay.com and ebay.de serve: the title text, then a
    # span.clipped for screen readers in the same box
    def card(item, title, tail):
        return (f'<li class="s-card"><a href="https://www.ebay.de/itm/{item}?hash=x"><div class="s-card__title">'
                f'<span class="su-styled-text primary default">{title}</span><span class="clipped">{tail}</span>'
                f'</div></a><div class="s-card__attribute-row">EUR 129,00</div></li>')
    page = ("<html><body><ul>" + card("111", "Lenovo ThinkPad X220 i5", "Wird in neuem Fenster oder Tab geöffnet")
            + card("222", "ThinkPad X220 Akku", "Opens in a new window or tab")
            # ebay.fr writes the tail in french, which a match on english and
            # german words left on the title (the wording is not a capture)
            + card("333", "ThinkPad X220 Dock", "S'ouvre dans une nouvelle fenêtre ou un nouvel onglet")
            + "</ul></body></html>")
    assert [(h["title"], h["url"]) for h in ebay.parse(page, "https://www.ebay.de/")] == [
        ("Lenovo ThinkPad X220 i5", "https://www.ebay.de/itm/111"),
        ("ThinkPad X220 Akku", "https://www.ebay.de/itm/222"),
        ("ThinkPad X220 Dock", "https://www.ebay.de/itm/333")]


def test_ebay_drops_a_clipped_span_inside_another_once():
    # decomposed match by match, the inner span was freed twice in the modest
    # backend: the nodes the tree made next (a text per card here) took the
    # slots of live ones, and cards fell out of it
    card = ('<li class="s-card"><a href="https://www.ebay.de/itm/{}"><div class="s-card__title">'
            '<span>ThinkPad X220</span><span class="clipped">Opens in a new window'
            '<span class="clipped"> or tab</span></span></div></a></li>')
    tree = HTMLParser("<ul>" + "".join(card.format(item) for item in ("111", "222", "333")) + "</ul>")
    cards = tree.css("li.s-card")
    assert [ebay._title(c) for c in cards] == ["ThinkPad X220"] * 3
    for c in cards:
        c.insert_child("x")
    assert [a.attributes["href"] for a in tree.css("li.s-card > a")] == [
        "https://www.ebay.de/itm/111", "https://www.ebay.de/itm/222", "https://www.ebay.de/itm/333"]


def test_kleinanzeigen_strips_a_script_inside_an_svg():
    ad = ('<article data-adid="1" data-href="/s-anzeige/x/1"><svg><script>evil()</script></svg>'
          '<h2>ThinkPad T14</h2><p>350 €</p><p>10115 Berlin</p><img src="a.png"></article>')
    assert kleinanzeigen.parse(f"<html><body>{ad}</body></html>") == [
        {"title": "ThinkPad T14", "url": "https://www.kleinanzeigen.de/s-anzeige/x/1", "snippet": "350 € · 10115 Berlin"}]


# -- airbnb ------------------------------------------------------------------------------

def test_airbnb_without_its_data_is_no_results_page_and_no_room():
    with pytest.raises(common.ParseError, match="no data-deferred-state"):
        airbnb.parse(HANDOFF)
    with pytest.raises(common.ParseError, match="not the room"):
        airbnb.room_text(HANDOFF)


def _stays(*results):
    """a search page of airbnb's shape around `results` (hand-written)."""
    data = {"niobeClientData": [["StaysSearch:{}", {"data": {"presentation": {"staysSearch": {
        "results": {"searchResults": list(results)}}}}}]]}
    return f'<html><body><script id="data-deferred-state-0" type="application/json">{json.dumps(data)}</script></body></html>'


def _listing(room, **more):
    return {"id": base64.b64encode(f"DemandStayListing:{room}".encode()).decode(), **more}


# the total-price display an EU exit IP gets (displayPriceStyle
# REGULATED_TOTAL): the price line holds the total alone, the nights are in
# the breakdown, written with no-break spaces as airbnb does (2026-11-27)
TOTAL_ONLY = {
    "demandStayListing": _listing(11112222, description={"name": {
        "localizedStringWithTranslationPreference": "Helle Wohnung am Fluss"}}),
    "title": "Wohnung in Ljubljana",
    "avgRatingLocalized": "4,9 (12)",
    "structuredContent": {"mapPrimaryLine": [{"body": "1 Schlafzimmer"}, {"body": "2 Betten"}]},
    "badges": [{"text": "Gäste-Favorit"}],
    "structuredDisplayPrice": {
        "primaryLine": {"accessibilityLabel": "665 € Gesamtpreis", "price": "665 €", "qualifier": "Gesamtpreis"},
        "explanationData": {"priceDetails": [
            {"items": [{"description": "7\xa0Nächte\xa0x 100,00\xa0€", "priceString": "700,00 €"},
                       {"description": "Rabatt für Aufenthalte ab einer Woche", "priceString": "-35,00 €"}]},
            {"items": [{"description": "Gesamtbetrag", "priceString": "665,00 €"}]}]},
        "displayPriceStyle": "REGULATED_TOTAL"},
}
# a price line without a breakdown
PLAIN = {"demandStayListing": _listing(33334444), "title": "Zimmer in Ljubljana",
         "structuredDisplayPrice": {"primaryLine": {"price": "90 €", "qualifier": "Nacht"}}}
STAY = "check_in=2026-12-25&check_out=2027-01-01&adults=2"


def test_airbnb_hits_name_the_nights_their_total_is_for():
    hits = airbnb.parse(_stays(TOTAL_ONLY, PLAIN), STAY)
    assert hits == [
        {"title": "Wohnung in Ljubljana · Helle Wohnung am Fluss", "url": f"https://www.airbnb.com/rooms/11112222?{STAY}",
         "snippet": "665 € Gesamtpreis · 7\xa0Nächte\xa0x 100,00\xa0€ · rated 4,9 (12) · 1 Schlafzimmer, 2 Betten · "
                    "Gäste-Favorit"},
        {"title": "Zimmer in Ljubljana", "url": f"https://www.airbnb.com/rooms/33334444?{STAY}", "snippet": "90 € Nacht"}]
    # as the reply carries it
    assert common.clean_hits(hits, 10)[0].snippet == ("665 € Gesamtpreis · 7 Nächte x 100,00 € · rated 4,9 (12) · "
                                                      "1 Schlafzimmer, 2 Betten · Gäste-Favorit")


@pytest.mark.parametrize("explanation", [
    "7 nights",  # a string for the object
    {"priceDetails": {"items": []}},  # an object for the list
    {"priceDetails": ["7 nights"]},  # a string for a group
    {"priceDetails": [{"items": "7 nights"}]},  # a string for the lines
    {"priceDetails": [{"items": [{"description": {"text": "7 nights"}}]}]},  # an object for the line
    {"priceDetails": [{"items": [{"description": 7}]}]},  # a number for the line
])
def test_airbnb_breakdown_of_another_shape_costs_the_nights_not_the_hit(explanation):
    room = {**PLAIN, "structuredDisplayPrice": {**PLAIN["structuredDisplayPrice"], "explanationData": explanation}}
    assert airbnb.parse(_stays(room)) == [
        {"title": "Zimmer in Ljubljana", "url": "https://www.airbnb.com/rooms/33334444", "snippet": "90 € Nacht"}]


FULL_SNIPPET = "665 € Gesamtpreis · 7\xa0Nächte\xa0x 100,00\xa0€ · rated 4,9 (12) · 1 Schlafzimmer, 2 Betten · Gäste-Favorit"


@pytest.mark.parametrize("field, value, title, snippet", [
    # a string where the price's object belongs: the price line and the nights go
    ("structuredDisplayPrice", "665 €", "Wohnung in Ljubljana · Helle Wohnung am Fluss",
     "rated 4,9 (12) · 1 Schlafzimmer, 2 Betten · Gäste-Favorit"),
    ("structuredDisplayPrice", {**TOTAL_ONLY["structuredDisplayPrice"], "primaryLine": "665 € Gesamtpreis"},
     "Wohnung in Ljubljana · Helle Wohnung am Fluss",
     "7\xa0Nächte\xa0x 100,00\xa0€ · rated 4,9 (12) · 1 Schlafzimmer, 2 Betten · Gäste-Favorit"),
    # a label of another shape: the amount and its qualifier stand in
    ("structuredDisplayPrice", {**TOTAL_ONLY["structuredDisplayPrice"], "primaryLine": {
        "accessibilityLabel": {"text": "x"}, "price": "665 €", "qualifier": "Gesamtpreis"}},
     "Wohnung in Ljubljana · Helle Wohnung am Fluss", FULL_SNIPPET),
    ("demandStayListing", _listing(11112222, description="Helle Wohnung am Fluss"), "Wohnung in Ljubljana",
     FULL_SNIPPET),
    ("title", {"text": "Wohnung in Ljubljana"}, "Helle Wohnung am Fluss", FULL_SNIPPET),
    ("structuredContent", {"mapPrimaryLine": "1 Schlafzimmer"}, "Wohnung in Ljubljana · Helle Wohnung am Fluss",
     "665 € Gesamtpreis · 7\xa0Nächte\xa0x 100,00\xa0€ · rated 4,9 (12) · Gäste-Favorit"),
    ("structuredContent", {"mapPrimaryLine": ["1 Schlafzimmer", {"body": 2}, {"body": "2 Betten"}]},
     "Wohnung in Ljubljana · Helle Wohnung am Fluss",
     "665 € Gesamtpreis · 7\xa0Nächte\xa0x 100,00\xa0€ · rated 4,9 (12) · 2 Betten · Gäste-Favorit"),
    ("badges", "Gäste-Favorit", "Wohnung in Ljubljana · Helle Wohnung am Fluss",
     "665 € Gesamtpreis · 7\xa0Nächte\xa0x 100,00\xa0€ · rated 4,9 (12) · 1 Schlafzimmer, 2 Betten"),
    ("badges", [{"text": ["Gäste-Favorit"]}], "Wohnung in Ljubljana · Helle Wohnung am Fluss",
     "665 € Gesamtpreis · 7\xa0Nächte\xa0x 100,00\xa0€ · rated 4,9 (12) · 1 Schlafzimmer, 2 Betten"),
    ("avgRatingLocalized", {"value": 4.9}, "Wohnung in Ljubljana · Helle Wohnung am Fluss",
     "665 € Gesamtpreis · 7\xa0Nächte\xa0x 100,00\xa0€ · 1 Schlafzimmer, 2 Betten · Gäste-Favorit"),
])
def test_airbnb_a_field_of_another_shape_costs_that_field_not_the_hit(field, value, title, snippet):
    # each raised AttributeError or TypeError, and the search failed as a weltsuche bug
    assert airbnb.parse(_stays({**TOTAL_ONLY, field: value})) == [
        {"title": title, "url": "https://www.airbnb.com/rooms/11112222", "snippet": snippet}]


def test_airbnb_leaves_out_a_result_of_another_shape_and_keeps_the_others():
    odd_id = base64.b64encode(b"DemandStayListing:1/../../wishlists").decode()
    results = ["Zimmer in Ljubljana", {**PLAIN, "demandStayListing": "DemandStayListing:1"},
               {**PLAIN, "demandStayListing": {"id": 33334444}}, {**PLAIN, "demandStayListing": {"id": odd_id}},
               {**PLAIN, "demandStayListing": {"id": "Zimmer ä"}}, PLAIN]
    assert [h["url"] for h in airbnb.parse(_stays(*results))] == ["https://www.airbnb.com/rooms/33334444"]
    page = _stays(PLAIN).replace('"searchResults": [', '"searchResults": {"0": ').replace("]}}}}", "}}}}}")
    with pytest.raises(common.ParseError, match="searchResults is a json dict, not a list"):
        airbnb.parse(page)
    # a query's answer of another shape holds no results: an empty search, no internal error
    odd = json.dumps({"niobeClientData": [["StaysSearch:{}", "x"], "x"]})
    assert airbnb.parse(f'<script id="data-deferred-state-0" type="application/json">{odd}</script>') == []


def test_airbnb_room_data_of_another_shape_is_drift():
    data = {"niobeClientData": [["StayPDP:{}", {"data": {"presentation": {"stayProductDetailPage": {
        "sections": "metadata"}}}}]]}
    page = f'<script id="data-deferred-state-0" type="application/json">{json.dumps(data)}</script>'
    with pytest.raises(common.ParseError, match="another shape"):
        airbnb.room_text(page)


SEARCH = "https://www.airbnb.com/s/Ljubljana/homes"
DATES = {"checkin": "2026-12-25", "checkout": "2027-01-01", "adults": 2}


def _airbnb_search(monkeypatch, tmp_path, answers, lang="de"):
    """airbnb.search for Ljubljana on DATES through a real net.Http, tolls
    and all, whose sending answers with `answers` (html) in turn; (hit urls,
    what was sent). nothing reaches the network: a warm-up fails as offline."""
    async def vet(url):
        return urlsplit(url).hostname, 443, [PUBLIC_IP]  # no dns in tests

    async def offline(self, *a, **kw):
        raise RequestException("an offline test")

    monkeypatch.setattr(net, "vet_url", vet)
    monkeypatch.setattr(net.AsyncSession, "request", offline)
    http, sent = net.Http(config(), None, tmp_path), []

    async def send(name, method, url, **kw):
        sent.append((method, url, kw["lang"], kw["params"]))
        return PageResp(200, answers.pop(0), url)

    http._send = send
    return [h["url"] for h in run(airbnb.search(http, "Ljubljana", lang, "fr", 10, dict(DATES)))], sent


@pytest.mark.parametrize("host,then", [
    # an EU exit IP's german search: the country domain, another site, whose
    # form tolls refuses to post as a block, and the engine rested an hour
    # (2026-11-27). the same path and parameters answer there
    ("www.airbnb.fr", ("https://www.airbnb.fr/s/Ljubljana/homes", "de")),
    # a host of the same site, as from another exit IP (2026-11-24)
    ("de.airbnb.com", ("https://de.airbnb.com/s/Ljubljana/homes", "de")),
    # a language host of a country domain, and one whose language code has a
    # suffix: both are airbnb's own, and a hand-over to a host HOSTS lacks
    # falls back to english (review 2026-11-27)
    ("fr.airbnb.ca", ("https://fr.airbnb.ca/s/Ljubljana/homes", "de")),
    ("zh-t.airbnb.com", ("https://zh-t.airbnb.com/s/Ljubljana/homes", "de")),
])
def test_airbnb_searches_the_airbnb_host_its_hand_over_names(host, then, monkeypatch, tmp_path):
    urls, sent = _airbnb_search(monkeypatch, tmp_path, [HANDOFF.replace("de.airbnb.com", host), _stays(PLAIN)])
    assert urls == [f"https://www.airbnb.com/rooms/33334444?{STAY}"]
    # the same request on that host, the form not posted
    assert sent == [("GET", SEARCH, "de", DATES), ("GET", *then, DATES)]


@pytest.mark.parametrize("host", ["www.airbnb.fr.tracker.example", "tracker.example"])
def test_airbnb_refuses_a_hand_over_off_airbnb_naming_the_host(host, monkeypatch, tmp_path):
    # never a host outside airbnb: no form goes there and no request either
    with pytest.raises(net.Blocked, match=f"posts to https://{host}, another site; not sent"):
        _airbnb_search(monkeypatch, tmp_path, [HANDOFF.replace("de.airbnb.com", host), _stays(PLAIN)])


def test_airbnb_follows_a_hand_over_behind_another_toll(monkeypatch, tmp_path):
    # behind a refresh, net refused the hand-over as a block, and the engine
    # rested an hour (an offline run, 2026-11-27)
    refresh = ('<html><head><meta http-equiv="refresh" content="0; url=https://www.airbnb.com/s/Ljubljana/homes?go=1">'
               '</head><body></body></html>')
    urls, sent = _airbnb_search(monkeypatch, tmp_path, [refresh, HANDOFF.replace("de.airbnb.com", "www.airbnb.fr"),
                                                        _stays(PLAIN)])
    assert urls == [f"https://www.airbnb.com/rooms/33334444?{STAY}"]
    assert sent == [("GET", SEARCH, "de", DATES), ("GET", "https://www.airbnb.com/s/Ljubljana/homes?go=1", "de", None),
                    ("GET", "https://www.airbnb.fr/s/Ljubljana/homes", "de", DATES)]


def test_airbnb_asks_once_without_a_hand_over_and_has_other_tolls_paid(monkeypatch, tmp_path):
    urls, sent = _airbnb_search(monkeypatch, tmp_path, [_stays(PLAIN)], lang="en")
    assert urls == [f"https://www.airbnb.com/rooms/33334444?{STAY}"] and sent == [("GET", SEARCH, "en", DATES)]
    # a toll of another kind (here a refresh to the real page) is paid on the
    # way, as a browser goes on
    refresh = ('<html><head><meta http-equiv="refresh" content="0; url=https://www.airbnb.com/s/Ljubljana/homes?go=1">'
               '</head><body></body></html>')
    urls, sent = _airbnb_search(monkeypatch, tmp_path, [refresh, _stays(PLAIN)])
    assert urls == [f"https://www.airbnb.com/rooms/33334444?{STAY}"]
    assert sent == [("GET", SEARCH, "de", DATES), ("GET", "https://www.airbnb.com/s/Ljubljana/homes?go=1", "de", None)]


# -- amazon and ebay in the browser ------------------------------------------------------

def test_amazon_and_ebay_render_their_results_page_in_the_browser():
    for name, start in (("amazon", "https://www.amazon.de/s?"), ("ebay", "https://www.ebay.de/sch/i.html?")):
        mod = engines_mod.MODULES[name]
        url = mod.browser_url("thinkpad t14", "de", "de", {"price_max": 900.0})
        assert url.startswith(start) and "thinkpad+t14" in url and "900" in url, name
        assert engines_mod.browser_parser(mod, url) is not None, name


PRICED = {"sort": "price_asc", "price_min": 300.0, "price_max": 899.5}
PRICED_URLS = {
    "ebay": "https://www.ebay.at/sch/i.html?_nkw=thinkpad+t14&_sop=15&_udlo=300&_udhi=899.5",
    "geizhals": "https://geizhals.at/?fs=thinkpad+t14&sort=p&bpmin=300&bpmax=899.5",
    "idealo": "https://www.idealo.at/preisvergleich/MainSearchProductCategory.html?q=thinkpad+t14&sortKey=minPrice"
              "&p=300.0-899.5",
}


@pytest.mark.parametrize("mod", [ebay, geizhals, idealo], ids=lambda m: m.NAME)
def test_browser_url_opens_the_query_search_sends(mod):
    for region, params in (("de", {}), ("at", PRICED)):
        http = Http(resp(200, "<html></html>", mod.HOME))
        run(mod.search(http, "thinkpad t14", "de", region, 10, params))
        sent = [(k, str(v)) for k, v in http.sent[-1][1]["params"].items()]
        assert parse_qsl(urlsplit(mod.browser_url("thinkpad t14", "de", region, params)).query) == sent, mod.NAME
    assert mod.browser_url("thinkpad t14", "de", "at", PRICED) == PRICED_URLS[mod.NAME]


# -- api answers of the wrong shape ------------------------------------------------------

def test_kleinanzeigen_place_lookup_answered_with_a_list_is_drift():
    class Http:
        async def request(self, *args, **kwargs):
            return JsonResp([])

    with pytest.raises(common.ParseError):
        run(kleinanzeigen.place_id(Http(), "berlin", "q"))


def test_kleinanzeigen_joins_its_links_and_reads_past_a_json_ld_list():
    html = ('<html><body>'
            '<article data-adid="1" data-href="/s-anzeige/a/1"><script type="application/ld+json">[1]</script>'
            '<h2>ThinkPad T14</h2><p>180 €</p></article>'
            '<article data-adid="2" data-href="https://www.kleinanzeigen.de/s-anzeige/b/2"><h2>T14s</h2></article>'
            '</body></html>')
    assert [(h["title"], h["url"]) for h in kleinanzeigen.parse(html)] == [
        ("ThinkPad T14", "https://www.kleinanzeigen.de/s-anzeige/a/1"),
        ("T14s", "https://www.kleinanzeigen.de/s-anzeige/b/2")]
