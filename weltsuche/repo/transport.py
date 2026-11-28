"""requests to forges and registries: one request with its hops vetted and
its body capped (_send), spacing per host, a body streamed to a file, json
from an api."""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from curl_cffi.requests.exceptions import RequestException

from .. import net
from .limits import API_GAP_S, DOWNLOAD_DEADLINE_S, ERROR_BODY_BYTES, GIT_GAP_S, SESSION, _left
from .models import GitError, PackError, _Failed, _Slow, _TooBig

log = logging.getLogger("weltsuche.repo")


@dataclass
class _Resp:
    status: int
    headers: dict
    body: bytes
    url: str


async def _slot(rt, bucket, gap):
    """wait for `bucket`'s next request slot, shared by every weltsuche
    process through the breakers file, and refuse while its breaker is open
    (the rule of net.Http's own spacing)."""
    wait = await rt.breakers.reserve(bucket, gap)
    if wait > 0:
        await asyncio.sleep(wait)
    is_open, reason, left = await rt.breakers.status(bucket)
    if is_open:
        raise net.Resting(f"resting {left}s: {reason}")


class _FileSink:
    """bytes to a file, written in a worker thread a few megabytes at a time."""

    def __init__(self, path):
        self.path = Path(path)
        self.fh = open(self.path, "wb")  # noqa: SIM115 - closed by close(), which every caller reaches in a finally
        self.buf = bytearray()
        self.size = 0

    async def write(self, data):
        self.buf += data
        self.size += len(data)
        if len(self.buf) >= 4 << 20:
            await self._flush()

    async def _flush(self):
        if self.buf:
            data = bytes(self.buf)
            self.buf.clear()
            await asyncio.to_thread(self.fh.write, data)

    async def close(self):
        try:
            await self._flush()
        finally:
            await asyncio.to_thread(self.fh.close)


async def _send(rt, method, url, *, headers=None, data=None, cap=8_000_000, sink=None, bucket=None,
                gap=None, spaced=True, deadline_s=None):
    """one request through the repo session, guarded as net.Http.navigate
    guards a page load: every hop goes through net.Http._hop (vetted before
    it goes out, curl pinned to the addresses that passed, the address it
    connected to checked again before any body is read), redirects followed
    here (an authorization header never follows to another scheme, host or
    port).
    the body streams: into memory up to `cap`, or for a 2xx answer into
    `sink`, so an archive or pack of up to MAX_DOWNLOAD_BYTES never sits in
    memory whole (Http.request would hold it all, navigate cuts it at
    TIMEOUT_S); an error page is kept only to ERROR_BODY_BYTES. _TooBig past
    the cap, _Slow past `deadline_s` (DOWNLOAD_DEADLINE_S, never more than
    what is left of the call), UnsafeUrl for a hop off the public web or a
    host name no request can carry, curl_cffi's DNSError for a host that
    does not resolve (nothing is sent to it), _TooManyRedirects past
    net.MAX_REDIRECTS. `gap` spaces `bucket` (one per host by default,
    GIT_GAP_S apart)."""
    gap = GIT_GAP_S if gap is None else gap
    deadline_s = min(DOWNLOAD_DEADLINE_S if deadline_s is None else deadline_s, _left(1))
    s = rt.http.session(SESSION)
    sent = {**rt.http.headers("en", document=False), **(headers or {})}
    origin = None
    for _ in range(net.MAX_REDIRECTS + 1):
        url = net.ascii_host(url)
        # a login goes only where it was meant to: the same scheme, host and
        # port (a redirect to http:// on the same host would carry it in clear)
        here = net._origin_key(url)
        host = urlsplit(url).hostname or ""
        origin = origin or here
        if here != origin:
            sent = {k: v for k, v in sent.items() if k.lower() not in ("authorization", "cookie")}
        if spaced:
            await _slot(rt, bucket or f"repo:{host}", gap)
            spaced = False  # the hops of one request go out at once, as a browser follows them
        started = time.monotonic()
        # stream=True: curl_cffi then sets a connect timeout and a low-speed
        # limit (1 byte/s for TIMEOUT_S) instead of a total one, so a long
        # download is bounded by `deadline_s` here, not cut at TIMEOUT_S
        resp = await rt.http._hop(s, method, url, headers=sent, data=data, stream=True, timeout=rt.config.TIMEOUT_S)
        try:
            location = resp.headers.get("location")
            if resp.status_code in net.REDIRECTS and location:
                if resp.status_code == 303 or (resp.status_code in (301, 302) and method == "POST"):
                    method, data = "GET", None
                url = urljoin(url, location)
                continue
            try:
                body = await _body(resp, cap, sink, deadline_s)
            except (_TooBig, TimeoutError) as e:
                log.info("repo: %s %s -> %d stopped after %.1fs: %s", method, url[:120], resp.status_code,
                         time.monotonic() - started, _why(e))
                raise
            log.info("repo: %s %s -> %d in %.1fs (%d bytes)", method, url[:120], resp.status_code,
                     time.monotonic() - started, sink.size if sink is not None else len(body))
            return _Resp(resp.status_code, dict(resp.headers), body, url)
        finally:
            if resp.quit_now is not None:
                resp.quit_now.set()
            try:
                async with asyncio.timeout(5):
                    await resp.aclose()
            except TimeoutError:
                log.warning("repo: %s did not close within 5s; curl drops it at its low-speed limit", url[:120])
    raise _TooManyRedirects(f"more than {net.MAX_REDIRECTS} redirects, last to {url[:300]}")


