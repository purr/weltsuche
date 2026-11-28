"""the platform a site runs on and the search api it implies, algolia docsearch included."""

import re
from html import unescape
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from selectolax.parser import HTMLParser

from .. import jsonshape
from ..engines.common import plain
from ..projects import INVISIBLE_CHARS
from .htmlhits import _cut
from .models import GITLAB_SEARCH, _Drift, Method, SiteHit
from .opensearch import _int, _obj, _str
from .site import _host, _same_registrable

def _wp_url(root, route, query):
    """a wordpress rest route under the api root the page announced: /wp-json/,
    or ?rest_route= where pretty permalinks are off."""
    if "rest_route=" in root:
        return root.split("rest_route=", 1)[0] + "rest_route=" + route + "&" + query
    return root.rstrip("/") + route + "?" + query


def mediawiki_query(api):
    """one api request for a wiki search: the hits with snippets and the
    total (list=search), the same search as a generator for each page's
    lead in plain text (prop=extracts) and its redirects resolved, and the
    site's article path (meta=siteinfo). a wiki on mediawiki's basic search
    (the arch wiki, 2026-11-24) gives wikitext as snippets and lists
    redirect stubs as hits; the extract and the redirect map fix both. a
    wiki without the TextExtracts extension answers the rest with a
    warning."""
    return (api + "?action=query&list=search&srsearch={searchTerms}&srlimit={count}"
                  "&srprop=snippet%7Ctimestamp%7Csectiontitle%7Cwordcount&srinfo=totalhits%7Csuggestion"
                  "&generator=search&gsrsearch={searchTerms}&gsrlimit={count}&redirects=1"
                  "&prop=extracts&exintro=1&explaintext=1&exsentences=2&exlimit=20"
                  "&meta=siteinfo&siprop=general&format=json&formatversion=2&utf8=1")


def _find(pattern, text, flags=re.I, group=1):
    m = re.search(pattern, text, flags)
    return m.group(group) if m else ""


def _link_with(tree, base, needle):
    """the first link or form action on the page whose url contains `needle`
    (a forum's search.php, wherever the board lives)."""
    for node in tree.css("a[href], form[action]"):
        target_ = node.attributes.get("href") or node.attributes.get("action") or ""
        if needle in target_.lower():
            url = urljoin(base, target_.strip())
            parts = urlsplit(url)
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return ""


