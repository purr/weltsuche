"""places and routes: google maps first, openstreetmap as the fallback.

google maps answers a plain client without a key or a browser (measured
2026-11-24 with the chrome fingerprint and CONSENT_COOKIES). three json
endpoints, each behind google's `)]}'` guard:

    /search?tbm=map&q=..&pb=..      the result list. the maps page
                                    /maps/search/<q> preloads exactly this
                                    url (a <link rel=preload>), which is how
                                    its `pb` was found
    /maps/preview/place?pb=!1m14!1s<feature id>..        one place's panel
    /maps/preview/directions?pb=!1m2!1s<from>!6e0!1m2!1s<to>!6e0..
                                    routes, and the duration of every mode

a place is one long array (about 260 slots, most empty) with the same layout
in all three; the slots read here were mapped on live answers for a café,
a search for twenty dentists and a restaurant (2026-11-24):

    2 address lines   4[7] rating, 4[8] reviews   7[0] website   9[2],9[3]
    lat, lon   10 feature id (0x..:0x..)   11 name   13 categories
    32[0][1] google's one-line summary   39 address   78 place id (ChIJ..)
    96[5] the "suggest an edit" menu (an entry of type 3, "reopen this
    place", only on a place google marks closed)   100 attributes
    154 the owner's description   175[3] review counts by star
    175[9][0][0] a sample of reviews   178[0][0] phone   203[0] the next
    seven days' hours, 203[1][4][0] the status line ("Closed · Opens 11 AM")

a list answer keeps its places at data[64][k][1], an answer that matched one
place at data[0][1][0][14], the place endpoint at data[6]. a text query
with a "near" ("ramen near 新宿駅") also says where google put that near
(search_anchor): a named `near` goes to google as words, and its anchor is
the centre the distances are measured from.

`pb` is google's request encoding: !<field><type><value>, `m` a nested
message followed by the count of the fields under it, s string, i int, d
double, b bool, e enum. the templates below are what the maps page itself
sent on 2026-11-24, with the query, the viewport, the count and the travel
mode filled in. when google changes the format and a template stops
answering, the maps page's own preload link is read for a fresh one (the
search keeps it a day).

what a signed-out client does not get: popular times. they were in none of
the json answers, nor in the older request the populartimes project used,
and the real browser was shown a "limited view of google maps" without
them (2026-11-24); place_details says so, and tries the browser only when
asked. directions come in the mode asked for, with every mode's duration
beside them (google's own figures, traffic included); openstreetmap's
routers and transitous add their own route as a cross-check, and answer
alone when google does not.

the real browser is the second rescue of a search: the result list it
renders is read card by card (name, rating, category, address, status,
phone, coordinates).

openstreetmap and friends, the fallback and the routers:
    nominatim   geocoding and named places; its usage policy asks for at
                most one request a second
    photon      komoot's geocoder, the second opinion
    overpass    "cafe near X": the tag around a point. mirrors in turn: on
                2026-11-24 overpass-api.de and maps.mail.ru sat 25 s without
                a byte, private.coffee answered 502, kumi.systems in 2 s
    osrm        router.project-osrm.org routes cars only: asked for foot it
                answered the identical car route (2026-11-24); the fossgis
                server routing.openstreetmap.de has real foot and bike
                profiles, and a car one as the second car router
    transitous  api.transitous.org, a community-run public-transport router
                over the open timetables of most countries, keyless

every public function answers with its reply model and never raises: a
failure is the `error` with its reason, what was tried is in `notes`. every
call ends within MAPS_DEADLINE_S: each request takes what is left of it, a step
that no longer fits is skipped and named, and a hard stop GRACE_S later
catches whatever ignores its own bound.
"""

import asyncio
import base64
import contextvars
import html as htmlmod
import json
import logging
import math
import re
import struct
from datetime import UTC, datetime
from urllib.parse import parse_qs, quote, unquote, unquote_plus, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

from curl_cffi.requests.exceptions import RequestException
from pydantic import BaseModel, Field
from selectolax.parser import HTMLParser

from . import browser, jsonshape, net, tolls

log = logging.getLogger("weltsuche.maps")

GOOGLE = "https://www.google.com"
MAPS_HOME = "https://www.google.com/maps/"
# a truncated SOCS and the legacy CONSENT cookie. from an EU exit ip they got
# /search (engines/google.py sends them too), /search?tbm=map and
# /maps/preview/directions past google's consent page (2026-11-27/28), but
# not /travel/flights: it answered them with a 302 to consent.google.com
# (2026-11-27), and that page is answered instead (tolls.GOOGLE_CONSENT)
CONSENT_COOKIES = {"SOCS": "CAESHAgBEhIaAB", "CONSENT": "PENDING+987"}
GM_SESSION = "maps"
GUARD = ")]}'"
OPEN_SESSION = "maps-open"

NOMINATIM = "https://nominatim.openstreetmap.org/search"
PHOTON = "https://photon.komoot.io/api/"
# tried in this order; a mirror that stalls rests OVERPASS_REST_S
OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
            "https://overpass.private.coffee/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter")
OVERPASS_WAIT_S = 20
OVERPASS_REST_S = 300
OSRM = {
    "driving": (("osrm", "https://router.project-osrm.org/route/v1/driving/", "router.project-osrm.org, car"),
                ("fossgis", "https://routing.openstreetmap.de/routed-car/route/v1/driving/",
                 "routing.openstreetmap.de, car")),
    "walking": (("fossgis", "https://routing.openstreetmap.de/routed-foot/route/v1/driving/",
                 "routing.openstreetmap.de, foot"),),
    "cycling": (("fossgis", "https://routing.openstreetmap.de/routed-bike/route/v1/driving/",
                 "routing.openstreetmap.de, bike"),),
}
TRANSITOUS = "https://api.transitous.org/api/v1/plan"

# api spacing: nominatim's policy is one request a second; the others ask
# for fair use, a second apart is that
GAP_NOMINATIM_S = 1.1
GAP_OPEN_S = 1.0
GAP_OVERPASS_S = 2.0

CACHE_PLACES_S = 3600       # ratings move slowly, the open/closed line hourly
CACHE_DETAILS_S = 3600
CACHE_GEO_S = 30 * 86400    # addresses do not move
CACHE_ROUTE_S = 3600        # traffic
CACHE_TRANSIT_S = 600       # departures
CACHE_TEMPLATE_S = 86400
# an answer put together after a source failed (google refused and
# openstreetmap answered, a page or a point missing): kept about as long as
# google's breaker rests, not the hour, or it outlives the fault by most of
# that hour (found in review 2026-11-25)
CACHE_DEGRADED_S = 600
# v2: keys of json-encoded parts (a "|" inside a name made two calls share a
# key) and entries that carry their own ttl
DOC_VERSION = 2

# one call, every source and rescue included, ends within MAPS_DEADLINE_S.
# before it a request that hung until curl's TIMEOUT_S (25 s) under each of
# six browser profiles alone took 150 s, and a places call with every source
# down about six minutes (review 2026-11-25). a step is not begun with less
# than MIN_STEP_S left; the hard stop GRACE_S later is for whatever ignores
# its own bound
GRACE_S = 10
MIN_STEP_S = 3
# one request: curl's own TIMEOUT_S plus a wait for its slot in a busy bucket
REQUEST_CAP_S = 45
# a network error or a 5xx says nothing about the fingerprint: one more
# profile is tried, not all six
NET_TRIES = 2
# when google fails, the browser rescue leaves this much of the deadline to
# openstreetmap, and is not begun when it would have less than BROWSER_MIN_S
OPEN_RESERVE_S = 25
BROWSER_MIN_S = 20
# a place name, an address or a query: longer text is cut (a 20,000-character
# query went to four services and came back as http 414 and 400s)
MAX_TEXT_CHARS = 300
MAX_URL_CHARS = 4000
# a router that snaps a point this far away has no road there: osrm's demo
# routed "london -> new york" to a coast near lisbon, 5,535 km from new
# york, and answered with that 2,149 km drive (2026-11-25)
SNAP_MAX_M = 2000
SNAP_NOTE_M = 250

MAX_RESULTS = 60
PAGE_SIZE = 20              # google's own page (the !7i20 of the template)
MAX_REVIEWS = 8
REVIEW_CHARS = 600
MAX_STEPS = 25
MAX_ALTERNATIVES = 3
MAX_VIA = 8
MATRIX_MAX_SIDE = 10
MATRIX_MAX_TRANSIT = 12
DEFAULT_RADIUS_M = 1500
# the browser is the slowest rescue; it gets this long per page
BROWSER_BUDGET_S = 60

MODES = {"driving": "driving", "drive": "driving", "car": "driving", "auto": "driving",
         "walking": "walking", "walk": "walking", "foot": "walking", "on foot": "walking",
         "cycling": "cycling", "bicycling": "cycling", "bike": "cycling", "bicycle": "cycling",
         "transit": "transit", "public transport": "transit", "public": "transit", "train": "transit",
         "bus": "transit", "subway": "transit", "metro": "transit", "öffi": "transit", "öffis": "transit"}
# google's mode numbers (directions answers, data urls: !3e0 driving ...)
GOOGLE_MODES = {0: "driving", 1: "cycling", 2: "walking", 3: "transit", 4: "flight"}
URL_TRAVELMODE = {"driving": "driving", "walking": "walking", "cycling": "bicycling", "transit": "transit"}

# the pb templates of 2026-11-24 (see the module docstring). search: the
# part after the query, the viewport and the count
SEARCH_PB_REST = (
    "!10b1!12m61!1m5!18b1!30b1!31m1!1b1!34e1!2m4!5m1!6e2!20e3!39b1!6m32!32i1!49b1!63m0!66b1!85b1!114b1!149b1"
    "!206b1!209b1!212b1!215b1!216b1!222b1!223b1!234b1!235b1!239b1!246b1!253b1!260b1!262b1!266b1!270b1!271b1"
    "!273b1!281b1!294b1!300b1!301b1!302i300!303i100!327m0!10b1!12b1!13b1!14b1!16b1!17m1!3e1!20m3!5e2!6b1"
    "!14b1!46m1!1b0!96b1!97m1!2b1!99b1!19m4!2m3!1i360!2i120!4i8!20m57!2m2!1i203!2i100!3m2!2i4!5b1!6m6!1m2"
    "!1i86!2i86!1m2!1i408!2i240!7m33!1m3!1e1!2b0!3e3!1m3!1e2!2b1!3e2!1m3!1e2!2b0!3e3!1m3!1e8!2b0!3e3!1m3"
    "!1e10!2b0!3e3!1m3!1e10!2b1!3e2!1m3!1e10!2b0!3e4!1m3!1e9!2b1!3e2!2b1!9b0!15m8!1m7!1m2!1m1!1e2!2m2"
    "!1i195!2i195!3i20!22m5!1sgCkGa9vqELuymtkPr5bksQs!7e81!14m1!3sgCkGa9vqELuymtkPr5bksQs!15i9937!24m109"
    "!1m25!13m9!2b1!3b1!4b1!6i1!8b1!9b1!14b1!20b1!25b1!18m14!3b1!4b1!5b1!6b1!13b1!14b1!17b1!21b1!22b1!32b1"
    "!33m1!1b1!34b1!36e2!4b1!10m1!8e3!11m1!3e1!17b1!20m2!1e3!1e6!24b1!25b1!26b1!27b1!29b1!30m1!2b1!36b1"
    "!37b1!39m3!2m2!2i1!3i1!43b1!52b1!54m1!1b1!55b1!56m1!1b1!61m2!1m1!1e1!65m5!3m4!1m3!1m2!1i224!2i298"
    "!72m22!1m8!2b1!5b1!7b1!12m4!1b1!2b1!4m1!1e1!4b1!8m10!1m6!4m1!1e1!4m1!1e3!4m1!1e4"
    "!3sother_user_google_review_posts__and__hotel_and_vr_partner_review_posts!6m1!1e1!9b1!89b1!90m2!1m1"
    "!1e2!98m4!1b1!2b1!3b1!6b0!103b1!113b1!114m3!1b1!2m1!1b1!117b1!122m1!1b1!126b1!127b1!128m1!1b1!26m4"
    "!2m3!1i80!2i92!4i8!30m28!1m6!1m2!1i0!2i0!2m2!1i530!2i768!1m6!1m2!1i974!2i0!2m2!1i1024!2i768!1m6!1m2"
    "!1i0!2i0!2m2!1i1024!2i20!1m6!1m2!1i0!2i748!2m2!1i1024!2i768!34m19!2b1!3b1!4b1!6b1!8m6!1b1!3b1!4b1"
    "!5b1!6b1!7b1!9b1!12b1!14b1!20b1!23b1!25b1!26b1!31b1!37m1!1e81!42b1!49m10!3b1!6m2!1b1!2b1!7m2!1e3"
    "!2b1!8b1!9b1!10e2!50m3!2e2!3m1!3b1!61b1!67m5!7b1!10b1!14b1!15m1!1b0!69i805!77b1")
# place: the part after the feature id and the viewport
PLACE_PB_REST = (
    "!12m4!2m3!1i360!2i120!4i8!13m57!2m2!1i203!2i100!3m2!2i4!5b1!6m6!1m2!1i86!2i86!1m2!1i408!2i240!7m33"
    "!1m3!1e1!2b0!3e3!1m3!1e2!2b1!3e2!1m3!1e2!2b0!3e3!1m3!1e8!2b0!3e3!1m3!1e10!2b0!3e3!1m3!1e10!2b1!3e2"
    "!1m3!1e10!2b0!3e4!1m3!1e9!2b1!3e2!2b1!9b0!15m8!1m7!1m2!1m1!1e2!2m2!1i195!2i195!3i20!14m3"
    "!1seyoGa6KoBZ6BqtsP95XLqQ0!7e81!15i10112!15m109!1m26!13m9!2b1!3b1!4b1!6i1!8b1!9b1!14b1!20b1!25b1"
    "!18m15!3b1!4b1!5b1!6b1!13b1!14b1!17b1!21b1!22b1!30b1!32b1!33m1!1b1!34b1!36e2!10m1!8e3!11m1!3e1!17b1"
    "!20m2!1e3!1e6!24b1!25b1!26b1!27b1!29b1!30m1!2b1!36b1!37b1!39m3!2m2!2i1!3i1!43b1!52b1!54m1!1b1!55b1"
    "!56m1!1b1!61m2!1m1!1e1!65m5!3m4!1m3!1m2!1i224!2i298!72m22!1m8!2b1!5b1!7b1!12m4!1b1!2b1!4m1!1e1!4b1"
    "!8m10!1m6!4m1!1e1!4m1!1e3!4m1!1e4!3sother_user_google_review_posts__and__hotel_and_vr_partner_review_posts"
    "!6m1!1e1!9b1!89b1!90m2!1m1!1e2!98m4!1b1!2b1!3b1!6b0!103b1!113b1!114m3!1b1!2m1!1b1!117b1!122m1!1b1"
    "!126b1!127b1!128m1!1b1!21m0!22m1!1e81!30m8!3b1!6m2!1b1!2b1!7m2!1e3!2b1!9b1!34m5!7b1!10b1!14b1!15m1"
    "!1b0!37i805")
# directions: the part after the waypoints and the viewport
DIR_PB_REST = (
    "!6m63!1m5!18b1!30b1!31m1!1b1!34e1!2m4!5m1!6e2!20e3!39b1!6m32!32i1!49b1!63m0!66b1!85b1!114b1!149b1"
    "!206b1!209b1!212b1!215b1!216b1!222b1!223b1!234b1!235b1!239b1!246b1!253b1!260b1!262b1!266b1!270b1!271b1"
    "!273b1!281b1!294b1!300b1!301b1!302i300!303i100!327m0!10b1!12b1!13b1!14b1!16b1!17m1!3e1!20m5!1e3!2e3"
    "!5e2!6b1!14b1!46m1!1b0!96b1!97m1!2b1!99b1!15m3!1sxisGa43mKYammtkPo6q-oQY!7e81!15i10142!20m28!1m6!1m2"
    "!1i0!2i0!2m2!1i530!2i768!1m6!1m2!1i974!2i0!2m2!1i1024!2i768!1m6!1m2!1i0!2i0!2m2!1i1024!2i20!1m6!1m2"
    "!1i0!2i748!2m2!1i1024!2i768!27b1!40i805!47m2!8b1!10e2")
# a viewport for google's own idea of the world: where its answer for an
# unplaced query is no worse for it (2026-11-24 it placed this ip far from the query)
WORLD_VIEW = (5000000.0, 0.0, 30.0)


# -- models ---------------------------------------------------------------------

class Place(BaseModel):
    """one place. `status` is google's own line for right now ("Closed ·
    Opens 11 AM") or that google marks it closed; `hours` the week, from the
    next seven days google lists (osm: the opening_hours tag as written).
    `distance_m` is from `near`. `maps_url` opens the place (google maps, or
    its openstreetmap page for an osm place); `source` names where it is
    from."""
    name: str = ""
    category: str = ""
    rating: float | None = None
    reviews: int | None = None
    address: str = ""
    phone: str = ""
    website: str = ""
    hours: str = ""
    status: str = ""
    price_level: str = ""
    description: str = ""
    lat: float | None = None
    lon: float | None = None
    distance_m: int | None = None
    maps_url: str = ""
    place_id: str = ""
    source: str = ""


class PlacesReply(BaseModel):
    """`places` in google's order (relevance; `distance_m` from `near`).
    `near` says how `near` was resolved; `maps_url` opens the same search on
    google maps; `as_of` is when the open/closed lines were read (utc)."""
    query: str = ""
    near: str = ""
    places: list[Place] = Field(default_factory=list)
    total: int = 0
    source: str = ""
    maps_url: str = ""
    as_of: str = ""
    notes: list[str] = Field(default_factory=list)
    error: str = ""
    cached: bool = False


class Review(BaseModel):
    rating: float | None = None
    date: str = ""
    text: str = ""


class PlaceDetails(Place):
    """one place in full: the week's hours one line a day, the review counts
    by star, a sample of reviews (google's own selection, most relevant
    first), popular times (0-100 per hour, from the place page in the real
    browser, when google shows them), the attributes google lists
    (accessibility, service options ...)."""
    query: str = ""
    hours_by_day: list[str] = Field(default_factory=list)
    rating_histogram: dict[str, int] = Field(default_factory=dict)
    reviews_sample: list[Review] = Field(default_factory=list)
    popular_times: dict[str, list[int]] = Field(default_factory=dict)
    popular_now: str = ""
    attributes: list[str] = Field(default_factory=list)
    as_of: str = ""
    notes: list[str] = Field(default_factory=list)
    error: str = ""
    cached: bool = False


