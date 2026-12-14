"""vimeo videos through api.vimeo.com's search, with the anonymous token
vimeo's own pages use: vimeo.com/_next/viewer hands every visitor a jwt
(no login), which the api takes as "Authorization: jwt <token>"; without it
the api answered 401, and vimeo.com/search is a cloudflare captcha
(2026-12-05). the viewer is asked with the cookies the real browser earned
on vimeo.com. the token is kept until shortly before the expiry it carries.
title, uploader, length, plays, likes and upload date. no `time` filter."""

import base64
import json
import time

from .. import net
from .common import ParseError, answer_shape, api_json, browser_session_get, clock, decode_json, hits_of, iso_day, plain

NAME = "vimeo"
HOME = "https://vimeo.com/"
VIEWER = "https://vimeo.com/_next/viewer"
API = "https://api.vimeo.com/search"
FIELDS = ("clip.name,clip.link,clip.duration,clip.created_time,clip.user.name,clip.description,"
          "clip.metadata.connections.likes.total,clip.stats.plays")
# a token is not used this close to its expiry, seconds
EXPIRY_MARGIN_S = 60

# when vimeo walls this machine off (cloudflare's challenge stood for the
# real browser too, 2026-12-05): its videos through web engines with
# site:vimeo.com instead
FALLBACK_LACKS = "length, plays and likes"


def fallback_domain(region):
    return "vimeo.com"


# this process's token: (jwt, the unix time it expires)
_token = {"jwt": "", "exp": 0.0}


def expiry(jwt):
    """the exp claim of a jwt, 0 when it carries none."""
    try:
        payload = jwt.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims.get("exp") or 0)
    except (IndexError, ValueError, TypeError, AttributeError):
        return 0.0


async def token(http, lang, query):
    if _token["jwt"] and _token["exp"] - EXPIRY_MARGIN_S > time.time():
        return _token["jwt"]
    # through the cookies the real browser earns on vimeo.com: asked plainly, the viewer answered one
    # session with its jwt and the next minutes with cloudflare's challenge, under every profile (2026-12-05)
    resp = await browser_session_get(http, NAME, HOME, VIEWER, lang=lang, cookie="vuid", wall=_wall, referer=HOME)
    net.classify(resp, query, markers=False)
    jwt = decode_json(resp, query).get("jwt")
    if not isinstance(jwt, str) or jwt.count(".") != 2:
        raise ParseError("vimeo: the viewer answer holds no jwt")
    # a token without an exp claim is used for this search alone
    _token.update(jwt=jwt, exp=expiry(jwt))
    return jwt


def _wall(resp):
    """cloudflare's challenge in place of the viewer's json, else None."""
    ctype = resp.headers.get("content-type") or ""
    return None if resp.status_code == 200 and "json" in ctype else f"http {resp.status_code} ({ctype or 'no type'})"


def parse(data):
    with answer_shape():
        return hits_of(NAME, data["data"], to_hit)


def to_hit(item):
    clip = item.get("clip") or {}
    link = clip.get("link")
    if not clip.get("name") or not isinstance(link, str) or not link.startswith(HOME):
        return None
    likes = (((clip.get("metadata") or {}).get("connections") or {}).get("likes") or {}).get("total")
    plays = (clip.get("stats") or {}).get("plays")
    facts = [(clip.get("user") or {}).get("name") or "", iso_day(clip.get("created_time")), clock(clip.get("duration")),
             f"{plays:,} plays" if isinstance(plays, int) else "", f"{likes:,} likes" if isinstance(likes, int) else "",
             " ".join(plain(clip.get("description") or "").split())[:200]]
    return {"title": clip["name"], "url": link, "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n, params=None):
    jwt = await token(http, lang, query)
    headers = {"Authorization": f"jwt {jwt}", "Accept": "application/vnd.vimeo.*+json;version=3.4.10",
               "Origin": "https://vimeo.com"}
    q = {"query": query, "filter_type": "clip", "per_page": min(max(n, 10), 50), "page": 1, "fields": FIELDS}
    try:
        data = await api_json(http, NAME, API, query, lang=lang, params=q, headers=headers, spaced=False)
    except net.Blocked:
        # a token the api no longer takes (401): the next search fetches a new one
        _token.update(jwt="", exp=0.0)
        raise
    return parse(data)[:n]
