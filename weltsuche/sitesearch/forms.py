"""a site's search forms, generic url patterns and each platform's default searches."""

import re
from urllib.parse import quote_plus, urljoin, urlsplit, urlunsplit

from selectolax.parser import HTMLParser

from .models import GITLAB_SEARCH, Method
from .platforms import mediawiki_query, _wp_url
from .site import _codec, _same_registrable

_SEARCH_WORDS = re.compile(r"search|such|find|query|recherch|busca|cerca|zoek|szuk|hledat|keres|haku|"
                           r"поиск|найти|искать|検索|搜索|搜尋|검색|بحث|חיפוש|ค้นหา|tìm", re.I)
_BOX_NAMES = {"q", "s", "query", "search", "keywords", "keyword", "k", "kw", "term", "terms", "text", "searchword",
              "searchtext", "search_query", "searchterm", "search_term", "searchstring", "w", "wd", "p", "srchtxt",
              "find", "words", "word", "qs", "suche", "search_api_fulltext", "searchphrase", "query_string"}
# per-visit values a form carries; stored in a template kept a week they
# would be stale, and a search that needs them needs a session anyway
_SESSION_FIELD = re.compile(r"token|csrf|nonce|^sid$|session|authenticity|^_xf|formhash|^hash$", re.I)


def _search_box(form, fields):
    best, best_score = None, 0
    for f in fields:
        if f.tag != "input":
            continue
        a = f.attributes
        typ = (a.get("type") or "text").strip().lower()
        name = (a.get("name") or "").strip()
        if typ not in ("text", "search") or not name:
            continue
        hint = " ".join(a.get(k) or "" for k in ("id", "class", "placeholder", "aria-label", "title"))
        score = (3 if typ == "search" else 0) + (3 if name.lower() in _BOX_NAMES else 0) \
            + (2 if _SEARCH_WORDS.search(hint) or _SEARCH_WORDS.search(name) else 0)
        if score > best_score:
            best, best_score = f, score
    if best is None:
        return None
    hint = " ".join(form.attributes.get(k) or "" for k in ("action", "id", "class", "role", "name", "aria-label"))
    return best if best_score >= 3 or _SEARCH_WORDS.search(hint) else None


def form_methods(html, page_url, origin, charset=""):
    """the page's search forms as templates: a GET form with a search box,
    its other fields as the form would send them (hidden values, checked
    boxes, selected options, the default submit button), session tokens
    left out. how a person searches a site nothing else here knows."""
    tree = HTMLParser(html)
    out = []
    for form in tree.css("form"):
        a = form.attributes
        if (a.get("method") or "get").strip().lower() != "get":
            continue
        fields = form.css("input, select, button")
        types = [(f.attributes.get("type") or "text").strip().lower() for f in fields if f.tag == "input"]
        if any(t in ("password", "email", "file", "tel") for t in types):
            continue  # a login or newsletter form
        box = _search_box(form, fields)
        if box is None:
            continue
        action = urljoin(page_url, (a.get("action") or "").strip() or page_url)
        if not action.startswith(("http://", "https://")) or not _same_registrable(action, origin):
            continue
        codec = _codec((a.get("accept-charset") or "").split(",")[0].split(" ")[0]) or charset
        params, submitted = [], False
        for f in fields:
            fa = f.attributes
            name = (fa.get("name") or "").strip()
            if not name or f.mem_id == box.mem_id:
                continue
            typ = (fa.get("type") or ("submit" if f.tag == "button" else "text")).strip().lower()
            if f.tag == "select":
                option = f.css_first("option[selected]") or f.css_first("option")
                value = "" if option is None else (option.attributes.get("value")
                                                   if option.attributes.get("value") is not None else option.text())
            elif typ in ("submit", "image"):
                # pressing enter in the box submits with the default button
                if submitted:
                    continue
                submitted, value = True, fa.get("value") or ""
            elif typ in ("button", "reset"):
                continue
            elif typ in ("checkbox", "radio") and "checked" not in fa:
                continue
            else:
                value = fa.get("value") or ""
            if _SESSION_FIELD.search(name):
                continue
            if typ in ("text", "search") and not value and name.lower() in _BOX_NAMES:
                continue  # a second, empty search box
            params.append((name, value or ""))
        enc = codec or "utf-8"
        query = "&".join(f"{quote_plus(k, encoding=enc, errors='xmlcharrefreplace')}="
                         f"{quote_plus(v, encoding=enc, errors='xmlcharrefreplace')}" for k, v in params)
        box_name = quote_plus(box.attributes.get("name") or "q", encoding=enc, errors="xmlcharrefreplace")
        parts = urlsplit(action)
        template = urlunsplit((parts.scheme, parts.netloc, parts.path, (query + "&" if query else "") + box_name + "={searchTerms}", ""))
        out.append(Method("html", "form", f"the site's search form ({parts.path or '/'}?{box_name}=)", template, 50, codec,
                          template))
    return out[:2]