class RoutePoint(BaseModel):
    """a place a route starts, passes or ends at: what was asked, what it
    was resolved to, and by whom."""
    query: str
    name: str = ""
    lat: float | None = None
    lon: float | None = None
    source: str = ""


class RouteOption(BaseModel):
    """one way to go. `traffic` is google's driving time for now with its
    range; `departure`/`arrival` are local times of a transit trip."""
    source: str
    mode: str = ""
    distance_km: float | None = None
    duration_min: float | None = None
    duration_text: str = ""
    traffic: str = ""
    summary: str = ""
    departure: str = ""
    arrival: str = ""
    steps: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class RouteReply(BaseModel):
    """the best route for `mode` (distance, duration, summary, short steps)
    and who computed it (`source`); `alternatives` other routes or the
    other source's figures; `by_mode` google's duration for every mode it
    lists for this trip; `google_maps_url` opens the directions with the
    mode. `notes` say what was and was not computed."""
    mode: str = ""
    origin: RoutePoint | None = None
    destination: RoutePoint | None = None
    via: list[RoutePoint] = Field(default_factory=list)
    distance_km: float | None = None
    duration_min: float | None = None
    duration_text: str = ""
    traffic: str = ""
    summary: str = ""
    departure: str = ""
    arrival: str = ""
    steps: list[str] = Field(default_factory=list)
    source: str = ""
    alternatives: list[RouteOption] = Field(default_factory=list)
    by_mode: dict[str, str] = Field(default_factory=dict)
    google_maps_url: str = ""
    notes: list[str] = Field(default_factory=list)
    error: str = ""
    cached: bool = False


class MatrixCell(BaseModel):
    destination: str
    distance_km: float | None = None
    duration_min: float | None = None
    note: str = ""


class MatrixRow(BaseModel):
    origin: str
    cells: list[MatrixCell] = Field(default_factory=list)


class MatrixReply(BaseModel):
    """one row per origin, one cell per destination, in the order given.
    a cell without figures says why in `note`."""
    mode: str = ""
    origins: list[RoutePoint] = Field(default_factory=list)
    destinations: list[RoutePoint] = Field(default_factory=list)
    rows: list[MatrixRow] = Field(default_factory=list)
    source: str = ""
    notes: list[str] = Field(default_factory=list)
    error: str = ""
    cached: bool = False


class MapsError(Exception):
    """one source gave no usable answer; the message says why."""


class OutOfTime(MapsError):
    """too little is left of the call's deadline to begin this step."""


class ConsentWall(Exception):
    """google's consent page could not be answered, or was back right after
    its answer. it is the same page for every browser profile from this ip,
    so no other profile is asked."""


class Spot:
    """a resolved point, with the size of what was found (a city is
    kilometres across, a café metres) to size a search around it."""

    def __init__(self, query, name, lat, lon, source, extent_m=0):
        self.query, self.name, self.lat, self.lon, self.source = query, name, lat, lon, source
        self.extent_m = extent_m

    def point(self):
        return RoutePoint(query=self.query, name=self.name, lat=round(self.lat, 6), lon=round(self.lon, 6),
                          source=self.source)

    def label(self):
        return f"{self.name} ({self.lat:.5f}, {self.lon:.5f}; {self.source})"


# -- small helpers ----------------------------------------------------------------

def _at(obj, *path):
    """obj[a][b]... or None where the payload is shorter or not a list."""
    for i in path:
        if not isinstance(obj, list) or not -len(obj) <= i < len(obj):
            return None
        obj = obj[i]
    return obj


def _list(v):
    """`v` when it is a list, else []: a slot that drifted to a number or a
    string is read as empty, never iterated (a number in the categories
    slot was a TypeError, in review 2026-11-25)."""
    return v if isinstance(v, list) else []


def _dict(v):
    return v if isinstance(v, dict) else {}


def _str(v):
    # google writes "11 AM" with a narrow no-break space (u+202f) and "Closed · Opens"
    # with a no-break one (u+00a0): plain spaces read the same
    return v.replace("\u202f", " ").replace("\xa0", " ").strip() if isinstance(v, str) else ""


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _float(v):
    """a coordinate or a number as float, None for anything unreadable."""
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _cut(text, limit):
    """`text` up to `limit` characters, marked where it was cut."""
    return text if len(text) <= limit else text[:limit].rstrip() + " [...]"


# -- arguments as they come (the tools validate them; direct callers may not) --

def _text(v):
    """a text argument as str: None is "", a list its items joined, any
    other type its str (a number as a query made the error reply itself
    fail to build, in review 2026-11-25)."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return " ".join(_text(x) for x in v)
    return str(v)


def _texts(v, what, notes):
    """a list argument as stripped strings: one string is one item (not its
    letters), blank items are left out and counted in notes."""
    items = [v] if isinstance(v, str) else list(v) if isinstance(v, (list, tuple)) else ([] if v is None else [v])
    out = [_text(x).strip() for x in items]
    blank = sum(1 for x in out if not x)
    if blank:
        notes.append(f"{blank} empty {what} left out")
    return [x for x in out if x]


def _int(v, what, notes):
    """an int argument, None when it is not given or is no number (said in notes)."""
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        f = _float(v)
        if f is not None:
            return int(f)
    notes.append(f"{what}={v!r} is not a number; the default is used")
    return None


def _clip(text, what, notes, limit=MAX_TEXT_CHARS):
    text = (text or "").strip()
    if len(text) > limit:
        notes.append(f"{what} is {len(text)} characters long; the first {limit} are used")
        return text[:limit].strip()
    return text


# -- the call's deadline ---------------------------------------------------------

# the end of this call (loop time), set by each public function; every
# request and rescue reads what is left of it. None outside a call (the
# parts called on their own, as the tests do)
_DEADLINE = contextvars.ContextVar("weltsuche_maps_deadline", default=None)


def _secs(s):
    """seconds for a message: "25s", "0.4s"."""
    return f"{s:.0f}s" if s >= 10 else f"{s:.1f}".rstrip("0").rstrip(".") + "s"


def _left():
    """seconds left of this call's deadline, None outside a call."""
    end = _DEADLINE.get()
    return None if end is None else end - asyncio.get_running_loop().time()


def _budget(cap, what, need=None):
    """how long `what` may take: `cap`, or less when the call's deadline is
    nearer; OutOfTime when less than `need` (MIN_STEP_S) seconds are left."""
    left = _left()
    if left is None:
        return cap
    if left < (MIN_STEP_S if need is None else need):
        raise OutOfTime(f"{what}: not tried, the call's time was used up ({max(0.0, left):.0f}s left of it)")
    return min(cap, left)


async def _call(rt, work, failed, label):
    """one public call: its deadline (MAPS_DEADLINE_S) for every step to
    read, a hard stop GRACE_S after it, and
    any exception turned into the reply `failed(error)` builds, so the call
    never raises and never runs much past its deadline."""
    limit = rt.config.MAPS_DEADLINE_S
    end = asyncio.get_running_loop().time() + limit
    outer = _DEADLINE.get()
    token = _DEADLINE.set(min(end, outer) if outer is not None else end)
    bound = asyncio.timeout(limit + GRACE_S)
    try:
        async with bound:
            return await work
    except TimeoutError:
        if not bound.expired():
            log.exception("maps: %s", label)
            return failed("internal TimeoutError (a weltsuche bug; the traceback is in weltsuche.log)")
        log.warning("maps: %s stopped at the hard limit of %.0fs", label, limit + GRACE_S)
        return failed(f"not finished within {limit + GRACE_S:.0f}s: a source kept answering past the call's own "
                      f"deadline ({limit:.0f}s); worth one retry, or fewer points or places at a time")
    except Exception as e:  # the reply names the failure; the traceback goes to the log
        log.exception("maps: %s", label)
        return failed(f"internal {type(e).__name__}: {e} (a weltsuche bug; the traceback is in weltsuche.log)")
    finally:
        _DEADLINE.reset(token)
        close = getattr(work, "close", None)
        if close is not None:
            close()  # a no-op once it ran; a coroutine never started is not left "never awaited"


# -- the cache: entries carry their own ttl ------------------------------------------

def _key(kind, *parts):
    """a cache key of json-encoded parts: "A|B" -> "C" and "A" via "B" -> "C"
    shared one key when the parts were joined with "|" (review 2026-11-25)."""
    return f"maps|{kind}|v{DOC_VERSION}|" + json.dumps(parts, ensure_ascii=False, separators=(",", ":"), default=str)


async def _cache_get(rt, key, ttl, model):
    """the cached reply of `model` under `key`, or None: an entry stored with
    a shorter ttl than `ttl` (an answer put together after a failure) is
    read with its own."""
    hit = await rt.cache.get(key, ttl)
    own = _num(_dict(hit).get("ttl"))
    if own is not None and own < ttl:
        hit = await rt.cache.get(key, own)
    reply = _dict(hit).get("reply")
    if not isinstance(reply, dict):
        return None
    try:
        return model.model_validate(reply).model_copy(update={"cached": True})
    except ValueError:
        return None  # an entry of another shape: asked again


async def _cache_put(rt, key, reply, ttl):
    await rt.cache.put(key, {"ttl": ttl, "reply": reply.model_dump()})


_LATLON = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*[,; ]\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


def latlon(text):
    """(lat, lon) for "45.5085,-73.5563", None for anything else."""
    m = _LATLON.match(text or "")
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def pb_text(text):
    """a string as a pb value: `!` separates fields and `*` escapes, so
    both are escaped the way google writes them (*21, *2A)."""
    return (text or "").replace("*", "*2A").replace("!", "*21")


def altitude_m(radius_m):
    """the camera height (pb !1d) that shows about `radius_m` around the
    centre on google's 1024x768 view with its 13.1 degree field of view:
    half the view's height over tan(6.55 degrees). checked against the
    page's own value: zoom 15, 10869.8 m for a view 2.5 km tall."""
    return max(300.0, float(radius_m) / math.tan(math.radians(6.55)))


def _km(m):
    return round(m / 1000, 2 if m < 10000 else 1) if isinstance(m, (int, float)) else None


def _minutes(s):
    return round(s / 60, 1) if isinstance(s, (int, float)) else None


def _dist_text(m):
    if not isinstance(m, (int, float)):
        return ""
    return f"{int(round(m))} m" if m < 1000 else f"{m / 1000:.1f} km"


def _dur_text(s):
    if not isinstance(s, (int, float)):
        return ""
    minutes = int(round(s / 60))
    if minutes < 60:
        return f"{max(minutes, 1)} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


def _now_iso():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ")


# a script subtag stands for the region google keys that language by
_SCRIPT_REGION = {"hant": "TW", "hans": "CN"}


def _hl(lang):
    """google's hl for `lang`: the language, with its region when one is
    given ("zh-TW", "pt-BR"). cut to plain "zh", lang="zh-TW" came back in
    simplified chinese with gl=cn ("正在营业", "中国面馆", 2026-11-25)."""
    t = _text(lang).strip().replace("_", "-")
    m = re.fullmatch(r"([A-Za-z]{2,3})(?:-([A-Za-z]{4}))?(?:-([A-Za-z]{2}))?(?:-.*)?", t)
    if not m:
        return "en"
    base = m.group(1).lower()
    region = (m.group(3) or _SCRIPT_REGION.get((m.group(2) or "").lower(), "")).upper()
    return f"{base}-{region}" if region else base


def _script_hl(hl, region):
    """plain "zh" for a region that writes traditional chinese (tw, hk, mo)
    as google's hl for that region: hl=zh alone is simplified."""
    return f"zh-{region.upper()}" if hl == "zh" and region in ("tw", "hk", "mo") else hl


def _region(rt, region, hl, notes=None):
    """the country bias (gl): `region` when it is a two-letter code, else the
    region of `hl` ("tw" of "zh-TW"), else REGION_BY_LANG of its language. a
    region given in another form ("Canada") is not dropped silently."""
    r = _text(region).strip().lower()
    if re.fullmatch(r"[a-z]{2}", r):
        return r
    base, _, own = (hl or "en").partition("-")
    fallback = own.lower() or rt.config.REGION_BY_LANG.get(base, "")
    if r and notes is not None:
        notes.append(f"region {_text(region)!r} is not a two-letter country code; {fallback or 'no region'} used")
    return fallback


def _strip_tags(text):
    return re.sub(r"\s+", " ", htmlmod.unescape(re.sub(r"<[^>]+>", "", text or ""))).strip()


def _cap(items, limit, what, notes):
    """the first `limit` items; a note says how many were left out."""
    if len(items) > limit:
        notes.append(f"{len(items)} {what}, the first {limit} kept")
        return items[:limit]
    return items


def google_search_url(query):
    """the official maps url of a search (opens in the app or the browser)."""
    return "https://www.google.com/maps/search/?" + urlencode({"api": "1", "query": query})


def google_place_url(name, address, place_id):
    params = {"api": "1", "query": ", ".join(p for p in (name, address) if p) or name}
    if place_id:
        params["query_place_id"] = place_id
    return "https://www.google.com/maps/search/?" + urlencode(params)


def google_directions_url(origin, destination, mode, via=()):
    """the official maps url of directions with the travel mode."""
    params = {"api": "1", "origin": origin, "destination": destination,
              "travelmode": URL_TRAVELMODE.get(mode, "driving")}
    if via:
        params["waypoints"] = "|".join(via)
    return "https://www.google.com/maps/dir/?" + urlencode(params)


# -- google maps: the requests -------------------------------------------------------

def _wall(resp):
    """why a google response is no answer, or "" for one worth reading
    (flights.py reads its pages by it too)."""
    final = str(resp.url)
    if "consent.google." in final:
        return "consent wall (consent.google.com)"
    if "/sorry/" in final or resp.status_code == 429:
        return f"google's 'unusual traffic' block (http {resp.status_code})"
    if resp.status_code == 403:
        return "http 403"
    return ""


async def _past_consent(rt, name, profile, load, lang):
    """`await load(again)`, past google's consent page, which an EU exit ip
    gets in front of google's pages for every browser profile: the page is
    answered with "reject all" (tolls.GOOGLE_CONSENT) through the session of
    `name` under `profile`, whose cookie file keeps the SOCS cookie the
    answer sets, and loaded again (`again` True). net.Http does not pay it on
    the way: it reads pages for tolls up to TOLL_MAX_BYTES, and this one is
    650 to 880 kb. ConsentWall when it cannot be answered or comes back
    (flights.py goes through here too)."""
    resp = await load(False)
    if not _wall(resp).startswith("consent"):
        return resp
    try:
        await tolls.pay(rt.http, rt.http.session_name(name, profile), str(resp.url), resp.text, lang,
                        tolls.GOOGLE_CONSENT, bucket=name)
    except (net.Blocked, net.UnsafeUrl) as e:
        raise ConsentWall(f"{_wall(resp)}, not answered: {e}") from None
    resp = await load(True)
    if _wall(resp).startswith("consent"):
        raise ConsentWall(f"{_wall(resp)} again right after answering it with 'reject all'")
    return resp


async def _google_get(rt, profile, path, params, lang, document, spaced):
    # sent with a request, the truncated SOCS went out as a host-only
    # www.google.com cookie ahead of the session's own .google.com one, and
    # google read it: the consent page came back after its answer (seen on
    # /travel/flights 2026-11-27). so CONSENT_COOKIES go only while the
    # session holds no SOCS of its own
    own = await rt.http.has_cookie(rt.http.session_name(GM_SESSION, profile), "SOCS", "google.com")
    return await rt.http.get(GM_SESSION, GOOGLE + path, lang=lang, params=params, check=False, document=document,
                             impersonate=profile, cookies=None if own else CONSENT_COOKIES, referer=MAPS_HOME,
                             spaced=spaced, bucket=GM_SESSION)


def _not_json(text):
    low = (text or "")[:20000].lower()
    if "unusual traffic" in low or "/sorry/" in low:
        return "google's 'unusual traffic' page"
    if "consent.google" in low and ("before you continue" in low or "bevor sie" in low):
        return "consent wall"
    if "please wait while we verify" in low or "sgsync-verification" in low:
        return "google's 'verifying your session' check"
    return f"not the json answer ({len(text or '')} bytes starting {(text or '')[:40]!r})"


class Refused(MapsError):
    """google refused the request itself (a 4xx other than 403/429): the
    request format may have gone stale, which the maps page can renew."""


async def _google(rt, path, params, lang, what, document=False):
    """(response text, tried) of one google request, tried under each browser
    profile until one is not refused. google's consent page is answered and
    the request sent again (_past_consent). a wall (a 403, a toll on the way
    that could not be paid) moves on to the next profile; 'unusual traffic'
    (a 429, /sorry/) and a consent page that stays end the tries: each is
    the ip's, which every profile meets and more requests only lengthen (six
    profiles went out in a burst into it, review 2026-11-24). a network error, a
    timeout or a 5xx says nothing about the fingerprint and gets one more
    profile, not five (six tries of curl's 25 s each were 150 s, review
    2026-11-25). every try takes what is left of the call's deadline.
    Refused when google rejects the request itself, MapsError naming every
    try otherwise."""
    tried, faults, tries = [], 0, 0
    for i, profile in enumerate(rt.http.profiles()):
        try:
            wait = _budget(REQUEST_CAP_S, what)
        except OutOfTime as e:
            if not tried:
                raise
            tried.append(str(e))
            break
        resp = None
        tries += 1
        try:
            async with asyncio.timeout(wait):
                resp = await _past_consent(rt, GM_SESSION, profile, lambda again: _google_get(
                    rt, profile, path, params, lang, document, i == 0 and not again), lang)
        except net.Resting as e:
            raise MapsError(f"{what}: google maps is {e}") from None
        except ConsentWall as e:
            tried.append(f"{profile}: {e}")
            break
        except TimeoutError:
            tried.append(f"{profile}: no answer within {_secs(wait)}")
        except RequestException as e:
            tried.append(f"{profile}: network error: {net.describe(e)}")
        except net.Rejected as e:
            raise Refused(f"{what}: google refused the request ({e})") from None
        except net.Unavailable as e:
            tried.append(f"{profile}: {e}")
        except net.RateLimited as e:
            tried.append(f"{profile}: google's 'unusual traffic' block ({e})")
            break
        except net.Blocked as e:
            # a toll on the way that could not be paid (tolls.py raises it
            # whatever `check` says): a wall for this profile, not a bug
            tried.append(f"{profile}: a wall on the way: {e}")
            continue
        if resp is None or resp.status_code >= 500:
            if resp is not None:
                tried.append(f"{profile}: http {resp.status_code}")
            faults += 1
            if faults >= NET_TRIES:
                tried.append(f"no further profile tried after {faults} network faults (they say nothing about the fingerprint)")
                break
            continue
        wall = _wall(resp)
        if wall:
            tried.append(f"{profile}: {wall}")
            if "unusual traffic" in wall:
                break
            continue
        if 400 <= resp.status_code < 500:
            # the request itself was refused; another fingerprint will not change that
            raise Refused(f"{what}: google refused the request (http {resp.status_code})"
                          + (f" after: {'; '.join(tried)}" if tried else ""))
        text = resp.text or ""
        if not document and not text.lstrip().startswith(GUARD):
            why = _not_json(text)
            tried.append(f"{profile}: {why}")
            if "unusual traffic" in why:
                break
            continue
        return text, tried
    reason = "; ".join(tried) or "no answer"
    if any("unusual traffic" in t for t in tried):
        rest = int(rt.config.BREAKER_RATE_LIMIT_S)
        await rt.breakers.open(GM_SESSION, rest, "google's unusual-traffic block")
        reason += f"; google maps rests {rest}s, openstreetmap answers meanwhile"
    raise MapsError(f"{what}: google maps did not answer ({tries} {'try' if tries == 1 else 'tries'}): {reason}")


