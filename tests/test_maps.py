"""offline tests of weltsuche/maps.py: no network, no browser. the google
payloads below are built in the layouts of the live answers of 2026-11-24
(search list, single match, place, directions; see the module docstring),
with made-up places: the live captures stay out of the repository, they
carry reviewers' names. run: uv run --frozen pytest -q tests/test_maps.py"""

import asyncio
import json
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from tests.helpers import PUBLIC_IP, MemCache, OpenBreakers, QuietBreakers, run
from weltsuche import maps, net, tolls

# -- payload builders ----------------------------------------------------------------

def info(slots, size=260):
    """a google place array with `slots` filled ({index: value})."""
    out = [None] * size
    for k, v in slots.items():
        out[k] = v
    return out


def day(name, num, ymd, spans):
    return [name, num, ymd, [[s, [[8], [17]]] for s in spans], 0, 1 if spans != ["Closed"] else 2]


WEEK = [day("Wednesday", 3, [2026, 11, 25], ["11 AM–10:30 PM"]), day("Thursday", 4, [2026, 11, 26], ["11 AM–10:30 PM"]),
        day("Friday", 5, [2026, 11, 27], ["11 AM–3 PM", "5–10:30 PM"]), day("Saturday", 6, [2026, 11, 28], ["Closed"]),
        day("Sunday", 7, [2026, 11, 29], ["Closed"]), day("Monday", 1, [2026, 11, 30], ["11 AM–10:30 PM"]),
        day("Tuesday", 2, [2026, 12, 1], ["11 AM–10:30 PM"])]


def review(text, stars, stamp_us, when):
    body = [[stars]] + [None] * 14 + [[[text]]]
    return [["review-id", ["0x0:0x1", None, stamp_us, stamp_us, None, None, when], body]]


BISTRO = info({
    2: ["Rue Saint-Paul Est 5", "Montréal, QC H2Y 1G2", "Canada"],
    4: [None, None, None, ["https://search.google.com/local/reviews?placeid=x", "7,869 reviews"], None, None, None, 4.3, 7869],
    7: ["https://bistro.example/", "bistro.example"],
    9: [None, None, 45.5093669, -73.5553662],
    10: "0x4cc91a5b2e4f6d01:0x3a8f5c2d9b7e1146",
    11: "Bistro Exemple",
    13: ["Québécois restaurant", "Restaurant"],
    32: [[None, "Poutine since 1905", None, None, None, 1], [None, "A long-standing inn.", None, None, None, 1]],
    39: "Rue Saint-Paul Est 5, Montréal, QC H2Y 1G2, Canada",
    78: "ChIJexamplePlaceId0000001",
    96: [None, None, 6, 1, None, [[None, None, "Change name or other details", "Edit", "https://www.gstatic.com/x/mode_edit_googblue_24dp.png", [], 1],
                                  [None, None, "Close or remove", "Mark", "https://www.gstatic.com/x/location_off_googblue_24dp.png", [], 2]]],
    100: [None, [["accessibility", "Accessibility", [
        ["/geo/a", "Wheelchair accessible entrance", [1, [[1, "Wheelchair accessible entrance"]]]],
        ["/geo/b", "Wheelchair accessible parking lot", [0, [[0, "No wheelchair accessible parking lot"]]]]]]]],
    175: [None, [None, 1], 0, [585, 237, 577, 1285, 5185], None, None, None, None, None,
          [[[review("Great poutine, book ahead.", 5, 1788114874656164, "2 months ago"),
             review("x" * 700, 3, 1790000000000000, "a month ago")]]]],
    178: [["+1 514-555-0187", [["(514) 555-0187", 1]], None, "+15145550187"]],
    203: [WEEK, [WEEK[0], 0, 4, None, ["Closed\xa0· Opens 11 AM", []]], 3],
})


CLOSED_CAFE = info({
    4: [None] * 7 + [4.3, 30438],
    9: [None, None, 45.5104274, -73.5645661],
    10: "0x4cc91a5a1f0c3b2f:0x7e2d1c4b5a693f08",
    11: "Café Exemple",
    13: ["Cafe"],
    39: "Rue Notre-Dame Ouest 14, Montréal, QC H2Y 1S5, Canada",
    78: "ChIJexempleCafeId00000001",
    96: [[[8, 0, [2]]], None, 6, 1, None, [[None, None, "Reopen this place", "Mark as open again",
                                            "https://www.gstatic.com/x/where_to_vote_googblue_24dp.png", [], 3]]],
})


def dentist(name, lat, lon, pid):
    return info({4: [None] * 7 + [4.8, 100], 9: [None, None, lat, lon], 10: f"0x1:0x{pid}", 11: name,
                 13: ["Dentist"], 39: f"{name} street 1, Québec, QC G1R 4S9", 78: f"ChIJ{pid:0>20}", 203: [WEEK[:2], [None, 0, 4, None, ["Open"]]]})


def list_answer(query, infos, anchor=None):
    """a tbm=map list answer: places at data[64][k][1], google's reading of
    the query (and of its "near") in data[0][1][0][10]."""
    data = [None] * 72
    reading = [query, 0] + ([None, anchor] if anchor else [])
    data[0] = [query, [[None] * 8 + ["ei", "ved", reading]], None, 1]
    data[1] = [[10869.8, -71.2114, 46.8107], None, [1024, 768], 13.1]
    data[64] = [[None, i] for i in infos]
    return data


def single_answer(place):
    data = [None] * 72
    data[0] = ["q", [[None] * 8 + ["ei", "ved", None, None, None, None, place]], None, 0]
    return data


def guarded(data):
    return ")]}'\n" + json.dumps(data, ensure_ascii=False)


def frag(*pieces):
    return [[14 if p in ("left", "right") else 2, [p, 1]] for p in pieces]


def directions_answer(chosen=0):
    """a /maps/preview/directions answer: waypoints, one driving route of
    two sections, one transit route, every mode's duration."""
    d0 = [None] * 58
    d0[0] = [[[["Place d'Armes, Montréal, QC H2Y 3Y5, Canada", "0x1:0x2", [None, None, 45.5087334, -73.5563235]]]],
             [[["Granby, QC, Canada", "0x3:0x4", [None, None, 45.4004012, -72.7325876]]]]]
    drive_head = [0, "A-10 and A-15", [81264, "81.3 km", 0], [3968, "1 hr 6 min"]] + [None] * 5
    drive_head += [[[None, "This route has tolls."]], [[3560, "59 min"], None, 3, [3528, "59 min"], [3438, 4607, "57 min to 1 hr 17 min"]]]
    groups = [[[0, None, [6872, "6.9 km", 0], [1050, "18 min"]] + [None] * 10 + [frag("Take ", "A-15", " to ", "A-10")], []],
              [[0, None, [72396, "72.4 km", 0], [2758, "46 min"]] + [None] * 10 + [frag("Continue on ", "A-10")], []]]
    drive = [drive_head, [[None, groups]]]
    transit_head = [3, None, [8002, "8.0 km", 0], [2203, "37 min"], None,
                    [[1795566701, "America/Toronto", "1:31 AM", -18000], [1795568904, "America/Toronto", "2:08 AM", -18000]]]
    transit_head += [None] * 8 + [[[1, None, [3, "walk.png", None, "Walk", [], "8"]], [9], [4, None, [3, "bus2.png", None, "Bus"]],
                                   [5, ["355", 1]], [9], [1, None, [3, "walk.png", None, "Walk", [], "8"]]]]
    walk_group = [[2, None, [562, "550 m", 0], [439, "8 min"]] + [None] * 10 + [[[2, ["Walk"]]]], []]
    ride_group = [[3, None, None, [1260, "21 min"], None, [[0, "", "1:39 AM"], [0, "", "2:00 AM"]]] + [None] * 8
                  + [[[4, None, [3, "bus2.png", None, "Bus"]], [5, ["355", 1]]]], []]
    transit = [transit_head, [[None, [walk_group, ride_group, walk_group]]]]
    d0[1] = [drive, transit] if chosen == 0 else [transit]
    d0[19] = chosen
    d0[20] = [[[0], 0, [3560, "59 min"]], [[3], 0, [2940, "49 min"]], [[2], 0, [52236, "15 hr"]]]
    return [d0]


# -- pure functions --------------------------------------------------------------------

def test_list_answer_places_hours_and_anchor():
    data = list_answer("Zahnarzt near Quebec City Hall",
                       [dentist("Dr. A", 46.8116, -71.2122, 1), dentist("Dr. B", 46.8139, -71.1945, 2), BISTRO],
                       anchor=["City Hall", [None, -71.21176, 46.81098], 1, "0x5:0x6"])
    places = maps.parse_search(data, 5000)
    assert [p.name for p in places] == ["Dr. A", "Dr. B", "Bistro Exemple"]
    assert maps.search_anchor(data) == ("City Hall", 46.81098, -71.21176)
    assert not maps.single_match(data)
    p = places[2]
    assert (p.rating, p.reviews, p.phone, p.website) == (4.3, 7869, "+1 514-555-0187", "https://bistro.example/")
    assert p.category == "Québécois restaurant, Restaurant" and p.place_id == "ChIJexamplePlaceId0000001"
    # the week from monday, google's own words; its status line with plain spaces
    assert p.hours.startswith("Monday 11 AM–10:30 PM; Tuesday") and "Friday 11 AM–3 PM, 5–10:30 PM" in p.hours
    assert p.status == "Closed · Opens 11 AM"
    assert "query_place_id=ChIJexamplePlaceId0000001" in p.maps_url and p.description == "Poutine since 1905"