def detect(html, page_url, origin, charset=""):
    """the search methods a page's markup points to: the platform it runs on
    (generator meta, its assets, its api links) and that platform's search.
    pure: the page is all it reads."""
    low = html.lower()
    tree = HTMLParser(html)
    generators, metas = [], {}
    for m in tree.css("meta"):
        a = m.attributes
        name = (a.get("name") or a.get("property") or "").strip().lower()
        content = (a.get("content") or "").strip()
        if name == "generator":
            generators.append(content.lower())
        if name and name not in metas:
            metas[name] = content
    links = []
    for l in tree.css("link"):
        a = l.attributes
        links.append(((a.get("rel") or "").lower().split(), (a.get("type") or "").lower(), (a.get("href") or "").strip()))

    def generator(word):
        return any(g.startswith(word) for g in generators)

    def link(rel, needle=""):
        return next((urljoin(page_url, href) for rels, _, href in links if rel in rels and needle in href.lower() and href), "")

    # the page's own scripts and stylesheets: a platform is told by what the
    # page loads, never by a word in its text. a nodebb forum with a topic on
    # xenforo was tried as xenforo, a ghost blog linking its merch shop as
    # shopify (community.nodebb.org, 404media.co, 2026-11-24)
    assets = []
    for node in tree.css("script[src], link[href]"):
        rel = (node.attributes.get("rel") or "").lower()
        if node.tag == "link" and not any(r in rel for r in ("stylesheet", "preload", "modulepreload", "prefetch")):
            continue
        ref = (node.attributes.get("src") or node.attributes.get("href") or "").strip().lower()
        if ref:
            assets.append(ref)

    def asset(needle, own=True):
        """whether the page loads a script or stylesheet whose url holds
        `needle`: from the site itself, or from anywhere with own=False."""
        return any(needle in ref and (not own or _same_registrable(urljoin(page_url, ref), origin)) for ref in assets)

    out = []
    root = origin + "/"

    # forums and communities with a json search
    if generator("discourse") or "data-discourse-setup" in low or "discourse-cdn" in low:
        node = tree.css_first("[data-base-uri]")
        base = origin + ((node.attributes.get("data-base-uri") or "").rstrip("/") if node else "")
        out.append(Method("discourse", "discourse", "discourse json (/search.json)", base + "/search.json?q={searchTerms}",
                          10, "", base + "/search?q={searchTerms}", {"base": base}))
    if generator("mediawiki") or "wgscriptpath" in low or link("edituri", "api.php"):
        # the page's EditURI names its api; without it, the script path in
        # the page's config, else the two usual places (/w/ and the root)
        edit = link("edituri", "api.php")
        script = re.search(r'"wgScriptPath"\s*:\s*"([^"]*)"', html)
        apis = ([edit.split("?", 1)[0]] if edit else [origin + script.group(1) + "/api.php"] if script
                else [origin + "/w/api.php", origin + "/api.php"])
        for api in dict.fromkeys(apis):
            out.append(Method("mediawiki", "mediawiki", "mediawiki api (list=search)", mediawiki_query(api), 10, "",
                              api.replace("api.php", "index.php") + "?search={searchTerms}&fulltext=1&ns0=1", {"api": api}))
    wp_root = link("https://api.w.org/")
    woo = asset("/plugins/woocommerce/") or "wc_add_to_cart_params" in low or "woocommerce_params" in low \
        or bool(re.search(r"""class\s*=\s*["'][^"']*\bwoocommerce(?:-no-js|-page)?\b""", low))
    if generator("wordpress") or wp_root or asset("/wp-content/") or asset("/wp-includes/"):
        rest = wp_root or root + "wp-json/"
        home = rest.split("?", 1)[0] if "rest_route=" in rest else (rest[: -len("wp-json/")] if rest.endswith("/wp-json/") else root)
        if woo:
            out.append(Method("woo_store", "woocommerce", "woocommerce store api (products)",
                              _wp_url(rest, "/wc/store/v1/products", "search={searchTerms}&per_page={count}"),
                              10, "", home + "?s={searchTerms}&post_type=product", {"root": rest}))
        out.append(Method("wp_posts", "wordpress", "wordpress rest api (wp/v2/posts)",
                          _wp_url(rest, "/wp/v2/posts", "search={searchTerms}&per_page={count}&orderby=relevance"
                                                        "&_fields=link,title,excerpt,date"),
                          10, "", home + "?s={searchTerms}", {"root": rest}))
        out.append(Method("rss", "wordpress", "wordpress search feed (?s=&feed=rss2)", home + "?s={searchTerms}&feed=rss2",
                          30, charset, home + "?s={searchTerms}"))
        if woo:
            out.append(Method("html", "woocommerce", "woocommerce search page (?s=&post_type=product)",
                              home + "?s={searchTerms}&post_type=product", 45, charset, home + "?s={searchTerms}&post_type=product"))
        out.append(Method("html", "wordpress", "wordpress search page (?s=)", home + "?s={searchTerms}", 45, charset,
                          home + "?s={searchTerms}"))
    if generator("ghost"):
        node = tree.css_first("script[data-sodo-search][data-key]")
        if node is not None:
            api = urljoin(node.attributes.get("data-sodo-search") or root, "ghost/api/content/posts/")
            key = node.attributes.get("data-key") or ""
            if re.fullmatch(r"[0-9a-f]{20,40}", key):
                out.append(Method("ghost", "ghost", "ghost content api (searched locally)",
                                  f"{api}?key={key}&limit=all&fields=title,url,excerpt,published_at", 20))
    if 'id="flarum-loading"' in low or "flarum-loading" in low:
        base = _find(r'"baseUrl"\s*:\s*"([^"]+)"', html).replace("\\/", "/") or origin
        out.append(Method("flarum", "flarum", "flarum api (discussions)",
                          base.rstrip("/") + "/api/discussions?filter%5Bq%5D={searchTerms}&page%5Blimit%5D={count}"
                                             "&include=mostRelevantPost", 10, "", base.rstrip("/") + "/?q={searchTerms}"))
    if generator("nodebb") or ("nodebb" in low and '"relative_path"' in low):
        rel = _find(r'"relative_path"\s*:\s*"([^"]*)"', html).replace("\\/", "/")
        base = origin + rel.rstrip("/")
        out.append(Method("nodebb", "nodebb", "nodebb api (search)", base + "/api/search?term={searchTerms}&in=titlesposts",
                          10, "", base + "/search?term={searchTerms}&in=titlesposts", {"base": base}))
    if "lemmy" in low and "isodata" in low:
        out.append(Method("lemmy", "lemmy", "lemmy api (search)",
                          root + "api/v3/search?q={searchTerms}&type_=Posts&sort=TopAll&listing_type=All&limit={count}",
                          10, "", root + "search?q={searchTerms}&type=Posts"))
    if 'id="mastodon"' in low or "id='mastodon'" in low:
        out.append(Method("mastodon", "mastodon", "mastodon api (v2/search)",
                          root + "api/v2/search?q={searchTerms}&limit={count}&resolve=false", 10, "",
                          root + "search?q={searchTerms}"))
    keywords = (metas.get("keywords", "") + " " + metas.get("author", "")).lower()
    # an instance may rewrite its metas (codeberg.org, 2026-11-24), never
    # gitea's own window.config with appSubUrl and assetVersionEncoded
    gitea_config = "appsuburl" in low and "assetversionencoded" in low
    if gitea_config or "gitea" in keywords or "forgejo" in keywords or "powered by gitea" in low or generator("forgejo"):
        sub = _find(r"""appSubUrl\s*:\s*['"]([^'"]*)['"]""", html).replace("\\/", "/").rstrip("/")
        base = origin + sub + "/"
        out.append(Method("gitea", "gitea", "gitea/forgejo api (repos/search)",
                          base + "api/v1/repos/search?q={searchTerms}&limit={count}&sort=stars&order=desc", 10, "",
                          base + "explore/repos?q={searchTerms}"))
        out.append(Method("html", "gitea", "gitea/forgejo explore page", base + "explore/repos?q={searchTerms}", 45, "",
                          base + "explore/repos?q={searchTerms}"))
    if metas.get("og:site_name", "").lower() == "gitlab" or "gon.gitlab_url" in low:
        # by stars: "similarity" orders only a signed-in member's own
        # projects, and a guest got that week's new projects with no star
        # first (gitlab.com, "terminal emulator", 2026-11-24)
        out.append(Method("gitlab", "gitlab", "gitlab api (projects)", root + GITLAB_SEARCH, 10, "",
                          root + "explore/projects?name={searchTerms}"))

    # shops: the shop's own theme and scripts, not a link to a shop
    if any(m in low for m in ("shopify.theme", "shopify.routes", "shopify.shop", "shopify.currency", 'name="shopify-')) \
            or asset("/cdn/shop/t/") or asset("cdn.shopify.com/s/files/", own=False):
        shop_root = _find(r"""Shopify\.routes\.root\s*=\s*["']([^"']+)["']""", html) or "/"
        base = urljoin(root, shop_root)
        out.append(Method("shopify", "shopify", "shopify json (search/suggest.json)",
                          base + "search/suggest.json?q={searchTerms}&resources%5Btype%5D=product%2Ccollection%2Carticle%2Cpage"
                                 "&resources%5Blimit%5D=10&resources%5Boptions%5D%5Bunavailable_products%5D=last",
                          10, "", base + "search?q={searchTerms}&type=product",
                          {"currency": _find(r'Shopify\.currency\s*=\s*\{\s*"active"\s*:\s*"([A-Z]{3})"', html, 0)}))
        out.append(Method("html", "shopify", "shopify search page", base + "search?q={searchTerms}&type=product", 45, "",
                          base + "search?q={searchTerms}&type=product"))
    if "x-magento-init" in low or "mage/cookies" in low or "magento_" in low:
        base = _find(r"""BASE_URL\s*=\s*['"]([^'"]+)['"]""", html) or root
        base = urljoin(root, base.replace("\\/", "/"))
        out.append(Method("html", "magento", "magento search (catalogsearch)", base.rstrip("/") + "/catalogsearch/result/?q={searchTerms}",
                          45, charset, base.rstrip("/") + "/catalogsearch/result/?q={searchTerms}"))
    if "var prestashop" in low or generator("prestashop"):
        out.append(Method("html", "prestashop", "prestashop search", root + "index.php?controller=search&s={searchTerms}", 45,
                          charset, root + "index.php?controller=search&s={searchTerms}"))

    # classic forums: html results pages
    if ('href="https://www.phpbb.com/' in low or "phpbb" in low) and ("viewforum.php" in low or "ucp.php" in low):
        search = _link_with(tree, page_url, "search.php") or urljoin(page_url, "search.php")
        out.append(Method("html", "phpbb", "phpbb search (search.php)",
                          search + "?keywords={searchTerms}&terms=all&sf=all&sr=posts&sk=t&sd=d", 45, charset,
                          search + "?keywords={searchTerms}&terms=all&sf=all&sr=posts&sk=t&sd=d"))
    if generator("vbulletin") or "vbulletin_" in low or "vbulletin.version" in low:
        if any("vbulletin 5" in g or "vbulletin 6" in g for g in generators) or "vb5" in low:
            out.append(Method("html", "vbulletin", "vbulletin search (/search?q=)", root + "search?q={searchTerms}", 45, charset,
                              root + "search?q={searchTerms}"))
        else:
            search = _link_with(tree, page_url, "search.php") or urljoin(page_url, "search.php")
            out.append(Method("html", "vbulletin", "vbulletin search (search.php)",
                              search + "?do=process&query={searchTerms}&showposts=0", 45, charset,
                              search + "?do=process&query={searchTerms}&showposts=0"))
    if '<html id="xf"' in low or "data-xf-init" in low or "xf.config" in low or generator("xenforo") or asset("/js/xf/"):
        # the board's base from xenforo's own config. a guest's GET of
        # search/search runs the search where the board lets guests search
        # (computerbase.de/forum, 2026-11-24); search/?q= only fills in the
        # form, but answers where the other wants the form's token
        base = (_find(r"""fullBase\s*:\s*['"]([^'"]+)['"]""", html).replace("\\/", "/")
                or urljoin(page_url, _find(r"""basePath\s*:\s*['"]([^'"]+)['"]""", html) or "./"))
        base = base if base.endswith("/") else base + "/"
        out.append(Method("html", "xenforo", "xenforo search (search/search?keywords=)",
                          base + "search/search?keywords={searchTerms}&o=relevance", 45, charset,
                          base + "search/search?keywords={searchTerms}&o=relevance"))
        out.append(Method("html", "xenforo", "xenforo search (search/?q=)", base + "search/?q={searchTerms}&o=relevance", 46,
                          charset, base + "search/?q={searchTerms}&o=relevance"))
    if "ipssettings" in low or "invision community" in low or "ips4" in low:
        base = urljoin(page_url, "/") if not _find(r'"baseURL"\s*:\s*"([^"]+)"', html) else \
            _find(r'"baseURL"\s*:\s*"([^"]+)"', html).replace("\\/", "/")
        out.append(Method("html", "invision", "invision community search", base.rstrip("/") + "/search/?q={searchTerms}&quick=1",
                          45, charset, base.rstrip("/") + "/search/?q={searchTerms}&quick=1"))
    if "ipb_var" in low or "ipb.vars" in low or "act=search" in low:
        search = _link_with(tree, page_url, "act=search") or urljoin(page_url, "index.php")
        out.append(Method("html", "invision", "invision board search (act=search)",
                          search + "?act=search&query={searchTerms}&source=all&result=topics", 45, charset,
                          search + "?act=search&query={searchTerms}&source=all&result=topics"))
    if "smf_scripturl" in low or "powered by smf" in low:
        script = _find(r"""smf_scripturl\s*=\s*["']([^"']+)["']""", html) or urljoin(page_url, "index.php")
        out.append(Method("html", "smf", "smf search (action=search2)", script.split("?")[0] + "?action=search2&search={searchTerms}",
                          45, charset, script.split("?")[0] + "?action=search2&search={searchTerms}"))
    if "my_post_key" in low or asset("jscripts/general.js") or re.search(r"powered by\s*(?:<a[^>]*>\s*)?mybb", low):
        search = _link_with(tree, page_url, "search.php") or urljoin(page_url, "search.php")
        out.append(Method("html", "mybb", "mybb search (search.php)",
                          search + "?action=do_search&keywords={searchTerms}&postthread=1&showresults=threads", 45, charset,
                          search + "?action=do_search&keywords={searchTerms}&postthread=1&showresults=threads"))
    if generator("discuz") or "discuz_uid" in low:
        search = _link_with(tree, page_url, "search.php") or urljoin(page_url, "search.php")
        out.append(Method("html", "discuz", "discuz search (search.php)",
                          search + "?mod=forum&srchtxt={searchTerms}&searchsubmit=yes", 45, charset,
                          search + "?mod=forum&srchtxt={searchTerms}&searchsubmit=yes"))

    # docs sites: their own server-side search, then their local index
    rtd_slug = metas.get("readthedocs-project-slug") or _find(r'READTHEDOCS_DATA[^{]*\{[^}]*?"project"\s*:\s*"([^"]+)"', html)
    host = _host(origin)
    if rtd_slug or host.endswith((".readthedocs.io", ".readthedocs-hosted.com")):
        slug = rtd_slug or host.split(".")[0]
        version = (metas.get("readthedocs-version-slug")
                   or _find(r'READTHEDOCS_DATA[^{]*\{[^}]*?"version"\s*:\s*"([^"]+)"', html)
                   or _find(r"^/[a-z]{2}(?:-[a-z]+)?/([^/]+)/", urlsplit(page_url).path) or "latest")
        out.append(Method("rtd", "readthedocs", "read the docs search api",
                          root + "_/api/v3/search/?q=project%3A" + quote(slug, safe="") + "%2F" + quote(version, safe="")
                          + "%20{searchTerms}", 11, "", "", {"project": slug, "version": version}))
    # algolia: its host preconnected, the docsearch widget, or a docusaurus
    # site that names it (its config is in main.js). a page that only
    # mentions algolia in its text costs no script reads
    # the docsearch widget is markup or a script (its container, its css, a
    # call), not the word in a post about it
    docsearch = asset("docsearch", own=False) or "docsearch(" in low or "@docsearch" in low \
        or bool(re.search(r"""(?:class|id)\s*=\s*["'][^"']*docsearch""", low))
    cfg = algolia_config(html) if "algolia" in low or docsearch else {}
    if cfg.get("api_key") or "-dsn.algolia.net" in low or "algolianet.com" in low or docsearch \
            or (generator("docusaurus") and "algolia" in low):
        out.append(Method("algolia", "algolia", "algolia docsearch", "", 12, "",
                          urljoin(root, "search?q={searchTerms}") if generator("docusaurus") else "",
                          {**cfg, "scan": not cfg.get("api_key")}))
    sphinx = "documentation_options" in low or "data-content_root" in low
    mdbook = "mdbook" in low and ("path_to_root" in low or "searchindex" in low)
    if sphinx and not mdbook:
        content_root = (tree.root.attributes.get("data-content_root") if tree.root is not None else None) or ""
        opts = tree.css_first("script#documentation_options")
        if not content_root and opts is not None:
            content_root = opts.attributes.get("data-url_root") or ""
            if not content_root and opts.attributes.get("src"):
                content_root = re.sub(r"_static/documentation_options\.js.*$", "", opts.attributes["src"])
        docs_root = urljoin(page_url, content_root or "./")
        suffix = _find(r"""FILE_SUFFIX\s*:\s*['"]([^'"]*)['"]""", html, re.I, 1)
        builder = _find(r"""BUILDER\s*:\s*['"](\w+)['"]""", html) or ""
        if not suffix and not builder:
            # documentation_options.js is a script of its own since sphinx 7;
            # the page's own links show the builder: .html pages or dirhtml's /
            hrefs = [a.attributes.get("href") or "" for a in tree.css("a[href]")]
            html_links = sum(1 for h in hrefs if h.split("#")[0].endswith(".html"))
            builder = "html" if html_links >= max(1, len(hrefs) // 10) else "dirhtml"
        out.append(Method("sphinx", "sphinx", "sphinx searchindex.js (searched locally)", docs_root + "searchindex.js", 20, "",
                          docs_root + "search.html?q={searchTerms}",
                          {"root": docs_root, "suffix": suffix or (".html" if builder != "dirhtml" else ""),
                           "builder": builder or "html"}))
    if generator("mkdocs") or ('id="__config"' in low and "search" in low) or "var base_url" in low:
        base = ""
        cfg = tree.css_first("script#__config")
        if cfg is not None:
            try:
                base = _str(_obj(jsonshape.loads(cfg.text() or "{}")).get("base"))
            except ValueError:
                base = ""
        base = base or _find(r"""var\s+base_url\s*=\s*['"]([^'"]*)['"]""", html) or "."
        docs_root = urljoin(page_url, base.rstrip("/") + "/")
        out.append(Method("mkdocs", "mkdocs", "mkdocs search_index.json (searched locally)",
                          docs_root + "search/search_index.json", 20, "", docs_root + "?q={searchTerms}", {"root": docs_root}))
    if mdbook:
        to_root = _find(r"""path_to_root\s*=\s*["']([^"']*)["']""", html)
        docs_root = urljoin(page_url, to_root or "./")
        named = _find(r"""["']([^"']*searchindex[\w.-]*\.js(?:on)?)["']""", html)
        indexes = ([urljoin(page_url, named)] if named else []) + [docs_root + "searchindex.json", docs_root + "searchindex.js"]
        for index in dict.fromkeys(indexes):
            out.append(Method("mdbook", "mdbook", "mdbook searchindex (searched locally)", index, 20, "", "",
                              {"root": docs_root}))
    for ref in _json_indexes(html):
        out.append(Method("jsonindex", "jsonindex", f"static json index {urlsplit(urljoin(page_url, ref)).path} (searched locally)",
                          urljoin(page_url, ref), 25, "", "", {"root": root}))
    return out


_JSON_INDEX = re.compile(r"""["'(]((?:[\w./-]*/)?(?:index|search|search[_-]?index|searchindex|lunr|fuse|search[_-]?data|"""
                         r"""pagefind-entry)[\w-]*\.json)(?:\?[^"')\s]*)?["')]""", re.I)


def _json_indexes(html):
    """static search indexes a page's scripts load (hugo's /index.json for
    fuse or lunr, jekyll's /search.json): a whole site's titles and text,
    searched here like a docs index. sphinx, mkdocs and mdbook indexes have
    their own readers."""
    out = []
    for m in _JSON_INDEX.finditer(html):
        ref = m.group(1)
        name = ref.rsplit("/", 1)[-1].lower()
        if name in ("search_index.json", "searchindex.json", "pagefind-entry.json") or "manifest" in name:
            continue
        # next.js page data, translations and apis are no site index
        if re.search(r"_next/|/locales?/|/i18n/|/api/|/lang/", ref, re.I):
            continue
        out.append(ref)
    return list(dict.fromkeys(out))[:2]


# -- algolia docsearch ------------------------------------------------------------------

_Q = r"""\\?["']"""
_ALG_APP = re.compile(r"(?:app(?:lication)?[_-]?id|algolia[_-]?app(?:lication)?[_-]?id)" + _Q + r"?\s*[:=]\s*" + _Q
                      + r"([A-Z0-9]{8,12})" + _Q, re.I)
_ALG_DSN = re.compile(r"https?://([A-Z0-9]{8,12})-dsn\.algolia\.net", re.I)
_ALG_KEY = re.compile(r"(?:api[_-]?key|search[_-]?(?:only[_-]?)?(?:api[_-]?)?key|algolia[_-]?(?:search[_-]?)?(?:api[_-]?)?key)"
                      + _Q + r"?\s*[:=]\s*" + _Q + r"([a-f0-9]{32})" + _Q, re.I)
_ALG_INDEX = re.compile(r"(?:index[_-]?name|algolia[_-]?index(?:[_-]?name)?)" + _Q + r"?\s*[:=]\s*" + _Q
                        + r"([\w.:-]{1,120})" + _Q, re.I)


# app ids looked at around in one page or script. each costs two searches of
# its 4 kb surroundings: a bundle of 400,000 "appId" values (any widget's)
# took 153 s, on the event loop, before this bound (2026-11-24)
ALGOLIA_APPS_MAX = 40


def algolia_config(text):
    """{"app_id", "api_key", "index"} of an algolia (docsearch) config in a
    page or script: the three values of one config, found close together.
    the search key is public by design (it ships to every visitor's
    browser), read-only and restricted to the site's index. cpu-bound on a
    big bundle: callers run it in a thread."""
    found = {}
    for i, m in enumerate(_ALG_APP.finditer(text)):
        if i >= ALGOLIA_APPS_MAX:
            break
        window = text[max(0, m.start() - 2000): m.end() + 2000]
        key, index = _ALG_KEY.search(window), _ALG_INDEX.search(window)
        if key and index:
            return {"app_id": m.group(1).upper(), "api_key": key.group(1), "index": index.group(1)}
        if not found:
            found = {"app_id": m.group(1).upper()}
    dsn = _ALG_DSN.search(text)
    if dsn and not found:
        found = {"app_id": dsn.group(1).upper()}
    if found:
        # one config on the page: its key and index anywhere
        key, index = _ALG_KEY.search(text), _ALG_INDEX.search(text)
        if key and index:
            found.update(api_key=key.group(1), index=index.group(1))
    return found


_SCRIPT_GOOD = re.compile(r"docsearch|algolia|search|main|app|layout|theme|index|bundle|site|common|entry|client", re.I)
_SCRIPT_BAD = re.compile(r"webpack|framework|polyfill|runtime|vendor|analytics|gtag|gtm|jquery|cookie|consent|ads|"
                         r"tracking|sentry|hotjar|recaptcha|chunk-vendors|react-dom", re.I)


# a next.js page streams its client components as I[id,["chunk.js", ...],
# "ExportName"]: the chunks of a component named for search hold its config.
# tailwindcss.com (2026-11-24): 15 chunks with hashed names, the docsearch
# key in one of the four of "SearchProvider"
_RSC_REF = re.compile(r'I\[\d+,\[((?:\\?"[^"\\\]]+\\?",?)*)\],\\?"([\w$]*)\\?"\]')
_RSC_SEARCH = re.compile(r"search|algolia|docsearch|cmdk|command", re.I)


def script_urls(html, page_url, origin):
    """the site's own scripts and preloaded modules, the likeliest home of a
    search config first: the chunks of a client component named for search,
    then by file name (search, main, app, layout; not the framework)."""
    tree = HTMLParser(html)
    found, named = [], []
    for node in tree.css("script[src], link[rel=modulepreload][href], link[rel=preload][as=script][href]"):
        src = node.attributes.get("src") or node.attributes.get("href") or ""
        url = urljoin(page_url, src.strip())
        if url.startswith(("http://", "https://")) and _same_registrable(url, origin):
            found.append(url)
    for m in _RSC_REF.finditer(html):
        if _RSC_SEARCH.search(m.group(2)):
            chunks = re.findall(r'\\?"([^"\\]+)\\?"', m.group(1))
            # the component's own chunk comes last, the shared ones first
            named += [urljoin(page_url, c) for c in reversed(chunks)]
    named = [u for u in dict.fromkeys(named) if u.startswith(("http://", "https://")) and _same_registrable(u, origin)]
    name = lambda u: urlsplit(u).path.rsplit("/", 1)[-1]  # noqa: E731
    ranked = sorted(dict.fromkeys(found), key=lambda u: -(2 * bool(_SCRIPT_GOOD.search(name(u)))
                                                          - 3 * bool(_SCRIPT_BAD.search(name(u)))))
    return list(dict.fromkeys([*named, *ranked]))


def algolia_hits(data, n):
    """(hits, total) of an algolia search answer: docsearch records (a
    hierarchy of headings, content, url) or an index of any other shape."""
    if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
        raise _Drift("no hits list in the answer")
    hits, seen = [], set()
    for h in data["hits"]:
        if not isinstance(h, dict):
            continue
        url = next((_str(h.get(k)) for k in ("url", "permalink", "link", "href", "path") if _str(h.get(k))), "")
        if not url or url in seen:
            continue
        seen.add(url)
        hierarchy = _obj(h.get("hierarchy"))
        if hierarchy:
            parts = [_str(hierarchy.get(f"lvl{i}")).strip() for i in range(1, 7)]
            title = " › ".join(p for p in parts if p) or _str(hierarchy.get("lvl0"))
        else:
            title = _str(h.get("title")) or _str(h.get("name")) or _str(h.get("headline")) or url
        snippet = _str(_obj(_obj(h.get("_snippetResult")).get("content")).get("value"))
        snippet = snippet or next((_str(h.get(k)) for k in ("content", "description", "excerpt", "text") if _str(h.get(k))), "")
        if not snippet and hierarchy:
            # a page or heading record has no text of its own: where it sits
            snippet = "in " + " › ".join(_str(hierarchy.get(f"lvl{i}")) for i in range(0, 2) if _str(hierarchy.get(f"lvl{i}")))
        # docusaurus ends each heading with a zero-width space (its anchor)
        title = INVISIBLE_CHARS.sub("", plain(unescape(title)))
        hits.append(SiteHit(title=title[:300], url=url, snippet=_cut(INVISIBLE_CHARS.sub("", plain(snippet)))))
        if len(hits) >= n:
            break
    return hits, _int(data.get("nbHits"))