async def _google_json(rt, path, params, lang, what):
    text, tried = await _google(rt, path, params, lang, what)
    try:
        data, _ = await asyncio.to_thread(jsonshape.parse_json, text)
    except (ValueError, RecursionError) as e:
        # RecursionError: json nested past the parser's stack (an internal
        # error before, review 2026-11-25)
        raise Refused(f"{what}: google's answer is not json ({type(e).__name__}: {str(e)[:120]})") from None
    return data, len(text), tried


def _renewable(e):
    """whether a failure may pass with a fresh request format off the maps
    page: a refused request or an answer that did not read. a wall or a
    rest would only meet the page itself."""
    return isinstance(e, Refused) or "changed its layout" in str(e) or "holds no" in str(e)


_PRELOAD = re.compile(r'<link[^>]+href="(/(?:search\?tbm=map|maps/preview/(?:place|directions))[^"]+)"')


def preload_url(page_html):
    """the json url the maps page preloads (path and query, unescaped), or ""."""
    m = _PRELOAD.search(page_html or "")
    return htmlmod.unescape(m.group(1)) if m else ""


async def _via_page(rt, page_path, lang, what):
    """the json answer the maps page itself preloads: the page, then its
    preload url. for when a template no longer answers. (data, size, pb)."""
    text, _ = await _google(rt, page_path, {"hl": lang}, lang, what, document=True)
    url = preload_url(text)
    if not url:
        raise MapsError(f"{what}: the maps page carries no preload link any more ({len(text)} bytes)")
    parts = urlsplit(url)
    params = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
    data, size, _ = await _google_json(rt, parts.path, params, lang, what)
    return data, size, params.get("pb", "")


# -- google maps: reading a place -----------------------------------------------------

def _hours(info):
    """(the week one line a day from monday, google's status line)."""
    entries = []
    for d in _list(_at(info, 203, 0)):
        name, num = _str(_at(d, 0)), _at(d, 1)
        spans = [_str(_at(s, 0)) for s in _list(_at(d, 3)) if _str(_at(s, 0))]
        if name and spans:
            entries.append((num if isinstance(num, int) else 9, name, ", ".join(spans)))
    entries.sort(key=lambda e: e[0])
    return [f"{name} {spans}" for _, name, spans in entries], _str(_at(info, 203, 1, 4, 0))


def marked_closed(info):
    """whether google's edit menu offers to reopen the place: it does on a
    place it marks closed (a closed café, 2026-11-24), not on an open
    one. the entry's type (3) and icon are the same in every language."""
    for e in _list(_at(info, 96, 5)):
        if _at(e, 6) == 3 or "where_to_vote" in _str(_at(e, 4)):
            return True
    return False


_PRICE = re.compile(r"^[€$£¥₩₹₽₺₫฿]{1,4}$|^[€$£¥₩₹₽₺₫฿][\d.,]+\s*[–-]\s*[€$£¥₩₹₽₺₫฿]?[\d.,]+")


def _price(info):
    """google's price level ("€€") or range ("€20–30"); "" when not given.
    its slot moved over the years: the known ones are looked at, then a
    short scan of the rating block."""
    for path in ((4, 2), (4, 10), (4, 2, 0)):
        v = _str(_at(info, *path))
        if v and _PRICE.match(v):
            return v
    for v in _list(_at(info, 4)):
        if isinstance(v, str) and _PRICE.match(v.strip()):
            return v.strip()
    return ""


def _coord(v, bound):
    f = _num(v)
    return float(f) if f is not None and -bound <= f <= bound else None


def place_from_info(info, source="google maps"):
    """a Place out of google's place array, or None without a name."""
    name = _str(_at(info, 11))
    if not name:
        return None
    hours, status = _hours(info)
    if marked_closed(info) and not hours:
        status = "marked closed on google maps (temporarily or for good); no opening hours listed"
    cats = [c.strip() for c in _list(_at(info, 13)) if isinstance(c, str) and c.strip()]
    address = _str(_at(info, 39)) or ", ".join(p for p in _list(_at(info, 2)) if isinstance(p, str))
    place_id = _str(_at(info, 78))
    rating, reviews = _num(_at(info, 4, 7)), _num(_at(info, 4, 8))
    return Place(
        name=name, category=", ".join(cats), rating=float(rating) if rating is not None else None,
        reviews=int(reviews) if reviews is not None else None, address=address,
        phone=_str(_at(info, 178, 0, 0)), website=_str(_at(info, 7, 0)), hours="; ".join(hours),
        status=status, price_level=_price(info), description=_cut(_str(_at(info, 32, 0, 1)), 300),
        lat=_coord(_at(info, 9, 2), 90), lon=_coord(_at(info, 9, 3), 180),
        maps_url=google_place_url(name, address, place_id), place_id=place_id or _str(_at(info, 10)),
        source=source)


def _is_place(info):
    return isinstance(info, list) and bool(_str(_at(info, 11)))


def search_infos(data):
    """the place arrays of a tbm=map answer, either layout, in order; the
    one place of a place answer (data[6]) when the maps page preloaded that
    instead of a search."""
    out, seen = [], set()
    candidates = [_at(e, 1) for e in _list(_at(data, 64))]
    candidates += [_at(r, 14) for r in _list(_at(data, 0, 1))]
    if not any(_is_place(c) for c in candidates) and _FID.fullmatch(_str(_at(data, 6, 10))):
        candidates.append(_at(data, 6))
    for info in candidates:
        if _is_place(info):
            # a string key: a drifted slot holding a list was unhashable (review 2026-11-25)
            key = _str(_at(info, 10)) or _str(_at(info, 11))
            if key not in seen:
                seen.add(key)
                out.append(info)
    return out


def parse_search(data, size):
    """the places of a tbm=map answer. MapsError when a big answer holds
    none (the layout moved); [] when google found nothing."""
    infos = search_infos(data)
    if not infos and size > 60000:
        raise MapsError(f"a {size}-byte search answer without one readable place: google maps changed its layout")
    if not infos and not isinstance(_at(data, 64), list) and not isinstance(_at(data, 0, 1), list):
        # a small answer that lost both place lists read as "found nothing"
        # (review 2026-11-25); one that found nothing keeps data[0][1]
        raise MapsError(f"a {size}-byte search answer with neither place list (data[64], data[0][1]): "
                        f"google maps changed its layout")
    return [p for p in (place_from_info(i) for i in infos) if p is not None]


def single_match(data):
    """whether google answered with the one place the query names (the
    data[0][1][0][14] layout) rather than a list."""
    return not isinstance(_at(data, 64), list) and isinstance(_at(data, 0, 1, 0, 14), list)


def search_anchor(data):
    """(name, lat, lon) of the place google read as the "near" of a text
    query, or None. "ラーメン near 新宿駅" came back (2026-11-24) as
    data[0][1][0][10] = [query, 0, -, ["新宿駅", [-, 139.70057, 35.68961],
    1, <feature id>]]: google's own resolution, better than any geocoder's
    (nominatim's first match for "Shinjuku Station" was a restaurant of that
    name in harrisburg, pennsylvania)."""
    a = _at(data, 0, 1, 0, 10, 3)
    lat, lon = _num(_at(a, 1, 2)), _num(_at(a, 1, 1))
    if lat is None or lon is None:
        return None
    return _str(_at(a, 0)), float(lat), float(lon)


def _day(stamp):
    """the date of a review's microsecond timestamp, "" for one out of range
    (10**30 was an OverflowError, in review 2026-11-25)."""
    if not isinstance(stamp, int) or isinstance(stamp, bool) or not 10**14 < stamp < 10**17:
        return ""
    try:
        return datetime.fromtimestamp(stamp / 1e6, UTC).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _reviews(info):
    """every review google's answer carries, in its order (most relevant
    first), as Reviews."""
    out = []
    for e in _list(_at(info, 175, 9, 0, 0)):
        r = _at(e, 0)
        text = _str(_at(r, 2, 15, 0, 0))
        rating = _num(_at(r, 2, 0, 0))
        when = _str(_at(r, 1, 6))
        day = _day(_at(r, 1, 2))
        if not (text or rating is not None):
            continue
        out.append(Review(rating=float(rating) if rating is not None else None,
                          date=" ".join(p for p in (day, f"({when})" if when else "") if p),
                          text=_cut(text, REVIEW_CHARS)))
    return out


MAX_ATTRIBUTES = 30


def _attributes(info):
    out = []
    for group in _list(_at(info, 100, 1)):
        title = _str(_at(group, 1))
        names = [_str(_at(a, 1)) for a in _list(_at(group, 2)) if _at(a, 2, 0) == 1 and _str(_at(a, 1))]
        if names:
            out.append(f"{title}: {', '.join(names)}" if title else ", ".join(names))
    return out


def details_from_info(info, query=""):
    """PlaceDetails out of google's place array (everything but popular
    times, which no json answer carries). what is cut is said in its notes."""
    place = place_from_info(info)
    if place is None:
        return None
    notes = []
    by_day, _ = _hours(info)
    hist = _at(info, 175, 3)
    histogram = {str(i + 1): int(n) for i, n in enumerate(hist)} if isinstance(hist, list) and len(hist) == 5 \
        and all(_num(n) is not None for n in hist) else {}
    long_text = " ".join(t for t in (_str(_at(info, 32, 1, 1)), _str(_at(info, 154, 0, 0))) if t)
    summary = _str(_at(info, 32, 0, 1))
    description = _cut(" ".join(t for t in (summary, long_text) if t), 900)
    reviews = _cap(_reviews(info), MAX_REVIEWS, "review texts in google's answer", notes)
    attributes = _cap(_attributes(info), MAX_ATTRIBUTES, "attribute groups", notes)
    return PlaceDetails(**{**place.model_dump(), "description": description}, query=query, hours_by_day=by_day,
                        rating_histogram=histogram, reviews_sample=reviews, attributes=attributes, notes=notes)


# -- google maps: the searches --------------------------------------------------------

def search_pb(query, n, offset=0, center=None, radius_m=DEFAULT_RADIUS_M, rest=SEARCH_PB_REST):
    """the pb of one tbm=map search: query, optional viewport, count."""
    pb = "!1s" + pb_text(query)
    if center is not None:
        lat, lon = center
        pb += f"!4m8!1m3!1d{altitude_m(radius_m):.1f}!2d{lon:.7f}!3d{lat:.7f}!3m2!1i1024!2i768!4f13.1"
    pb += f"!7i{n}"
    if offset:
        pb += f"!8i{offset}"
    return pb + rest


_TEMPLATE_KEY = "maps|template|search"


async def _search_rest(rt):
    """the search template's fixed part: one read off the maps page within
    the day, else the built-in one."""
    hit = await rt.cache.get(_TEMPLATE_KEY, CACHE_TEMPLATE_S)
    return hit if isinstance(hit, str) and hit.startswith("!") else SEARCH_PB_REST


def template_rest(pb):
    """the fixed part of a search pb read off the page: what follows its
    count (and offset). "" when it has none."""
    m = re.search(r"!7i\d+(?:!8i\d+)?", pb or "")
    return pb[m.end():] if m else ""


def _search_page_path(query, center):
    path = "/maps/search/" + quote(query, safe="")
    if center is not None:
        path += f"/@{center[0]:.6f},{center[1]:.6f},15z"
    return path


async def _keep_template(rt, pb):
    """the fixed part of the search pb the maps page sent, kept a day; the
    built-in one stays when the page's has none."""
    fresh_rest = template_rest(pb)
    if fresh_rest:
        await rt.cache.put(_TEMPLATE_KEY, fresh_rest)
    return fresh_rest


async def google_places(rt, query, center, radius_m, lang, region, n, notes, seen=None, faults=None):
    """(google's places for a query, around `center` when given, up to `n`
    in pages of twenty; the place google read as the query's "near", or
    None; whether google matched one named place). MapsError when google
    gave no answer. `seen` skips places already found; a page that failed
    after the first is named in `notes` and in `faults`."""
    rest = await _search_rest(rt)
    params = {"tbm": "map", "authuser": "0", "hl": lang, "q": query}
    if region:
        params["gl"] = region
    out, offset, refreshed, anchor, single = [], 0, False, None, False
    seen = set(seen or ())
    while len(out) < n:
        size_wanted = min(PAGE_SIZE, n - len(out)) if offset else PAGE_SIZE
        params["pb"] = search_pb(query, size_wanted, offset, center, radius_m, rest)
        try:
            data, size, tried = await _google_json(rt, "/search", params, lang, "google maps search")
            page = await asyncio.to_thread(parse_search, data, size)
        except MapsError as e:
            if offset or refreshed or not _renewable(e):
                if out:
                    failed = f"google maps: page {offset // PAGE_SIZE + 1} failed ({e}); the first {len(out)} places kept"
                    notes.append(failed)
                    if faults is not None:
                        faults.append(failed)
                    break
                raise
            # the template may be stale: the page's own preload, once
            refreshed = True
            notes.append(f"google maps: the built-in request failed ({e}); read a fresh one off the maps page")
            data, size, pb = await _via_page(rt, _search_page_path(query, center), lang, "google maps search page")
            page = await asyncio.to_thread(parse_search, data, size)
            rest = await _keep_template(rt, pb) or rest
            tried = []
        if tried:
            notes.append(f"google maps answered after: {'; '.join(tried)}")
        if offset == 0:
            anchor, single = search_anchor(data), single_match(data)
        new = [p for p in page if (p.place_id or p.name) not in seen]
        seen.update(p.place_id or p.name for p in new)
        out.extend(new)
        if len(page) < size_wanted or not new:
            break  # the last page, or an answer that matched one place
        offset += len(page)
    return out[:n], anchor, single


async def google_search_infos(rt, query, center, radius_m, lang, region, notes):
    """the place arrays of google's first page for `query`: the built-in
    request, or the maps page's own when google refused that (as
    google_places does; place_details asked only the built-in one, so a
    stale template failed every name lookup until a places call renewed it)."""
    params = {"tbm": "map", "authuser": "0", "hl": lang, "q": query,
              "pb": search_pb(query, PAGE_SIZE, 0, center, radius_m, await _search_rest(rt))}
    if region:
        params["gl"] = region
    try:
        data, _, tried = await _google_json(rt, "/search", params, lang, "google maps search")
        if tried:
            notes.append(f"google maps answered after: {'; '.join(tried)}")
    except MapsError as e:
        if not _renewable(e):
            raise
        notes.append(f"google maps: the built-in request failed ({e}); read a fresh one off the maps page")
        data, _, pb = await _via_page(rt, _search_page_path(query, center), lang, "google maps search page")
        await _keep_template(rt, pb)
    return await asyncio.to_thread(search_infos, data)


async def google_place(rt, fid, center, lang, region):
    """google's place panel for a feature id (0x..:0x..), as a place array."""
    lat, lon = center if center else (WORLD_VIEW[2], WORLD_VIEW[1])
    alt = 2658.8 if center else WORLD_VIEW[0]
    pb = (f"!1m14!1s{fid}!3m12!1m3!1d{alt:.1f}!2d{lon:.7f}!3d{lat:.7f}!2m3!1f0.0!2f0.0!3f0.0!3m2!1i1024"
          f"!2i768!4f13.1" + PLACE_PB_REST)
    params = {"authuser": "0", "hl": lang, "pb": pb}
    if region:
        params["gl"] = region
    try:
        data, _, _ = await _google_json(rt, "/maps/preview/place", params, lang, "google maps place")
    except MapsError as e:
        if not _renewable(e):
            raise
        data, _, _ = await _via_page(rt, f"/maps/place/data=!4m2!3m1!1s{fid}", lang, "google maps place page")
    info = _at(data, 6)
    if not isinstance(info, list) or not isinstance(_at(info, 11), str):
        raise MapsError("google maps' place answer holds no place: the feature id is unknown, or the layout moved")
    return info


# -- google maps: directions -------------------------------------------------------------

# the travel mode of a directions request: !20m5!1e<mode> inside its options
# (!6m..), as the maps app sent it for /dir/..data=!4m2!4m1!3e0 and !3e2
# (watched in the real browser, 2026-11-24). the page's own preload leaves
# it at 3 (transit), which is why every answer used to come back as transit
DIR_MODE_CODES = {"driving": 0, "cycling": 1, "walking": 2, "transit": 3}
_DIR_MODE = re.compile(r"!20m5!1e\d")


def directions_pb(points, mode="driving", rest=DIR_PB_REST):
    pb = "".join(f"!1m2!1s{pb_text(p)}!6e0" for p in points)
    lat, lon = WORLD_VIEW[2], WORLD_VIEW[1]
    pb += (f"!3m12!1m3!1d{WORLD_VIEW[0]:.1f}!2d{lon:.7f}!3d{lat:.7f}!2m3!1f0.0!2f0.0!3f0.0!3m2!1i1024!2i768"
           f"!4f13.1")
    return pb + _DIR_MODE.sub(f"!20m5!1e{DIR_MODE_CODES.get(mode, 0)}", rest, count=1)


