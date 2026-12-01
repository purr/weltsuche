"""reddit's search of posts, read off the search page of public redlib
instances as fetch reads a reddit.com/search url (sites/reddit.py,
redlib_posts): a hit is the post on reddit, its snippet the subreddit,
author, score, comment count, date and the start of its text. reddit's own
search answers this client 403, and 3 of 9 redlib instances served their
search page (2026-11-28, the same three 2026-11-29). when none answers,
engines.run asks the web engines with site:reddit.com (fallback_domain).

reddit has no language filter: the query's words find posts in any
language, and `lang` only sets the Accept-Language header. its relevance
order favours recent posts: an old thread famous on the web may rank lower
here than in a web engine's index (3rd for the thread a web engine put
first, 2026-11-29)."""

import logging
import time
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit

from .. import net
from .common import QueryError

log = logging.getLogger("weltsuche.engines")

NAME = "reddit"
HOME = "https://www.reddit.com/"

# reddit's own t= values. no sort: ordered by new or top, reddit's search
# matched any one of the words ("framework laptop 16" by new gave songs and
# acer laptops, on all three instances that answered; by top, a five-word
# query gave the site's all-time top posts, 2026-11-29)
PARAMS = {"time": ("day", "week", "month", "year")}

# reddit's newer search answers a query it has nothing for with near matches
# ("qwxzv plokmnb trrvq" gave seven posts asking to solve a cipher,
# 2026-11-29): weak matches, no decoy of a search that distrusts this client
LOOSE_MATCHES = True

# a search that wants more results than PER_ENGINE_RESULTS hands them on as
# `n` (search.py): redlib_posts reads the instance's next pages, at most
# REDDIT_MORE_PAGES, within the run's time
PAGED = True


def fallback_domain(region):
    return "reddit.com"


# what the site: fallback's hits lack, named in its note: the shops' words
# ("no live prices or filters") were given for reddit too (2026-11-30)
FALLBACK_LACKS = "the posts' scores, comment counts and dates"


def search_url(query, params):
    """the reddit.com search of posts this engine reads: fetch reads the
    same redlib search page for this url."""
    pairs = [("q", query), *([("t", params["time"])] if params.get("time") else [])]
    return f"{HOME}search/?{urlencode(pairs)}"


async def search(http, query, lang, region, n, params=None, end=None):
    # imported on first use: any import of weltsuche.sites runs
    # sites/__init__.py, whose sites.table imports sites.pub2web, which
    # imports fetch -> papers -> search, and search reads
    # engines.BROWSER_MIN_S at import while engines/__init__.py is still at
    # its import of this module (traced 2026-11-30). moving these three out
    # of the sites package would take sites.common's request helpers along
    from ..sites.common import ApiError
    from ..sites.reddit import _reddit_search, post_facts, redlib_posts

    path = _reddit_search(urlsplit(search_url(query, params or {})))
    if path is None:
        raise QueryError("reddit: the query has nothing to search for")
    rt = SimpleNamespace(config=http.config, http=http, breakers=http.breakers, cache=http.cache)
    # half of what is left of the run (`end`, engines._run's): the other half
    # is its site: fallback's when no instance answers. half of http.config's
    # deadline outlived a search search_many started late (2026-11-30)
    now = time.monotonic()
    if end is None:
        end = now + float(http.config.SEARCH_ENGINE_DEADLINE_S)
    until = now + max(0.0, end - now) / 2
    # a walled instance is left for the next one, as fetch's reads of these
    # pages leave it: rotated through every browser profile (engines.run sets
    # ROTATE_ON_WALL), each was sent up to six more requests in a row
    token = net.ROTATE_ON_WALL.set(False)
    try:
        found = await redlib_posts(rt, path, lang, want=n, until=until)
    except ApiError as e:
        # no breaker of the engine's own: each instance that failed rests as
        # long as its failure is likely to last (frontends.park), the next
        # search asks those whose rest is over, and engines.run asks the web
        # engines for this one
        raise net.Resting(str(e)) from e
    finally:
        net.ROTATE_ON_WALL.reset(token)
    if not found.posts:
        # every instance asked found no posts, which a dried instance shows too:
        # the web engines' site: search is asked (review 2026-11-29)
        raise net.Resting("the redlib instances found no posts: " + "; ".join(found.notes)[:300])
    log.info("engine reddit: %d posts through %s", len(found.posts), urlsplit(found.via).hostname)
    return [{"title": p["title"], "url": p["url"], "snippet": " · ".join(x for x in (post_facts(p), p.get("text")) if x)}
            for p in found.posts[:n]]