def test_single_answer_and_closed_marker():
    data = single_answer(CLOSED_CAFE)
    assert maps.single_match(data) and maps.search_anchor(data) is None
    [p] = maps.parse_search(data, 3000)
    assert p.name == "Café Exemple" and p.rating == 4.3 and p.reviews == 30438
    assert p.status.startswith("marked closed on google maps")
    assert not maps.marked_closed(BISTRO)


def test_empty_and_drifted_answers():
    assert maps.parse_search(list_answer("nothing", []), 3000) == []
    with pytest.raises(maps.MapsError, match="changed its layout"):
        maps.parse_search(list_answer("nothing", []), 200000)


def test_details_reviews_histogram_attributes():
    d = maps.details_from_info(BISTRO, "Bistro Exemple Montreal")
    assert d.rating_histogram == {"1": 585, "2": 237, "3": 577, "4": 1285, "5": 5185}
    assert d.hours_by_day[0] == "Monday 11 AM–10:30 PM" and len(d.hours_by_day) == 7
    first, second = d.reviews_sample
    assert (first.rating, first.text) == (5.0, "Great poutine, book ahead.")
    assert first.date == "2026-08-30 (2 months ago)"
    assert second.text.endswith("[...]") and len(second.text) == maps.REVIEW_CHARS + 6
    assert d.attributes == ["Accessibility: Wheelchair accessible entrance"]
    assert "A long-standing inn." in d.description


def test_directions_routes_modes_and_steps():
    points, chosen, by_mode, routes = maps.parse_directions(directions_answer(chosen=0))
    assert points[0] == ("Place d'Armes, Montréal, QC H2Y 3Y5, Canada", 45.5087334, -73.5563235)
    assert chosen == "driving" and by_mode == {"driving": "59 min", "transit": "49 min", "walking": "15 hr"}
    drive, transit = routes
    assert (drive.distance_km, drive.duration_min, drive.summary) == (81.3, 66.1, "via A-10 and A-15")
    assert drive.traffic == "59 min with traffic now (typically 57 min to 1 hr 17 min)"
    assert drive.notes == ["This route has tolls."]
    assert drive.steps == ["Take A-15 to A-10, 6.9 km, 18 min", "Continue on A-10, 72.4 km, 46 min"]
    assert transit.summary == "walk 8 min, Bus 355, walk 8 min"
    assert (transit.departure, transit.arrival) == ("1:31 AM", "2:08 AM")
    assert transit.steps[1] == "Bus 355 1:39 AM -> 2:00 AM (21 min)"


def test_request_encoding():
    pb = maps.search_pb("ramen!*", 20, 20, (35.6896, 139.7006), 1250)
    assert pb.startswith("!1sramen*21*2A!4m8!1m3!1d") and "!2d139.7006000!3d35.6896000" in pb
    assert "!7i20!8i20!10b1" in pb
    # the camera height of a 2.5 km tall view: the page's own value at zoom 15 was 10869.8 m
    assert 10700 < maps.altitude_m(1250) < 11000
    for mode, code in maps.DIR_MODE_CODES.items():
        assert f"!20m5!1e{code}!2e3" in maps.directions_pb(["A", "B"], mode)
    assert maps.directions_pb(["Montreal", "Granby"]).startswith("!1m2!1sMontreal!6e0!1m2!1sGranby!6e0!3m12")
    assert maps.template_rest("!1sx!4m8!1m3!1d1!2d2!3d3!3m2!1i1!2i1!4f13.1!7i20!8i40!10b1!12m1") == "!10b1!12m1"
    assert maps.template_rest(maps.search_pb("q", 20)) == maps.SEARCH_PB_REST


def test_preload_link_and_maps_urls():
    page = ('<link href="/search?tbm=map&amp;authuser=0&amp;hl=en&amp;q=x&amp;pb=%211sx%217i20" as="fetch" rel="preload">')
    assert maps.preload_url(page) == "/search?tbm=map&authuser=0&hl=en&q=x&pb=%211sx%217i20"
    url = ("https://www.google.com/maps/place/Caf%C3%A9+Exemple/@45.5104274,-73.5645661,17z/data=!4m6!3m5"
           "!1s0x4cc91a5a1f0c3b2f:0x7e2d1c4b5a693f08!8m2!3d45.5104274!4d-73.5645661")
    assert maps.parse_maps_url(url) == ("0x4cc91a5a1f0c3b2f:0x7e2d1c4b5a693f08", (45.5104274, -73.5645661), "Café Exemple", "")
    assert maps.parse_maps_url("https://www.google.com/maps/search/?api=1&query=x&query_place_id=ChIJabcdefghijklmnopqrst")[3] == \
        "ChIJabcdefghijklmnopqrst"
    d = maps.google_directions_url("Montreal", "Granby", "cycling", ["Chambly"])
    assert "travelmode=bicycling" in d and "waypoints=Chambly" in d and d.startswith("https://www.google.com/maps/dir/?api=1")


def test_words_categories_points():
    assert maps.split_near("Zahnarzt near Quebec City Hall") == ("Zahnarzt", "Quebec City Hall")
    assert maps.split_near("cafe in Montreal") == ("cafe", "Montreal")
    assert maps.split_near("Café am Markt") == ("Café am Markt", "")  # a name, not "café near hof"
    assert maps.category_of("Zahnarzt")[1] == "dentist" and maps.category_of("ラーメン")[1] == "ramen restaurant"
    assert maps.category_of("barber shop")[1] == "hairdresser" and maps.category_of("Café Névé")[1] == "cafe"
    assert maps.category_of("Wilensky") == (None, "")
    assert maps.latlon("45.5085, -73.5569") == (45.5085, -73.5569) and maps.latlon("Montreal") is None
    assert maps.latlon("91,10") is None
    restaurant = {"importance": 0.00001, "address": {"country_code": "us"}, "display_name": "Shinjuku Station, Harrisburg"}
    station = {"importance": 0.55, "address": {"country_code": "jp"}, "display_name": "新宿駅"}
    assert maps.best_nominatim([restaurant, station], "us") is station
    spot = maps.Spot("x", "x", 46.81, -71.22, "test")
    near = [maps.Place(name="a", lat=46.811, lon=-71.21), maps.Place(name="b", lat=46.82, lon=-71.20)]
    assert maps._agrees(spot, near) and not maps._agrees(maps.Spot("x", "x", 40.27, -76.81, "t"), near)


def test_open_data_parsers():
    osrm = {"code": "Ok", "routes": [{"distance": 6047.0, "duration": 4840.1, "legs": [{"summary": "Rue Notre-Dame Ouest, Rue Saint-Jacques", "steps": [
        {"maneuver": {"type": "depart"}, "name": "Place d'Armes", "distance": 10.1},
        {"maneuver": {"type": "turn", "modifier": "left"}, "name": "Rue Notre-Dame Ouest", "distance": 120},
        {"maneuver": {"type": "roundabout", "exit": 2}, "name": "", "distance": 300},
        {"maneuver": {"type": "arrive", "modifier": "right"}, "name": "", "distance": 0}]}]}]}
    [r] = maps.parse_osrm(osrm, "walking", "fossgis foot")
    assert (r.distance_km, r.duration_min, r.summary) == (6.05, 80.7, "via Rue Notre-Dame Ouest, Rue Saint-Jacques")
    assert r.steps == ["start on Place d'Armes (10 m)", "turn left onto Rue Notre-Dame Ouest (120 m)", "at the roundabout take exit 2 (300 m)",
                       "arrive, destination on the right"]
    with pytest.raises(maps.MapsError, match="NoRoute"):
        maps.parse_osrm({"code": "NoRoute", "message": "Impossible route"}, "driving", "osrm")
    plan = {"itineraries": [{"duration": 2280, "transfers": 1, "legs": [
        {"mode": "WALK", "duration": 660, "distance": 757.0, "from": {"name": "START", "tz": "America/Toronto"},
         "to": {"name": "Place-d'Armes", "tz": "America/Toronto"}, "startTime": "2026-11-25T13:36:00Z", "endTime": "2026-11-25T13:47:00Z"},
        {"mode": "SUBWAY", "routeShortName": "2", "headsign": "Côte-Vertu", "from": {"name": "Place-d'Armes", "tz": "America/Toronto"},
         "to": {"name": "Lionel-Groulx", "tz": "America/Toronto"}, "startTime": "2026-11-25T13:49:00Z", "endTime": "2026-11-25T13:58:00Z"},
        {"mode": "WALK", "duration": 420, "distance": 500.0, "from": {"name": "Lionel-Groulx"}, "to": {"name": "END"},
         "startTime": "2026-11-25T13:58:00Z", "endTime": "2026-11-25T14:14:00Z"}]}]}
    [t] = maps.parse_transitous(plan)
    assert t.summary == "subway 2" and t.duration_min == 38.0 and t.notes == ["1 transfer"]
    assert t.steps[0] == "walk 11 min (757 m) to Place-d'Armes" and t.steps[2].endswith("to the destination")
    assert "08:49" in t.steps[1] and "Lionel-Groulx" in t.steps[1]  # utc 13:49 is 08:49 in montreal
    overpass_el = {"type": "node", "id": 76515393, "lat": 45.51, "lon": -73.56,
                   "tags": {"name": "Café Exemple Nord", "addr:street": "Rue Saint-Paul Ouest", "addr:housenumber": "9", "addr:postcode": "H2Y 1Z8",
                            "addr:city": "Montréal", "opening_hours": "Mo-Su 08:00-24:00", "cuisine": "coffee_shop;cake"}}
    p = maps.place_from_osm(overpass_el, "cafe", "de")
    assert (p.name, p.address, p.hours, p.category) == ("Café Exemple Nord", "Rue Saint-Paul Ouest 9, H2Y 1Z8 Montréal", "Mo-Su 08:00-24:00",
                                                        "cafe, coffee_shop, cake")
    assert p.maps_url == "https://www.openstreetmap.org/node/76515393" and maps.place_from_osm({"tags": {}}, "cafe", "de") is None
    q = maps.overpass_query(('["amenity"="dentist"]', '["healthcare"="dentist"]'), 46.81, -71.22, 800, 60)
    assert q == ('[out:json][timeout:20];(nwr["amenity"="dentist"](around:800,46.810000,-71.220000);'
                 'nwr["healthcare"="dentist"](around:800,46.810000,-71.220000););out center tags 60;')