def _frag_text(frags):
    """google's instruction fragments as text: [2, ["Turn "]], [14, ["left",
    1]], [2, [" onto "]], [2, ["Kärntner Str.", 1]] (type 2 words and road
    names, 14 the turn's side; 2026-11-24)."""
    out = []
    for f in _list(frags):
        piece = _at(f, 1, 0)
        if isinstance(piece, str):
            out.append(piece)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _chips(chips):
    """a transit route's line chips as "walk 8 min, Bus N60, walk 8 min".
    the vehicle comes before its line, as a chip of its own: of kind 4 for a
    city bus ([4, -, [3, "bus2.png", -, "Bus"]]), of kind 5 with the line's
    icon and no line name in tokyo ([5, -, [3, ".../Z.png", -, "地下鉄"]],
    2026-11-25: read as a line, it left empty items, ", 半蔵門線")."""
    out, vehicle = [], ""
    for c in _list(chips):
        kind = _at(c, 0)
        line = _str(_at(c, 1, 0))
        if kind == 1:
            mins = _str(_at(c, 2, 5))
            out.append(f"walk {mins} min" if mins else "walk")
        elif kind in (4, 5) and not line:
            vehicle = _str(_at(c, 2, 3)) or vehicle
        elif kind == 5:
            out.append(" ".join(p for p in (vehicle, line) if p))
            vehicle = ""
    if vehicle:
        out.append(vehicle)
    return ", ".join(p for p in out if p)


def _google_steps(route, mode):
    """short steps of one google route: a line per section when it has
    several (driving: "Take B1 and B227 to A4, 6.9 km, 18 min"; transit:
    walk / ride / walk), else the turns of its one section."""
    groups = _list(_at(route, 1, 0, 1))
    lines = []
    if len(groups) > 1 or mode == "transit":
        for g in groups:
            head = _at(g, 0)
            gmode = _at(head, 0)
            dist, dur = _str(_at(head, 2, 1)), _str(_at(head, 3, 1))
            if gmode == 3:
                times = _at(head, 5)
                dep, arr = _str(_at(times, 0, 2)), _str(_at(times, 1, 2))
                text = _chips(_at(head, 14)) or "ride"
                when = f" {dep} -> {arr}" if dep and arr else ""
                lines.append(f"{text}{when} ({dur})" if dur else f"{text}{when}")
            else:
                text = _frag_text(_at(head, 14)) or ("walk" if gmode == 2 else "")
                lines.append(", ".join(p for p in (text, dist, dur) if p))
        return [line for line in lines if line]
    for st in _list(_at(groups, 0, 1)):
        head = _at(st, 0)
        text = _frag_text(_at(head, 14)) or _strip_tags(_str(_at(head, 1)))
        dist = _str(_at(head, 2, 1))
        if text:
            lines.append(f"{text} ({dist})" if dist else text)
    return lines


def parse_directions(data):
    """(waypoints [(name, lat, lon)], google's chosen mode, {mode: duration
    text}, routes as RouteOption). MapsError without a directions block."""
    d0 = _at(data, 0)
    if not isinstance(d0, list):
        raise MapsError("google maps' directions answer holds no directions block: the layout moved")
    points = []
    for wp in _list(_at(d0, 0)):
        head = _at(wp, 0, 0)  # [name, feature id, [-, -, lat, lon], ...]
        points.append((_str(_at(head, 0)), _coord(_at(head, 2, 2), 90), _coord(_at(head, 2, 3), 180)))
    chosen = GOOGLE_MODES.get(_at(d0, 19), "") if isinstance(_at(d0, 19), int) else ""
    by_mode = {}
    for e in _list(_at(d0, 20)):
        code, text = _at(e, 0, 0), _str(_at(e, 2, 1))
        if isinstance(code, int) and text:
            by_mode[GOOGLE_MODES.get(code, f"mode {code}")] = text
    routes = []
    for r in _list(_at(d0, 1)):
        s = _at(r, 0)
        code = _at(s, 0)
        mode = GOOGLE_MODES.get(code, "") if isinstance(code, int) else ""
        if not mode:
            continue
        meters, secs = _num(_at(s, 2, 0)), _num(_at(s, 3, 0))
        traffic = ""
        now, span = _str(_at(s, 10, 0, 1)), _str(_at(s, 10, 4, 2))
        if now:
            traffic = f"{now} with traffic now" + (f" (typically {span})" if span else "")
        advisories = [_str(_at(a, 1)) for a in _list(_at(s, 9)) if _str(_at(a, 1))]
        if mode == "transit":
            summary = _chips(_at(s, 14))
            dep, arr = _str(_at(s, 5, 0, 2)), _str(_at(s, 5, 1, 2))
        else:
            via = _str(_at(s, 1))
            summary = f"via {via}" if via else ""
            dep = arr = ""
        steps = _google_steps(r, mode)
        if len(steps) > MAX_STEPS:
            # the first steps and the last, said (they were cut silently before, review 2026-11-25)
            advisories.append(f"{len(steps)} steps, the first {MAX_STEPS - 1} and the last shown")
            steps = steps[:MAX_STEPS - 1] + steps[-1:]
        routes.append(RouteOption(
            source="google maps", mode=mode, distance_km=_km(meters), duration_min=_minutes(secs),
            duration_text=_str(_at(s, 3, 1)), traffic=traffic, summary=summary, departure=dep, arrival=arr,
            steps=steps, notes=advisories))
    return points, chosen, by_mode, routes


async def google_directions(rt, texts, lang, region, mode="driving"):
    params = {"authuser": "0", "hl": lang, "pb": directions_pb(texts, mode)}
    if region:
        params["gl"] = region
    try:
        data, _, tried = await _google_json(rt, "/maps/preview/directions", params, lang, "google maps directions")
        return await asyncio.to_thread(parse_directions, data), tried
    except MapsError as e:
        if not _renewable(e):
            raise
        page = "/maps/dir/" + "/".join(quote(t, safe=",") for t in texts) + "/"
        data, _, _ = await _via_page(rt, page, lang, "google maps directions page")
        return await asyncio.to_thread(parse_directions, data), [f"the built-in request failed ({e}); the maps page's own was used"]


# -- the real browser: google's result cards and popular times ---------------------------

async def _rendered_html(rt, url, lang, reserve_s=0.0):
    """the page as the real browser renders it: browser.render when this
    weltsuche has it, else fetch's browser route. it takes what is left of
    the call's deadline but `reserve_s` (kept for what comes after), at
    most BROWSER_BUDGET_S; OutOfTime when that is less than a render needs.
    MapsError with the reason."""
    left = _left()
    budget = float(BROWSER_BUDGET_S) if left is None else min(float(BROWSER_BUDGET_S), left - reserve_s)
    if budget < BROWSER_MIN_S:
        kept = f" besides the {reserve_s:.0f}s kept for openstreetmap" if reserve_s else ""
        raise OutOfTime(f"browser: not tried, {max(0.0, left or 0.0):.0f}s were left of the call's time and a render "
                        f"needs about {BROWSER_MIN_S}s{kept}")
    render = getattr(browser, "render", None)
    try:
        # the render's own budget leaves out its wait for a browser slot
        async with asyncio.timeout(budget + 5):
            if render is not None:
                r = await render(rt, url, lang, budget_s=budget)
            else:
                from . import fetch as fetch_mod  # late: fetch imports a great deal
                page = await fetch_mod.fetch(rt, url, lang, max_chars=4_000_000, raw=True, route="browser", fresh=True)
    except TimeoutError:
        raise MapsError(f"browser: no page within {_secs(budget)}") from None
    except net.UnsafeUrl as e:
        raise MapsError(f"browser: refused: {e}") from None
    except Exception as e:  # noqa: BLE001 - BrowserError and playwright's own; the reply names it
        raise MapsError(f"browser: {type(e).__name__}: {str(e)[:200]}") from None
    if render is not None:
        if getattr(r, "wall", ""):
            raise MapsError(f"browser: the page stayed a wall ({r.wall})")
        html, final = r.html or "", r.final_url
    else:
        if page.error:
            raise MapsError(f"browser: {page.error}")
        html, final = page.text, page.via or url
    if "consent.google." in (final or "") or ("consent.google" in html[:50000] and "before you continue" in html[:50000].lower()):
        raise MapsError("browser: google's consent page instead of the map (the browser holds no consent cookie for google)")
    return html, final


_CARD_LINK = re.compile(r'<a[^>]+href="(https://www\.google\.[a-z.]+/maps/place/[^"]+)"[^>]*aria-label="([^"]+)"'
                        r'|<a[^>]+aria-label="([^"]+)"[^>]*href="(https://www\.google\.[a-z.]+/maps/place/[^"]+)"')
_CARD_RATING = re.compile(r'aria-label="(\d(?:[.,]\d)?)\s[^"]*?(\d[\d.,\s\u202f]*)\s[^"\d]*"')
_COORD = re.compile(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)")


# a piece that is only separators or icon-font glyphs (the private use area)
_PUA = re.compile(r"^[\ue000-\uf8ff\s\u00b7-]*$")
_RATING_PIECE = re.compile(r"^\d[.,]\d$")
_COUNT_PIECE = re.compile(r"^\(([\d.,\s\u202f\xa0]+)\)$")
_PHONE_PIECE = re.compile(r"^\+?[\d][\d\s()/.\-]{5,}\d$")


def _card_place(card, href, name):
    """one rendered result card (div[role=article]) as a Place. its text
    pieces came (2026-11-24, hl=en) as: name, name, "4.9", "(426)",
    "Dentist", "·", an icon glyph, "·", "Murgasse 4", "Closed", "· Opens
    8 AM", "·", "+43 316 823491", glyph, "Website", glyph, "Directions"."""
    pieces = []
    for raw in card.text(separator="\n", strip=True).split("\n"):
        piece = _str(raw)
        if not piece or _PUA.match(piece) or piece == name:
            continue
        if piece.startswith("· ") and pieces:
            pieces[-1] = f"{pieces[-1]} {piece}"  # "Closed" + "· Opens 8 AM"
            continue
        pieces.append(piece)
    rating = reviews = None
    rest = pieces
    for i, piece in enumerate(pieces):
        if _RATING_PIECE.match(piece):
            rating = float(piece.replace(",", "."))
            rest = pieces[i + 1:]
            m = _COUNT_PIECE.match(rest[0]) if rest else None
            if m:
                reviews = int(re.sub(r"\D", "", m.group(1)) or 0) or None
                rest = rest[1:]
            break
    phone = next((p for p in rest if _PHONE_PIECE.match(p)), "")
    before_phone = rest[:rest.index(phone)] if phone else rest[:3]
    category = before_phone[0] if before_phone else ""
    address = before_phone[1] if len(before_phone) > 1 else ""
    status = before_phone[2] if len(before_phone) > 2 else ""
    c = _COORD.search(href)
    return Place(name=name, category=category, rating=rating, reviews=reviews, address=address, phone=phone,
                 status=status, lat=float(c.group(1)) if c else None, lon=float(c.group(2)) if c else None,
                 maps_url=href.split("?")[0], source="google maps (rendered result list)")


def parse_cards(page_html):
    """places off the rendered result list (div[role=feed]): each card is a
    div[role=article] whose link carries the name (aria-label) and the
    coordinates (!3d..!4d..), its text the rating, count, category,
    address, status and phone (see _card_place). pages without such cards
    are read by their links alone. a rescue for when the json is refused."""
    out, seen = [], set()
    tree = HTMLParser(page_html or "")
    for card in tree.css('[role="article"]'):
        a = card.css_first('a[href*="/maps/place/"][aria-label]')
        if a is None:
            continue
        name = _str(a.attributes.get("aria-label"))
        if not name or name in seen:
            continue
        seen.add(name)
        for junk in card.css("script, style"):
            junk.decompose()
        out.append(_card_place(card, a.attributes.get("href") or "", name))
    if out:
        return out
    matches = list(_CARD_LINK.finditer(page_html or ""))
    for i, m in enumerate(matches):
        href = htmlmod.unescape(m.group(1) or m.group(4))
        name = htmlmod.unescape(m.group(2) or m.group(3)).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        end = matches[i + 1].start() if i + 1 < len(matches) else m.end() + 6000
        card = page_html[m.end():min(end, m.end() + 6000)]
        rating = reviews = None
        r = _CARD_RATING.search(card)
        if r:
            try:
                rating = float(r.group(1).replace(",", "."))
                reviews = int(re.sub(r"\D", "", r.group(2)) or 0) or None
            except ValueError:
                rating = reviews = None
        c = _COORD.search(href)
        out.append(Place(name=name, rating=rating, reviews=reviews,
                         lat=float(c.group(1)) if c else None, lon=float(c.group(2)) if c else None,
                         maps_url=href.split("?")[0], source="google maps (rendered result list)"))
    return out


async def browser_places(rt, query, center, lang, reserve_s=0.0):
    path = "https://www.google.com/maps/search/" + quote(query, safe="")
    if center is not None:
        path += f"/@{center[0]:.6f},{center[1]:.6f},15z"
    html, _ = await _rendered_html(rt, f"{path}?hl={quote(lang)}", lang, reserve_s=reserve_s)
    places = await asyncio.to_thread(parse_cards, html)
    if not places:
        raise MapsError(f"browser: the rendered maps page shows no result card ({len(html)} bytes)")
    return places


_BAR = re.compile(r'aria-label="(\d{1,3})\s?% busy at (\d{1,2})\s?(AM|PM)\.?"', re.I)
_NOW = re.compile(r'aria-label="(Currently \d{1,3}\s?% busy, usually \d{1,3}\s?% busy\.?)"', re.I)
_DAYS_EN = ("Sundays", "Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays")


def parse_popular_times(page_html):
    """({day: 24 values}, the live line) off a place page rendered with
    hl=en: its chart labels each bar "45% busy at 6 PM." and the live bar
    "Currently 60% busy, usually 45% busy.". the days come in the order of
    the chart's day picker (sunday first in english); a day with no bar
    (closed) has none."""
    bars = [(int(p), int(h) % 12 + (12 if ap.upper() == "PM" else 0)) for p, h, ap in _BAR.findall(page_html or "")]
    days, current, last = [], None, -1
    for pct, hour in bars:
        if current is None or hour <= last:
            current = [0] * 24
            days.append(current)
        current[hour] = pct
        last = hour
    names = [d for d in _DAYS_EN if d in (page_html or "")]
    order = names if len(names) == 7 else list(_DAYS_EN)
    table = {order[i][:-1].lower() if i < len(order) else f"day {i + 1}": v for i, v in enumerate(days[:7])}
    now = _NOW.search(page_html or "")
    return table, (htmlmod.unescape(now.group(1)) if now else "")


# -- openstreetmap: geocoding and places -------------------------------------------------

async def _open_get(rt, service, url, params, lang, gap=GAP_OPEN_S, method="GET", data=None, bucket=None):
    """one request to an open api: its own bucket and spacing, the session's
    browser fingerprint (nominatim, photon and osrm answered it, measured
    2026-11-24). the json, or MapsError naming the failure."""
    bucket = bucket or f"{OPEN_SESSION}-{service}"
    wait = _budget(REQUEST_CAP_S, service)
    try:
        kw = dict(lang=lang, check=False, document=False, gap=gap, bucket=bucket, rotate=False)
        async with asyncio.timeout(wait):
            if method == "POST":
                resp = await rt.http.post(OPEN_SESSION, url, data=data, **kw)
            else:
                resp = await rt.http.get(OPEN_SESSION, url, params=params, **kw)
    except TimeoutError:
        raise MapsError(f"{service}: no answer within {_secs(wait)}") from None
    except net.Resting as e:
        raise MapsError(f"{service} is {e}") from None
    except RequestException as e:
        raise MapsError(f"{service}: network error: {net.describe(e)}") from None
    except (net.Blocked, net.RateLimited, net.Rejected) as e:
        # a toll on the way that could not be paid raises Blocked whatever
        # `check` says (an internal error before, review 2026-11-25)
        raise MapsError(f"{service}: {type(e).__name__.lower()}: {e}") from None
    if resp.status_code == 429:
        rest = net.retry_after_s(resp.headers.get("retry-after")) or 120
        await rt.breakers.open(bucket, rest, f"{service}: http 429")
        raise MapsError(f"{service}: rate limited (http 429); it rests {rest}s")
    if resp.status_code >= 400:
        raise MapsError(f"{service}: http {resp.status_code} from {urlsplit(str(resp.url)).hostname}")
    try:
        # jsonshape.loads: json.loads kept a lone surrogate (half an emoji in a
        # place name), which failed the reply's serialization (tests/test_fuzz.py, 2026-11-25)
        return await asyncio.to_thread(jsonshape.loads, resp.text or "")
    except (ValueError, RecursionError):
        raise MapsError(f"{service}: the answer is not json ({(resp.text or '')[:80]!r})") from None


def _bbox_extent(box):
    """half the diagonal of a nominatim bounding box [s, n, w, e], metres."""
    parts = [_float(x) for x in _list(box)]
    if len(parts) != 4 or None in parts:
        return 0
    s, n, w, e = parts
    return int(haversine_m(s, w, n, e) / 2)


def _short_name(display, keep=4):
    parts = [p.strip() for p in (display or "").split(",") if p.strip()]
    return ", ".join(parts[:keep])


async def _nominatim(rt, q, lang, limit=1, viewbox=None, details=False):
    params = {"format": "jsonv2", "q": q, "limit": limit, "accept-language": lang, "addressdetails": 1}
    if details:
        params.update({"extratags": 1, "namedetails": 1})
    if viewbox:
        params.update({"viewbox": ",".join(f"{v:.6f}" for v in viewbox), "bounded": 1})
    found = await _open_get(rt, "nominatim", NOMINATIM, params, lang, gap=GAP_NOMINATIM_S)
    if not isinstance(found, list):
        raise MapsError("nominatim: an answer that is no list")
    return found


async def _photon(rt, q, lang, limit=1, center=None):
    params = {"q": q, "limit": limit}
    base = _text(lang).split("-")[0]
    if base in ("en", "de", "fr"):
        params["lang"] = base  # photon speaks these; any other gets the local names
    if center is not None:
        params.update({"lat": f"{center[0]:.6f}", "lon": f"{center[1]:.6f}"})
    found = await _open_get(rt, "photon", PHOTON, params, lang)
    feats = found.get("features") if isinstance(found, dict) else None
    if not isinstance(feats, list):
        raise MapsError("photon: an answer without features")
    return feats


def _s(v):
    """a tag or field value as text ("" for none or for another type)."""
    return v.strip() if isinstance(v, str) else ""


def _photon_name(props):
    props = _dict(props)
    street = " ".join(p for p in (_s(props.get("street")), _s(props.get("housenumber"))) if p)
    city = " ".join(p for p in (_s(props.get("postcode")), _s(props.get("city")) or _s(props.get("town"))) if p)
    return ", ".join(p for p in (_s(props.get("name")), street, city, _s(props.get("country"))) if p)


def best_nominatim(found, region=""):
    """the candidate a person most likely means: nominatim ranks an exact
    name match first, so "Shinjuku Station" gave a restaurant of that name in
    pennsylvania before the station (2026-11-24). importance (how known a
    place is) decides here, with a lift for the asked region's country."""
    def score(f):
        imp = _float(f.get("importance")) or 0.0
        country = _s(_dict(f.get("address")).get("country_code")).lower()
        return imp + (0.15 if region and country == region else 0.0)
    found = [f for f in (found or []) if isinstance(f, dict)]
    return max(found, key=score) if found else None