class _TooManyRedirects(GitError):
    """a redirect loop: a failure of the request, counted with _NET_ERRORS
    (as a GitError only the git route caught it, and an archive url that
    redirected forever was reported as a weltsuche bug, 2026-11-24)."""


async def _body(resp, cap, sink, deadline_s):
    ok = 200 <= resp.status_code < 300
    length = resp.headers.get("content-length") or ""
    if ok and length.isdigit() and int(length) > cap:
        raise _TooBig(int(length), cap)
    # an error page is read only as far as a reply shows it: a pack fetch
    # answered with http 500 and 300 mb held all of it (2026-11-24)
    keep = cap if ok else min(cap, ERROR_BODY_BYTES)
    chunks, size = [], 0
    try:
        async with asyncio.timeout(deadline_s):
            async for chunk in resp.aiter_content():
                size += len(chunk)
                if not ok and size > keep:
                    chunks.append(chunk[:max(0, keep - (size - len(chunk)))])
                    break
                if size > cap:
                    raise _TooBig(size, cap)
                if sink is not None and ok:
                    await sink.write(chunk)
                else:
                    chunks.append(chunk)
    except TimeoutError:
        raise _Slow(deadline_s, size) from None
    return b"".join(chunks)


def _why(e):
    """one line for a failed request or read."""
    if isinstance(e, RequestException):
        return f"network error: {net.describe(e)}"
    if isinstance(e, _Slow):
        return str(e)
    if isinstance(e, TimeoutError):
        return "ran out of time"
    if isinstance(e, net.UnsafeUrl):
        return f"refused: {e}"
    if isinstance(e, (GitError, PackError, _Failed, net.Resting, _TooBig)):
        return str(e)
    return f"{type(e).__name__}: {e}"


# what a request through _send can fail with, besides a status it answers
_NET_ERRORS = (RequestException, TimeoutError, net.UnsafeUrl, net.Resting, _TooBig, _TooManyRedirects)


async def _json_get(rt, url, *, headers=None, bucket=None, gap=None, what="api"):
    """a json api answer; _Failed naming the status and what the api said."""
    r = await _send(rt, "GET", url, headers={"Accept": "application/json", **(headers or {})}, cap=8_000_000,
                    bucket=bucket, gap=API_GAP_S if gap is None else gap)
    if r.status != 200:
        try:
            said = str((json.loads(r.body) or {}).get("message") or "")[:160]
        except (ValueError, AttributeError):
            said = ""  # an html error page: the status says enough
        raise _Failed(f"{what}: http {r.status}" + (f" ({said})" if said else ""))
    try:
        return json.loads(r.body)
    except ValueError as e:
        raise _Failed(f"{what}: http 200 but not json ({e})") from None