CARDS = ('<div role="feed"><div role="article"><a class="hfpxzc" aria-label="Dr. Alice Exemple" '
         'href="https://www.google.com/maps/place/Dr.+Alice+Exemple/data=!4m7!3m6!1s0x1:0x2!8m2!3d46.8114672!4d-71.212809!16s?authuser=0"></a>'
         '<div>Dr. Alice Exemple</div><span role="img" aria-label="4.9 stars 426 Reviews"><span>4.9</span><span>(426)</span></span>'
         '<div><span>Dentist</span><span>·</span><span></span><span>·</span><span>Rue Saint-Jean 4</span></div>'
         '<div><span>Closed</span><span>· Opens 8 AM</span><span>·</span><span>+1 418-555-0142</span></div>'
         '<span></span><span>Website</span><span></span><span>Directions</span></div></div>')


def test_rendered_cards_and_popular_times():
    [p] = maps.parse_cards(CARDS)
    assert (p.name, p.rating, p.reviews, p.category, p.address) == ("Dr. Alice Exemple", 4.9, 426, "Dentist", "Rue Saint-Jean 4")
    assert (p.status, p.phone, p.lat, p.lon) == ("Closed · Opens 8 AM", "+1 418-555-0142", 46.8114672, -71.212809)
    bars = "".join(f'<div aria-label="{v}% busy at {h % 12 or 12} {"AM" if h < 12 else "PM"}."></div>'
                   for d in range(2) for h, v in ((9, 10 + d), (12, 60), (18, 85)))
    table, now = maps.parse_popular_times('<div>Sundays</div>' + bars + '<div aria-label="Currently 60% busy, usually 45% busy."></div>')
    assert list(table) == ["sunday", "monday"] and table["sunday"][9] == 10 and table["monday"][18] == 85
    assert now == "Currently 60% busy, usually 45% busy."
    assert maps.parse_popular_times("<html>no chart</html>") == ({}, "")


# -- the public functions, with a fake runtime --------------------------------------------

def resp(status=200, text="", url="https://www.google.com/search", headers=None):
    h = {k.lower(): v for k, v in (headers or {}).items()}
    return SimpleNamespace(status_code=status, text=text, url=url, headers=SimpleNamespace(get=lambda k, d=None: h.get(k.lower(), d)))