def _point(lat, lon):
    lat, lon = _float(lat), _float(lon)
    return (lat, lon) if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 else None


def _nominatim_spot(text, f):
    ll = _point(f.get("lat"), f.get("lon"))
    if ll is None:
        return None
    return Spot(text, _short_name(_s(f.get("display_name"))) or text, ll[0], ll[1], "nominatim",
                _bbox_extent(f.get("boundingbox")))


def _photon_spot(text, f):
    f = _dict(f)
    coords = _list(_dict(f.get("geometry")).get("coordinates"))
    ll = _point(coords[1], coords[0]) if len(coords) >= 2 else None
    if ll is None:
        return None
    props = _dict(f.get("properties"))
    ext = [_float(x) for x in _list(props.get("extent"))]
    extent = int(haversine_m(ext[3], ext[0], ext[1], ext[2]) / 2) if len(ext) == 4 and None not in ext else 0
    return Spot(text, _photon_name(props) or text, ll[0], ll[1], "photon", extent)


async def geocode(rt, text, lang, notes, region=""):
    """`text` as a Spot: coordinates as given, else nominatim (its five best
    by importance), else photon (cached a month). None when nothing resolves
    it, with the reasons in `notes`."""
    text = _text(text).strip()
    ll = latlon(text)
    if ll:
        return Spot(text, f"{ll[0]:.5f},{ll[1]:.5f}", ll[0], ll[1], "coordinates as given")
    if not text:
        return None
    key = _key("geo", lang, region, text.lower())
    hit = _dict(await rt.cache.get(key, CACHE_GEO_S))
    own = _num(hit.get("ttl"))
    if own is not None and own < CACHE_GEO_S:
        hit = _dict(await rt.cache.get(key, own))
    ll = _point(hit.get("lat"), hit.get("lon"))
    if ll and isinstance(hit.get("name"), str):
        return Spot(text, hit["name"], ll[0], ll[1], _s(hit.get("source")), int(_float(hit.get("extent_m")) or 0))
    spot, why, nominatim_failed = None, [], False
    try:
        found = await _nominatim(rt, text, lang, limit=5)
        best = best_nominatim(found, region)
        spot = _nominatim_spot(text, best) if best else None
        if spot is None:
            why.append("nominatim: no match" if not found else "nominatim: a match without coordinates")
    except MapsError as e:
        why.append(str(e))
        nominatim_failed = True
    if spot is None:
        try:
            feats = await _photon(rt, text, lang)
            spot = _photon_spot(text, feats[0]) if feats else None
            if spot is None:
                why.append("photon: no match" if not feats else "photon: a match without coordinates")
        except MapsError as e:
            why.append(str(e))
    if spot is None:
        notes.append(f"{text!r} could not be located: {'; '.join(why)}")
        return None
    # photon's first match, taken because nominatim failed for a passing
    # reason, is kept a day, not the month: a second choice can be the wrong
    # place (see best_nominatim), and nominatim may answer tomorrow
    ttl = 86400 if nominatim_failed else CACHE_GEO_S
    await rt.cache.put(key, {"name": spot.name, "lat": spot.lat, "lon": spot.lon, "source": spot.source,
                             "extent_m": spot.extent_m, "ttl": ttl})
    return spot


# osm categories: words a query may hold (lower case, several languages) ->
# overpass filters (one bracket chain per alternative) and a label
CATEGORIES = (
    (("cafe", "café", "cafes", "cafés", "coffee", "coffeeshop", "kaffee", "kaffeehaus", "kaffeehäuser",
      "kaffeehaeuser", "caffè", "cafetería", "kawiarnia", "кафе", "кофейня", "カフェ", "喫茶店", "咖啡", "咖啡馆",
      "咖啡廳", "카페"), ('["amenity"="cafe"]',), "cafe"),
    (("ramen", "ラーメン", "拉面", "拉麵", "라멘"), ('["amenity"="restaurant"]["cuisine"~"ramen",i]',), "ramen restaurant"),
    (("sushi", "寿司", "すし", "스시"), ('["amenity"="restaurant"]["cuisine"~"sushi",i]',), "sushi restaurant"),
    (("pizza", "pizzeria", "ピザ", "披萨"), ('["cuisine"~"pizza",i]',), "pizza"),
    (("restaurant", "restaurants", "gasthaus", "wirtshaus", "beisl", "gaststätte", "ristorante", "restaurante",
      "ресторан", "レストラン", "餐厅", "餐廳", "饭店", "식당", "레스토랑"), ('["amenity"="restaurant"]',), "restaurant"),
    (("fast food", "imbiss", "snack", "kebab", "döner", "burger"), ('["amenity"="fast_food"]',), "fast food"),
    (("bar", "bars", "pub", "pubs", "kneipe", "beisl bar", "バー", "酒吧", "술집", "бар"), ('["amenity"~"^(bar|pub)$"]',), "bar"),
    (("bakery", "bäckerei", "baeckerei", "bäcker", "boulangerie", "panadería", "パン屋", "面包店", "빵집"),
     ('["shop"="bakery"]',), "bakery"),
    (("supermarket", "supermarkt", "grocery", "lebensmittel", "supermarché", "スーパー", "超市", "마트", "супермаркет"),
     ('["shop"="supermarket"]',), "supermarket"),
    (("convenience", "konbini", "コンビニ", "便利店", "편의점", "späti"), ('["shop"="convenience"]',), "convenience store"),
    (("pharmacy", "apotheke", "pharmacie", "farmacia", "аптека", "薬局", "药店", "藥局", "약국"),
     ('["amenity"="pharmacy"]',), "pharmacy"),
    (("dentist", "dentists", "zahnarzt", "zahnärzte", "zahnaerzte", "zahnärztin", "dentiste", "dentista",
      "стоматолог", "歯医者", "歯科", "牙医", "牙科", "치과"), ('["amenity"="dentist"]', '["healthcare"="dentist"]'), "dentist"),
    (("doctor", "doctors", "arzt", "ärzte", "ärztin", "hausarzt", "médecin", "medico", "врач", "医者", "医院", "诊所",
      "병원", "의원"), ('["amenity"="doctors"]', '["healthcare"="doctor"]'), "doctor"),
    (("hospital", "krankenhaus", "spital", "klinik", "hôpital", "ospedale", "больница", "病院", "医院", "병원"),
     ('["amenity"="hospital"]',), "hospital"),
    (("hotel", "hotels", "hostel", "pension", "gasthof", "ホテル", "酒店", "宾馆", "호텔", "гостиница", "отель"),
     ('["tourism"~"^(hotel|hostel|guest_house|motel)$"]',), "hotel"),
    (("atm", "bankomat", "geldautomat", "cajero", "банкомат", "atm機"), ('["amenity"="atm"]', '["atm"="yes"]'), "atm"),
    (("bank", "banks", "banque", "banco", "банк", "銀行", "银行", "은행"), ('["amenity"="bank"]',), "bank"),
    (("gas station", "petrol station", "fuel", "tankstelle", "station-service", "gasolinera", "заправка",
      "ガソリンスタンド", "加油站", "주유소"), ('["amenity"="fuel"]',), "fuel station"),
    (("charging station", "ladestation", "e-tankstelle", "ev charging", "充電", "充电站"),
     ('["amenity"="charging_station"]',), "charging station"),
    (("parking", "car park", "car parks", "parkplatz", "parkhaus", "garage", "駐車場", "停车场", "주차장"), ('["amenity"="parking"]',), "parking"),
    (("toilet", "toilets", "wc", "toilette", "klo", "トイレ", "厕所", "화장실"), ('["amenity"="toilets"]',), "toilets"),
    (("museum", "museums", "musée", "museo", "музей", "博物館", "博物馆", "박물관"), ('["tourism"="museum"]',), "museum"),
    (("park", "parks", "parc", "parque", "公園", "公园", "공원"), ('["leisure"="park"]',), "park"),
    (("playground", "spielplatz", "aire de jeux"), ('["leisure"="playground"]',), "playground"),
    (("gym", "fitness", "fitnessstudio", "ジム", "健身房", "헬스장"), ('["leisure"="fitness_centre"]',), "gym"),
    (("post office", "postamt", "postfiliale", "la poste", "郵便局", "邮局", "우체국"), ('["amenity"="post_office"]',), "post office"),
    (("police", "polizei", "commissariat", "полиция", "警察", "交番", "派出所", "경찰"), ('["amenity"="police"]',), "police"),
    (("drugstore", "drogerie", "drogeriemarkt"), ('["shop"="chemist"]',), "drugstore"),
    (("ice cream", "eis", "eissalon", "gelato", "glacier", "アイス", "冰淇淋"), ('["amenity"="ice_cream"]',), "ice cream"),
    (("cinema", "kino", "cinéma", "映画館", "电影院", "영화관"), ('["amenity"="cinema"]',), "cinema"),
    (("library", "bibliothek", "bücherei", "bibliothèque", "図書館", "图书馆", "도서관"), ('["amenity"="library"]',), "library"),
    (("veterinarian", "vet", "tierarzt", "vétérinaire", "動物病院", "宠物医院"), ('["amenity"="veterinary"]',), "veterinarian"),
    (("hairdresser", "friseur", "barber", "coiffeur", "美容院", "理髪店", "理发店", "미용실"), ('["shop"="hairdresser"]',), "hairdresser"),
    (("laundry", "waschsalon", "laverie", "コインランドリー", "洗衣店"), ('["shop"~"^(laundry|dry_cleaning)$"]',), "laundry"),
    (("train station", "bahnhof", "gare", "estación", "вокзал", "駅", "火车站", "기차역"), ('["railway"="station"]',), "station"),
    (("bike rental", "fahrradverleih", "citybike", "bike sharing"), ('["amenity"="bicycle_rental"]',), "bike rental"),
    (("car rental", "autovermietung", "mietwagen", "location de voiture"), ('["amenity"="car_rental"]',), "car rental"),
)
# only words that mean "near" or "in": "um", "am", "an der" stay out, they
# are inside names ("Café am Hof" would be looked for at Hof in bavaria).
# longest first: with "in" ahead of "in der nähe von", "Hotel in der Nähe
# von Hauptbahnhof" was looked for at "der Nähe von Hauptbahnhof" (review
# 2026-11-25)
_NEAR_WORDS = sorted((
    "near", "nearby", "around", "close to", "next to", "in", "bei", "nahe", "nähe", "in der nähe von",
    "in der nähe", "près de", "à côté de", "cerca de", "vicino a", "рядом с", "около", "возле", "ליד", "בקרבת",
    "بالقرب من", "قرب"), key=len, reverse=True)
_NEAR_SPLIT = re.compile(r"^(.*?)\s+(?:" + "|".join(re.escape(w) for w in _NEAR_WORDS) + r")\s+(.+)$", re.I)
# chinese, japanese and korean put the place first: "新宿駅の近くのラーメン",
# "台北車站附近的牛肉麵", "강남역 근처 카페"
_NEAR_SPLIT_CJK = re.compile(r"^(.+?)\s*(?:の近くの|の近くにある|の近く|周辺の|付近の|附近的|附近|周边的|周邊的|周边|周邊|근처의|근처)\s*(.+)$")
# "near me": the searcher's own position, which this server does not know.
# the phrases after a near word that mean it too, and a time word after them:
# "Kaffee in der Nähe", "cafe near me now" and "pizza in my area" were looked
# for at "der Nähe", "me now" and "my area" (review 2026-11-25)
_HERE = {"me", "here", "mir", "hier", "moi", "ici", "mí", "aquí", "aqui", "мне", "меня", "you", "us",
         "my area", "my location", "the area", "this area", "der nähe", "meiner nähe", "der umgebung",
         "meiner umgebung"}
_HERE_TIME = re.compile(r"\s+(?:right now|now|open now|today|tonight|jetzt|gerade|heute)$", re.I)
# a near-me search that ends in its near word: "cafe nearby", "Bar in der Nähe"
_HERE_END = re.compile(r"^(.+?)\s+(?:nearby|close by|around here|in der nähe|in der umgebung|in meiner nähe|"
                       r"à proximité)$", re.I)


def _near_parts(query):
    """(what, place, whether the place is the searcher's own position)."""
    q = _text(query).strip()
    m = _NEAR_SPLIT.match(q)
    if m and m.group(1).strip() and m.group(2).strip():
        if _HERE_TIME.sub("", m.group(2).strip()).lower() in _HERE:
            return m.group(1).strip(), "", True
        return m.group(1).strip(), m.group(2).strip(), False
    m = _HERE_END.match(_HERE_TIME.sub("", q))
    if m:
        return m.group(1).strip(), "", True
    m = _NEAR_SPLIT_CJK.match(q)
    if m and m.group(1).strip() and m.group(2).strip():
        return m.group(2).strip(), m.group(1).strip(), False
    return q, "", False


def split_near(query):
    """("cafe", "Place d'Armes Montreal") for "cafe near Place d'Armes Montreal";
    (query, "") when the query names no place after near/in/bei ... (or
    only "me": see near_me)."""
    what, place, _ = _near_parts(query)
    return what, place


def near_me(query):
    """whether the query asks for places near the searcher ("near me",
    "in der Nähe", "nearby")."""
    return _near_parts(query)[2]


def category_of(text):
    """(filters, label) of the osm category `text` asks for, or (None, "")."""
    low = _text(text).lower().strip()
    words = set(re.findall(r"[\w\-]+", low))
    for keys, filters, label in CATEGORIES:
        for k in keys:
            if (" " in k and k in low) or k in words or (not k.isascii() and k in low):
                return filters, label
    return None, ""


# words beside a category that name no place of it ("best pizza", "open
# pharmacy", "coffee shop")
_GENERIC = {
    "shop", "shops", "store", "stores", "place", "places", "spot", "spots", "best", "good", "great", "nice", "cheap",
    "top", "open", "now", "nearby", "local", "new", "old", "the", "a", "an", "of", "for", "with", "and", "or", "my",
    "24h", "24", "7", "beste", "besten", "bester", "gute", "guter", "gutes", "günstig", "günstige", "billig", "offen",
    "offene", "geöffnet", "jetzt", "der", "die", "das", "ein", "eine", "einen", "und", "oder", "laden", "geschäft",
    "le", "la", "les", "un", "une", "des", "et", "ou", "el", "los", "las", "y", "il", "lo", "gli", "di", "de",
    "лучший", "лучшие", "хороший", "дешево", "открыто"}


def extra_words(text):
    """the words of `text` besides its category words: what names one place
    of the kind ("olimpico" of "Café Olimpico"), or qualifies it ("vegan").
    category words of every language here and a few generic ones ("best",
    "open", "shop") do not count."""
    low = _text(text).lower()
    for keys, _, _ in CATEGORIES:
        for k in sorted(keys, key=len, reverse=True):
            if " " in k or not k.isascii():
                low = low.replace(k, " ")
            else:
                low = re.sub(rf"(?<![\w-]){re.escape(k)}(?![\w-])", " ", low)
    return [w for w in re.findall(r"\w+", low)
            if w not in _GENERIC and not w.isdigit() and (len(w) > 1 or not w.isascii())]


def overpass_query(filters, lat, lon, radius_m, limit, named=()):
    """the overpass query for `filters` around a point. `named`: words the
    place's name, brand or cuisine must hold, in order (word characters
    only, so nothing a person types reaches the query's syntax); one
    statement per key, in the ["key"~"regex",i] form the cuisine filters
    above use (overpass's union is a set: a place matching two keys comes
    once)."""
    words = [w for w in (re.sub(r"\W", "", _text(x)) for x in named) if w]
    pattern = ".*".join(words)
    matches = [f'["{k}"~"{pattern}",i]' for k in ("name", "brand", "cuisine")] if words else [""]
    around = f"(around:{int(radius_m)},{lat:.6f},{lon:.6f});"
    parts = "".join(f"nwr{f}{m}{around}" for f in filters for m in matches)
    return f"[out:json][timeout:20];({parts});out center tags {int(limit)};"


def place_from_osm(el, label, lang):
    """a Place out of an overpass element, or None for one without a name
    (or one that is no element at all)."""
    if not isinstance(el, dict):
        return None
    tags = {k: v for k, v in _dict(el.get("tags")).items() if isinstance(v, str)}
    base = _text(lang).split("-")[0]
    name = (tags.get(f"name:{lang}") or tags.get(f"name:{base}") or tags.get("name") or tags.get("brand") or "").strip()
    if not name:
        return None
    center = _dict(el.get("center"))
    ll = _point(el.get("lat", center.get("lat")), el.get("lon", center.get("lon")))
    street = " ".join(p for p in (tags.get("addr:street"), tags.get("addr:housenumber")) if p)
    city = " ".join(p for p in (tags.get("addr:postcode"), tags.get("addr:city")) if p)
    cuisine = tags.get("cuisine", "").replace(";", ", ")
    kind, ident = _s(el.get("type")) or "node", el.get("id")
    ident = ident if isinstance(ident, int) and not isinstance(ident, bool) else None
    return Place(
        name=name, category=", ".join(p for p in (label, cuisine) if p), address=", ".join(p for p in (street, city) if p),
        phone=tags.get("phone") or tags.get("contact:phone") or "",
        website=tags.get("website") or tags.get("contact:website") or "",
        hours=tags.get("opening_hours", ""), lat=ll[0] if ll else None, lon=ll[1] if ll else None,
        maps_url=f"https://www.openstreetmap.org/{kind}/{ident}" if ident else "",
        place_id=f"osm:{kind}/{ident}" if ident else "", source="openstreetmap (overpass)")


async def _overpass_once(rt, url, query, lang):
    """(host, answer, elements) of one mirror, MapsError naming its fault. a
    mirror that sits silent rests OVERPASS_REST_S."""
    host = urlsplit(url).hostname
    bucket = f"{OPEN_SESSION}-overpass-{host}"
    try:
        async with asyncio.timeout(OVERPASS_WAIT_S):
            found = await _open_get(rt, "overpass", url, None, lang, gap=GAP_OVERPASS_S, method="POST",
                                    data={"data": query}, bucket=bucket)
    except TimeoutError:
        await rt.breakers.open(bucket, OVERPASS_REST_S, f"no answer within {OVERPASS_WAIT_S}s")
        raise MapsError(f"{host}: no answer within {OVERPASS_WAIT_S}s (rests {OVERPASS_REST_S}s)") from None
    except MapsError as e:
        raise MapsError(f"{host}: {e}") from None
    elements = found.get("elements") if isinstance(found, dict) else None
    if not isinstance(elements, list):
        remark = str(found.get("remark", ""))[:120] if isinstance(found, dict) else ""
        raise MapsError(f"{host}: an answer without elements ({remark})")
    return host, found, elements


