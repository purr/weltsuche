"""google flights: real fares and itineraries without a browser or an api key.

google flights reads its whole search from one url parameter, `tfs`: a
protobuf message (Info) in base64. this module writes that message by hand
(the schema is fast-flights' flights.proto, MIT, github.com/AWeirdDev/flights),
loads the results page with the project's browser fingerprint, and reads the
itineraries out of the page's `ds:1` data callback, which carries them as
json, best flights first.

    Info        3 data (FlightData, repeated), 8 passengers (enum, packed),
                9 seat (enum), 12 max_price, 19 trip (enum)
    FlightData  2 date "yyyy-mm-dd", 5 max_stops, 6 airlines (repeated),
                13 from Airport (repeated), 14 to Airport (repeated)
    Airport     2 iata code

payload layout (fast-flights' parser, checked against live pages): [2][0]
the "best" itineraries, [3][0] the rest, [7][1][1] (code, name) of every
airline. one itinerary k: k[1][0][1] its price in the requested currency,
k[0] the trip: [1] airline names, [2] legs, [3]/[6] from/to airport,
[4]/[7] dates, [5]/[8] times, [9] minutes, [13] layovers, [22][7] grams of
co2. one leg: [3]/[6] from/to airport, [4]/[5] their names, [8]/[10]
departure/arrival time, [20]/[21] their dates, [11] minutes, [14] legroom,
[17] aircraft, [22] (airline code, number, -, airline name).

a round trip lists the outbound flights, each priced for the whole trip;
google picks the return after one is chosen, so the url is given to open it.
every failure comes back in `error` with its reason, never as an empty list.

an EU exit ip gets google's consent page first, under every profile
(2026-11-27). it is answered with "reject all" (maps._past_consent) once
per profile session, whose cookie file keeps the answer; a consent page
that cannot be answered or stays ends the search, as no other profile
would get past it.
"""

import asyncio
import base64
import json
import logging
import re
from datetime import date as Date
from urllib.parse import urlencode

from curl_cffi.requests.exceptions import RequestException
from pydantic import BaseModel, Field

from . import net
from .maps import MIN_STEP_S, NET_TRIES, REQUEST_CAP_S, ConsentWall, _at, _past_consent, _secs, _wall

log = logging.getLogger("weltsuche.flights")

URL = "https://www.google.com/travel/flights"
SEARCH_URL = "https://www.google.com/travel/flights/search"
# "show all flights and prices" (fast-flights: querying.py)
TFU = "EgQIABABIgA"
SESSION = "flights"
CACHE_TTL_S = 1800  # fares move; half an hour, and `fresh` skips it
DOC_VERSION = 1

SEATS = {"economy": 1, "premium-economy": 2, "premium_economy": 2, "premium": 2, "business": 3, "first": 4}
ROUND_TRIP, ONE_WAY = 1, 2
ADULT, CHILD = 1, 2
_IATA = re.compile(r"^[A-Z]{3}$")
# an airline's iata designator: two letters or digits (LH, U2, 4U)
_CARRIER = re.compile(r"^[A-Z0-9]{2}$")
ALLIANCES = ("STAR_ALLIANCE", "ONEWORLD", "SKYTEAM")
# one search, every profile tried included: the profile loop had no bound,
# and six network faults of curl's 25 s each were 150 s (review 2026-11-25).
# maps.py's deadline numbers, so both google tools stop alike
DEADLINE_S = 100
_DS1 = re.compile(r"key:\s*'ds:1'.*?data:", re.S)
# google's "Verifying..." interstitial (2026-11-24, after a few searches in a
# row): a botguard script computes a snapshot, stores it as the SG_SS cookie
# and reloads. no results in it; it passed again on its own minutes later, and
# under another fingerprint (its own cookie jar) at once
_VERIFYING = ("please wait while we verify your session", "verifying your request", "'sg_ss='", "sgsync-verification")
VERIFYING_WALL = ("google's 'Verifying your session' check (a javascript botguard page, served after several "
                  "searches in a row)")
# rest after every profile met that check: it lifted within minutes
VERIFYING_REST_S = 90