class FakeHttp:
    """answers by url: `routes` maps a substring of the url (or of its pb) to
    a response or a function of (url, kw) giving one."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.held = set()  # (session, cookie name, cookie domain) its jar holds

    def profiles(self):
        return ["chrome", "safari"]

    def session_name(self, name, impersonate=None):
        return name if impersonate in (None, "chrome") else f"{name}@{impersonate}"

    async def has_cookie(self, name, cookie_name, domain=None):
        # matched at a dot as net.Http.has_cookie does, so a wrong domain from maps fails here too (review 2026-11-28)
        return any(s == name and c == cookie_name and (domain is None or d.lstrip(".") == domain or d.endswith("." + domain))
                   for s, c, d in self.held)

    async def _answer(self, url, kw):
        self.calls.append((url, kw))
        key = url + " " + str((kw.get("params") or {}).get("pb", "")) + " " + str((kw.get("params") or {}).get("q", ""))
        for part, answer in self.routes.items():
            if part in key:
                return answer(url, kw) if callable(answer) else answer
        raise AssertionError(f"unexpected request {url} {kw.get('params')}")

    async def get(self, name, url, **kw):
        return await self._answer(url, kw)

    async def post(self, name, url, **kw):
        return await self._answer(url, kw)

    async def request(self, name, method, url, **kw):
        return await self._answer(url, kw)


def fake_rt(routes):
    return SimpleNamespace(http=FakeHttp(routes), cache=MemCache(), breakers=QuietBreakers(),
                           config=SimpleNamespace(BREAKER_RATE_LIMIT_S=600, REGION_BY_LANG={"en": "us", "de": "de", "ja": "jp"},
                                                  MAPS_DEADLINE_S=100))


@pytest.fixture(autouse=True)
def no_browser(monkeypatch):
    async def refuse(rt, url, lang, **kw):
        raise maps.MapsError("browser: switched off in the tests")
    monkeypatch.setattr(maps, "_rendered_html", refuse)


def test_places_text_near_uses_googles_anchor_and_widens():
    first = list_answer("Zahnarzt near Quebec City Hall", [dentist("Dr. A", 46.8116, -71.2122, 1)],
                        anchor=["City Hall", [None, -71.21176, 46.81098], 1, "0x5:0x6"])
    wider = list_answer("Zahnarzt", [dentist("Dr. A", 46.8116, -71.2122, 1), dentist("Dr. B", 46.8139, -71.1945, 2)])
    rt = fake_rt({"!1sZahnarzt near": resp(text=guarded(first)), "!1sZahnarzt!4m8": resp(text=guarded(wider))})
    r = run(maps.places(rt, "Zahnarzt", near="Quebec City Hall", lang="de"))
    assert not r.error and r.source == "google maps" and r.near.startswith("City Hall (46.81098, -71.21176; google maps)")
    assert [p.name for p in r.places] == ["Dr. A", "Dr. B"] and r.places[0].distance_m < 100
    assert any("1 more from its map" in n for n in r.notes)
    # the words went to google as written, the region came from the language
    params = rt.http.calls[0][1]["params"]
    assert params["q"] == "Zahnarzt near Quebec City Hall" and params["gl"] == "de" and params["tbm"] == "map"
    assert r.maps_url == "https://www.google.com/maps/search/?api=1&query=Zahnarzt+near+Quebec+City+Hall"
    assert len(rt.cache.data) == 1  # answered, so cached
    again = run(maps.places(rt, "Zahnarzt", near="Quebec City Hall", lang="de"))
    assert again.cached and len(rt.http.calls) == 2


def test_places_coordinates_centre_the_view_and_single_match_does_not_widen():
    rt = fake_rt({"!1sCafe Exemple Montreal": resp(text=guarded(single_answer(CLOSED_CAFE)))})
    r = run(maps.places(rt, "Cafe Exemple Montreal", near="45.5105,-73.5645"))
    assert [p.name for p in r.places] == ["Café Exemple"] and r.places[0].distance_m < 100
    assert "!4m8!1m3!1d" in rt.http.calls[0][1]["params"]["pb"] and len(rt.http.calls) == 1


def test_places_falls_back_to_overpass_when_google_walls():
    consent = resp(url="https://consent.google.com/ml?continue=x", text="<html>Before you continue</html>")
    nominatim = [{"lat": "45.50808", "lon": "-73.55848", "display_name": "Place d'Armes, Vieux-Montréal, Montréal", "importance": 0.4,
                  "boundingbox": ["45.5080", "45.5082", "-73.5586", "-73.5584"], "address": {"country_code": "at"}}]
    elements = {"osm3s": {"timestamp_osm_base": "2026-11-24T10:00:00Z"}, "elements": [
        {"type": "node", "id": 2, "lat": 45.5100, "lon": -73.5593, "tags": {"name": "Nord", "amenity": "cafe"}},
        {"type": "node", "id": 1, "lat": 45.5082, "lon": -73.5580, "tags": {"name": "Olive", "amenity": "cafe"}},
        {"type": "node", "id": 3, "lat": 45.5090, "lon": -73.5590, "tags": {"amenity": "cafe"}}]}
    rt = fake_rt({"www.google.com/search": consent, "nominatim.openstreetmap.org": resp(text=json.dumps(nominatim)),
                  "overpass": resp(text=json.dumps(elements))})
    r = run(maps.places(rt, "cafe", near="Place d'Armes, Montreal"))
    assert not r.error and r.source == "openstreetmap (overpass)"
    assert [p.name for p in r.places] == ["Olive", "Nord"]  # nearest first
    assert any("consent wall" in n for n in r.notes) and any("without a name" in n for n in r.notes)
    assert any("browser: switched off" in n for n in r.notes)
    # the open services get the session's browser user agent, no name of the client
    sent = next(kw.get("extra_headers") or {} for url, kw in rt.http.calls if "nominatim" in url)
    assert "User-Agent" not in sent


def test_overpass_pair_and_nominatim_kind_filter():
    """the first two mirrors are asked at once: one 502 does not cost the
    answer of the other; with every mirror down, nominatim's matches of the
    asked kind are kept and the rest named."""
    good = {"elements": [{"type": "node", "id": 1, "lat": 45.5082, "lon": -73.5580, "tags": {"name": "Olive"}}]}
    nominatim = [{"lat": "45.5083", "lon": "-73.5578", "display_name": "Place d'Armes, Montreal", "importance": 0.4}]

    def overpass(url, kw):
        return resp(status=502, text="bad gateway") if "overpass-api.de" in url else resp(text=json.dumps(good))
    rt = fake_rt({"www.google.com/search": resp(status=403, text="no"), "nominatim": resp(text=json.dumps(nominatim)),
                  "interpreter": overpass})
    r = run(maps.places(rt, "cafe", near="Place d'Armes, Montreal"))
    assert [p.name for p in r.places] == ["Olive"] and any("after: overpass-api.de: overpass: http 502" in n for n in r.notes)

    mixed = [{"lat": "45.509", "lon": "-73.555", "name": "Cafe", "type": "apartments", "category": "building",
              "display_name": "Cafe, Rue Saint-Paul"},
             {"lat": "45.511", "lon": "-73.554", "name": "Café Névé", "type": "cafe", "category": "amenity",
              "display_name": "Café Névé, Rue Rachel Est"}]

    def nominatim_both(url, kw):
        return resp(text=json.dumps(nominatim if kw["params"].get("limit") == 5 else mixed))
    rt = fake_rt({"www.google.com/search": resp(status=403, text="no"), "nominatim": nominatim_both,
                  "interpreter": resp(status=504, text="timeout")})
    r = run(maps.places(rt, "cafe", near="Place d'Armes, Montreal"))
    assert r.source == "openstreetmap (nominatim)" and [p.name for p in r.places] == ["Café Névé"]
    assert any("1 match that is no cafe left out" in n for n in r.notes)
    assert any("no mirror answered" in n for n in r.notes)


def test_route_names_points_google_could_not_place():
    d0 = [None] * 58
    d0[0] = [[[[None, None, None]]], [[["Montreal, Canada", "0x1:0x2", [None, None, 45.5, -73.56]]]]]
    rt = fake_rt({"/maps/preview/directions": resp(text=guarded([d0])), "nominatim": resp(text="[]"),
                  "photon": resp(text='{"features": []}')})
    r = run(maps.route(rt, "Qxzvwq Blorpstadt 99", "Montreal", "driving"))
    assert r.error.startswith("no driving route computed")
    assert any("it could not place 'Qxzvwq Blorpstadt 99'" in n for n in r.notes)


def test_places_reports_every_failure():
    rt = fake_rt({"www.google.com/search": resp(status=429, text="<html>unusual traffic</html>"),
                  "nominatim": resp(status=503, text="busy"), "photon": resp(status=500, text="x")})
    r = run(maps.places(rt, "Wilensky", near="Montreal"))
    assert r.places == [] and r.error.startswith("no places found")
    assert "unusual traffic" in r.error and "nominatim: http 503" in r.error and "photon: http 500" in r.error
    assert rt.breakers.opened and rt.breakers.opened[0][0] == maps.GM_SESSION
    assert rt.cache.data == {}  # failures are not cached


def test_places_never_raises():
    class Broken(FakeHttp):
        async def get(self, name, url, **kw):
            raise ZeroDivisionError("boom")
    rt = fake_rt({})
    rt.http = Broken({})
    r = run(maps.places(rt, "cafe", near="Montreal"))
    assert r.error.startswith("internal ZeroDivisionError")
    assert run(maps.places(rt, "  ")).error.startswith("not searched")


def test_place_details_from_url_and_name():
    place = [None] * 44
    place[6] = BISTRO
    rt = fake_rt({"/maps/preview/place": resp(text=guarded(place))})
    d = run(maps.place_details(rt, "https://www.google.com/maps/place/Bistro/data=!4m2!3m1!1s0x4cc91a5b2e4f6d01:0x3a8f5c2d9b7e1146"))
    assert not d.error and d.name == "Bistro Exemple" and d.reviews_sample and d.rating_histogram["5"] == 5185
    assert "!1s0x4cc91a5b2e4f6d01:0x3a8f5c2d9b7e1146" in rt.http.calls[0][1]["params"]["pb"]
    assert any(n.startswith("popular times: google leaves them out") for n in d.notes)
    rt2 = fake_rt({"!1sBistro Exemple": resp(text=guarded(list_answer("Bistro Exemple", [BISTRO, CLOSED_CAFE])))})
    d2 = run(maps.place_details(rt2, "Bistro Exemple", popular_times=True))
    assert d2.name == "Bistro Exemple" and any("2 places match" in n for n in d2.notes)
    assert any("popular times: browser: switched off" in n for n in d2.notes)
    assert run(maps.place_details(rt2, "https://example.com/nothing")).error.startswith("this url names no place")


def test_route_google_driving_with_open_data_beside():
    osrm = {"code": "Ok", "routes": [{"distance": 80800, "duration": 3642, "legs": [{"summary": "A-10", "steps": []}]}]}
    rt = fake_rt({"/maps/preview/directions": resp(text=guarded(directions_answer(chosen=0))),
                  "router.project-osrm.org": resp(text=json.dumps(osrm))})
    r = run(maps.route(rt, "Place d'Armes, Montreal", "Granby", "driving"))
    assert not r.error and r.source == "google maps" and (r.distance_km, r.duration_text) == (81.3, "1 hr 6 min")
    assert r.traffic.startswith("59 min with traffic now") and "This route has tolls." in r.notes
    assert r.alternatives[-1].source == "openstreetmap (router.project-osrm.org, car)" and r.alternatives[-1].distance_km == 80.8
    assert r.origin.lat == 45.508733 and r.destination.name == "Granby, QC, Canada"  # six decimals: 11 cm
    assert r.by_mode["transit"] == "49 min" and "travelmode=driving" in r.google_maps_url
    pb = rt.http.calls[0][1]["params"]["pb"]
    assert "!20m5!1e0" in pb
    # osrm got google's own points, lon first
    osrm_url = next(url for url, _ in rt.http.calls if "osrm" in url)
    assert "/route/v1/driving/-73.55632" in osrm_url and ",45.50873" in osrm_url and ";-72.73258" in osrm_url


def test_route_walking_when_google_sends_another_mode():
    foot = {"code": "Ok", "routes": [{"distance": 5810, "duration": 4650, "legs": [{"summary": "Rue Sainte-Catherine Ouest", "steps": [
        {"maneuver": {"type": "depart"}, "name": "Place d'Armes", "distance": 6}]}]}]}
    rt = fake_rt({"/maps/preview/directions": resp(text=guarded(directions_answer(chosen=3))),
                  "routed-foot": resp(text=json.dumps(foot))})
    r = run(maps.route(rt, "Place d'Armes, Montreal", "Granby", "walk"))
    assert r.mode == "walking" and r.source == "openstreetmap (routing.openstreetmap.de, foot)" and r.distance_km == 5.81
    assert any("google maps chose transit" in n and "(15 hr)" in n for n in r.notes)


def test_route_transit_without_google_uses_transitous():
    nominatim = [{"lat": "45.5085", "lon": "-73.5579", "display_name": "Place d'Armes, Montreal", "importance": 0.4}]
    plan = {"itineraries": [{"duration": 2280, "legs": [
        {"mode": "BUS", "routeShortName": "24", "from": {"name": "A"}, "to": {"name": "B"},
         "startTime": "2026-11-25T08:49:00Z", "endTime": "2026-11-25T09:27:00Z"}]}]}
    rt = fake_rt({"/maps/preview/directions": resp(status=403, text="no"), "nominatim": resp(text=json.dumps(nominatim)),
                  "transitous": resp(text=json.dumps(plan))})
    r = run(maps.route(rt, "Place d'Armes, Montreal", "Lionel-Groulx, Montreal", "transit"))
    assert not r.error and r.source == "transitous (open timetables)" and r.summary == "bus 24"
    assert any("http 403" in n for n in r.notes) and "travelmode=transit" in r.google_maps_url
    assert r.origin.source == "nominatim"


def test_route_refuses_what_it_cannot_do():
    rt = fake_rt({})
    assert run(maps.route(rt, "A", "B", "teleport")).error.startswith("not routed: mode 'teleport'")
    assert run(maps.route(rt, "", "B")).error.startswith("not routed: origin and destination")


def test_distance_matrix_and_caps():
    def nominatim(url, kw):
        q = kw["params"]["q"]
        lat, lon = {"A": (45.5, -73.56), "B": (45.51, -73.63), "C": (45.49, -73.62)}[q]
        return resp(text=json.dumps([{"lat": str(lat), "lon": str(lon), "display_name": q, "importance": 0.5}]))
    table = {"code": "Ok", "durations": [[600.0, None]], "distances": [[4360.0, None]]}
    rt = fake_rt({"nominatim": nominatim, "/table/v1/driving/": resp(text=json.dumps(table))})
    r = run(maps.distance_matrix(rt, ["A"], ["B", "C"], "car"))
    assert not r.error and r.source == "openstreetmap (router.project-osrm.org, car)"
    [row] = r.rows
    assert (row.cells[0].distance_km, row.cells[0].duration_min) == (4.36, 10.0)
    assert row.cells[1].note.startswith("no route")
    table_url = next(url for url, _ in rt.http.calls if "/table/" in url)
    assert "router.project-osrm.org/table/v1/driving/-73.560000,45.500000;" in table_url
    many = run(maps.distance_matrix(fake_rt({"nominatim": resp(text="[]"), "photon": resp(text='{"features": []}')}),
                                    [str(i) for i in range(12)], ["x"], "walking"))
    assert any("12 origins, the first 10 kept" in n for n in many.notes) and many.error.startswith("not computed")


def test_open_get_rests_a_rate_limit():
    rt = fake_rt({"photon": resp(status=429, text="slow down", headers={"Retry-After": "30"})})
    with pytest.raises(maps.MapsError, match="rate limited"):
        run(maps._photon(rt, "x", "en"))
    assert rt.breakers.opened == [(f"{maps.OPEN_SESSION}-photon", 30, "photon: http 429")]


def test_google_refusal_renews_the_request_off_the_page():
    page = ('<html><link href="/search?tbm=map&amp;hl=en&amp;q=x&amp;pb=%211sx%217i20%2110b1%21NEW" rel="preload"></html>')
    answer = guarded(list_answer("x", [dentist("Dr. A", 46.8116, -71.2122, 1)]))
    calls = []

    def search(url, kw):
        calls.append(kw["params"]["pb"])
        return resp(status=400, text="bad") if len(calls) == 1 else resp(text=answer)
    rt = fake_rt({"/maps/search/": resp(text=page, url="https://www.google.com/maps/search/x"), "www.google.com/search": search})
    r = run(maps.places(rt, "x"))
    assert [p.name for p in r.places] == ["Dr. A"] and any("fresh one off the maps page" in n for n in r.notes)
    assert calls[1].endswith("!10b1!NEW") and rt.cache.data[maps._TEMPLATE_KEY] == "!10b1!NEW"


def test_network_errors_are_named():
    from curl_cffi.requests.exceptions import RequestException

    class Down(FakeHttp):
        async def get(self, name, url, **kw):
            raise RequestException("Failed to perform, curl: (28) Operation timed out")
    rt = fake_rt({})
    rt.http = Down({})
    with pytest.raises(maps.MapsError, match="network error"):
        run(maps._google(rt, "/search", {}, "en", "google maps search"))
    assert net.describe(RequestException("x")).startswith("RequestException")


# -- regressions of the review of 2026-11-25 (each bug was confirmed first) ---------------------

SIX = ["chrome", "safari", "firefox", "chrome_android", "safari_ios", "edge"]


def test_a_toll_that_cannot_be_paid_is_a_wall_not_a_bug():
    """net raises Blocked for a toll it cannot pay whatever `check` says: it
    came out of every tool as "internal Blocked ... (a weltsuche bug)"."""
    def blocked(url, kw):
        raise net.Blocked("javascript cookie wall at https://www.google.com/: no script evaluator")
    nominatim = [{"lat": "45.5083", "lon": "-73.5575", "display_name": "Montreal", "importance": 0.8}]
    elements = {"elements": [{"type": "node", "id": 1, "lat": 45.5085, "lon": -73.5573, "tags": {"name": "Olive"}}]}
    rt = fake_rt({"www.google.com": blocked, "nominatim": resp(text=json.dumps(nominatim)),
                  "interpreter": resp(text=json.dumps(elements))})
    r = run(maps.places(rt, "cafe", near="Montreal"))
    assert r.source == "openstreetmap (overpass)" and "internal" not in json.dumps(r.model_dump())
    assert any("a wall on the way: javascript cookie wall" in n for n in r.notes)
    rt = fake_rt({"/maps/preview/directions": blocked, "nominatim": blocked, "photon": blocked})
    r = run(maps.route(rt, "Montreal", "Quebec"))
    assert r.error.startswith("no driving route computed") and "internal" not in r.error
    assert any("nominatim: blocked:" in n for n in r.notes)


def test_network_faults_try_two_profiles_not_six():
    """six profiles of curl's 25 s timeout were 150 s for one request."""
    from curl_cffi.requests.exceptions import RequestException

    class Down(FakeHttp):
        def profiles(self):
            return SIX

        async def get(self, name, url, **kw):
            self.calls.append((url, kw))
            raise RequestException("Failed to perform, curl: (28) Operation timed out after 25000 ms")
    rt = fake_rt({})
    rt.http = Down({})
    with pytest.raises(maps.MapsError, match="no further profile tried after 2 network faults"):
        run(maps._google(rt, "/search", {}, "en", "google maps search"))
    assert len(rt.http.calls) == maps.NET_TRIES == 2


