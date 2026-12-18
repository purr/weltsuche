"""One JSON request to an explicitly configured SearXNG on IPv4 loopback."""

import asyncio
import json
import math
import re
from urllib.parse import urlsplit

from curl_cffi import CurlOpt
from curl_cffi.curl import CURL_WRITEFUNC_ERROR
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException, Timeout
from pydantic import PrivateAttr

from . import net
from .engines.common import clean_hits, plain
from .models import MAX_RESULTS_CAP, URL_MAX_CHARS, EngineStatus, Hit

NAME = "searxng_local"
PARAMS = {"time": ("day", "week", "month", "year")}
MAX_BYTES = 1_000_000
# the browser profile of config.example's IMPERSONATE: this request gets no config
BROWSER = "chrome"
_SAFE = {"off": "0", "moderate": "1", "strict": "2"}


def bucket(port):
    return f"{NAME}:{port}"


class _Status(EngineStatus):
    _wait: int | None = PrivateAttr(default=None)
    _limited: bool = PrivateAttr(default=False)


def rate_limited(status):
    return isinstance(status, _Status) and status._limited


def retry_after(status: EngineStatus) -> int | None:
    """Seconds for the shared breaker, independent of any text from the instance."""
    return status._wait if isinstance(status, _Status) else None


def _failure(reason, wait=None, *, limited=False):
    status = _Status(engine=NAME, ok=False, count=0, note=reason)
    status._wait = wait
    status._limited = limited
    return [], status


def _http_error(response):
    code = response.status_code
    reason = f"http {code}"
    wait = None
    if code in (429, 503):
        try:
            wait = net.retry_after_s(response.headers.get("retry-after"))
        except (OverflowError, OSError):
            wait = None
        if code == 429 and wait is None:
            wait = 60
        if wait is not None:
            wait = min(86400, max(1, wait))
            reason += f", retry after {wait}s"
    return _failure(reason, wait, limited=code == 429)


def _public_link(url):
    """Reject malformed or local destinations without performing DNS lookups.
    Fetch still resolves and vets every address separately before reading."""
    if not isinstance(url, str) or not url or len(url) > URL_MAX_CHARS or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return None
    try:
        url.encode("utf-8")
        parts = urlsplit(net.ascii_host(url))
        host = (parts.hostname or "").rstrip(".")
        if (parts.scheme not in ("http", "https") or not host or parts.username is not None
                or parts.port == 0 or parts.netloc.endswith(":") or net.holds_onion(url)):
            return None
        from .fetch import _holds_secret
        if _holds_secret(url):
            return None
        number = host if ":" in host else net.numeric_host(host)
        if number:
            net.vet_ip(url, number)
        elif net.local_name(host) or any(not label or len(label) > 63 for label in host.split(".")):
            return None
    except (ValueError, net.UnsafeUrl):
        return None
    return parts.scheme + url[len(parts.scheme):]


def _invalid_constant(value):
    raise ValueError("nonfinite JSON value")


def _text(value):
    return plain(value[:4096].encode("utf-8", "replace").decode()) if isinstance(value, str) else ""


def _parse(body, n):
    data = json.loads(body.decode("utf-8"), parse_constant=_invalid_constant)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        return _failure("expected a SearXNG JSON results list")
    results = data["results"]
    answers = data.get("answers", [])
    failures = data.get("unresponsive_engines", [])
    if not isinstance(answers, list) or not isinstance(failures, list):
        return _failure("invalid SearXNG answers or unresponsive engines")

    raw, seen, excerpts = [], set(), []

    def add(url, title, content):
        if (len(raw) < n and (link := _public_link(url)) and link not in seen and isinstance(title, str)
                and (content is None or isinstance(content, str))):
            seen.add(link)
            raw.append(dict(url=link, title=_text(title), snippet=_text(content)))

    for row in answers[:12]:
        if isinstance(row, str):
            row = {"answer": row}
        if isinstance(row, dict) and (answer := _text(row.get("answer"))):
            if row.get("url"):
                add(row["url"], row.get("title") or "SearXNG answer", row["answer"])
            elif len(excerpts) < 3:
                excerpts.append(answer[:200])
    for row in results[:2 * MAX_RESULTS_CAP]:
        if isinstance(row, dict):
            add(row.get("url"), row.get("title", ""), row.get("content"))
        if len(raw) >= n:
            break
    hits = clean_hits(raw, n)
    for hit in hits:
        hit.engines = [NAME]
    notes = []
    if failures:
        names = [row[0] for row in failures[:6] if isinstance(row, list) and row and isinstance(row[0], str)
                 and re.fullmatch(r"[\w .-]{1,48}", row[0])]
        notes.append(f"{len(failures)} unresponsive engines" + (": " + ", ".join(names) if names else ""))
    if not hits and results:
        notes.append("no usable public result URLs")
    ok = bool(hits) or not (results or failures)
    raw_text = "uncited answers: " + " | ".join(excerpts) if excerpts else ""
    return hits, EngineStatus(engine=NAME, ok=ok, count=len(hits), note="; ".join(notes), raw=raw_text)


async def local_search(port, query, lang, n, timeout, *, safe_search="moderate", time_range=None,
                       region=None) -> tuple[list[Hit], EngineStatus]:
    """Only the local config supplies the port. No public instance or alternate route is tried."""
    if type(port) is not int or not 1 <= port <= 65535:
        return _failure("local SearXNG port is missing or invalid")
    if not math.isfinite(timeout) or timeout <= 0:
        return _failure("local SearXNG timed out")
    params = {"q": query, "language": f"{lang}-{region.upper()}" if lang and region else lang or "all",
              "format": "json", "safesearch": _SAFE.get(safe_search, "1")}
    if time_range:
        params["time_range"] = time_range
    body = bytearray()
    oversized = False

    def receive(chunk):
        nonlocal oversized
        if len(body) + len(chunk) > MAX_BYTES:
            oversized = True
            return CURL_WRITEFUNC_ERROR
        body.extend(chunk)
        return len(chunk)

    # decoded before receive() counts it, so MAX_BYTES bounds a compressed answer's real size too
    # finish 4xx/5xx responses at the headers. a stalled error body must not lose retry-after.
    options = {CurlOpt.PROXY: "", CurlOpt.NOPROXY: "*", CurlOpt.PROTOCOLS_STR: "http", CurlOpt.FAILONERROR: 1}
    # a browser's user agent, accept, accept-language and gzip: searxng's bot detection answered 429 without them.
    # Http.headers reads no instance state, and this request has no Http of its own
    headers = net.Http.headers(None, lang)
    try:
        async with asyncio.timeout(timeout), AsyncSession(
                impersonate=BROWSER, trust_env=False, allow_redirects=False, discard_cookies=True, timeout=timeout,
                curl_options=options) as session:
            response = await session.get(f"http://127.0.0.1:{port}/search", params=params, headers=headers,
                                         content_callback=receive)
    except (RequestException, TimeoutError) as exc:
        response = getattr(exc, "response", None)
        if response is not None and response.status_code >= 400:
            return _http_error(response)
        if isinstance(exc, (Timeout, TimeoutError)):
            return _failure("local SearXNG timed out")
        return _failure("response too large" if oversized else "local SearXNG unavailable")
    if response.status_code != 200:
        return _http_error(response)
    if oversized:
        return _failure("response too large")
    if response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return _failure("expected application/json, check local SearXNG output formats")
    try:
        return _parse(body, min(MAX_RESULTS_CAP, max(1, n)))
    except (ValueError, RecursionError):
        return _failure("invalid SearXNG JSON")
