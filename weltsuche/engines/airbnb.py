"""airbnb's stays search: the query is the place ("Berlin Prenzlauer Berg").

airbnb's pages are a javascript app, but each carries its data as json in
<script id="data-deferred-state-0">: a search page its results under
niobeClientData[...].data.presentation.staysSearch.results.searchResults, a
room page its facts under ...stayProductDetailPage.sections.metadata. both
are read from there; a room's description is in its json-ld (VacationRental). a listing's id hides in a base64 "DemandStayListing:<id>".

www.airbnb.com hands a visitor whose language has a host of its own over to
that host with a form that submits itself (tolls.AUTO_FORM): to de.airbnb.com
from another exit IP (2026-11-24), and from an EU exit IP to the country
domain, which is another site (2026-11-27). the same path and parameters
answer there, where net.Http sends them in place of the form (load).

prices are totals for the stay, also without checkin and checkout, where
airbnb prices a stay of its own choosing ("$169 for 2 nights", seen
2026-11-24); each hit carries the first line of the price's breakdown too
("7 nights x €127.29"). price_min and price_max filter by the price per night
(2026-10-03)."""

import base64
import json
import re
from datetime import date
from urllib.parse import quote, urlencode

from selectolax.parser import HTMLParser

from ..text import head_meta, visible_text
from .common import ParseError, amount, answer_shape, hits_of, settle

NAME = "airbnb"
HOME = "https://www.airbnb.com/"
# airbnb's own hosts, the only ones a hand-over is followed to (fullmatch):
# airbnb.com, airbnb.cat, airbnb.<cc>, airbnb.co.<cc> and airbnb.com.<cc>,
# each bare, with www. or with a language (fr.airbnb.ca, zh-t.airbnb.com).
# hosts like these two were left out, and their hand-over fell back to
# english (review 2026-11-27)
HOSTS = re.compile(r"(?:(?:www|[a-z]{2}(?:-[a-z]+)?)\.)?airbnb\.(?:cat|com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})")

ROOM_TYPES = {"entire": "Entire home/apt", "private": "Private room", "shared": "Shared room", "hotel": "Hotel room"}
PARAMS = {"checkin": date, "checkout": date, "adults": int, "children": int, "price_min": float, "price_max": float,
          "room_type": tuple(ROOM_TYPES)}

# when airbnb refuses this client, rooms through web engines instead
FALLBACK_KEEP = ("/rooms/",)


# what the site: fallback's hits lack, for its note (engines._run)
FALLBACK_LACKS = "live prices, stock and the shop's own filters"


def fallback_domain(region):
    return "airbnb.com"


def query_params(params):
    out = {k: params[k] for k in ("checkin", "checkout", "adults", "children") if k in params}
    out.update({k: amount(params[k]) for k in ("price_min", "price_max") if k in params})
    if "room_type" in params:
        out["room_types[]"] = ROOM_TYPES[params["room_type"]]
    return out


def state(html):
    """the page's data: the json of its first data-deferred-state script."""
    node = HTMLParser(html).css_first('script[id^="data-deferred-state"]')
    if node is None:
        return None
    try:
        data = json.loads(node.text())
    except ValueError as e:
        raise ParseError(f"the data-deferred-state script is not json: {e}") from e
    if not isinstance(data, dict):
        # a list raised AttributeError in _presentation, a weltsuche bug in the status (review 2026-11-25)
        raise ParseError(f"the data-deferred-state script is a json {type(data).__name__}, not an object")
    return data


def _obj(value):
    """`value` when it is a json object, else an empty one: a field of
    another shape reads as missing."""
    return value if isinstance(value, dict) else {}


def _texts(values, key):
    """the strings under `key` in the list of objects `values`; none from a
    value of another shape."""
    if not isinstance(values, list):
        return []
    return [v[key] for v in values if isinstance(v, dict) and isinstance(v.get(key), str) and v[key]]


def _presentation(data):
    entries = data.get("niobeClientData")
    for entry in entries if isinstance(entries, list) else ():
        # [the query's name, its answer]; an entry of another shape holds nothing
        answer = entry[1] if isinstance(entry, list) and len(entry) > 1 else None
        presentation = _obj(_obj(answer).get("data")).get("presentation")
        if isinstance(presentation, dict) and presentation:
            return presentation
    return {}


def listing_id(result):
    """the room id out of the base64 "DemandStayListing:<id>"; "" for none,
    and for one of another shape."""
    raw = _obj(result.get("demandStayListing")).get("id")
    if not isinstance(raw, str):
        return ""
    try:
        room = base64.b64decode(raw).decode().rpartition(":")[2]
    except ValueError:  # binascii.Error, UnicodeDecodeError and a non-ascii id all are
        return ""
    # digits only: the id becomes the room's address
    return room if room.isascii() and room.isdigit() else ""


def _price_line(price):
    """the price as airbnb reads it out ("665 € Gesamtpreis"), else its
    amount and qualifier ("90 € Nacht"); "" for one of another shape."""
    label = price.get("accessibilityLabel")
    if isinstance(label, str) and label:
        return label
    return " ".join(p for p in (price.get("price") or price.get("discountedPrice"), price.get("qualifier"))
                    if isinstance(p, str) and p)