class Hang(FakeHttp):
    """every request hangs (a host that accepts and never answers)."""

    def profiles(self):
        return SIX

    async def get(self, name, url, **kw):
        self.calls.append((url, kw))
        await asyncio.sleep(60)

    async def post(self, name, url, **kw):
        return await self.get(name, url, **kw)


def test_every_call_ends_within_its_deadline(monkeypatch):
    """with every host hanging, a call took minutes (six profiles for google,
    then the browser, nominatim, photon and four overpass mirrors twice);
    now each request takes what is left of MAPS_DEADLINE_S, and what no longer
    fits is named."""
    import time
    monkeypatch.setattr(maps, "GRACE_S", 2)
    monkeypatch.setattr(maps, "REQUEST_CAP_S", 0.4)
    monkeypatch.setattr(maps, "MIN_STEP_S", 0.2)
    calls = {"places": lambda rt: maps.places(rt, "cafe", near="Place d'Armes, Montreal"),
             "route": lambda rt: maps.route(rt, "Montreal", "Quebec"),
             "place_details": lambda rt: maps.place_details(rt, "Wilensky Montreal"),
             "distance_matrix": lambda rt: maps.distance_matrix(rt, ["A", "B", "C"], ["D", "E"], "transit")}
    for label, call in calls.items():
        rt = fake_rt({})
        rt.config.MAPS_DEADLINE_S = 1.5
        rt.http = Hang({})
        started = time.monotonic()
        r = run(call(rt))
        took = time.monotonic() - started
        assert took < 3, (label, took)  # it was minutes; the margin is for a loaded machine
        text = json.dumps(r.model_dump(), ensure_ascii=False)
        assert r.error and "internal" not in r.error, (label, r.error)
        assert "no answer within 0.4s" in text, (label, text[:400])
        if label == "places":
            assert "the call's time was used up" in text


def test_a_step_that_ignores_its_bound_meets_the_hard_stop(monkeypatch):
    monkeypatch.setattr(maps, "GRACE_S", 0.5)

    class SlowCache(MemCache):
        async def get(self, key, ttl):
            await asyncio.sleep(60)
    rt = fake_rt({})
    rt.config.MAPS_DEADLINE_S = 0.5
    rt.cache = SlowCache()
    r = run(maps.places(rt, "cafe", near="Montreal"))
    assert r.error.startswith("not finished within 1s") and r.query == "cafe"


def test_layout_drift_is_read_not_raised():
    """slots that drifted to another type: a list in the feature-id slot was
    unhashable, a number in the categories slot not iterable, a timestamp
    past 2286 an OverflowError, deeply nested json a RecursionError."""
    drifted = info({11: "Drift Place", 13: 5, 2: 7, 10: ["0x1", "0x2"], 203: [7, [None, 0, 4, None, ["Open"]]],
                    96: [None, None, 6, 1, None, 9], 4: 3,
                    175: [None, None, None, [1, 2], None, None, None, None, None, [[[review("ok", 5, 10**30, "now")]]]]})
    [p] = maps.parse_search(list_answer("x", [drifted, drifted]), 3000)
    assert (p.name, p.category, p.status) == ("Drift Place", "", "Open")
    d = maps.details_from_info(drifted, "x")
    assert d.reviews_sample[0].date == "(now)" and d.rating_histogram == {}
    rt = fake_rt({"www.google.com/search": resp(text=")]}'\n" + "[" * 100000 + "]" * 100000)})
    with pytest.raises(maps.Refused, match="not json"):
        run(maps._google_json(rt, "/search", {}, "en", "google maps search"))
    with pytest.raises(maps.MapsError, match="no route"):
        maps.parse_osrm({"code": "Ok", "routes": ["x", {"legs": ["x"]}]}, "driving", "osrm")
    [t] = maps.parse_transitous({"itineraries": ["x", {"duration": 60, "transfers": "2",
                                                       "legs": ["x", {"mode": "BUS", "startTime": 5}]}]})
    assert t.summary == "bus" and t.departure == ""
    assert maps.place_from_osm("x", "cafe", "en") is None
    assert maps.place_from_osm({"type": "node", "id": 1, "lat": "abc", "tags": {"name": "x"}}, "cafe", "en").lat is None


