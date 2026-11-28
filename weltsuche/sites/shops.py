"""amazon products and airbnb rooms, read through their engines' sessions."""

import re
from urllib.parse import urlsplit

from ..engines import airbnb, amazon
from ..engines.common import ParseError
from .common import ApiError, api_page


_AMAZON_HOST = re.compile(r"^(?:www\.)?amazon\.(?:com|de|co\.uk|fr|it|es|nl|se|pl|com\.be|com\.tr|co\.jp|ca|com\.mx|"
                          r"com\.br|com\.au|in|ae|sa|sg|eg)$")
_AMAZON_ASIN = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?]|$)")
_AIRBNB_ROOM = re.compile(r"^/rooms/(\d+)")


def amazon_asin(url):
    """(store, asin) of an amazon product url, else None. the store is always
    https://www.amazon.<tld>/, the form the engine's session knows: a link
    without www. crashed it (found in review 2026-10-03)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    found = _AMAZON_ASIN.search(parts.path) if _AMAZON_HOST.match(host) else None
    return (f"https://www.{host.removeprefix('www.')}/", found.group(1)) if found else None


def airbnb_room_url(url):
    """the room page an airbnb room url stands for, else None: the room id and
    the url's query on airbnb.com, whose rooms are the same on every airbnb
    domain. the url itself is never requested: this route reads through the
    engine's session, which fetch's vetting does not guard, and
    http://airbnb.localhost:6379/rooms/1 must not lead off the public web
    (found in review 2026-10-03)."""
    parts = urlsplit(url)
    # the hosts the engine follows a hand-over to: a list of its own here left
    # out language hosts (es.airbnb.com from a site: fallback, fr.airbnb.ca)
    if not airbnb.HOSTS.fullmatch((parts.hostname or "").lower()):
        return None
    room = _AIRBNB_ROOM.match(parts.path)
    return f"{airbnb.HOME}rooms/{room.group(1)}" + (f"?{parts.query}" if parts.query else "") if room else None


async def amazon_product(rt, url, lang):
    store, asin = amazon_asin(url)
    title, text = await amazon.product(rt.http, f"{store}dp/{asin}", lang)
    if not title:
        raise ApiError("amazon showed no product: an interstitial, or the product is gone")
    return api_page(url, f"{store}dp/{asin}", text,
                    ["read through weltsuche's amazon session: price, rating, availability, bullet points, description "
                     "and details as amazon shows them to a visitor of this store"],
                    title=title, sitename=store.split("www.")[-1].strip("/"))


async def airbnb_room(rt, url, lang):
    room = airbnb_room_url(url)
    # through the engine's hand-over: from an EU exit IP a german room fetch met
    # the hand-over to the country domain, another site, and was refused as a
    # block under every profile (2026-11-28)
    resp = await airbnb.load(rt.http, room.removeprefix(airbnb.HOME), lang, check=True)
    try:
        title, text = airbnb.room_text(resp.text)
    except ParseError as e:
        # the page's data changed shape: a route's failure, not a weltsuche bug
        raise ApiError(f"the room page's data cannot be read: {e}") from e
    if not title:
        raise ApiError("the room page carries no listing data: the room is gone, or the page changed")
    # the host it was read on, which a hand-over makes another than airbnb.com
    return api_page(url, str(resp.url), text, ["read from the room page's own data: facts, ratings and description; "
                                               "the price for given dates is in the search results"],
                    title=title, sitename="airbnb")