def parse(html, stay=""):
    """hits of a search page; `stay` is the dates and guests to put on each
    room link, so a fetch of it shows the same stay. a page without the data
    script is no results page: airbnb's hand-over to its regional host (an
    838-byte form, tolls.AUTO_FORM) read as "no results" (2026-11-24). a
    field of another shape than airbnb's is left out of its hit, a result of
    another shape left out (common.hits_of): a string where an object
    belongs raised, and the search failed as a weltsuche bug (found in
    review, recorded 2026-11-28)."""
    data = state(html)
    if data is None:
        raise ParseError("the page carries no data-deferred-state script: no results page (a wall, a hand-over "
                         "to another airbnb host, or the markup changed)")
    results = _obj(_obj(_presentation(data).get("staysSearch")).get("results")).get("searchResults")
    if results is None:
        if len(html) > 20000:
            raise ParseError("no staysSearch results in the page's data")
        return []
    if not isinstance(results, list):
        raise ParseError(f"staysSearch's searchResults is a json {type(results).__name__}, not a list")

    def hit(result):
        room = listing_id(result)
        if not room:
            return None
        display = _obj(result.get("structuredDisplayPrice"))
        name = _obj(_obj(_obj(result.get("demandStayListing")).get("description")).get("name"))
        rating = result.get("avgRatingLocalized")
        facts = [_price_line(_obj(display.get("primaryLine"))),
                 # the nights: under the total-price display (REGULATED_TOTAL, an EU exit IP) the
                 # price line reads "€847 total" alone (2026-11-27)
                 _stay_line(display),
                 f"rated {rating}" if isinstance(rating, str) and rating else "",
                 ", ".join(_texts(_obj(result.get("structuredContent")).get("mapPrimaryLine"), "body")),
                 ", ".join(_texts(result.get("badges"), "text"))]
        title = " · ".join(t for t in (result.get("title"), name.get("localizedStringWithTranslationPreference"))
                           if isinstance(t, str) and t)
        return {"title": title, "url": f"{HOME}rooms/{room}" + (f"?{stay}" if stay else ""),
                "snippet": " · ".join(f for f in facts if f)}

    return hits_of(NAME, results, hit)


def _stay_line(display):
    """the first line of a price's breakdown, its nights and the price of one
    ("7 nights x €127.29"); "" for none, and for one of another shape."""
    # each step checked: a string or an object where a list or a line belongs raised, and the
    # search lost every hit as a weltsuche bug (review 2026-11-27)
    explanation = display.get("explanationData")
    groups = explanation.get("priceDetails") if isinstance(explanation, dict) else None
    items = groups[0].get("items") if isinstance(groups, list) and groups and isinstance(groups[0], dict) else None
    line = items[0].get("description") if isinstance(items, list) and items and isinstance(items[0], dict) else None
    return line if isinstance(line, str) else ""


async def load(http, path, lang, params=None, check=False):
    """the answer for `path` on www.airbnb.com, or on the host its hand-over
    names when that host is airbnb's own (HOSTS): net.Http.request sends the
    same request there (`hand_over`), behind any other toll too. a hand-over
    to another site is the Blocked net raises for a form to another site.
    `check` as for net.Http.request."""
    # a form posted to the country domain, another site, was refused as a block and the engine
    # rested an hour (2026-11-27); behind a refresh or an akamai page the hand-over was refused so
    # (an offline run, 2026-11-27)
    return await http.get(NAME, f"{HOME}{path}", lang=lang, referer=HOME, params=params, check=check, hand_over=HOSTS)


async def search(http, query, lang, region, n, params=None):
    params = params or {}
    stay = urlencode({k.replace("checkin", "check_in").replace("checkout", "check_out"): params[k]
                      for k in ("checkin", "checkout", "adults") if k in params})
    resp = await load(http, f"s/{quote(query, safe='')}/homes", lang, query_params(params))
    return settle(resp, lambda html: parse(html, stay), query)[:n]


def room_text(html):
    """(title, text) of a room page from its data: kind, capacity, ratings,
    superhost, and the description; ("", "") when the data names no room.
    ParseError for a page without the data script, which is no room page:
    the hand-over to de.airbnb.com was reported as a room that is gone
    (2026-11-24); and for data of another shape than airbnb's, which
    raised as a weltsuche bug (as parse did, recorded 2026-11-28)."""
    data = state(html)
    if data is None:
        raise ParseError("the page carries no data-deferred-state script: airbnb answered with another page "
                         "(a wall, or a hand-over to another airbnb host), not the room")
    with answer_shape():
        sections = (_presentation(data).get("stayProductDetailPage") or {}).get("sections") or {}
        meta = sections.get("metadata") or {}
        share = meta.get("sharingConfig") or {}
        facts = ((meta.get("loggingContext") or {}).get("eventDataLogging")) or {}
        if not share:
            return "", ""
        ratings = ", ".join(f"{k.removesuffix('Rating')} {facts[k]}" for k in
                            ("accuracyRating", "cleanlinessRating", "checkinRating", "communicationRating",
                             "locationRating", "valueRating") if facts.get(k) is not None)
        lines = [share.get("title") or "",
                 " · ".join(filter(None, (share.get("propertyType"), facts.get("roomType"),
                                          f"up to {share['personCapacity']} guests" if share.get("personCapacity") else "",
                                          "superhost" if facts.get("isSuperhost") else "",
                                          f"{facts['visibleReviewCount']} reviews" if facts.get("visibleReviewCount") else ""))),
                 f"ratings: {ratings}" if ratings else ""]
        rental = _rental(html)
        address = rental.get("address") or {}
        lines.insert(1, ", ".join(filter(None, (rental.get("name"), address.get("addressLocality"),
                                                address.get("addressCountry")))))
        body = visible_text(rental.get("description") or "") or head_meta(html).get("description") or ""
        return share.get("title") or "", "\n".join(line for line in lines if line) + ("\n\n" + body if body else "")


def _rental(html):
    """the page's json-ld VacationRental: name, description, address."""
    for node in HTMLParser(html).css('script[type="application/ld+json"]'):
        try:
            found = json.loads(node.text())
        except ValueError:
            continue  # another script's broken json-ld says nothing about the rental
        if isinstance(found, dict) and found.get("@type") == "VacationRental":
            return found
    return {}
