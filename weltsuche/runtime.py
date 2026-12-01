"""the objects one process shares: config, http sessions, breakers, cache,
all kept in one data directory (see settings.py)."""

import asyncio
import logging
from pathlib import Path

from . import browser, engines, extractworker, fetch, net, onion, search, settings, state

log = logging.getLogger("weltsuche.runtime")

# how long close() waits for its cancelled work to wind down: a read whose
# cleanup hangs held close, and with it the sessions, the browser and the
# exit of a one-shot command, without end (seen 2026-11-25)
CLOSE_GRACE_S = 5.0


class Runtime:
    def __init__(self, config, data_dir):
        faults = settings.config_faults(config)
        if faults:
            raise settings.ConfigError("config: " + "; ".join(faults))
        self.config = config
        self.data_dir = Path(data_dir)
        self.breakers = state.Breakers(self.data_dir / "state.db")
        self.cache = state.Cache(self.data_dir / "cache", int(config.CACHE_MAX_MB * 1e6))
        self.http = net.Http(config, self.breakers, self.data_dir / "cookies")
        # the cache too: the reddit engine reads the frontend instance list
        # that fetch keeps there (frontends.py) through the client it is handed
        self.http.cache = self.cache
        # tor and the abuse list; the onion engines reach them through http
        self.onion = self.http.onion = onion.Onion(config, self.data_dir, self.http)

    async def start(self):
        """the first work of a process: keep the cache within CACHE_MAX_MB.
        no prune by age: each reader checks its own ttl, and a prune at
        3 x CACHE_TTL_S deleted geocodes kept 30 days and site search methods
        kept 7 (review 2026-11-25); the oldest go first when the cap is hit."""
        await self.cache.trim()

    async def engine_breakers(self):
        """breaker state for the engines only; the state file also holds one
        spacing bucket per host that `fetch` has read. a site engine rests
        under its carrier's name, so the modules are all the names there are."""
        known = engines.MODULES
        # a per-store breaker (amazon:amazon.de) is its engine's too
        return {name: b for name, b in (await self.breakers.all()).items() if name.split(":", 1)[0] in known}

    async def close(self):
        """end this runtime's work in flight, then the sessions and the
        browser. closing the sessions under running work handed it empty
        answers, read as engine failures that rested engines in the state
        file every process shares (review 2026-10-30); a failing http close
        must still stop camoufox and the playwright driver."""
        # a task of an earlier event loop cannot be awaited on this one
        loop = asyncio.get_running_loop()
        flights = [t for k, t in [*fetch._INFLIGHT.items(), *search._INFLIGHT.items()]
                   if k[0] == id(self) and t.get_loop() is loop]
        for task in flights:
            task.cancel()
        if flights:
            # gather retrieves what each one raised; asyncio.wait bounds it without cancelling it again
            _, stuck = await asyncio.wait({asyncio.gather(*flights, return_exceptions=True)}, timeout=CLOSE_GRACE_S)
            if stuck:
                log.warning("runtime: %d cancelled tasks still winding down after %.0f s; closing the sessions under them",
                            sum(not t.done() for t in flights), CLOSE_GRACE_S)
        try:
            # an idle extraction worker lived on for EXTRACT_IDLE_S after the close
            await extractworker.close_pool()
        finally:
            try:
                await self.http.close()
            finally:
                try:
                    await browser.close()
                finally:
                    try:
                        await self.onion.close()
                    finally:
                        await self.breakers.close()
