"""crates.io: its api for a crate's facts and readme."""

import re
from urllib.parse import urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import net
from ..text import visible_text
from .common import ApiError, _json, _may_pass, _text, api_page


# a crate, at a version or not, and its tabs (/versions, /dependencies),
# which are read as the crate: a tab name is no version
_CRATE = re.compile(r"^/crates/([A-Za-z0-9_-]+)(?:/(\d[^/]*))?(?:/[a-z_]+)?/?$")


async def crates_page(rt, url, lang):
    """a crate's facts and readme through crates.io's api."""
    name, version = _CRATE.match(urlsplit(url).path).groups()
    api = f"https://crates.io/api/v1/crates/{name}"
    crate = (await _json(rt, api, {"include": "default_version"})).get("crate") or {}
    version = version or crate.get("default_version") or crate.get("max_version") or ""
    facts = [crate.get("description") or "", f"v{version}" if version else "",
             f"{crate.get('downloads') or 0:,} downloads", crate.get("repository") or "",
             f"updated {(crate.get('updated_at') or '')[:10]}"]
    try:
        # asked for json, the readme endpoint answers with where the
        # rendered readme lives
        # no headers: the custom user agent they held went on 2026-11-24 and
        # left an undefined name here, a NameError on every crate's readme
        where = (await _json(rt, f"{api}/{version}/readme", spaced=False)).get("url")
        if not where:
            raise ApiError("the readme answer names no url")
        readme = visible_text(await _text(rt, where, spaced=False))
        note, partial = "the crate's facts and readme, read through crates.io's api", False
    except ApiError as e:
        readme, note, partial = "", f"the crate's facts through crates.io's api; no readme ({e})", _may_pass(e)
    except RequestException as e:
        readme, note, partial = "", f"the crate's facts through crates.io's api; the readme could not be read ({net.describe(e)})", True
    return api_page(url, api, " · ".join(" ".join(f.split()) for f in facts if f) + ("\n\n" + readme if readme else ""),
                    [note], title=f"{name} {version}".strip(), sitename="crates.io",
                    date=(crate.get("updated_at") or "")[:10], partial=partial)