def test_wrong_types_never_raise():
    """the never-raises wrappers raised themselves for a number as the query
    (their error reply put it into a str field); a str as `via` was routed
    letter by letter."""
    rt = fake_rt({"www.google.com/search": resp(status=403, text="no"), "/maps/preview": resp(status=403, text="no"),
                  "nominatim": resp(text="[]"), "photon": resp(text='{"features": []}')})
    assert run(maps.places(rt, 12345)).error.startswith("no places found")
    assert run(maps.place_details(rt, 42)).error.startswith("no details")
    r = run(maps.places(rt, "cafe", near="Montreal", max_results="many", radius_m="far", lang=7))
    assert any("max_results='many' is not a number" in n for n in r.notes)
    assert any("radius_m='far' is not a number" in n for n in r.notes)
    r = run(maps.route(rt, ["Montreal"], "Quebec", via="Trois-Rivieres"))
    assert [v.query for v in r.via] == ["Trois-Rivieres"] and r.origin.query == "Montreal"
    m = run(maps.distance_matrix(rt, "Montreal", ["Quebec", ""], mode=3))
    assert m.error.startswith("not computed: mode '3'")
    m = run(maps.distance_matrix(rt, "Montreal", ["Quebec", ""], mode="car"))
    assert [o.query for o in m.origins] == ["Montreal"] and any("1 empty destinations left out" in n for n in m.notes)


def test_long_text_is_cut_and_said():
    rt = fake_rt({"www.google.com/search": resp(text=guarded(list_answer("x", [dentist("Dr. A", 46.81, -71.22, 1)])))})
    r = run(maps.places(rt, "x" * 20000, near="46.81,-71.22"))
    assert len(rt.http.calls[0][1]["params"]["q"]) == maps.MAX_TEXT_CHARS
    assert any("the query is 20000 characters long" in n for n in r.notes)


def test_a_named_place_is_looked_for_by_its_name():
    """"Café Olimpico" near montreal, google down, overpass up: the nearest cafés of
    the centre came back as the answer for café olimpico."""
    montreal = [{"lat": "45.5083", "lon": "-73.5575", "display_name": "Montréal, Québec, Canada", "importance": 0.8,
             "boundingbox": ["45.41", "45.62", "-73.75", "-73.36"], "address": {"country_code": "at"}}]
    others = [{"type": "node", "id": 1, "lat": 45.5085, "lon": -73.5573, "tags": {"name": "Café Olive", "amenity": "cafe"}}]
    olimpico = [{"type": "node", "id": 2, "lat": 45.4980, "lon": -73.5660, "tags": {"name": "Café Olimpico", "amenity": "cafe"}}]
    asked = []

    def overpass_with(named):
        def answer(url, kw):
            q = kw["data"]["data"]
            asked.append(q)
            return resp(text=json.dumps({"elements": named if '"name"~"olimpico",i]' in q else others}))
        return answer

    def nominatim(found):
        def answer(url, kw):
            return resp(text=json.dumps(montreal if kw["params"]["q"] == "Montreal" else found))
        return answer
    google_down = {"www.google.com/search": resp(status=403, text="no")}
    rt = fake_rt({**google_down, "nominatim": nominatim([]), "interpreter": overpass_with(olimpico)})
    r = run(maps.places(rt, "Café Olimpico", near="Montreal"))
    assert [p.name for p in r.places] == ["Café Olimpico"]
    assert all(f'nwr["amenity"="cafe"]["{k}"~"olimpico",i](around:' in asked[0] for k in ("name", "brand", "cuisine"))
    # osm knows no café of that name: nominatim's match of the name, inside the view
    by_name = [{"lat": "45.4981", "lon": "-73.5659", "name": "Café Olimpico", "type": "cafe", "category": "amenity",
                "display_name": "Café Olimpico, Rue Saint-Viateur Ouest 124, Montreal", "osm_type": "node", "osm_id": 2}]
    rt = fake_rt({**google_down, "nominatim": nominatim(by_name), "interpreter": overpass_with([])})
    r = run(maps.places(rt, "Café Olimpico", near="Montreal"))
    assert r.source == "openstreetmap (nominatim)" and [p.name for p in r.places] == ["Café Olimpico"]
    nominatim_q = [kw["params"] for url, kw in rt.http.calls if "nominatim" in url and kw["params"]["q"] != "Montreal"]
    assert nominatim_q[0]["q"] == "Café Olimpico" and nominatim_q[0]["bounded"] == 1
    # nothing of the name anywhere: the nearest cafés, saying they are no match
    rt = fake_rt({**google_down, "nominatim": nominatim([]), "photon": resp(text='{"features": []}'),
                  "interpreter": overpass_with([])})
    r = run(maps.places(rt, "Café Olimpico", near="Montreal"))
    assert [p.name for p in r.places] == ["Café Olive"]
    assert any("nothing named like 'olimpico' was found" in n and "not matches of the name" in n for n in r.notes)
    assert maps.extra_words("best pizza open now") == [] and maps.extra_words("Café Olimpico") == ["olimpico"]
    q = maps.overpass_query(('["amenity"="cafe"]',), 45.5, -73.56, 2500, 30, named=['olim"pico\\', "x"])
    # only word characters reach overpass: the stray quote and backslash are gone (3 statements of 8 quotes)
    assert '["name"~"olimpico.*x",i]' in q and '\\' not in q and q.count('"') == 3 * 8


def test_route_cache_keys_do_not_collide():
    """"A|B" -> "C" and "A" via "B" -> "C" shared one key."""
    osrm = {"code": "Ok", "routes": [{"distance": 1000, "duration": 100, "legs": [{"summary": "x", "steps": []}]}]}

    def nominatim(url, kw):
        return resp(text=json.dumps([{"lat": "45.5", "lon": "-73.6", "display_name": kw["params"]["q"], "importance": 0.5}]))
    rt = fake_rt({"/maps/preview/directions": resp(status=403, text="no"), "nominatim": nominatim,
                  "router.project-osrm.org": resp(text=json.dumps(osrm))})
    run(maps.route(rt, "A|B", "C"))
    second = run(maps.route(rt, "A", "C", via=["B"]))
    assert not second.cached and [v.query for v in second.via] == ["B"]


class TimedCache(MemCache):
    """a cache that honours the ttl a get asks for, on a clock the test moves."""

    def __init__(self):
        super().__init__()
        self.now, self.stamps = 0.0, {}

    async def get(self, key, ttl):
        return self.data.get(key) if key in self.data and self.now - self.stamps[key] <= ttl else None

    async def put(self, key, value):
        await super().put(key, value)
        self.stamps[key] = self.now


def test_an_answer_after_a_failure_is_kept_briefly():
    """google refused and openstreetmap answered: that answer was cached the
    full hour, outliving google's ten-minute rest by fifty minutes."""
    nominatim = [{"lat": "45.50808", "lon": "-73.55848", "display_name": "Place d'Armes", "importance": 0.4}]
    elements = {"elements": [{"type": "node", "id": 1, "lat": 45.5082, "lon": -73.5580, "tags": {"name": "Olive"}}]}
    rt = fake_rt({"www.google.com/search": resp(status=429, text="unusual traffic"),
                  "nominatim": resp(text=json.dumps(nominatim)), "interpreter": resp(text=json.dumps(elements))})
    rt.cache = TimedCache()
    assert run(maps.places(rt, "cafe", near="Place d'Armes, Montreal")).source == "openstreetmap (overpass)"
    [entry] = [v for k, v in rt.cache.data.items() if "|places|" in k]
    assert entry["ttl"] == maps.CACHE_DEGRADED_S
    rt.cache.now = 300
    assert run(maps.places(rt, "cafe", near="Place d'Armes, Montreal")).cached
    rt.cache.now = maps.CACHE_DEGRADED_S + 60
    assert not run(maps.places(rt, "cafe", near="Place d'Armes, Montreal")).cached
    # google's own answer keeps the hour
    rt = fake_rt({"!1sCafe Exemple Montreal": resp(text=guarded(single_answer(CLOSED_CAFE)))})
    rt.cache = TimedCache()
    run(maps.places(rt, "Cafe Exemple Montreal", near="45.5105,-73.5645"))
    rt.cache.now = maps.CACHE_DEGRADED_S + 60
    assert run(maps.places(rt, "Cafe Exemple Montreal", near="45.5105,-73.5645")).cached


def test_a_matrix_with_a_point_not_located_is_kept_briefly():
    def nominatim(url, kw):
        if kw["params"]["q"] == "B":
            return resp(status=503, text="busy")
        return resp(text=json.dumps([{"lat": "45.5", "lon": "-73.56", "display_name": kw["params"]["q"], "importance": 0.5}]))
    table = {"code": "Ok", "durations": [[600.0]], "distances": [[4000.0]]}
    rt = fake_rt({"nominatim": nominatim, "photon": resp(status=500, text="x"), "/table/v1/driving/": resp(text=json.dumps(table))})
    m = run(maps.distance_matrix(rt, ["A", "B"], ["C"]))
    assert m.rows[1].cells[0].note == "not located" and m.rows[0].cells[0].distance_km == 4.0
    [entry] = [v for k, v in rt.cache.data.items() if "|matrix|" in k]
    assert entry["ttl"] == maps.CACHE_DEGRADED_S
    # photon's match, taken while nominatim was down, is kept a day, not the month
    photon = {"features": [{"geometry": {"coordinates": [-73.56, 45.5]}, "properties": {"name": "B"}}]}
    rt = fake_rt({"nominatim": resp(status=503, text="busy"), "photon": resp(text=json.dumps(photon))})
    rt.cache = TimedCache()
    assert run(maps.geocode(rt, "B", "en", [])).source == "photon"
    [entry] = [v for k, v in rt.cache.data.items() if "|geo|" in k]
    assert entry["ttl"] == 86400
    rt.cache.now = 2 * 86400
    rt.http.routes["photon"] = resp(status=500, text="x")
    assert run(maps.geocode(rt, "B", "en", [])) is None