async def overpass_places(rt, filters, label, center, radius_m, lang, n, notes, named=()):
    """the named osm places of `filters` around `center` (and whose name,
    brand or cuisine holds the words `named`, when given). the first two
    mirrors are asked at once and the first good answer wins (on 2026-11-24
    each of the four in turn sat silent, answered 502 or 504, or answered in
    2 s, minutes apart), then the others."""
    limit = max(n * 3, 30)
    query = overpass_query(filters, center[0], center[1], radius_m, limit, named)
    why, live = [], []
    for url in OVERPASS:
        host = urlsplit(url).hostname
        resting, reason, left = await rt.breakers.status(f"{OPEN_SESSION}-overpass-{host}")
        if resting:
            why.append(f"{host}: resting {left}s ({reason})")
        else:
            live.append(url)
    result = None
    # two at a time: each mirror gets one request, and the worst case (all
    # four silent) is two waits, not four
    for batch in [live[i:i + 2] for i in range(0, len(live), 2)]:
        left = _left()
        if left is not None and left < MIN_STEP_S:
            why.append(f"{', '.join(urlsplit(u).hostname for u in batch)}: not asked, the call's time was used up")
            continue
        tasks = [asyncio.ensure_future(_overpass_once(rt, u, query, lang)) for u in batch]
        try:
            for fut in asyncio.as_completed(tasks):
                try:
                    result = await fut
                    break
                except MapsError as e:
                    why.append(str(e))
        finally:
            for t in tasks:
                t.cancel()
        # the mirror still asked is cancelled, and waited for here: nothing
        # of this call goes on running after it answered
        await asyncio.gather(*tasks, return_exceptions=True)
        if result is not None:
            break
    if result is None:
        raise MapsError(f"overpass: no mirror answered: {'; '.join(why) or 'none to ask'}")
    host, found, elements = result
    if why:
        notes.append(f"overpass answered from {host} after: {'; '.join(why)}")
    stamp = _s(_dict(found.get("osm3s")).get("timestamp_osm_base"))[:10]
    if stamp and stamp < datetime.now(UTC).date().isoformat()[:7]:
        notes.append(f"{host} holds openstreetmap data as of {stamp}")
    places = [p for p in (place_from_osm(e, label, lang) for e in elements) if p is not None]
    unnamed = len(elements) - len(places)
    if unnamed:
        notes.append(f"{unnamed} {label} entries without a name in openstreetmap left out")
    if len(elements) >= limit:
        # overpass cuts in its own order (by id), not by distance
        notes.append(f"overpass returns at most {limit} entries and had more within {radius_m} m: the nearest "
                     f"of those {limit} are shown; a smaller radius_m gives the truly nearest")
    return places


def _osm_ref(kind, ident):
    """(element url, osm place id) for an element, ("", "") without one."""
    kind = _s(kind)
    if kind not in ("node", "way", "relation") or not isinstance(ident, int) or isinstance(ident, bool):
        return "", ""
    return f"https://www.openstreetmap.org/{kind}/{ident}", f"osm:{kind}/{ident}"


def place_from_nominatim(f):
    f = _dict(f)
    extra = {k: v for k, v in _dict(f.get("extratags")).items() if isinstance(v, str)}
    name = _s(_dict(f.get("namedetails")).get("name")) or _s(f.get("name")) or _short_name(_s(f.get("display_name")), 1)
    url, pid = _osm_ref(f.get("osm_type"), f.get("osm_id"))
    ll = _point(f.get("lat"), f.get("lon"))
    return Place(
        name=name, category=" ".join(p for p in (_s(f.get("category")), _s(f.get("type"))) if p).replace("_", " "),
        address=_s(f.get("display_name")), phone=extra.get("phone") or extra.get("contact:phone") or "",
        website=extra.get("website") or extra.get("contact:website") or "", hours=extra.get("opening_hours", ""),
        lat=ll[0] if ll else None, lon=ll[1] if ll else None, maps_url=url, place_id=pid,
        source="openstreetmap (nominatim)")


def place_from_photon(f):
    f = _dict(f)
    props = _dict(f.get("properties"))
    coords = _list(_dict(f.get("geometry")).get("coordinates"))
    ll = _point(coords[1], coords[0]) if len(coords) >= 2 else None
    lat, lon = ll if ll else (None, None)
    kind = {"N": "node", "W": "way", "R": "relation"}.get(_s(props.get("osm_type")), "")
    ident = props.get("osm_id")
    full = _photon_name(props)
    url, pid = _osm_ref(kind, ident)
    return Place(name=_s(props.get("name")) or full.split(",")[0], category=" ".join(
        p for p in (_s(props.get("osm_key")), _s(props.get("osm_value"))) if p).replace("_", " "),
        address=full, lat=lat, lon=lon, maps_url=url, place_id=pid, source="photon (openstreetmap)")


async def _category_around(rt, filters, label, spot, radius_m, lang, n, notes, radius_given):
    """overpass's named places of a category around `spot`: [] when there
    are none, MapsError when no mirror answered. overpass cannot rank by
    distance and cuts at its limit in id order (1500 m around a city-centre
    square held more than 60 cafés, 2026-11-24), so the default starts walkable
    and widens only when that is thin."""
    arounds = [radius_m] if radius_given else [800, 2500]
    found = []
    try:
        for around in arounds:
            found = await overpass_places(rt, filters, label, (spot.lat, spot.lon), around, lang, n, notes)
            if len(found) >= min(n, 10):
                break
            if around != arounds[-1]:
                notes.append(f"overpass: {len(found)} named {label} within {around} m; asked again within {arounds[-1]} m")
    except MapsError as e:
        if not found:
            raise
        notes.append(f"overpass: widening failed ({e}); the {len(found)} found first are kept")
    if not found:
        notes.append(f"overpass: no named {label} within {arounds[-1]} m of {spot.name}")
    return found


async def open_places(rt, query, near_spot, radius_m, lang, n, notes, radius_given=False):
    """openstreetmap's answer: overpass for a category around a point,
    nominatim for names and addresses, photon when nominatim has none. a
    query that names one place of a category ("Café Olimpico") is looked for
    by its name: before, the nearest cafés of the city centre came back as
    the answer for that café (review 2026-11-25); only when nothing of that
    name is found are the nearest of the kind listed, saying so."""
    what, place_part = split_near(query)
    filters, label = category_of(what)
    named = extra_words(what) if filters else []
    if filters and near_spot is None and place_part:
        near_spot = await geocode(rt, place_part, lang, notes)
    why = []
    if filters and near_spot is not None:
        try:
            if named:
                around = radius_m if radius_given else max(radius_m, 2500)
                found = await overpass_places(rt, filters, label, (near_spot.lat, near_spot.lon), around, lang, n,
                                              notes, named=named)
                if not found:
                    notes.append(f"overpass: no {label} named like {' '.join(named)!r} within {around} m of {near_spot.name}")
            else:
                found = await _category_around(rt, filters, label, near_spot, radius_m, lang, n, notes, radius_given)
            if found:
                return found, "openstreetmap (overpass)"
        except MapsError as e:
            why.append(str(e))
    text = query if near_spot is None or place_part else f"{query} {near_spot.query}"
    viewbox = None
    if near_spot is not None:
        d = max(radius_m, 500) / 111000
        dl = d / max(0.2, math.cos(math.radians(near_spot.lat)))
        viewbox = (near_spot.lon - dl, near_spot.lat + d, near_spot.lon + dl, near_spot.lat - d)
    try:
        found = [f for f in await _nominatim(rt, what if viewbox else text, lang, limit=min(n, 40), viewbox=viewbox,
                                             details=True) if isinstance(f, dict)]
        kinds = {v for f in (filters or ()) for v in re.findall(r'="([^"]+)"', f)}
        typed = [f for f in found if f.get("type") in kinds]
        if typed and len(typed) < len(found):
            # "cafe" near a city-centre square also matched a block of flats named
            # "Cafe" (2026-11-24): what is of the asked kind goes first
            other = len(found) - len(typed)
            notes.append(f"nominatim: {other} match{'es' if other > 1 else ''} that {'are' if other > 1 else 'is'} "
                         f"no {label} left out")
            found = typed
        places = [p for p in (place_from_nominatim(f) for f in found) if p.name]
        if places:
            if why:
                notes.append("nominatim answered after: " + "; ".join(why))
            return places, "openstreetmap (nominatim)"
        why.append("nominatim: no match")
    except MapsError as e:
        why.append(str(e))
    try:
        center = (near_spot.lat, near_spot.lon) if near_spot is not None else None
        feats = await _photon(rt, text, lang, limit=min(n, 40), center=center)
        places = [p for p in (place_from_photon(f) for f in feats) if p.name]
        if places:
            notes.append("photon answered after: " + "; ".join(why))
            return places, "photon (openstreetmap)"
        why.append("photon: no match")
    except MapsError as e:
        why.append(str(e))
    if named and near_spot is not None:
        # the last resort for "vegan cafe" or a café osm does not know by
        # that name: the nearest of the kind, never passed off as matches
        try:
            found = await _category_around(rt, filters, label, near_spot, radius_m, lang, n, notes, radius_given)
            if found:
                notes.append(f"nothing named like {' '.join(named)!r} was found ({'; '.join(why)}); these are the "
                             f"nearest {label} places around {near_spot.name} instead, not matches of the name")
                return found, "openstreetmap (overpass)"
        except MapsError as e:
            why.append(str(e))
    raise MapsError("openstreetmap: " + "; ".join(why))


# -- places --------------------------------------------------------------------------------