# -- models ---------------------------------------------------------------------

class Leg(BaseModel):
    """one flight of an itinerary. airports are iata codes; their names are
    in FlightsReply.airports."""
    from_airport: str
    to_airport: str
    departure: str = ""
    arrival: str = ""
    airline: str = ""
    flight_number: str = ""
    duration: str = ""
    plane: str = ""
    legroom: str = ""


class Flight(BaseModel):
    """one itinerary: its price (in `currency`, for every passenger and, on a
    round trip, both ways), its legs, and whether google ranks it among the
    best."""
    # whole units of `currency` as google shows them (int), kept int: as
    # float | str pydantic turned 4939 into 4939.0
    price: int | float | str | None = None
    currency: str = ""
    airlines: list[str] = Field(default_factory=list)
    departure: str = ""
    arrival: str = ""
    duration: str = ""
    duration_min: int | None = None
    stops: int = 0
    layovers: list[str] = Field(default_factory=list)
    legs: list[Leg] = Field(default_factory=list)
    is_best: bool = False
    co2_kg: int | None = None


class FlightsReply(BaseModel):
    """`url` opens the same search on google flights. `query` says what was
    searched; `flights` best first, then the others by price; `cheapest` in
    one line; `notes` what the list is and lacks; `error` why there is none."""
    url: str = ""
    query: str = ""
    currency: str = ""
    total: int = 0
    flights: list[Flight] = Field(default_factory=list)
    cheapest: str = ""
    airports: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    error: str = ""
    cached: bool = False


class FlightsError(Exception):
    """the page came back without a readable result list (drift, an error
    status, a wall). the message is the reply's error."""


# -- the tfs parameter ------------------------------------------------------------

def _varint(n):
    n &= (1 << 64) - 1  # a negative int32 goes out as ten bytes, as protobuf writes it
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _key(field, wire):
    return _varint((field << 3) | wire)


def _int(field, value):
    return _key(field, 0) + _varint(int(value))


def _bytes(field, data):
    return _key(field, 2) + _varint(len(data)) + data


def _str(field, text):
    return _bytes(field, text.encode("utf-8"))


def _packed(field, values):
    """a repeated enum, packed, as proto3 writes it by default."""
    return _bytes(field, b"".join(_varint(v) for v in values)) if values else b""


def flight_data(day, origins, destinations, max_stops=None, airlines=()):
    """one FlightData message: a leg of the search (fields in number order,
    as protobuf serializes them)."""
    out = _str(2, day)
    if max_stops is not None:
        out += _int(5, max_stops)
    for code in airlines:
        out += _str(6, code)
    for code in origins:
        out += _bytes(13, _str(2, code))
    for code in destinations:
        out += _bytes(14, _str(2, code))
    return out


def encode_tfs(legs, seat, passengers, trip, max_price=None):
    """the Info message as google flights' `tfs` parameter (standard base64,
    as fast-flights sends it)."""
    out = b"".join(_bytes(3, leg) for leg in legs)
    out += _packed(8, passengers)
    out += _int(9, seat)
    if max_price is not None:
        out += _int(12, max_price)
    out += _int(19, trip)
    return base64.b64encode(out).decode("ascii")