def test_a_point_the_router_snapped_far_away_has_no_route():
    """osrm's demo snapped "new york" to a coast near lisbon, 5,535 km away,
    and its 2,149 km drive came back as london -> new york."""
    far = {"code": "Ok", "waypoints": [{"distance": 2.3, "name": "Charing Cross"}, {"distance": 5534800.75, "name": ""}],
           "routes": [{"distance": 2149139.4, "duration": 100650.1, "legs": [{"summary": "", "steps": []}]}]}
    with pytest.raises(maps.MapsError, match="no road near 'New York': the nearest it can route to is 5534.8 km away"):
        maps.parse_osrm(far, "driving", "router.project-osrm.org, car", ["London", "New York"])
    near = {**far, "waypoints": [{"distance": 2.3}, {"distance": 400.0}]}
    [r] = maps.parse_osrm(near, "driving", "osrm", ["London", "Pier"])
    assert any("'Pier' is 400 m from the nearest road" in n for n in r.notes)
    d0 = [None] * 58
    d0[0] = [[[["London, UK", "0x1:0x2", [None, None, 51.507218, -0.127586]]]],
             [[["New York, NY, USA", "0x3:0x4", [None, None, 40.712775, -74.005973]]]]]
    rt = fake_rt({"/maps/preview/directions": resp(text=guarded([d0])), "router.project-osrm.org": resp(text=json.dumps(far)),
                  "routed-car": resp(text=json.dumps(far))})
    r = run(maps.route(rt, "London", "New York"))
    assert r.error.startswith("no driving route computed") and "no road near 'New York'" in r.error
    assert r.distance_km is None
    table = {"code": "Ok", "durations": [[100650.1]], "distances": [[2149139.4]],
             "sources": [{"distance": 2.3}], "destinations": [{"distance": 5534800.75}]}

    def nominatim(url, kw):
        ll = {"London": ("51.5", "-0.12"), "New York": ("40.71", "-74.0")}[kw["params"]["q"]]
        return resp(text=json.dumps([{"lat": ll[0], "lon": ll[1], "display_name": kw["params"]["q"], "importance": 0.9}]))
    rt = fake_rt({"nominatim": nominatim, "/table/v1/driving/": resp(text=json.dumps(table))})
    [row] = run(maps.distance_matrix(rt, ["London"], ["New York"])).rows
    assert row.cells[0].distance_km is None and row.cells[0].note.startswith("no figures:")


def test_maps_links_read_whole():
    """a /maps/search/<name> link named no place, "&" cut a name, "+" in a
    name became a space, a bare data= segment passed for a name, a ?cid=
    link was not read, and coordinates out of range were taken."""
    p = maps.parse_maps_url
    assert p("https://www.google.com/maps/search/Wilensky+Montreal/@45.5,-73.56,15z") == ("", (45.5, -73.56), "Wilensky Montreal", "")
    assert p("https://www.google.com/maps/search/?api=1&query=Ben%20%26%20Jerry%27s%20Montreal")[2] == "Ben & Jerry's Montreal"
    assert p("https://www.google.com/maps/place/C%2B%2B+Bar/@45.5,-73.6,17z")[2] == "C++ Bar"
    assert p("https://www.google.com/maps/place/data=!4m2!3m1!1s0x4cc91a5b2e4f6d01:0x3a8f5c2d9b7e1146")[2] == ""
    assert p("https://maps.google.com/?cid=4219692726821458246")[0] == "0x0:0x3a8f5c2d9b7e1146"
    assert p("https://www.google.com/maps/@999.0,999.0,15z")[1] is None
    assert p("https://maps.google.com/?q=45.5085,-73.5569")[1] == (45.5085, -73.5569)
    assert maps._looks_like_url("www.google.com/maps/place/Caf%C3%A9+N%C3%A9v%C3%A9") and not maps._looks_like_url("Cafe Neve")


def test_place_ids_cids_and_bare_ids_reach_the_place_endpoint():
    """a place-id link was searched as "place_id:ChIJ.." and google found
    nothing (2026-11-25); the id encodes the feature id."""
    assert maps.fid_from_place_id("ChIJAW1PLlsayUwRRhF-my1cjzo") == "0x4cc91a5b2e4f6d01:0x3a8f5c2d9b7e1146"
    assert maps.fid_from_place_id("ChIJabcdefghijklmnopqrst") == "" and maps.fid_from_place_id("EiZ0ZXN0") == ""
    place = [None] * 44
    place[6] = BISTRO
    for asked, fid in (("https://www.google.com/maps/place/?q=place_id:ChIJAW1PLlsayUwRRhF-my1cjzo", "0x4cc91a5b2e4f6d01:0x3a8f5c2d9b7e1146"),
                       ("ChIJAW1PLlsayUwRRhF-my1cjzo", "0x4cc91a5b2e4f6d01:0x3a8f5c2d9b7e1146"),
                       ("0x4cc91a5b2e4f6d01:0x3a8f5c2d9b7e1146", "0x4cc91a5b2e4f6d01:0x3a8f5c2d9b7e1146"),
                       ("https://maps.google.com/?cid=4219692726821458246", "0x0:0x3a8f5c2d9b7e1146")):
        rt = fake_rt({"/maps/preview/place": resp(text=guarded(place))})
        d = run(maps.place_details(rt, asked))
        assert d.name == "Bistro Exemple" and f"!1s{fid}!" in rt.http.calls[0][1]["params"]["pb"], asked
    rt = fake_rt({})
    assert "directions link" in run(maps.place_details(rt, "https://www.google.com/maps/dir/Montreal/Quebec/")).error
    assert "encodes no feature id" in run(maps.place_details(rt, "https://www.google.com/maps/place/?q=place_id:EiZhbm90aGVyIGtpbmQgb2YgaWQ")).error


def test_a_short_links_target_is_read_never_fetched():
    """the redirect of a short link is parsed, never requested: a target on
    this machine must not be something a link can make us fetch."""
    def short(url, kw):
        return resp(status=302, url=url, headers={"Location": "http://127.0.0.1:8080/maps/place/Bistro+Exemple/@45.5093,-73.5554,17z"})
    rt = fake_rt({"maps.app.goo.gl": short, "!1sBistro Exemple": resp(text=guarded(list_answer("Bistro Exemple", [BISTRO])))})
    d = run(maps.place_details(rt, "https://maps.app.goo.gl/abc123"))
    assert d.name == "Bistro Exemple" and not any("127.0.0.1" in url for url, _ in rt.http.calls)
    assert rt.http.calls[0][1]["allow_redirects"] is False
    rt = fake_rt({"maps.app.goo.gl": resp(status=200, text="<html>Dynamic Link Not Found</html>")})
    assert "leads nowhere" in run(maps.place_details(rt, "maps.app.goo.gl/zzzz")).error


def test_a_maps_link_as_near_centres_the_view():
    rt = fake_rt({"www.google.com/search": resp(text=guarded(list_answer("Apotheke", [dentist("Dr. A", 45.5085, -73.5569, 1)])))})
    r = run(maps.places(rt, "Apotheke", near="https://www.google.com/maps/place/Place+d%27Armes/@45.5084,-73.5569,17z"))
    pb = rt.http.calls[0][1]["params"]["pb"]
    assert "!2d-73.5569000!3d45.5084000" in pb and rt.http.calls[0][1]["params"]["q"] == "Apotheke"
    assert any("near: the link's coordinates 45.508400,-73.556900 used" in n for n in r.notes)
    assert r.places[0].distance_m is not None and r.places[0].distance_m < 50


def test_near_words_in_more_languages():
    s = maps.split_near
    assert s("Hotel in der Nähe von Place d'Armes") == ("Hotel", "Place d'Armes")
    assert s("Starbucks near me") == ("Starbucks", "") and maps.near_me("Starbucks near me")
    assert s("صيدلية بالقرب من برج خليفة") == ("صيدلية", "برج خليفة")
    assert s("פלאפל ליד דיזנגוף סנטר") == ("פלאפל", "דיזנגוף סנטר")
    assert s("кофейня возле Невского проспекта") == ("кофейня", "Невского проспекта")
    assert s("新宿駅の近くのラーメン") == ("ラーメン", "新宿駅")
    assert s("台北車站附近的牛肉麵") == ("牛肉麵", "台北車站")
    assert s("강남역 근처 카페") == ("카페", "강남역")
    assert s("Café am Markt") == ("Café am Markt", "")
    # "near me" is placed by google at its guess of this ip's position; the reply says whose position it is
    data = list_answer("Starbucks near me", [dentist("Starbucks", 45.5085, -73.5569, 1)],
                       anchor=["(Custom-Location)", [None, -73.55690, 45.50850], 1, "0x5:0x6"])
    rt = fake_rt({"www.google.com/search": resp(text=guarded(data))})
    r = run(maps.places(rt, "Starbucks near me", max_results=1))
    assert r.near.startswith("this ip's position as google guesses it") and any("'near me'" in n for n in r.notes)


