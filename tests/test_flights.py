"""offline checks of weltsuche/flights.py: the tfs encoding round-trips to the
fields of fast-flights' flights.proto, and the parser reads fast-flights'
captured live payload (tests/pages/flights/flights_tpe_nrt_fastflights.json, from the
fast-flights project, mit licence, 2026-08-18)."""

import asyncio
import base64
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from curl_cffi.requests.exceptions import RequestException

from tests.helpers import PUBLIC_IP
from weltsuche import flights as fl
from weltsuche import net, tolls

DATA = Path(__file__).resolve().parent / "pages" / "flights"


def results_page():
    """a results page around fast-flights' captured payload: two itineraries."""
    payload = (DATA / "flights_tpe_nrt_fastflights.json").read_text(encoding="utf-8")
    return ("<html><head></head><body><script class=\"ds:1\" nonce=\"x\">AF_initDataCallback({key: 'ds:1', hash: '2', "
            f"data:{payload}, sideChannel: {{}}}});</script></body></html>")


def test_encoding_round_trip():
    legs = [fl.flight_data("2026-12-15", ["JFK", "EWR"], ["BCN"], 1, ["VY"]),
            fl.flight_data("2026-12-22", ["BCN"], ["JFK", "EWR"], 1, ["VY"])]
    info = fl.decode_fields(base64.b64decode(fl.encode_tfs(legs, 3, [1, 1, 2], fl.ROUND_TRIP, 400)))
    assert [f for f, _, _ in info] == [3, 3, 8, 9, 12, 19]
    assert info[2] == (8, 2, bytes([1, 1, 2]))      # passengers, packed
    assert info[3] == (9, 0, 3)                      # business
    assert info[4] == (12, 0, 400)                   # max price
    assert info[5] == (19, 0, 1)                     # round trip
    fd = fl.decode_fields(info[0][2])
    assert [f for f, _, _ in fd] == [2, 5, 6, 13, 13, 14]
    assert fd[0][2] == b"2026-12-15" and fd[1] == (5, 0, 1) and fd[2][2] == b"VY"
    assert fl.decode_fields(fd[3][2]) == [(2, 2, b"JFK")]
    assert fl.decode_fields(fd[4][2]) == [(2, 2, b"EWR")]
    assert fl.decode_fields(fd[5][2]) == [(2, 2, b"BCN")]


def test_stops_and_varints():
    assert (5, 0, 0) in fl.decode_fields(fl.flight_data("2026-12-15", ["MUC"], ["NRT"], 0))   # nonstop is sent
    assert all(f != 5 for f, _, _ in fl.decode_fields(fl.flight_data("2026-12-15", ["MUC"], ["NRT"], None)))
    assert fl._varint(300) == b"\xac\x02"
    assert len(fl._varint(-1)) == 10


def test_parse_captured_payload():
    found, airports = fl.parse_page(results_page(), "TWD")
    assert len(found) == 2
    a, b = found
    assert a.airlines == ["Jin Air"] and a.stops == 1 and a.price == 4939
    assert (a.departure, a.arrival) == ("2026-09-01 01:25", "2026-09-01 09:55")
    assert (a.duration, a.duration_min) == ("7h 30m", 450)
    leg = a.legs[0]
    assert (leg.from_airport, leg.to_airport, leg.departure, leg.arrival, leg.flight_number) == \
        ("TPE", "ICN", "2026-09-01 01:25", "2026-09-01 05:00", "LJ 734")
    assert a.legs[1].plane == "Boeing 737" and a.legs[1].legroom == "29 in"
    assert a.layovers == ["2h 25m in ICN (Seoul)"] and a.co2_kg == 259
    assert (b.airlines, b.stops, b.price, b.departure[-5:], b.arrival[-5:]) == (["Scoot"], 0, 6081, "15:30", "20:00")
    assert airports.get("NRT") == "Narita International Airport"
    assert fl._cheapest(found, found).startswith("4939 TWD: Jin Air, 1 stop")


