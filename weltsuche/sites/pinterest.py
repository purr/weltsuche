"""pinterest: its widget api and the pin page's own title and description."""

import asyncio
import re
from urllib.parse import urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import net
from .common import ApiError, _html, _json, _line, _meta, _n, api_page


_PIN = re.compile(r"^/pin/(?:[^/]*--)?(\d{6,})/?")


def _pinterest(url):
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return re.search(r"(^|\.)pinterest\.(?:com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})$", host) is not None \
        and _PIN.match(parts.path) is not None


async def pinterest_pin(rt, url, lang):
    """a pin through pinterest's widget api (what its embeds load: board,
    pinner, saves, the link) and the pin page's own title and description
    (the widget api leaves both empty for an uploaded image)."""
    pin = _PIN.match(urlsplit(url).path).group(1)
    api = "https://widgets.pinterest.com/v3/pidgets/pins/info/"
    data = await _json(rt, api, {"pin_ids": pin})
    items = [d for d in data.get("data") or [] if isinstance(d, dict)]
    if not items:
        raise ApiError(f"no pin {pin} in the answer", 404)
    p = items[0]
    title = _line(p.get("title") or p.get("grid_title") or ((p.get("rich_metadata") or {}).get("title")))
    description = _line(p.get("description") or ((p.get("rich_metadata") or {}).get("description")))
    notes = ["read through pinterest's widget api"]
    if not title or not description:
        try:
            status, final, html = await _html(rt, f"https://www.pinterest.com/pin/{pin}/", lang)
            if status == 200:
                title = title or await asyncio.to_thread(_meta, html, "og:title")
                description = description or await asyncio.to_thread(_meta, html, "og:description", "description")
                notes.append("the title and description from the pin's page")
            else:
                notes.append(f"the pin's page answered http {status}; no title or description")
        except RequestException as e:
            notes.append(f"the pin's page could not be read for its title ({net.describe(e)})")
    pinner = p.get("native_creator") or p.get("pinner") or {}
    board = p.get("board") or {}
    lines = [title or "(a pin without a title)", description,
             " · ".join(f for f in (f"by {pinner.get('full_name')}" if pinner.get("full_name") else "",
                                    f"board {board.get('name')}" if board.get("name") else "",
                                    f"{_n(p.get('repin_count'))} saves" if p.get("repin_count") is not None else "") if f)]
    if p.get("link"):
        lines.append(f"links to: {p['link']}")
    elif p.get("domain"):
        lines.append(f"source: {p['domain']}")
    if board.get("url"):
        lines.append(f"board: https://www.pinterest.com{board['url']}")
    return api_page(url, f"{api}?pin_ids={pin}", "\n".join(line for line in lines if line), notes,
                    title=title, author=pinner.get("full_name", ""), sitename="pinterest")