def test_a_language_keeps_its_region():
    """lang="zh-TW" was cut to "zh" with gl=cn, and google answered in
    simplified chinese ("正在营业", "中国面馆", 2026-11-25)."""
    assert maps._hl("zh-TW") == "zh-TW" and maps._hl("zh_Hant") == "zh-TW" and maps._hl("pt-br") == "pt-BR"
    assert maps._hl("de") == "de" and maps._hl("") == "en" and maps._hl(None) == "en" and maps._hl("x!") == "en"
    rt = fake_rt({"www.google.com/search": resp(text=guarded(list_answer("牛肉麵", [dentist("老店", 25.047, 121.517, 1)])))})
    run(maps.places(rt, "牛肉麵", near="25.0474,121.5171", lang="zh-TW"))
    params = rt.http.calls[0][1]["params"]
    assert (params["hl"], params["gl"]) == ("zh-TW", "tw")
    run(maps.places(rt, "牛肉麵", near="22.28,114.16", lang="zh", region="hk"))
    assert (rt.http.calls[-1][1]["params"]["hl"], rt.http.calls[-1][1]["params"]["gl"]) == ("zh-HK", "hk")
    assert maps._script_hl("zh", "cn") == "zh" and maps._script_hl("ja", "tw") == "ja"
    notes = []
    assert maps._region(rt, "Canada", "de", notes) == "de" and "not a two-letter country code" in notes[0]


def test_tokyo_line_chips_and_cut_steps_are_said():
    """tokyo's vehicle chip is of kind 5 with no line name: read as a line it
    left empty items (", 半蔵門線"); google's steps past MAX_STEPS were cut
    without a word."""
    chips = [[5, None, [3, "jp-tokyo-metro/Z.png", None, "地下鉄", []]], [5, ["半蔵門線", 1, "#8f76d6", "#000000"]],
             [9], [1, None, [3, "walk.png", None, "徒歩", [], "3"]], [5, None, [3, "x.png", None, "地下鉄"]],
             [5, ["浅草線", 1]]]
    assert maps._chips(chips) == "地下鉄 半蔵門線, walk 3 min, 地下鉄 浅草線"
    d = directions_answer(chosen=0)
    step = [0, None, [100, "100 m", 0], [60, "1 min"]] + [None] * 10 + [frag("Turn ", "left")]
    d[0][1][0][1] = [[None, [[[0, None, [1000, "1 km", 0], [60, "1 min"]], [[step, []]] * 40]]]]
    route = maps.parse_directions(d)[3][0]
    assert len(route.steps) == maps.MAX_STEPS and "40 steps, the first 24 and the last shown" in route.notes
    assert maps.osrm_step_text({"maneuver": {"type": "continue", "modifier": "uturn"}, "name": "청파로", "distance": 1200}) == \
        "make a u-turn onto 청파로 (1.2 km)"


def test_the_mirror_still_asked_is_cancelled_and_awaited():
    """overpass asks two mirrors at once; the slower one went on running
    after the first answered."""
    good = {"elements": [{"type": "node", "id": 1, "lat": 45.5082, "lon": -73.5580, "tags": {"name": "Olive"}}]}
    started = []

    class Mirrors(FakeHttp):
        async def post(self, name, url, **kw):
            started.append(asyncio.current_task())
            if "overpass-api.de" in url:
                await asyncio.sleep(60)
            return resp(text=json.dumps(good))
    rt = fake_rt({})
    rt.http = Mirrors({})
    found = run(maps.overpass_places(rt, ('["amenity"="cafe"]',), "cafe", (45.5, -73.56), 800, "en", 20, []))
    assert [p.name for p in found] == ["Olive"] and len(started) == 2 and all(t.done() for t in started)


def test_place_details_renews_a_stale_template_too():
    """the name lookup of place_details asked only the built-in request: a
    refused template failed every lookup until a places call renewed it."""
    page = '<html><link href="/search?tbm=map&amp;hl=en&amp;q=x&amp;pb=%211sx%217i20%2110b1%21NEW" rel="preload"></html>'
    answer = guarded(list_answer("Bistro Exemple", [BISTRO]))

    def search(url, kw):
        return resp(status=400, text="bad") if not kw["params"]["pb"].endswith("!NEW") and "%21" not in kw["params"]["pb"] \
            and kw["params"]["pb"].endswith(maps.SEARCH_PB_REST) else resp(text=answer)
    rt = fake_rt({"/maps/search/": resp(text=page, url="https://www.google.com/maps/search/x"), "www.google.com/search": search})
    d = run(maps.place_details(rt, "Bistro Exemple"))
    assert d.name == "Bistro Exemple" and any("fresh one off the maps page" in n for n in d.notes)
    assert rt.cache.data[maps._TEMPLATE_KEY] == "!10b1!NEW"


# -- maps --------------------------------------------------------------------------------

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


# -- maps --------------------------------------------------------------------------------

def test_googles_unusual_traffic_block_ends_the_tries():
    class Http:
        def __init__(self):
            self.profiles_asked = []

        def profiles(self):
            return ["chrome", "safari", "firefox", "chrome_android", "safari_ios", "edge"]

        def session_name(self, name, impersonate=None):
            return name

        async def has_cookie(self, name, cookie_name, domain=None):
            return False

        async def get(self, name, url, **kw):
            self.profiles_asked.append(kw["impersonate"])
            return SimpleNamespace(url="https://www.google.com/sorry/index", status_code=429, text="unusual traffic",
                                   headers={})

    breakers = OpenBreakers()
    rt = SimpleNamespace(http=Http(), breakers=breakers, config=SimpleNamespace(BREAKER_RATE_LIMIT_S=600))
    with pytest.raises(maps.MapsError, match="unusual traffic"):
        run(maps._google(rt, "/search", {"q": "cafe"}, "en", "places"))
    assert rt.http.profiles_asked == ["chrome"] and breakers.opened == [maps.GM_SESSION]


# -- google's consent page ---------------------------------------------------------------

CONSENT_URL = "https://consent.google.com/m?continue=https://www.google.com/search?tbm%3Dmap&gl=FR&m=0&hl=en"
CONSENT_PAGE = ('<html><head><title>Before you continue</title></head><body>'
                '<form action="https://consent.google.com/save" method="POST"><button>Reject all</button>'
                '<input type="hidden" name="gl" value="FR"><input type="hidden" name="continue" '
                'value="https://www.google.com/search?tbm=map"><input type="hidden" name="set_eom" value="true">'
                '</form></body></html>')


def consent_rt(monkeypatch, stays=False):
    """google's consent page in front of /search until the session's jar
    holds the SOCS its answer sets (always, with `stays`); no waits, no dns."""
    async def no_sleep(seconds):
        return None

    async def vet(url):
        return urlsplit(url).hostname, 443, [PUBLIC_IP]

    monkeypatch.setattr(tolls, "_sleep", no_sleep)
    monkeypatch.setattr(net, "vet_url", vet)
    found = guarded(single_answer(CLOSED_CAFE))

    def search(url, kw):
        if ("maps", "SOCS", ".google.com") in rt.http.held and not stays:
            return resp(text=found)
        return resp(url=CONSENT_URL, text=CONSENT_PAGE)

    def save(url, kw):
        # google's answer sets its SOCS for .google.com (seen 2026-11-27)
        rt.http.held.add(("maps", "SOCS", ".google.com"))
        return resp(303, headers={"Location": "https://www.google.com/search?tbm=map"})

    rt = fake_rt({"consent.google.com/save": save, "www.google.com/search": search})
    return rt, found


def test_googles_consent_page_is_answered_and_asked_again_without_the_stand_in_cookies(monkeypatch):
    # sent with the request, their truncated SOCS went out ahead of the SOCS
    # the answer set, and google showed its consent page again (2026-11-27)
    rt, found = consent_rt(monkeypatch)
    assert run(maps._google(rt, "/search", {"q": "cafe"}, "en", "google maps search")) == (found, [])
    assert [(url, kw.get("cookies"), kw.get("data")) for url, kw in rt.http.calls] == [
        ("https://www.google.com/search", {"SOCS": "CAESHAgBEhIaAB", "CONSENT": "PENDING+987"}, None),
        ("https://consent.google.com/save", None, "gl=FR&continue=https%3A%2F%2Fwww.google.com%2Fsearch%3Ftbm%3Dmap&set_eom=true"),
        ("https://www.google.com/search", None, None)]


def test_a_consent_page_that_stays_ends_the_maps_tries(monkeypatch):
    # the same page for every profile from this ip: the next one is not asked
    rt, _ = consent_rt(monkeypatch, stays=True)
    with pytest.raises(maps.MapsError) as e:
        run(maps._google(rt, "/search", {"q": "cafe"}, "en", "google maps search"))
    assert str(e.value) == ("google maps search: google maps did not answer (1 try): chrome: consent wall "
                            "(consent.google.com) again right after answering it with 'reject all'")
    assert [kw.get("impersonate") for url, kw in rt.http.calls] == ["chrome", None, "chrome"]