def _agrees(spot, places, limit_m=25000):
    """whether a geocoded point lies where the places are (the median place
    within limit_m of it)."""
    far = sorted(haversine_m(spot.lat, spot.lon, p.lat, p.lon) for p in places if p.lat is not None and p.lon is not None)
    return bool(far) and far[len(far) // 2] <= limit_m


def _with_distance(places, spot):
    if spot is None:
        return places
    out = []
    for p in places:
        if p.lat is not None and p.lon is not None:
            p = p.model_copy(update={"distance_m": int(round(haversine_m(spot.lat, spot.lon, p.lat, p.lon)))})
        out.append(p)
    return out


async def places(rt, query, near=None, lang="en", region=None, max_results=20, radius_m=None, fresh=False):
    """places for a query, as a PlacesReply: google maps (its json, then
    its rendered result list in the real browser), then openstreetmap.
    `near` is a place name, "lat,lon" or a google maps link: the search is
    centred there; `radius_m` sizes the view and the osm search (default:
    the size of what `near` names, at least 1500 m). never raises, and
    answers within MAPS_DEADLINE_S."""
    return await _call(rt, _places(rt, query, near, lang, region, max_results, radius_m, fresh),
                       lambda error: PlacesReply(query=_text(query)[:MAX_TEXT_CHARS], error=error),
                       f"places {_text(query)[:80]!r}")


def _bounded_int(value, what, low, high, default, notes):
    """an int argument within [low, high]: `default` when not given or no
    number, a value outside the range moved into it; both said in notes."""
    asked = _int(value, what, notes)
    if asked is None:
        return default
    used = max(low, min(asked, high))
    if used != asked:
        notes.append(f"{what} is {low} to {high}; {used} used for {asked}")
    return used


async def _places(rt, query, near, lang, region, max_results, radius_m, fresh):
    notes = []
    query, near = _text(query).strip(), _text(near).strip()
    hl = _hl(lang)
    region = _region(rt, region, hl, notes)
    hl = _script_hl(hl, region)
    if _looks_like_url(query):
        # a maps link as the query: the place it names, around where it points
        _, ll, name, _ = parse_maps_url(_as_url(query)[:MAX_URL_CHARS])
        if not name:
            return PlacesReply(query=query[:MAX_TEXT_CHARS], error=(
                "not searched: the query is a link that names no place; for the place a link opens use "
                "place_details, for places around it pass what to find with near=<the link>"))
        notes.append(f"the query is a google maps link: searched for the place it names ({name!r})")
        query = name
        if ll and not near:
            near = f"{ll[0]:.6f},{ll[1]:.6f}"
    query = _clip(query, "the query", notes)
    if not query:
        return PlacesReply(error="not searched: the query is empty (what to look for, e.g. \"cafe\" or \"Cafe Olimpico Montreal\")")
    if near and _looks_like_url(near):
        near = await _from_url(rt, near, "near", hl, notes)
    near = _clip(near, "near", notes)
    n = _bounded_int(max_results, "max_results", 1, MAX_RESULTS, 20, notes)
    radius_m = _bounded_int(radius_m, "radius_m", 100, 50000, None, notes) if radius_m else None
    key = _key("places", query, near, hl, region, n, radius_m)
    if not fresh:
        hit = await _cache_get(rt, key, CACHE_PLACES_S, PlacesReply)
        if hit is not None:
            return hit

    # a point given as coordinates centres google's view; a place name goes
    # to google as words ("ramen near 新宿駅"): google resolves it better than
    # any geocoder and says where it put it (search_anchor)
    ll = latlon(near) if near else None
    near_text = near or split_near(query)[1]
    spot = Spot(near, f"{ll[0]:.5f},{ll[1]:.5f}", ll[0], ll[1], "coordinates as given") if ll else None
    g_query = query if (ll or not near) else f"{query} near {near}"
    radius = radius_m or DEFAULT_RADIUS_M
    reply = PlacesReply(query=query, as_of=_now_iso(),
                        maps_url=google_search_url(g_query if not ll else f"{query} near {near}"))
    if near_me(query) and not near:
        notes.append("'near me': this server does not know where you are, so google ranks by this ip's region; "
                     "pass near=\"place\" or \"lat,lon\" for your own surroundings")

    found, source, errors, faults, anchor, single = [], "", [], [], None, False
    center = (spot.lat, spot.lon) if spot is not None else None
    try:
        found, anchor, single = await google_places(rt, g_query, center, radius, hl, region, n, notes, faults=faults)
        source = "google maps"
        if not single and not near_text and not near_me(query) and latlon(query) is None:
            # a list ranked by where google places this ip; one named place is not
            notes.append("no `near` given: a query that names no town is ranked by google's own idea of where the "
                         "search comes from (this ip's region); pass near=\"place\" or \"lat,lon\" for a local search")
        if not found:
            errors.append("google maps found no place for this search")
        elif anchor is not None and not single and center is None and len(found) < min(n, 10):
            # google's text answer keeps to the closest few; a view of
            # `radius` around the place it read as "near" brings the rest
            what = query if near else split_near(query)[0]
            try:
                more, _, _ = await google_places(rt, what, anchor[1:], radius, hl, region, n - len(found), notes,
                                                 seen={p.place_id or p.name for p in found}, faults=faults)
                if more:
                    notes.append(f"google's answer for {g_query!r} held {len(found)} places; {len(more)} more from "
                                 f"its map {radius} m around {anchor[0] or near_text}")
                    found = found + more
            except MapsError as e:
                notes.append(f"widening the search around {anchor[0] or near_text} failed: {e}")
                faults.append(str(e))
    except MapsError as e:
        errors.append(str(e))
        log.info("maps: google failed for %r: %s", query, e)
        if "is resting" not in str(e):
            try:
                # openstreetmap keeps OPEN_RESERVE_S of the deadline
                found = await browser_places(rt, g_query, center, hl, reserve_s=OPEN_RESERVE_S)
                source = "google maps (rendered result list)"
                notes.append("read off the result list the real browser rendered: name, rating, category, address, "
                             "status, phone, coordinates (no weekly hours there; place_details has them)")
            except MapsError as be:
                errors.append(str(be))
    if spot is None and anchor is not None:
        name = anchor[0] or near_text
        if near_me(query) and not near:
            # google's anchor for "me" is "(Custom-Location)", its guess of
            # this ip's position, not the person's
            name = "this ip's position as google guesses it"
        spot = Spot(near_text or anchor[0], name, anchor[1], anchor[2], "google maps")
    if not found:
        if spot is None and near_text:
            spot = await geocode(rt, near_text, hl, notes, region)
        if spot is not None and not radius_m:
            radius = max(DEFAULT_RADIUS_M, min(spot.extent_m, 30000))
        try:
            found, source = await open_places(rt, query, spot, radius, hl, n, notes, radius_given=bool(radius_m))
        except MapsError as e:
            errors.append(str(e))
    if spot is None and near_text and found:
        if not any(p.lat is not None and p.lon is not None for p in found):
            notes.append("no distances: the places found carry no coordinates")
        else:
            # the distances need a centre google did not name: a geocoder's, if
            # it agrees with where the places are (see search_anchor for why not
            # blindly)
            guess = await geocode(rt, near_text, hl, notes, region)
            if guess is not None and _agrees(guess, found):
                spot = guess
            elif guess is not None:
                notes.append(f"{near_text!r} geocoded to {guess.label()}, far from the places found: no distances given")
    reply = reply.model_copy(update={"near": spot.label() if spot else ""})
    if not found:
        return reply.model_copy(update={"notes": notes, "error": "no places found: " + "; ".join(errors)})
    if errors:
        notes.append("before this answer: " + "; ".join(errors))
    found = _with_distance(found, spot)
    if source.startswith("openstreetmap") and spot is not None:
        found.sort(key=lambda p: p.distance_m if p.distance_m is not None else 10**9)
    total = len(found)
    found = _cap(found, n, "places", notes)
    if source.startswith(("openstreetmap", "photon")):
        notes.append("from openstreetmap: no ratings or reviews; `hours` is the opening_hours tag as mapped")
    reply = reply.model_copy(update={"places": found, "total": total, "source": source, "notes": notes})
    # an answer put together after a failure is kept briefly (CACHE_DEGRADED_S)
    degraded = bool(errors or faults) or source != "google maps"
    await _cache_put(rt, key, reply, CACHE_DEGRADED_S if degraded else CACHE_PLACES_S)
    return reply


# -- place details ---------------------------------------------------------------------------

_FID = re.compile(r"(0x[0-9a-f]{6,16}:0x[0-9a-f]{6,16})", re.I)
# the place's own pin (!3d lat !4d lon in data=) before the view's centre (@lat,lon)
_URL_PIN = re.compile(r"!3d(-?\d{1,3}(?:\.\d+)?)!4d(-?\d{1,3}(?:\.\d+)?)")
_URL_VIEW = re.compile(r"@(-?\d{1,3}(?:\.\d+)?),(-?\d{1,3}(?:\.\d+)?)")
_PLACE_ID = re.compile(r"ChIJ[A-Za-z0-9_-]{20,}")
SHORT_HOSTS = ("maps.app.goo.gl", "goo.gl")
# a google maps link without its scheme ("www.google.com/maps/place/...")
_LINKISH = re.compile(r"^(?:www\.google\.[a-z.]{2,8}/maps|maps\.google\.[a-z.]{2,8}/|google\.[a-z.]{2,8}/maps"
                      r"|maps\.app\.goo\.gl/|goo\.gl/maps/)", re.I)


def _looks_like_url(text):
    t = _text(text).strip().lower()
    return t.startswith(("http://", "https://")) or bool(_LINKISH.match(t))


def _as_url(text):
    t = _text(text).strip()
    return t if t.lower().startswith(("http://", "https://")) else "https://" + t


def fid_from_place_id(pid):
    """the feature id (0x..:0x..) a ChIJ place id encodes, or "". such an id
    is base64 of a protobuf holding the id's two halves as fixed64 numbers
    (0a 12 09 <8 bytes> 11 <8 bytes>): on 2026-11-25 three ids decoded to the
    feature ids google lists for those places, and the place endpoint
    answered for the decoded id (a search for "place_id:ChIJ.." found nothing)."""
    if not isinstance(pid, str) or not _PLACE_ID.fullmatch(pid):
        return ""
    try:
        raw = base64.urlsafe_b64decode(pid + "=" * (-len(pid) % 4))
    except ValueError:
        return ""
    if len(raw) < 20 or raw[:3] != b"\x0a\x12\x09" or raw[11] != 0x11:
        return ""
    a, b = struct.unpack("<QQ", raw[3:11] + raw[12:20])
    return f"0x{a:x}:0x{b:x}"


def fid_from_cid(cid):
    """the feature id of a ?cid= link: the cid is the id's second half, and
    the place endpoint answers "0x0:0x<cid>" with the place and its full id
    (2026-11-25, Зингеръ in st petersburg)."""
    try:
        n = int(_text(cid))
    except ValueError:
        return ""
    return f"0x0:0x{n:x}" if 0 < n < 2**64 else ""


def parse_maps_url(url):
    """(feature id, (lat, lon), name, place id) out of a google maps url;
    any of them "" / None when the url does not carry it. a ?cid= link's
    feature id is made from its cid. the name comes from /maps/place/<name>
    or /maps/search/<name> (not a bare data= segment), else from q= or
    query= read whole ("Ben & Jerry's" was cut at its "&", "C++" lost its
    pluses before: review 2026-11-25)."""
    raw = _text(url)
    text = unquote(raw)
    # the query cut out by hand: urlsplit refuses a host like "www.google.com["
    # and raised out of places (tests/test_fuzz.py, 2026-11-25)
    args = parse_qs(raw.partition("#")[0].partition("?")[2])

    def arg(*names):
        for k in names:
            for v in args.get(k, []):
                if v.strip():
                    return v.strip()
        return ""

    fid_m = _FID.search(text)
    fid = fid_m.group(1).lower() if fid_m else fid_from_cid(arg("cid"))
    ll = None
    for rx in (_URL_PIN, _URL_VIEW):
        ll = next((p for p in (_point(m.group(1), m.group(2)) for m in rx.finditer(text)) if p), None)
        if ll:
            break
    if ll is None:
        ll = latlon(arg("q", "query", "ll", "center"))
    name = ""
    nm = re.search(r"/maps/(?:place|search)/([^/@?#]+)", raw)
    if nm:
        seg = unquote_plus(nm.group(1)).strip()
        if seg and not seg.startswith("data=") and not latlon(seg):
            name = seg
    pid = ""
    pm = re.search(r"(?:query_place_id=|place_id[:=]|placeid=)([A-Za-z0-9_-]{20,})", text)
    if pm:
        pid = pm.group(1)
    if not name:
        q = arg("q", "query")
        if q and not q.startswith("place_id:") and not latlon(q):
            name = q
    return fid, ll, name, pid


async def _expand_short(rt, url, lang):
    """the long url behind a maps.app.goo.gl / goo.gl/maps link: its
    redirects read one at a time (three at most, each only while it stays on
    a short-link host); the target is parsed by the caller, never fetched."""
    for _ in range(3):
        wait = _budget(REQUEST_CAP_S, "the short link")
        try:
            async with asyncio.timeout(wait):
                resp = await rt.http.get(GM_SESSION, url, lang=lang, check=False, allow_redirects=False, rotate=False,
                                         bucket=f"{GM_SESSION}-links")
        except TimeoutError:
            raise MapsError(f"no answer within {_secs(wait)}") from None
        except RequestException as e:
            raise MapsError(f"network error: {net.describe(e)}") from None
        except (net.Resting, net.Blocked, net.RateLimited, net.Rejected) as e:
            raise MapsError(f"{type(e).__name__.lower()}: {e}") from None
        location = resp.headers.get("location") or ""
        if resp.status_code in (301, 302, 303, 307, 308) and location:
            target = urljoin(url, location)
            if (urlsplit(target).hostname or "").lower() in SHORT_HOSTS:
                url = target
                continue
            return target
        if resp.status_code == 200:
            # maps.app.goo.gl answers an unknown link with a page of its own (2026-11-25)
            raise MapsError("the link leads nowhere: google answered http 200 without a redirect (an unknown or "
                            "expired link)")
        raise MapsError(f"the short link answered http {resp.status_code} without a target")
    raise MapsError("the short link went on redirecting between short-link hosts (three hops)")


async def _from_url(rt, text, what, lang, notes):
    """a google maps link given where a place belongs (`near`, a route's
    points): its coordinates, else the place it names, said in notes; the
    text as it is when it holds neither. a short link is followed first
    (its target is read, never fetched)."""
    url = _as_url(text)[:MAX_URL_CHARS]
    if (urlsplit(url).hostname or "").lower() in SHORT_HOSTS:
        try:
            url = await _expand_short(rt, url, lang)
        except MapsError as e:
            notes.append(f"{what}: the short link could not be followed ({e}); its text was used as given")
            return text
    _, ll, name, _ = parse_maps_url(url)
    if ll:
        notes.append(f"{what}: the link's coordinates {ll[0]:.6f},{ll[1]:.6f} used" + (f" ({name})" if name else ""))
        return f"{ll[0]:.6f},{ll[1]:.6f}"
    if name:
        notes.append(f"{what}: the place the link names ({name!r}) used")
        return name
    notes.append(f"{what}: a link that holds no coordinates and no place name; its text was used as given")
    return text


# popular times are out of a signed-out client's reach (2026-11-24): slot
# [84] is empty in the place json, in the search json and in the older
# tch=1 search the populartimes project used, for a busy restaurant too, and
# the real browser is shown a "limited view of google maps" without them.
# popular_times=True still tries the browser (20-60 s): google tests such
# limits by region and may lift it
LIMITED_VIEW = "limited view of Google Maps"
NO_POPULAR_TIMES = ("popular times: google leaves them out for a signed-out client (its json answers and the "
                    "browser's 'limited view', checked 2026-11-24); popular_times=true tries the browser anyway")


async def place_details(rt, name_or_url, lang="en", region=None, popular_times=False, fresh=False):
    """one place in full, as PlaceDetails: from a google maps url (place,
    search, ?cid= or short link), a place id (ChIJ..), a feature id
    (0x..:0x..) or a name ("Cafe Olimpico Montreal"). `popular_times`
    tries the place page in the real browser for them (up to a minute; see
    NO_POPULAR_TIMES). never raises, and answers within MAPS_DEADLINE_S."""
    return await _call(rt, _place_details(rt, name_or_url, lang, region, popular_times, fresh),
                       lambda error: PlaceDetails(query=_text(name_or_url)[:MAX_URL_CHARS], error=error),
                       f"place_details {_text(name_or_url)[:80]!r}")


NO_FEATURE_ID = "only ChIJ.. place ids encode the feature id google's keyless answers take"


async def _place_details(rt, name_or_url, lang, region, popular_times, fresh):
    notes = []
    text = _text(name_or_url).strip()
    if not text:
        return PlaceDetails(error="not looked up: give a place name or a google maps url")
    hl = _hl(lang)
    region = _region(rt, region, hl, notes)
    hl = _script_hl(hl, region)
    is_url = _looks_like_url(text)
    text = text[:MAX_URL_CHARS] if is_url else _clip(text, "the place", notes)
    key = _key("details", text, hl, region, bool(popular_times))
    if not fresh:
        hit = await _cache_get(rt, key, CACHE_DETAILS_S, PlaceDetails)
        if hit is not None:
            return hit
    fid, ll, name, pid = "", None, "", ""
    if is_url:
        url = _as_url(text)
        if (urlsplit(url).hostname or "").lower() in SHORT_HOSTS:
            try:
                url = await _expand_short(rt, url, hl)
            except MapsError as e:
                return PlaceDetails(query=text, notes=notes, error=f"the short link could not be followed: {e}")
            notes.append(f"the short link leads to {url[:160]}")
        if "/maps/dir/" in url:
            return PlaceDetails(query=text, notes=notes, error=(
                "this is a directions link, not one place: route takes its start and end"))
        fid, ll, name, pid = parse_maps_url(url)
        # a place id link ("?q=place_id:ChIJ..") is looked up by the feature
        # id it encodes: google's search finds nothing for it (2026-11-25)
        fid = fid or fid_from_place_id(pid)
        if not (fid or name):
            why = f"its place id encodes no feature id: {NO_FEATURE_ID}" if pid else "no feature id, place id or name in it"
            return PlaceDetails(query=text, notes=notes, error=(
                f"this url names no place google maps could look up ({why}); pass the place's name with its town"))
    elif _FID.fullmatch(text):
        fid = text.lower()
    elif _PLACE_ID.fullmatch(text):
        pid, fid = text, fid_from_place_id(text)
        if not fid:
            return PlaceDetails(query=text, notes=notes, error=(
                f"not looked up: {NO_FEATURE_ID}, and this one does not decode; pass the place's name with its town"))
    else:
        name = text
    info, errors = None, []
    if fid:
        try:
            info = await google_place(rt, fid, ll, hl, region)
        except MapsError as e:
            errors.append(str(e))
    if info is None and name:
        try:
            infos = await google_search_infos(rt, name, ll, 600, hl, region, notes)
            if infos:
                info = infos[0]
                if len(infos) > 1:
                    others = ", ".join(_str(_at(i, 11)) for i in infos[1:6])
                    notes.append(f"{len(infos)} places match {name!r}; the first is described "
                                 f"(others: {others}{', ...' if len(infos) > 6 else ''}); a maps url or a fuller "
                                 f"name picks another")
            else:
                errors.append(f"google maps found no place named {name!r}")
        except MapsError as e:
            errors.append(str(e))
    if info is None:
        if not name:
            return PlaceDetails(query=text, notes=notes, error="no details: " + "; ".join(errors or ["nothing to look up"]))
        return await _details_fallback(rt, text, name, hl, notes, errors)
    details = await asyncio.to_thread(details_from_info, info, text)
    if details is None:
        return PlaceDetails(query=text, notes=notes, error="google's place answer holds no name: the layout moved")
    notes = [*details.notes, *notes]
    details = details.model_copy(update={"as_of": _now_iso()})
    if popular_times:
        details = await _with_popular_times(rt, details, notes)
    else:
        notes.append(NO_POPULAR_TIMES)
    if errors:
        notes.append("before this answer: " + "; ".join(errors))
    if not details.reviews_sample:
        notes.append("no review texts in google's answer for this place")
    details = details.model_copy(update={"notes": notes})
    await _cache_put(rt, key, details, CACHE_DEGRADED_S if errors else CACHE_DETAILS_S)
    return details


async def _with_popular_times(rt, details, notes):
    """popular times off the place page in the real browser (hl=en, the
    labels read here are english), or a note why there are none."""
    target = google_place_url(details.name, details.address, details.place_id if details.place_id.startswith("ChI") else "")
    try:
        html, _ = await _rendered_html(rt, target + "&hl=en", "en")
    except MapsError as e:
        notes.append(f"popular times: {e}")
        return details
    table, now = await asyncio.to_thread(parse_popular_times, html)
    if not table:
        if LIMITED_VIEW in html:
            notes.append("popular times: google showed the browser its 'limited view of google maps' "
                         "(signed out), which leaves them out")
        else:
            notes.append("popular times: the rendered place page shows none (google shows them for busy places only)")
        return details
    notes.append("popular times from the place page google rendered in the real browser: 0-100 for each hour "
                 "(index = hour of day, local time), relative to the place's busiest hour")
    return details.model_copy(update={"popular_times": table, "popular_now": now})


async def _details_fallback(rt, text, name, lang, notes, errors):
    """openstreetmap's description of a place google did not answer for."""
    try:
        found = [f for f in await _nominatim(rt, name, lang, limit=3, details=True) if isinstance(f, dict)]
    except MapsError as e:
        return PlaceDetails(query=text, notes=notes, error="no details: " + "; ".join([*errors, str(e)]))
    if not found:
        return PlaceDetails(query=text, notes=notes, error="no details: " + "; ".join([*errors, f"nominatim: no place named {name!r}"]))
    p = place_from_nominatim(found[0])
    if len(found) > 1:
        others = "; ".join(_short_name(_s(f.get("display_name")), 3) for f in found[1:])
        notes.append(f"nominatim knows {len(found)} places of this name; the first is described (others: {others})")
    notes.append("from openstreetmap (nominatim): no ratings, reviews or popular times there")
    if errors:
        notes.append("before this answer: " + "; ".join(errors))
    return PlaceDetails(**p.model_dump(), query=text, notes=notes, as_of=_now_iso(),
                        hours_by_day=[p.hours] if p.hours else [])


# -- routing: osrm and transitous ---------------------------------------------------------------

_TURN = {"uturn": "make a u-turn", "sharp right": "turn sharp right", "right": "turn right",
         "slight right": "bear right", "straight": "go straight", "slight left": "bear left",
         "left": "turn left", "sharp left": "turn sharp left"}


def osrm_step_text(step):
    """one osrm step as a short english line with its length."""
    step = _dict(step)
    m = _dict(step.get("maneuver"))
    kind, mod = _s(m.get("type")), _s(m.get("modifier"))
    road = _s(step.get("name")) or _s(step.get("ref"))
    onto = f" onto {road}" if road else ""
    if kind == "depart":
        text = f"start{(' on ' + road) if road else ''}"
    elif kind == "arrive":
        text = "arrive" + (f", destination on the {mod}" if mod in ("left", "right") else "")
    elif kind in ("roundabout", "rotary", "roundabout turn"):
        exit_no = m.get("exit")
        text = f"at the roundabout take exit {exit_no}{onto}" if exit_no else f"go through the roundabout{onto}"
    elif kind in ("exit roundabout", "exit rotary"):
        text = f"leave the roundabout{onto}"
    elif kind == "merge":
        text = f"merge{(' ' + mod) if mod else ''}{onto}"
    elif kind == "on ramp":
        text = f"take the ramp{(' ' + mod) if mod else ''}{onto}"
    elif kind == "off ramp":
        text = f"take the exit{(' ' + mod) if mod else ''}{onto}"
    elif kind == "fork":
        text = f"keep {mod or 'ahead'} at the fork{onto}"
    elif kind == "end of road":
        text = f"at the end of the road {_TURN.get(mod, 'turn')}{onto}"
    elif kind in ("new name", "continue"):
        # "continue uturn onto 청파로" came from seoul (2026-11-25)
        text = f"make a u-turn{onto}" if mod == "uturn" else \
            f"continue{(' ' + mod) if mod and mod != 'straight' else ''}{onto}"
    else:
        text = f"{_TURN.get(mod, 'turn')}{onto}"
    dist = _num(step.get("distance"))
    return f"{text} ({_dist_text(dist)})" if dist is not None and dist >= 1 and kind != "arrive" else text


def snap_check(waypoints, names, source, mode):
    """notes for the points an osrm router moved to its nearest road (past
    SNAP_NOTE_M); MapsError for one it moved past SNAP_MAX_M: the router
    has no road there, and its route goes somewhere else. "new york" was
    snapped to a coast near lisbon, 5,535 km away, and the 2,149 km drive
    to there came back as london -> new york (2026-11-25)."""
    notes = []
    for i, w in enumerate(_list(waypoints)):
        d = _num(_dict(w).get("distance"))
        if d is None or d <= SNAP_NOTE_M:
            continue
        label = repr(names[i]) if i < len(names) else f"point {i + 1}"
        if d > SNAP_MAX_M:
            raise MapsError(f"{source}: no road near {label}: the nearest it can route to is {_dist_text(d)} away, "
                            f"so it has no {mode} route there")
        notes.append(f"{source}: {label} is {_dist_text(d)} from the nearest road it knows; the route uses that road")
    return notes


def parse_osrm(found, mode, source, names=()):
    """RouteOptions out of an osrm route answer; MapsError for its errors
    and for a point it could not reach (snap_check). `names` are the
    points in order, for the notes."""
    if not isinstance(found, dict):
        raise MapsError(f"{source}: an answer that is no object")
    if found.get("code") != "Ok":
        raise MapsError(f"{source}: {_s(found.get('code')) or 'no code'}: {_s(found.get('message'))}".strip())
    snapped = snap_check(found.get("waypoints"), list(names), source, mode)
    out = []
    for r in _list(found.get("routes")):
        if not isinstance(r, dict):
            continue
        steps, roads = [], []
        for leg in _list(r.get("legs")):
            if not isinstance(leg, dict):
                continue
            if _s(leg.get("summary")):
                roads.append(_s(leg.get("summary")))
            for st in _list(leg.get("steps")):
                steps.append(osrm_step_text(st))
        notes = list(snapped)
        if len(steps) > MAX_STEPS:
            notes.append(f"{len(steps)} steps, the first {MAX_STEPS - 1} and the arrival shown")
            steps = steps[:MAX_STEPS - 1] + steps[-1:]
        meters, secs = _num(r.get("distance")), _num(r.get("duration"))
        if meters is None and secs is None:
            continue  # a route without figures is none
        out.append(RouteOption(source=f"openstreetmap ({source})", mode=mode, distance_km=_km(meters),
                               duration_min=_minutes(secs), duration_text=_dur_text(secs),
                               summary=f"via {'; '.join(roads)}" if roads else "", steps=steps, notes=notes))
    if not out:
        raise MapsError(f"{source}: no route")
    return out


async def osrm_route(rt, spots, mode, notes):
    """openstreetmap routes between the spots (in order) for driving,
    walking or cycling, the routers of OSRM[mode] in turn."""
    coords = ";".join(f"{s.lon:.6f},{s.lat:.6f}" for s in spots)
    names = [s.query for s in spots]
    why = []
    for service, base, label in OSRM[mode]:
        params = {"overview": "false", "steps": "true", "alternatives": "true" if len(spots) == 2 else "false"}
        try:
            found = await _open_get(rt, service, base + coords, params, "en")
            return parse_osrm(found, mode, label, names)
        except MapsError as e:
            why.append(str(e))
    raise MapsError("openstreetmap routing: " + "; ".join(why))


def _local_time(iso, tz):
    """an iso utc time as local HH:MM in `tz` (the stop's zone), with the
    date when it is not today there; the utc time when the zone is unknown."""
    if not isinstance(iso, str):
        return ""
    tz = tz if isinstance(tz, str) else ""
    try:
        moment = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return iso
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    try:
        zone = ZoneInfo(tz) if tz else None
    except Exception:  # noqa: BLE001 - no tz database or an unknown zone: utc, said so
        zone = None
    if zone is None:
        return moment.strftime("%Y-%m-%d %H:%M UTC")
    local = moment.astimezone(zone)
    today = datetime.now(zone).date()
    return local.strftime("%H:%M") if local.date() == today else local.strftime("%Y-%m-%d %H:%M")


# motis' modes as a rider says them (ODM is its on-demand service: a city's
# night bus came as one, 2026-11-24)
VEHICLES = {"BUS": "bus", "COACH": "coach", "TRAM": "tram", "SUBWAY": "subway", "METRO": "subway",
            "RAIL": "train", "REGIONAL_RAIL": "train", "REGIONAL_FAST_RAIL": "train", "HIGHSPEED_RAIL": "train",
            "LONG_DISTANCE": "train", "NIGHT_RAIL": "night train", "SUBURBAN": "s-bahn", "FERRY": "ferry",
            "AIRPLANE": "flight", "ODM": "on-demand bus", "FUNICULAR": "funicular", "AERIAL_LIFT": "cable car",
            "CABLE_CAR": "cable car", "AREAL_LIFT": "cable car"}


def parse_transitous(found):
    """RouteOptions out of a transitous (motis) plan answer."""
    if not isinstance(found, dict):
        raise MapsError("transitous: an answer that is no object")
    out = []
    for it in _list(found.get("itineraries")):
        if not isinstance(it, dict):
            continue
        legs, steps, rides = [leg for leg in _list(it.get("legs")) if isinstance(leg, dict)], [], []
        for leg in legs:
            mode = _s(leg.get("mode")).upper()
            frm, to = _dict(leg.get("from")), _dict(leg.get("to"))
            dep = _local_time(leg.get("startTime"), frm.get("tz"))
            arr = _local_time(leg.get("endTime"), to.get("tz"))
            to_name = _s(to.get("name")) if _s(to.get("name")) not in ("END", "") else "the destination"
            if mode == "WALK":
                steps.append(f"walk {_dur_text(_num(leg.get('duration')))} ({_dist_text(_num(leg.get('distance')))}) "
                             f"to {to_name}")
                continue
            line = _s(leg.get("routeShortName")) or _s(leg.get("displayName")) or _s(leg.get("tripShortName"))
            head = f" towards {_s(leg.get('headsign'))}" if _s(leg.get("headsign")) else ""
            vehicle = VEHICLES.get(mode, mode.lower().replace("_", " "))
            steps.append(f"{vehicle} {line}{head}: {dep} {_s(frm.get('name'))} -> {arr} {to_name}".replace("  ", " "))
            rides.append(f"{vehicle} {line}".strip())
        if not legs:
            continue
        first, last = legs[0], legs[-1]
        transfers = _num(it.get("transfers"))
        notes = [f"{int(transfers)} transfer{'s' if transfers > 1 else ''}"] if transfers else []
        if len(steps) > MAX_STEPS:
            notes.append(f"{len(steps)} steps, the first {MAX_STEPS - 1} and the last shown")
            steps = steps[:MAX_STEPS - 1] + steps[-1:]
        secs = _num(it.get("duration"))
        out.append(RouteOption(
            source="transitous (open timetables)", mode="transit", duration_min=_minutes(secs),
            duration_text=_dur_text(secs), summary=", ".join(rides) or "walk only",
            departure=_local_time(first.get("startTime"), _dict(first.get("from")).get("tz")),
            arrival=_local_time(last.get("endTime"), _dict(last.get("to")).get("tz")),
            steps=steps, notes=notes))
    return out


async def transitous_route(rt, origin, destination):
    params = {"fromPlace": f"{origin.lat:.6f},{origin.lon:.6f}", "toPlace": f"{destination.lat:.6f},{destination.lon:.6f}"}
    found = await _open_get(rt, "transitous", TRANSITOUS, params, "en")
    options = parse_transitous(found)
    if not options:
        raise MapsError("transitous: no itinerary between these points (no timetable covers them, or no "
                        "connection at this time)")
    return options


# -- route -----------------------------------------------------------------------------------------

def _mode(mode):
    return MODES.get((_text(mode) or "driving").strip().lower(), "")


async def route(rt, origin, destination, mode="driving", lang="en", via=None, region=None, fresh=False):
    """a route as RouteReply: google maps' own routes and every mode's
    duration (one json request), openstreetmap's routers for driving,
    walking and cycling, transitous for public transport. origin,
    destination and each `via` take a place name, an address, "lat,lon" or
    a google maps link. never raises, and answers within MAPS_DEADLINE_S."""
    return await _call(rt, _route(rt, origin, destination, mode, lang, via, region, fresh),
                       lambda error: RouteReply(mode=_text(mode)[:40], error=error),
                       f"route {_text(origin)[:60]!r} -> {_text(destination)[:60]!r}")


async def _route(rt, origin, destination, mode, lang, via, region, fresh):
    notes = []
    origin, destination = _text(origin).strip(), _text(destination).strip()
    wanted = _mode(mode)
    if not origin or not destination:
        return RouteReply(mode=wanted or _text(mode)[:40], error="not routed: origin and destination are both needed")
    if not wanted:
        return RouteReply(mode=_text(mode)[:40], error=(
            f"not routed: mode {_text(mode)[:40]!r} is not one of driving, walking, cycling, transit"))
    hl = _hl(lang)
    region = _region(rt, region, hl, notes)
    hl = _script_hl(hl, region)
    # one string is one stop, not its letters (via="Laval" was routed through
    # "L", "a", "v", "a", "l" before, review 2026-11-25)
    stops = _cap(_texts(via, "via points", notes), MAX_VIA, "via points", notes)
    texts = []
    for what, t in (("origin", origin), *((f"via point {i + 1}", s) for i, s in enumerate(stops)),
                    ("destination", destination)):
        if _looks_like_url(t):
            t = await _from_url(rt, t, what, hl, notes)
        texts.append(_clip(t, what, notes))
    origin, stops, destination = texts[0], texts[1:-1], texts[-1]
    url = google_directions_url(origin, destination, wanted, stops)
    ttl = CACHE_TRANSIT_S if wanted == "transit" else CACHE_ROUTE_S
    key = _key("route", wanted, hl, region, texts)
    if not fresh:
        hit = await _cache_get(rt, key, ttl, RouteReply)
        if hit is not None:
            return hit

    errors = []
    g_points, g_chosen, by_mode, g_routes = [], "", {}, []
    try:
        (g_points, g_chosen, by_mode, g_routes), tried = await google_directions(rt, texts, hl, region, wanted)
        if tried:
            notes.append(f"google maps answered after: {'; '.join(tried)}")
    except MapsError as e:
        errors.append(str(e))

    # the points: google's resolution when it gave one for each, else geocoded
    spots = []
    if len(g_points) == len(texts) and all(lat is not None and lon is not None for _, lat, lon in g_points):
        spots = [Spot(t, name or t, lat, lon, "google maps") for t, (name, lat, lon) in zip(texts, g_points)]
    else:
        for t in texts:
            spots.append(await geocode(rt, t, hl, notes, region))
    points = [s.point() if s else RoutePoint(query=t) for s, t in zip(spots, texts)]
    reply = RouteReply(mode=wanted, origin=points[0], destination=points[-1], via=points[1:-1], by_mode=by_mode,
                       google_maps_url=url)

    mine = [r for r in g_routes if r.mode == wanted]
    if g_routes and not mine:
        notes.append(f"google maps chose {g_chosen or g_routes[0].mode} for this trip and sent only those routes; "
                     f"its {wanted} time is in by_mode" + (f" ({by_mode[wanted]})" if wanted in by_mode else
                                                           " (not listed: google offers no such route here)"))
    elif not g_routes and not errors:
        unresolved = [t for t, (_, lat, lon) in zip(texts, g_points) if lat is None or lon is None] if g_points else texts
        notes.append("google maps answered without a route" + (
            f"; it could not place {', '.join(repr(t) for t in unresolved)}" if unresolved else ""))
    open_routes = []
    if all(spots):
        try:
            if wanted == "transit":
                if stops:
                    notes.append("transitous routes origin to destination only; the via points were not used for transit")
                open_routes = await transitous_route(rt, spots[0], spots[-1])
            else:
                open_routes = await osrm_route(rt, spots, wanted, notes)
        except MapsError as e:
            errors.append(str(e))
    else:
        errors.append("openstreetmap routing skipped: not every point could be located")

    best = mine or open_routes
    if not best:
        reason = "; ".join(errors) or "no source had a route"
        if wanted == "transit" and "transit" in by_mode:
            notes.append(f"google maps puts transit at {by_mode['transit']}; open google_maps_url for its lines and times")
        return reply.model_copy(update={"notes": notes, "error": f"no {wanted} route computed: {reason}"})
    primary, rest = best[0], best[1:]
    alternatives = rest[:MAX_ALTERNATIVES - 1]
    other = open_routes if mine else []
    if other:
        alternatives.append(other[0])  # the open-data figures beside google's, as a cross-check
        if len(other) > 1:
            notes.append(f"{other[0].source} had {len(other)} routes; its first is in alternatives as a cross-check "
                         f"of google's")
    if len(rest) > MAX_ALTERNATIVES - 1:
        notes.append(f"{len(best)} routes from {primary.source}; {MAX_ALTERNATIVES - 1} alternatives kept")
    if wanted == "transit" and primary.source.startswith("transitous"):
        notes.append("transit itineraries are for departures from now on (the time of this call), local times")
    if wanted == "transit" and "transit" in by_mode and not mine:
        notes.append(f"google maps puts transit at {by_mode['transit']} right now")
    if errors:
        notes.append("did not answer: " + "; ".join(errors))
    reply = reply.model_copy(update={
        "distance_km": primary.distance_km, "duration_min": primary.duration_min,
        "duration_text": primary.duration_text, "traffic": primary.traffic, "summary": primary.summary,
        "departure": primary.departure, "arrival": primary.arrival, "steps": primary.steps,
        "source": primary.source, "alternatives": alternatives,
        "notes": [*notes, *primary.notes]})
    # a route put together after a source failed is kept briefly
    await _cache_put(rt, key, reply, min(ttl, CACHE_DEGRADED_S) if errors else ttl)
    return reply


# -- distance matrix ------------------------------------------------------------------------------

async def distance_matrix(rt, origins, destinations, mode="driving", lang="en", fresh=False):
    """distance and duration from every origin to every destination, as a
    MatrixReply: osrm's table service (driving: router.project-osrm.org,
    walking and cycling: routing.openstreetmap.de), transitous pair by pair
    for transit. at most MATRIX_MAX_SIDE points a side (MATRIX_MAX_TRANSIT
    cells for transit); what was cut is said. never raises, and answers
    within MAPS_DEADLINE_S: points and pairs the time did not reach are named."""
    return await _call(rt, _matrix(rt, origins, destinations, mode, lang, fresh),
                       lambda error: MatrixReply(mode=_text(mode)[:40], error=error), "distance_matrix")


OUT_OF_TIME = "not computed: the call's time was used up"


async def _locate_all(rt, texts, lang, notes, what):
    """each text geocoded in turn; once the call's time runs out the rest
    stay unlocated, with one note."""
    spots = []
    for k, t in enumerate(texts):
        left = _left()
        if left is not None and left < MIN_STEP_S:
            notes.append(f"{len(texts) - k} {what} not located: the call's time was used up")
            return spots + [None] * (len(texts) - k)
        spots.append(await geocode(rt, t, lang, notes))
    return spots


async def _matrix(rt, origins, destinations, mode, lang, fresh):
    notes = []
    wanted = _mode(mode)
    if not wanted:
        return MatrixReply(mode=_text(mode)[:40], error=(
            f"not computed: mode {_text(mode)[:40]!r} is not one of driving, walking, cycling, transit"))
    hl = _hl(lang)
    # one string is one point, not its letters (review 2026-11-25)
    origins = _cap(_texts(origins, "origins", notes), MATRIX_MAX_SIDE, "origins", notes)
    destinations = _cap(_texts(destinations, "destinations", notes), MATRIX_MAX_SIDE, "destinations", notes)
    if not origins or not destinations:
        return MatrixReply(mode=wanted, notes=notes, error="not computed: at least one origin and one destination are needed")
    sides = []
    for what, items in (("origin", origins), ("destination", destinations)):
        side = []
        for k, t in enumerate(items):
            if _looks_like_url(t):
                t = await _from_url(rt, t, f"{what} {k + 1}", hl, notes)
            side.append(_clip(t, f"{what} {k + 1}", notes))
        sides.append(side)
    origins, destinations = sides
    ttl = CACHE_TRANSIT_S if wanted == "transit" else CACHE_ROUTE_S
    key = _key("matrix", wanted, hl, origins, destinations)
    if not fresh:
        hit = await _cache_get(rt, key, ttl, MatrixReply)
        if hit is not None:
            return hit
    o_spots = await _locate_all(rt, origins, hl, notes, "origins")
    d_spots = await _locate_all(rt, destinations, hl, notes, "destinations")
    reply = MatrixReply(mode=wanted, origins=[s.point() if s else RoutePoint(query=t) for s, t in zip(o_spots, origins)],
                        destinations=[s.point() if s else RoutePoint(query=t) for s, t in zip(d_spots, destinations)])
    rows = [MatrixRow(origin=o, cells=[MatrixCell(destination=d, note="not located") for d in destinations]) for o in origins]
    oi = [i for i, s in enumerate(o_spots) if s]
    di = [j for j, s in enumerate(d_spots) if s]
    if not oi or not di:
        return reply.model_copy(update={"rows": rows, "notes": notes, "error": "not computed: no origin or no destination could be located"})
    # a point not located (a geocoder's hiccup as much as a typo) makes the
    # answer one to keep briefly: it was cached the hour before (review 2026-11-25)
    complete = len(oi) == len(origins) and len(di) == len(destinations)
    if wanted == "transit":
        source = "transitous (open timetables), one plan per pair"
        pairs = [(i, j) for i in oi for j in di]
        if len(pairs) > MATRIX_MAX_TRANSIT:
            notes.append(f"{len(pairs)} origin-destination pairs; transit plans one by one, the first {MATRIX_MAX_TRANSIT} computed")
            for i, j in pairs[MATRIX_MAX_TRANSIT:]:
                rows[i].cells[j].note = "not computed (the transit cap)"
            pairs = pairs[:MATRIX_MAX_TRANSIT]
        for k, (i, j) in enumerate(pairs):
            left = _left()
            if left is not None and left < MIN_STEP_S:
                for i2, j2 in pairs[k:]:
                    rows[i2].cells[j2].note = OUT_OF_TIME
                notes.append(f"{len(pairs) - k} pairs {OUT_OF_TIME}")
                complete = False
                break
            try:
                best = (await transitous_route(rt, o_spots[i], d_spots[j]))[0]
                rows[i].cells[j] = MatrixCell(destination=destinations[j], duration_min=best.duration_min,
                                              note=f"{best.summary}, departs {best.departure}")
            except MapsError as e:
                rows[i].cells[j] = MatrixCell(destination=destinations[j], note=str(e)[:200])
                complete = False
        notes.append("transit durations are for the next departures from now")
        reply = reply.model_copy(update={"rows": rows, "source": source, "notes": notes})
        await _cache_put(rt, key, reply, ttl if complete else min(ttl, CACHE_DEGRADED_S))
        return reply
    coords = [o_spots[i] for i in oi] + [d_spots[j] for j in di]
    joined = ";".join(f"{s.lon:.6f},{s.lat:.6f}" for s in coords)
    params = {"annotations": "duration,distance", "sources": ";".join(str(k) for k in range(len(oi))),
              "destinations": ";".join(str(len(oi) + k) for k in range(len(di)))}
    why, found, label = [], None, ""
    for service, base, label in OSRM[wanted]:
        try:
            found = await _open_get(rt, service, base.replace("/route/", "/table/") + joined, params, "en")
            if isinstance(found, dict) and found.get("code") == "Ok":
                break
            got = _dict(found)
            why.append(f"{label}: {_s(got.get('code')) or 'no object'} {_s(got.get('message'))}".strip())
            found = None
        except MapsError as e:
            why.append(str(e))
    if found is None:
        error = "no table: " + "; ".join(why)
        # the located cells said "not located" after every router failed (review 2026-11-25)
        for i in oi:
            for j in di:
                rows[i].cells[j].note = error[:200]
        return reply.model_copy(update={"rows": rows, "notes": notes, "error": error})
    # a point the router moved past SNAP_MAX_M to reach a road has no
    # figures: they would be those of somewhere else (see snap_check)
    far = {}
    for side, idx, names in (("sources", oi, origins), ("destinations", di, destinations)):
        for k, w in enumerate(_list(found.get(side))):
            d = _num(_dict(w).get("distance"))
            if d is not None and d > SNAP_MAX_M and k < len(idx):
                far[(side, k)] = f"{label} has no road near {names[idx[k]]!r} (its nearest is {_dist_text(d)} away)"
    durations, distances = _list(found.get("durations")), _list(found.get("distances"))
    for a, i in enumerate(oi):
        for b, j in enumerate(di):
            secs, meters = _num(_at(durations, a, b)), _num(_at(distances, a, b))
            snag = far.get(("sources", a)) or far.get(("destinations", b))
            if snag:
                rows[i].cells[j] = MatrixCell(destination=destinations[j], note=f"no figures: {snag}")
                continue
            cell = MatrixCell(destination=destinations[j], distance_km=_km(meters), duration_min=_minutes(secs))
            if secs is None and meters is None:
                cell.note = "no route between these points (the router found none)"
            rows[i].cells[j] = cell
    if far:
        notes.append("; ".join(sorted(set(far.values()))))
    reply = reply.model_copy(update={"rows": rows, "source": f"openstreetmap ({label})", "notes": notes})
    await _cache_put(rt, key, reply, ttl if complete else min(ttl, CACHE_DEGRADED_S))
    return reply
