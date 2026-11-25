"""offline checks of weltsuche/flights.py: the tfs encoding round-trips to the
fields of fast-flights' flights.proto, and the parser reads fast-flights'
captured live payload (tests/pages/flights/flights_tpe_nrt_fastflights.json, from the
fast-flights project, mit licence, 2026-08-18)."""

import asyncio
import base64
from pathlib import Path
from types import SimpleNamespace

import pytest

from weltsuche import flights as fl

DATA = Path(__file__).resolve().parent / "pages" / "flights"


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
    payload = (DATA / "flights_tpe_nrt_fastflights.json").read_text(encoding="utf-8")
    page = ("<html><head></head><body><script class=\"ds:1\" nonce=\"x\">AF_initDataCallback({key: 'ds:1', hash: '2', "
            f"data:{payload}, sideChannel: {{}}}});</script></body></html>")
    found, airports = fl.parse_page(page, "TWD")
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