def decode_fields(raw):
    """(field, wire, value) of one protobuf message, for tests and
    debugging: varints as ints, length-delimited values as bytes."""
    i, out = 0, []
    while i < len(raw):
        key, i = _read_varint(raw, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _read_varint(raw, i)
        elif wire == 2:
            size, i = _read_varint(raw, i)
            value, i = raw[i:i + size], i + size
        else:
            raise ValueError(f"wire type {wire} at byte {i}")
        out.append((field, wire, value))
    return out


def _read_varint(raw, i):
    shift = value = 0
    while True:
        byte = raw[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, i
        shift += 7


# -- reading the page ---------------------------------------------------------------

def _hm(value):
    """a time as google sends it: [h, m] with trailing zeros dropped and a
    leading zero as null ([8] is 08:00, [null, 31] is 00:31)."""
    if not isinstance(value, list):
        return ""
    padded = [*value, None, None]
    return f"{padded[0] or 0:02d}:{padded[1] or 0:02d}"


def _ymd(value):
    if isinstance(value, list) and len(value) >= 3 and all(isinstance(v, int) for v in value[:3]):
        return f"{value[0]:04d}-{value[1]:02d}-{value[2]:02d}"
    return ""


def _when(day, time):
    return " ".join(p for p in (_ymd(day), _hm(time)) if p)


def _dur(minutes):
    if not isinstance(minutes, int):
        return ""
    h, m = divmod(minutes, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _price(value):
    if isinstance(value, (int, float)):
        return float(value) if isinstance(value, float) and not value.is_integer() else int(value)
    return None


def payload_of(html):
    """the json of the page's ds:1 data callback. FlightsError when the
    page has none (a wall, a javascript shell, drift) or google answered the
    search with its error status."""
    m = _DS1.search(html)
    if m is None:
        low = html[:200000].lower()
        if "unusual traffic" in low or "/sorry/" in low:
            raise FlightsError("blocked: google's 'unusual traffic' page")
        if any(marker in low for marker in _VERIFYING):
            raise FlightsError(f"blocked: {VERIFYING_WALL}")
        if "consent.google" in low and "before you continue" in low:
            raise FlightsError("consent wall: google asked for cookie consent instead of the results")
        raise FlightsError(f"no ds:1 data block on the page ({len(html)} bytes): google flights changed its page, or served a javascript shell")
    i = m.end()
    while i < len(html) and html[i] in " \t\r\n":
        i += 1
    try:
        payload, _ = json.JSONDecoder().raw_decode(html, i)
    except ValueError as e:
        if "errorhasstatus: true" in html[i:i + 400].lower():
            raise FlightsError("google flights answered this search with its error status: no flights "
                               "(check the airport codes and the dates)") from None
        raise FlightsError(f"the ds:1 data block is not json ({e})") from None
    if payload is None or not isinstance(payload, list):
        raise FlightsError("google flights answered this search with an empty data block: no flights "
                           "(check the airport codes and the dates)")
    return payload


def _layovers(trip):
    out = []
    for stop in _at(trip, 13) or []:
        minutes, arrive, depart, city = _at(stop, 0), _at(stop, 1), _at(stop, 2), _at(stop, 5)
        where = arrive if arrive == depart or not depart else f"{arrive} -> {depart} (change of airport)"
        out.append(" ".join(p for p in (_dur(minutes), "in", where or "?", f"({city})" if city else "") if p))
    return out


def _leg(seg, airports):
    code_from, code_to = _at(seg, 3) or "", _at(seg, 6) or ""
    if code_from and _at(seg, 4):
        airports.setdefault(code_from, _at(seg, 4))
    if code_to and _at(seg, 5):
        airports.setdefault(code_to, _at(seg, 5))
    number = _at(seg, 22)
    flight_number = " ".join(str(p) for p in (_at(number, 0), _at(number, 1)) if p)
    return Leg(
        from_airport=code_from, to_airport=code_to,
        departure=_when(_at(seg, 20), _at(seg, 8)), arrival=_when(_at(seg, 21), _at(seg, 10)),
        airline=str(_at(number, 3) or ""), flight_number=flight_number, duration=_dur(_at(seg, 11)),
        plane=str(_at(seg, 17) or ""), legroom=str(_at(seg, 14) or ""),
    )


def _itinerary(k, best, currency, airports):
    trip = _at(k, 0)
    if not isinstance(trip, list):
        return None
    legs = [_leg(seg, airports) for seg in (_at(trip, 2) or []) if isinstance(seg, list)]
    if not legs:
        return None
    grams = _at(trip, 22, 7)
    return Flight(
        price=_price(_at(k, 1, 0, 1)), currency=currency,
        airlines=[str(a) for a in (_at(trip, 1) or []) if a],
        departure=_when(_at(trip, 4), _at(trip, 5)) or legs[0].departure,
        arrival=_when(_at(trip, 7), _at(trip, 8)) or legs[-1].arrival,
        duration=_dur(_at(trip, 9)), duration_min=_at(trip, 9) if isinstance(_at(trip, 9), int) else None,
        stops=len(legs) - 1, layovers=_layovers(trip), legs=legs, is_best=best,
        co2_kg=round(grams / 1000) if isinstance(grams, (int, float)) else None,
    )


def parse_page(html, currency):
    """(itineraries best first then the rest, airport names). FlightsError
    when the page carries no result list."""
    payload = payload_of(html)
    airports = {}
    out = []
    for best, group in ((True, _at(payload, 2, 0)), (False, _at(payload, 3, 0))):
        for k in group or []:
            flight = _itinerary(k, best, currency, airports)
            if flight is not None:
                out.append(flight)
    if not out and (_at(payload, 2) or _at(payload, 3)):
        # result groups exist but none read: the itinerary layout moved
        raise FlightsError("the result groups are there but no itinerary could be read: google flights changed its data layout")
    return out, airports


# -- the search ---------------------------------------------------------------------

def _codes(value, what):
    codes = [c.strip().upper() for c in re.split(r"[,\s/;]+", value or "") if c.strip()]
    bad = [c for c in codes if not _IATA.match(c)]
    if not codes:
        raise ValueError(f"{what}: no airport code given (iata codes like JFK, or several: JFK,EWR)")
    if bad:
        raise ValueError(f"{what}: {', '.join(bad)} is not a three-letter iata airport code")
    return codes


def _day(value, what):
    try:
        day = Date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError(f"{what} {value!r} is not a date in the form yyyy-mm-dd") from None
    if day < Date.today():
        raise ValueError(f"{what} {day} is in the past")
    return day


def _cheapest(found, shown):
    """the cheapest of every itinerary found, and where it stands in `shown`
    (the list max_results cut): taken from `shown` alone, it named the
    cheapest of the first few, not of the search (review 2026-11-25)."""
    priced = [(f.price, i) for i, f in enumerate(found) if isinstance(f.price, (int, float))]
    if not priced:
        return ""
    price, i = min(priced)
    f = found[i]
    at = next((k for k, s in enumerate(shown) if s is f), None)
    where = f"flights[{at}]" if at is not None else "not among the flights shown; raise max_results to see it"
    stops = "nonstop" if not f.stops else f"{f.stops} stop{'s' if f.stops > 1 else ''}"
    return (f"{price} {f.currency}: {', '.join(f.airlines) or '?'}, {stops}, {f.departure} -> {f.arrival}, "
            f"{f.duration} ({where})")


def _carriers(airlines):
    """the airline codes and alliances asked for, upper case; ValueError
    names one that is neither (it went into the search as it was)."""
    carriers = [a.strip().upper() for a in (airlines or []) if a and a.strip()]
    bad = [a for a in carriers if not _CARRIER.match(a) and a not in ALLIANCES]
    if bad:
        raise ValueError(f"airlines: {', '.join(bad)} is not a two-character iata airline code (LH, U2) "
                         f"or one of {', '.join(ALLIANCES)}")
    return carriers


async def flights(rt, origin, destination, date, return_date=None, adults=1, children=0, seat="economy",
                  max_stops=None, currency="EUR", lang="en", max_results=15, airlines=None, max_price=None,
                  fresh=False):
    """google flights for one search, as a FlightsReply. `origin` and
    `destination` take iata codes, several comma-separated ("JFK,EWR");
    `return_date` makes it a round trip; `max_stops` 0 is nonstop only;
    `airlines` iata airline codes or alliances (STAR_ALLIANCE, ONEWORLD,
    SKYTEAM); `max_price` in `currency`. never raises: every failure comes
    back in `error`."""
    currency = (currency or "EUR").strip().upper()
    lang = (lang or "en").strip().lower() or "en"
    try:
        origins = _codes(origin, "origin")
        destinations = _codes(destination, "destination")
        out_day = _day(date, "date")
        back_day = _day(return_date, "return_date") if return_date else None
        if back_day is not None and back_day < out_day:
            raise ValueError(f"return_date {back_day} is before date {out_day}")
        seat_code = SEATS.get(str(seat or "economy").strip().lower())
        if seat_code is None:
            raise ValueError(f"seat {seat!r}: one of economy, premium-economy, business, first")
        adults, children = int(adults or 0), int(children or 0)
        if adults < 1 or adults + children > 9 or children < 0:
            raise ValueError("passengers: at least one adult, at most nine people")
        if max_stops is not None and not 0 <= int(max_stops) <= 3:
            raise ValueError("max_stops: 0 (nonstop) to 3, or none for any")
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError(f"currency {currency!r} is not a three-letter code like EUR or USD")
        carriers = _carriers(airlines)
        max_price = int(max_price) if max_price else None
        if max_price is not None and max_price < 0:
            raise ValueError(f"max_price {max_price} is below 0")
    except (ValueError, TypeError) as e:
        return FlightsReply(error=f"not searched: {e}")
    max_results = max(1, min(int(max_results or 15), 60))
    stops = int(max_stops) if max_stops is not None else None

    legs = [flight_data(out_day.isoformat(), origins, destinations, stops, carriers)]
    if back_day is not None:
        legs.append(flight_data(back_day.isoformat(), destinations, origins, stops, carriers))
    tfs = encode_tfs(legs, seat_code, [ADULT] * adults + [CHILD] * children,
                     ROUND_TRIP if back_day else ONE_WAY, max_price)
    params = {"tfs": tfs, "tfu": TFU, "hl": lang, "curr": currency}
    human = f"{SEARCH_URL}?{urlencode(params)}"
    people = f"{adults} adult{'s' if adults > 1 else ''}" + (f", {children} child{'ren' if children > 1 else ''}" if children else "")
    query = (f"{','.join(origins)} -> {','.join(destinations)}, "
             + (f"round trip {out_day} / {back_day}" if back_day else f"one way {out_day}")
             + f", {people}, {next(k for k, v in SEATS.items() if v == seat_code)}"
             + (f", max {stops} stop{'s' if stops != 1 else ''}" if stops is not None else "")
             + (f", airlines {','.join(carriers)}" if carriers else "")
             + (f", max {max_price} {currency}" if max_price else "") + f", prices in {currency}")
    reply = FlightsReply(url=human, query=query, currency=currency)

    key = f"flights|v{DOC_VERSION}|{tfs}|{lang}|{currency}|{max_results}"
    if not fresh:
        hit = await rt.cache.get(key, CACHE_TTL_S)
        if hit is not None:
            try:
                return FlightsReply.model_validate(hit).model_copy(update={"cached": True})
            except ValueError:
                pass  # a cache entry of an older shape: searched again

    tried, faults, consent = [], 0, False
    html = found = airports = None
    end = asyncio.get_running_loop().time() + DEADLINE_S

    async def get(profile, spaced):
        # no CONSENT_COOKIES: /travel/flights answered their truncated SOCS
        # with the consent page, and sent with the request it went out ahead
        # of the SOCS the session got for answering that page (2026-11-27)
        return await rt.http.get(SESSION, URL, lang=lang, params=params, check=False, impersonate=profile,
                                 referer="https://www.google.com/travel/flights", spaced=spaced, bucket=SESSION)

    for i, profile in enumerate(rt.http.profiles()):
        left = end - asyncio.get_running_loop().time()
        if left < MIN_STEP_S:
            tried.append(f"no further profile tried: the search's {DEADLINE_S}s were used up")
            break
        wait = min(REQUEST_CAP_S, left)
        try:
            async with asyncio.timeout(wait):
                resp = await _past_consent(rt, SESSION, profile, lambda again: get(profile, i == 0 and not again), lang)
        except net.Resting as e:
            return reply.model_copy(update={"error": f"google flights is {e}; retry after that, or open the url"})
        except (TimeoutError, RequestException) as e:
            said = f"no answer within {_secs(wait)}" if isinstance(e, TimeoutError) else f"network error: {net.describe(e)}"
            tried.append(f"{profile}: {said}")
            faults += 1
            if faults >= NET_TRIES:
                # a fault says nothing about the fingerprint (as in maps._google)
                tried.append(f"no further profile tried after {faults} network faults")
                break
            continue
        except ConsentWall as e:
            # the same consent page stands in front of every profile from this
            # ip: all six were sent into it before (2026-11-27)
            tried.append(f"{profile}: {e}")
            consent = True
            break
        except net.Blocked as e:
            # a toll on the way that net could not pay (it raises that whatever
            # `check` says) came out as an internal error: a wall for this
            # profile, as in maps._google
            tried.append(f"{profile}: a wall on the way: {e}")
            continue
        wall = _wall(resp)
        if wall:
            tried.append(f"{profile}: {wall}")
            if "unusual traffic" in wall:
                break  # an ip-level block: the other profiles meet it too, and quick asks deepen it
            continue
        if resp.status_code >= 400:
            tried.append(f"{profile}: http {resp.status_code} from {resp.url}")
            if resp.status_code < 500:
                break  # the request itself was refused; another fingerprint will not change that
            faults += 1
            if faults >= NET_TRIES:
                tried.append(f"no further profile tried after {faults} network faults")
                break
            continue
        try:
            found, airports = parse_page(resp.text, currency)
        except FlightsError as e:
            tried.append(f"{profile}: {e}")
            if "unusual traffic" in str(e):
                break  # an ip-level block, as above
            if str(e).startswith(("blocked", "consent")):
                continue
            log.info("flights: %s: %s", query, e)
            return reply.model_copy(update={"error": str(e), "notes": tried[:-1]})
        html = resp.text
        break
    if html is None or found is None:
        reason = "; ".join(tried) or "no answer"
        advice = ""
        if any("unusual traffic" in t for t in tried):
            await rt.breakers.open(SESSION, rt.config.BREAKER_RATE_LIMIT_S, "google's unusual-traffic block")
            advice = f"; resting {rt.config.BREAKER_RATE_LIMIT_S}s, then it can be asked again"
        elif any("Verifying" in t for t in tried):
            await rt.breakers.open(SESSION, VERIFYING_REST_S, VERIFYING_WALL)
            advice = (f"; resting {VERIFYING_REST_S}s (it lifted within minutes when measured), then retry; "
                      f"meanwhile `url` opens the search in a browser")
        elif consent:
            advice = ("; google's consent page stands in front of every browser profile from this ip, so no further "
                      "profile was asked; `url` opens the search in a browser")
        return reply.model_copy(update={"error": f"google flights did not answer with results under any browser profile: {reason}{advice}"})

    notes = [f"answered after: {'; '.join(tried)}"] if tried else []
    if back_day is not None:
        notes.append("round trip: these are the outbound flights, each priced for the whole trip; "
                     "google shows the matching returns after one is picked, open `url` for those")
    if adults + children > 1:
        notes.append(f"prices are for all {adults + children} passengers")
    if not found:
        return reply.model_copy(update={
            "notes": notes,
            "error": "google flights found no itinerary for this search: try other dates, nearby airports "
                     "(several codes: JFK,EWR), more stops, or open `url` to check"})
    best = [f for f in found if f.is_best]
    rest = sorted((f for f in found if not f.is_best),
                  key=lambda f: (not isinstance(f.price, (int, float)), f.price if isinstance(f.price, (int, float)) else 0))
    ordered = (best + rest)[:max_results]
    if len(found) > len(ordered):
        notes.append(f"{len(found)} itineraries, the first {len(ordered)} shown (best first, then the rest by price); raise max_results for more")
    unpriced = sum(1 for f in ordered if f.price is None)
    if unpriced:
        notes.append(f"{unpriced} itinerar{'ies have' if unpriced > 1 else 'y has'} no fare on google (sold out, or price on request)")
    used = {c for f in ordered for leg in f.legs for c in (leg.from_airport, leg.to_airport)}
    reply = reply.model_copy(update={
        "total": len(found), "flights": ordered, "cheapest": _cheapest(found, ordered),
        "airports": {c: n for c, n in (airports or {}).items() if c in used}, "notes": notes,
    })
    await rt.cache.put(key, reply.model_dump())
    return reply