@pytest.mark.parametrize("html, want", [
    ("<html>" + "x" * 5000 + "</html>", "no ds:1"),
    ("<html>Our systems have detected unusual traffic from your computer network</html>", "blocked"),
    ("<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:, errorHasStatus: true, sideChannel: {}});</script>", "error status"),
    ("<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:null, sideChannel: {}});</script>", "empty data block"),
    # google's botguard interstitial, reduced to its markers (the live capture
    # of 2026-11-24 is not committed: it carries a session's tokens)
    ("<html><body>Please wait while we verify your session<script>document.cookie='SG_SS=x'</script></body></html>", "blocked"),
])
def test_failures_are_named(html, want):
    with pytest.raises(fl.FlightsError) as e:
        fl.parse_page(html, "EUR")
    assert want in str(e.value)


def test_an_unusual_traffic_block_ends_the_profile_rotation():
    # six profiles in a row into google's 429 deepened the block (review 2026-11-24)
    asked, rested = [], []

    async def get(session, url, **kw):
        asked.append(kw["impersonate"])
        return SimpleNamespace(url="https://www.google.com/sorry/index", status_code=429, text="")

    async def nothing(*a):
        return None

    async def rest(name, seconds, why):
        rested.append((name, seconds))

    rt = SimpleNamespace(http=SimpleNamespace(profiles=lambda: ["chrome", "safari", "firefox", "edge"], get=get),
                         cache=SimpleNamespace(get=nothing), breakers=SimpleNamespace(open=rest),
                         config=SimpleNamespace(BREAKER_RATE_LIMIT_S=3600))
    reply = asyncio.run(fl.flights(rt, "FRA", "LIS", "2030-05-01"))
    assert asked == ["chrome"] and rested == [("flights", 3600)]
    assert "unusual traffic" in reply.error and "resting 3600s" in reply.error


# -- flights -----------------------------------------------------------------------------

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


# -- google's consent page ---------------------------------------------------------------

# where /travel/flights sent an EU exit ip (2026-11-27), and that page cut
# down to its two kinds of form, with a placeholder region
CONSENT = "https://consent.google.com/m?continue=https://www.google.com/travel/flights?hl%3Den&gl=FR&m=0&pc=flt&hl=en"
ACCEPT_ALL = ('<form action="https://consent.google.com/save" method="POST"><button>Accept all</button>'
              '<input type="hidden" name="gl" value="FR"><input type="hidden" name="set_sc" value="true">'
              '<input type="hidden" name="set_eom" value="false"></form>')
REJECT_ALL = ('<form action="https://consent.google.com/save" method="POST"><button>Reject all</button>'
              '<input type="hidden" name="gl" value="FR"><input type="hidden" name="continue" '
              'value="https://www.google.com/travel/flights?hl=en"><input type="hidden" name="set_eom" value="true">'
              '</form>')
CONSENT_PAGE = f"<html><head><title>Before you continue</title></head><body>{ACCEPT_ALL}{REJECT_ALL}</body></html>"
BACK = "https://www.google.com/travel/flights?hl=en"


def _consent_rt(monkeypatch, pages, posts):
    """a runtime whose GETs answer `pages` in turn and whose toll POSTs
    (recorded in `posts`) answer google's 303 back; no waits, no dns."""
    async def no_sleep(seconds):
        return None

    async def vet(url):
        return urlsplit(url).hostname, 443, [PUBLIC_IP]

    monkeypatch.setattr(tolls, "_sleep", no_sleep)
    monkeypatch.setattr(net, "vet_url", vet)
    gets = []

    async def get(session, url, **kw):
        gets.append((kw["impersonate"], kw.get("cookies")))
        return pages.pop(0) if len(pages) > 1 else pages[0]

    async def request(session, method, url, **kw):
        posts.append((session, method, url, dict(parse_qsl(kw["data"]))))
        return SimpleNamespace(status_code=303, headers={"location": BACK})

    rt = _flights_rt(get)
    rt.http.request = request
    rt.http.session_name = lambda name, profile: name if profile == "chrome" else f"{name}@{profile}"
    return rt, gets


