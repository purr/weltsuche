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
answer there (load).

prices are totals for the stay, also without checkin and checkout, where
airbnb prices a stay of its own choosing ("$169 for 2 nights", seen
2026-11-24); each hit carries the first line of the price's breakdown too
("7 nights x €127.29"). price_min and price_max filter by the price per night
(2026-10-03)."""

import base64
import binascii
import json
import logging
import re
from datetime import date
from urllib.parse import quote, urlencode, urlsplit

from selectolax.parser import HTMLParser

from .. import net, tolls
from ..text import head_meta, visible_text
from .common import ParseError, amount, settle

log = logging.getLogger("weltsuche.engines.airbnb")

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


def _presentation(data):
    for entry in (data or {}).get("niobeClientData") or []:
        presentation = (((entry[1] if len(entry) > 1 else {}) or {}).get("data") or {}).get("presentation")
        if presentation:
            return presentation
    return {}


def listing_id(result):
    """the room id out of the base64 "DemandStayListing:<id>"."""
    raw = ((result.get("demandStayListing") or {}).get("id")) or ""
    try:
        return base64.b64decode(raw).decode().rpartition(":")[2]
    except (binascii.Error, UnicodeDecodeError):
        return ""


def parse(html, stay=""):
    """hits of a search page; `stay` is the dates and guests to put on each
    room link, so a fetch of it shows the same stay. a page without the data
    script is no results page: airbnb's hand-over to its regional host (an
    838-byte form, tolls.AUTO_FORM) read as "no results" (2026-11-24)."""
    data = state(html)
    if data is None:
        raise ParseError("the page carries no data-deferred-state script: no results page (a wall, a hand-over "
                         "to another airbnb host, or the markup changed)")
    results = ((_presentation(data).get("staysSearch") or {}).get("results") or {}).get("searchResults")
    if results is None:
        if len(html) > 20000:
            raise ParseError("no staysSearch results in the page's data")
        return []
    hits = []
    for result in results:
        room = listing_id(result)
        if not room:
            continue
        display = result.get("structuredDisplayPrice") or {}
        price = display.get("primaryLine") or {}
        name = (((result.get("demandStayListing") or {}).get("description") or {}).get("name") or {})
        beds = [line.get("body") for line in ((result.get("structuredContent") or {}).get("mapPrimaryLine") or [])]
        facts = [price.get("accessibilityLabel") or " ".join(filter(None, (price.get("price") or price.get("discountedPrice"),
                                                                             price.get("qualifier")))),
                 # the nights: under the total-price display (REGULATED_TOTAL, an EU exit IP) the
                 # price line reads "€847 total" alone (2026-11-27)
                 _stay_line(display),
                 f"rated {result['avgRatingLocalized']}" if result.get("avgRatingLocalized") else "",
                 ", ".join(b for b in beds if b),
                 ", ".join(b.get("text") for b in result.get("badges") or [] if b.get("text"))]
        title = " · ".join(filter(None, (result.get("title"), name.get("localizedStringWithTranslationPreference"))))
        hits.append({"title": title, "url": f"{HOME}rooms/{room}" + (f"?{stay}" if stay else ""),
                     "snippet": " · ".join(f for f in facts if f)})
    return hits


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
    names: that host when it is airbnb's own (HOSTS), else www.airbnb.com in
    english, logged. tolls of any other kind are paid as on every request;
    `check` as for net.Http.request."""
    url = f"{HOME}{path}"
    # tolls unpaid at first: tolls refuses a hand-over to another site (www.airbnb.com to the
    # country domain, 2026-11-27) as a block, and the engine rested an hour
    resp = await http.get(NAME, url, lang=lang, referer=HOME, params=params, check=check, pay_tolls=False)
    html = net.toll_html(resp)
    kind = tolls.detect(resp.status_code, str(resp.url), html) if html else None
    if kind is None:
        return resp
    # shortcut: only a hand-over that comes first is followed. a toll of another kind costs the
    # request once more, and a hand-over behind it is still refused as a block; upgrade when
    # net.Http.request can follow a hand-over to the hosts its caller names
    if kind == tolls.AUTO_FORM:
        host = urlsplit(tolls.auto_form(str(resp.url), html)[1]).hostname or ""
        if HOSTS.fullmatch(host):
            url = f"https://{host}/{path}"
        else:
            # logged: the answer came in english with no word why (review 2026-11-27)
            log.warning("airbnb: the hand-over goes to %s, no airbnb host: www.airbnb.com in english instead",
                        host or "no host")
            lang = "en"
    # the rest of one page load, as a browser goes on at once
    return await http.get(NAME, url, lang=lang, referer=HOME, params=params, check=check, spaced=False)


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
    (2026-11-24)."""
    data = state(html)
    if data is None:
        raise ParseError("the page carries no data-deferred-state script: airbnb answered with another page "
                         "(a wall, or a hand-over to another airbnb host), not the room")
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