_PATTERNS = ("search?q={searchTerms}", "search?query={searchTerms}", "?s={searchTerms}", "search/?q={searchTerms}")


def pattern_methods(t):
    """the usual places of a site search, below the page given and at the
    root; tried last and only while tries are left."""
    out = []
    for base in dict.fromkeys([t.home_dir, t.origin + "/"]):
        for p in _PATTERNS:
            url = urljoin(base, p)
            rel = url.removeprefix(t.origin).split("{")[0]
            out.append(Method("html", "pattern", f"generic pattern {rel}", url, 60, "", url))
    return out


def gitflic_method(root):
    """gitflic's project search under `root`, forced or found by its own ui
    (sitesearch.run._gitflic): its api, and the page its search form opens."""
    return Method("gitflic", "gitflic", "gitflic api (search/project)",
                  root + "api/search/project?q={searchTerms}&page=0&size={count}&sort=score&direction=DESC", 10, "",
                  root + "search/project?q={searchTerms}")


# forced families that need no markup: their search lives at a fixed place
def defaults(t, family):
    root = t.origin + "/"
    q = "{searchTerms}"
    table = {
        "discourse": [Method("discourse", "discourse", "discourse json (/search.json)", f"{t.origin}/search.json?q={q}", 10, "",
                             f"{t.origin}/search?q={q}", {"base": t.origin})],
        "mediawiki": [Method("mediawiki", "mediawiki", "mediawiki api (list=search)", mediawiki_query(api), 10, "",
                             api.replace("api.php", "index.php") + f"?search={q}&fulltext=1", {"api": api})
                      for api in (t.origin + "/w/api.php", t.origin + "/api.php")],
        "wordpress": [Method("wp_posts", "wordpress", "wordpress rest api (wp/v2/posts)",
                             _wp_url(root + "wp-json/", "/wp/v2/posts", f"search={q}&per_page={{count}}&orderby=relevance"
                                                                       "&_fields=link,title,excerpt,date"), 10, "", f"{root}?s={q}"),
                      Method("rss", "wordpress", "wordpress search feed (?s=&feed=rss2)", f"{root}?s={q}&feed=rss2", 30, "", f"{root}?s={q}")],
        "woocommerce": [Method("woo_store", "woocommerce", "woocommerce store api (products)",
                               _wp_url(root + "wp-json/", "/wc/store/v1/products", f"search={q}&per_page={{count}}"), 10, "",
                               f"{root}?s={q}&post_type=product")],
        "shopify": [Method("shopify", "shopify", "shopify json (search/suggest.json)",
                           f"{root}search/suggest.json?q={q}&resources%5Btype%5D=product%2Ccollection%2Carticle%2Cpage&resources%5Blimit%5D=10",
                           10, "", f"{root}search?q={q}&type=product")],
        "phpbb": [Method("html", "phpbb", "phpbb search (search.php)", urljoin(t.home_dir, "search.php") + f"?keywords={q}&sr=posts",
                         45, "", urljoin(t.home_dir, "search.php") + f"?keywords={q}&sr=posts")],
        "lemmy": [Method("lemmy", "lemmy", "lemmy api (search)", f"{root}api/v3/search?q={q}&type_=Posts&sort=TopAll&limit={{count}}", 10)],
        "mastodon": [Method("mastodon", "mastodon", "mastodon api (v2/search)", f"{root}api/v2/search?q={q}&limit={{count}}&resolve=false", 10)],
        "gitea": [Method("gitea", "gitea", "gitea/forgejo api (repos/search)", f"{root}api/v1/repos/search?q={q}&limit={{count}}", 10)],
        "gitlab": [Method("gitlab", "gitlab", "gitlab api (projects)", root + GITLAB_SEARCH, 10)],
        "gitflic": [gitflic_method(root)],
        "flarum": [Method("flarum", "flarum", "flarum api (discussions)", f"{root}api/discussions?filter%5Bq%5D={q}&page%5Blimit%5D={{count}}"
                                                                          "&include=mostRelevantPost", 10)],
        "nodebb": [Method("nodebb", "nodebb", "nodebb api (search)", f"{root}api/search?term={q}&in=titlesposts", 10, "", "",
                          {"base": t.origin})],
        "magento": [Method("html", "magento", "magento search (catalogsearch)", f"{root}catalogsearch/result/?q={q}", 45)],
        "sphinx": [Method("sphinx", "sphinx", "sphinx searchindex.js (searched locally)", t.home_dir + "searchindex.js", 20, "",
                          t.home_dir + f"search.html?q={q}", {"root": t.home_dir, "suffix": ".html", "builder": "html"})],
        "mkdocs": [Method("mkdocs", "mkdocs", "mkdocs search_index.json (searched locally)", t.home_dir + "search/search_index.json",
                          20, "", "", {"root": t.home_dir})],
        "mdbook": [Method("mdbook", "mdbook", "mdbook searchindex (searched locally)", t.home_dir + "searchindex.json", 20, "", "",
                          {"root": t.home_dir})],
        "pattern": pattern_methods(t),
    }
    return table.get(family, [])
