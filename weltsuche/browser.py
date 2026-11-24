"""a real browser, for the pages nothing lighter reads: camoufox (a firefox
build with a consistent, human fingerprint, no webdriver flag), headless.

used as the last rescue of a fetch (FETCH_RESCUE "browser") and by
`fetch(route="browser")`. one browser per process, started on first use (about
10 s) and kept; each read gets its own private context (no cookies shared
between sites), closed after the read. pages are given BROWSER_WAIT_S to run
their scripts after load, then the rendered dom is read like any other page.

the browser binary is downloaded by `python -m camoufox fetch` (about 100 mb,
once). when it is missing, the reply says exactly that command.
"""

import asyncio
import logging
from urllib.parse import urlsplit

from . import net
from .models import Page

log = logging.getLogger("weltsuche.browser")

_lock = asyncio.Lock()
_state = {"cm": None, "browser": None, "download": None}
# reads at once; a browser tab costs memory, and a toll page costs cpu
_slots = asyncio.Semaphore(2)

# the first read that needs the browser downloads it (about 100 mb) and waits
# this long for it; a slower download goes on in the background and the
# reply says to try again
DOWNLOAD_WAIT_S = 90


def available():
    try:
        import camoufox  # noqa: F401
    except ImportError:
        return False
    return True


def _installed():
    try:
        from camoufox.pkgman import installed_verstr
        return bool(installed_verstr())
    except Exception:  # noqa: BLE001 - any failure means "not usable yet"
        return False


def _download():
    """camoufox's own fetch: the browser build and its fingerprint data."""
    from camoufox.pkgman import CamoufoxFetcher
    CamoufoxFetcher().install()


async def ensure_installed():
    """'' when the browser is ready, otherwise why not (the download runs
    once per process, in a worker thread, and survives this call)."""
    if _installed():
        return ""
    if _state["download"] is None or (_state["download"].done() and _state["download"].exception()):
        log.info("browser: camoufox not downloaded yet; downloading it now (once, about 100 mb)")
        _state["download"] = asyncio.ensure_future(asyncio.to_thread(_download))
    try:
        await asyncio.wait_for(asyncio.shield(_state["download"]), DOWNLOAD_WAIT_S)
    except TimeoutError:
        return f"the browser (camoufox, about 100 mb) is still downloading after {DOWNLOAD_WAIT_S}s; it goes on in the background, retry in a minute"
    except Exception as e:  # noqa: BLE001 - the reply names the fault
        return f"downloading the browser failed: {type(e).__name__}: {e}; run `uv run python -m camoufox fetch` in the weltsuche folder"
    return "" if _installed() else "the browser download finished but camoufox does not find it; run `uv run python -m camoufox fetch`"


async def _browser():
    async with _lock:
        if _state["browser"] is None:
            from camoufox.async_api import AsyncCamoufox
            cm = AsyncCamoufox(headless=True, humanize=False, block_webrtc=True, i_know_what_im_doing=True)
            _state["browser"] = await cm.__aenter__()
            _state["cm"] = cm
            log.info("browser: camoufox started")
        return _state["browser"]


async def close():
    cm, _state["cm"], _state["browser"] = _state["cm"], None, None
    if cm is not None:
        try:
            await cm.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001 - shutting down; logged
            log.exception("browser: close failed")


async def read(rt, url, lang, raw, document):
    """the page rendered by the browser, as a Page built by `document` (the
    fetch module's _document). failures come back in `error`."""
    if not available():
        return Page(url=url, error="browser route unavailable: the camoufox package is not installed (uv sync)")
    try:
        host, port, addresses = await net.vet_url(url)
        for a in addresses:
            net.vet_ip(url, a)
    except net.UnsafeUrl as e:
        return Page(url=url, error=f"refused: {e}")
    wait_s = float(getattr(rt.config, "BROWSER_WAIT_S", 4))
    timeout_s = float(getattr(rt.config, "TIMEOUT_S", 25)) + 15
    missing = await ensure_installed()
    if missing:
        return Page(url=url, error=f"browser route: {missing}")
    async with _slots:
        try:
            browser = await _browser()
        except Exception as e:  # noqa: BLE001 - the reply names the fault
            msg = str(e)
            if "fetch" in msg.lower() or "not installed" in msg.lower() or "executable" in msg.lower():
                return Page(url=url, error=f"browser route: the camoufox browser is not downloaded; run `uv run python -m camoufox fetch` once ({type(e).__name__})")
            log.exception("browser: start failed")
            return Page(url=url, error=f"browser route: camoufox did not start: {type(e).__name__}: {msg[:200]}")
        context = await browser.new_context(locale=net.accept_language(lang or "en").split(",")[0])
        try:
            page = await context.new_page()
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
            try:
                await page.wait_for_load_state("networkidle", timeout=wait_s * 1000)
            except Exception:  # noqa: BLE001 - a page that never goes idle is read as it stands
                pass
            final = page.url
            # a redirect in the browser can land anywhere; the page's own
            # host is checked again before its text is used
            try:
                await net.vet_url(final)
            except net.UnsafeUrl as e:
                return Page(url=url, error=f"refused: the browser was redirected off the public web: {e}")
            html = await page.content()
            status = resp.status if resp is not None else 200
        except Exception as e:  # noqa: BLE001 - playwright raises its own error types
            return Page(url=url, error=f"browser route: {type(e).__name__}: {str(e).splitlines()[0][:200]}")
        finally:
            await context.close()
    body = html.encode("utf-8")
    page_obj = await asyncio.to_thread(document, url, final, status, "text/html; charset=utf-8", body, "", raw)
    if page_obj.error:
        return page_obj
    note = f"rendered in a real browser (camoufox, {(urlsplit(final).hostname or '')}); the plain read failed"
    return page_obj.model_copy(update={"via": final if final != url else "browser", "notes": [note, *page_obj.notes]})