def test_googles_consent_page_is_answered_with_reject_all_and_the_search_asked_again(monkeypatch):
    # an EU exit ip got the consent page under all six profiles, and the
    # truncated SOCS sent with every request kept it there (2026-11-27)
    posts = []
    rt, gets = _consent_rt(monkeypatch, [SimpleNamespace(url=CONSENT, status_code=200, text=CONSENT_PAGE),
                                         SimpleNamespace(url=BACK, status_code=200, text=results_page())], posts)
    reply = asyncio.run(fl.flights(rt, "FRA", "LIS", "2030-05-01"))
    assert reply.error == "" and reply.total == 2 and reply.notes == []
    assert gets == [("chrome", None), ("chrome", None)]
    assert posts == [("flights", "POST", "https://consent.google.com/save",
                      {"gl": "FR", "continue": "https://www.google.com/travel/flights?hl=en", "set_eom": "true"})]


def test_a_consent_page_that_stays_ends_the_search_under_the_first_profile(monkeypatch):
    posts = []
    rt, gets = _consent_rt(monkeypatch, [SimpleNamespace(url=CONSENT, status_code=200, text=CONSENT_PAGE)], posts)
    reply = asyncio.run(fl.flights(rt, "FRA", "LIS", "2030-05-01"))
    assert [g[0] for g in gets] == ["chrome", "chrome"] and len(posts) == 1
    assert reply.error == ("google flights did not answer with results under any browser profile: chrome: consent wall "
                           "(consent.google.com) again right after answering it with 'reject all'; google's consent "
                           "page stands in front of every browser profile from this ip, so no further profile was "
                           "asked; `url` opens the search in a browser")


def test_a_consent_page_without_its_reject_form_ends_the_search_unanswered(monkeypatch):
    posts = []
    page = CONSENT_PAGE.replace(REJECT_ALL, "")
    rt, gets = _consent_rt(monkeypatch, [SimpleNamespace(url=CONSENT, status_code=200, text=page)], posts)
    reply = asyncio.run(fl.flights(rt, "FRA", "LIS", "2030-05-01"))
    assert [g[0] for g in gets] == ["chrome"] and posts == []
    assert reply.error.startswith("google flights did not answer with results under any browser profile: chrome: "
                                  "consent wall (consent.google.com), not answered: google consent page at "
                                  "https://consent.google.com without its 'reject all' form")


def test_the_javascript_consent_page_is_answered_on_its_no_script_page(monkeypatch):
    # one session got consent.google.com/c/o on every visit, a javascript app
    # without a form, and its search failed as "not answered" (2026-11-28)
    ml = "https://consent.google.com/ml?continue=https://www.google.com/travel/flights?hl%3Den&gl=FR&m=0&pc=flt&hl=en"
    page = (f"<html><head><noscript><meta http-equiv=\"refresh\" content=\"0;URL='{ml.replace('&', '&amp;')}'\">"
            "</noscript></head><body><button>Reject all</button></body></html>")
    js = SimpleNamespace(url="https://consent.google.com/c/o?continue=https://www.google.com/travel/flights?hl%3Den",
                         status_code=200, text=page)
    sent = []
    rt, gets = _consent_rt(monkeypatch, [js, SimpleNamespace(url=BACK, status_code=200, text=results_page())], [])

    async def request(session, method, url, **kw):
        sent.append((session, method, url))
        if method == "GET":
            return SimpleNamespace(url=ml, status_code=200, text=CONSENT_PAGE, headers={})
        return SimpleNamespace(status_code=303, headers={"location": BACK})

    rt.http.request = request
    reply = asyncio.run(fl.flights(rt, "FRA", "LIS", "2030-05-01"))
    assert reply.error == "" and reply.total == 2
    assert [g[0] for g in gets] == ["chrome", "chrome"]
    assert sent == [("flights", "GET", ml), ("flights", "POST", "https://consent.google.com/save")]


def test_a_toll_net_could_not_pay_is_a_wall_for_that_profile():
    # net raises Blocked for such a toll whatever `check` says; it ended the
    # search as an internal error
    asked = []

    async def get(session, url, **kw):
        asked.append(kw["impersonate"])
        if len(asked) == 1:
            raise net.Blocked("javascript cookie wall at https://www.google.com: no cookie it sets could be read")
        return SimpleNamespace(url=BACK, status_code=200, text=results_page())

    reply = asyncio.run(fl.flights(_flights_rt(get), "FRA", "LIS", "2030-05-01"))
    assert asked == ["chrome", "safari"] and reply.total == 2
    assert reply.notes == ["answered after: chrome: a wall on the way: javascript cookie wall at https://www.google.com: "
                           "no cookie it sets could be read"]
