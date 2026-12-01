"""`site_search`: search inside one website with the site's own search.

web engines index forums, shops, wikis and docs sites badly: last week's
thread, a product's variants, a section deep in a manual are often missing
from their index. nearly every such site has a search of its own, and most
of those answer a plain client; this module finds out how a site searches
and asks it, as a person would type into the site's search box.

discovery runs once per site (the method that worked is cached a week):
  1. the homepage (or the page given), read like any fetch: walls, rescues
  2. its markup: the platform it runs on and the search api that implies
     (discourse, mediawiki, wordpress, woocommerce, shopify, phpbb,
     vbulletin, xenforo, invision, smf, mybb, discuz, flarum, nodebb, lemmy,
     mastodon, gitea/forgejo, gitlab, gitflic, ghost, magento, prestashop, read the
     docs, sphinx, mkdocs, mdbook, algolia docsearch, a static json index)
  3. its opensearch descriptor (<link rel="search">): the results template,
     and the suggestions template
  4. its search forms: a GET form with a search box
  5. generic patterns (/search?q=, /?s=, ...), tried with care
the candidates are then tried best data first (a json api before an html
page; a docs site's own index before its javascript search page), at most
MAX_TRIES of them, until one answers. an html page counts as an answer only
when it shows the query back and its links mention it; a json api or a
local index is trusted to say "nothing found". a site that walls off plain
clients (its homepage opened only in the real browser) has its search read
in the browser too, json apis included; a javascript search page gets one
browser render. when the site's own search cannot be used, or finds
nothing, the web engines are asked with site: (the "deep" set). every try
that failed is in `tried` with its reason; nothing is dropped without a
note. a site where every try answered "not here" (404s, pages that ignore
the query) is remembered as such for NONE_TTL_S, so its probes are not
repeated for every query; walls, javascript challenges, 5xx and network
errors never are, nor a site whose homepage was a wall.

a call ends within CALL_DEADLINE_S, the pages it reads included: the own
search, the web engines and the reads each get their share, and the
fetches, renders and engine searches inside are handed what is left of it
(search.with_limits), so they stop in time and say what they did not finish.

all network goes through fetch (vetted urls, walls, anubis tolls, charsets)
and the browser module, except the algolia api, a fixed public host reached
through rt.http.
"""

# what server.py reads. the tests reach every other name through the
# submodule that owns it: a re-exported copy a test patched was one no module
# read (review 2026-11-27)
from .run import MAX_RESULTS, QUERY_MAX_CHARS, READ_MAX, site_search

__all__ = ["MAX_RESULTS", "QUERY_MAX_CHARS", "READ_MAX", "site_search"]
