"""the site asked: its address, host and registrable domain; page charsets and search url templates."""

import codecs
import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

@dataclass
class Target:
    origin: str   # scheme://host[:port]
    home: str     # the page discovery reads: the url given, or the root
    host: str
    key: str      # cache key: host[:port] and the first path segment (docs.python.org/3)
    home_dir: str  # the directory of `home`, where relative patterns go


# a path segment that is a script or a page, not a section of the site
# (/index.php, /forum.php/..., /default.aspx). a version directory is a
# section: docs.python.org/3.12/ and /3.13/ are two indexes, which one key
# for both (any segment with a dot counted as a file) mixed up (2026-11-24)
_FILE_SEGMENT = re.compile(r".+\.(?:php\d?|s?html?|xhtml|aspx?|asp|jsp|cgi|pl|cfm|do|action)", re.I)
_HOST_CHARS = re.compile(r"[\w-]+(?:\.[\w-]+)+")


def target(site):
    """the site to search from what the caller gave: a domain, a url, or a
    url with a path (a docs version, a forum below a portal). ValueError
    when it names no web site."""
    s = (site or "").strip()
    if not s:
        raise ValueError("no site given (a domain like discuss.python.org, or a url)")
    if "://" not in s.split("/")[0] and not s.startswith(("http:", "https:")):
        s = "https://" + s.lstrip("/")
    p = urlsplit(s)
    if p.scheme not in ("http", "https") or not p.hostname or "." not in p.hostname.strip("."):
        raise ValueError(f"{site!r} names no web site (give a domain like discuss.python.org, or a url)")
    host = p.hostname.lower().rstrip(".")
    if not _HOST_CHARS.fullmatch(host) or any(len(label) > 63 for label in host.split(".")):
        raise ValueError(f"{site[:120]!r}: {host[:80]!r} is no host name (give a domain like discuss.python.org, or a url)")
    try:
        port = p.port
    except ValueError as e:
        raise ValueError(f"{site!r}: {e}") from None
    netloc = host + (f":{port}" if port else "")
    origin = f"{p.scheme}://{netloc}"
    path = p.path or "/"
    home = origin + path + (f"?{p.query}" if p.query else "")
    first = [seg for seg in path.split("/") if seg][:1]
    key = netloc + (f"/{first[0]}" if first and not _FILE_SEGMENT.fullmatch(first[0]) else "")
    home_dir = urljoin(origin + path, "./")
    return Target(origin, home, host, key, home_dir)


def _host(url):
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _origin_of(url):
    """scheme://host[:port] of a url, "" when it has none."""
    try:
        p = urlsplit(url)
    except ValueError:
        return ""
    return f"{p.scheme}://{p.netloc.lower()}" if p.scheme in ("http", "https") and p.netloc else ""


def _registrable(host):
    """the name a site is registered under, roughly: the last two labels,
    three under a short second level (example.co.uk, example.com.au). an
    address is its own: 10.184.216.34 and 93.184.216.34 are not one site."""
    host = host.strip("[]")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    parts = host.removeprefix("www.").split(".")
    if len(parts) > 2 and len(parts[-2]) <= 3 and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _same_registrable(url, other):
    a, b = _host(url), _host(other)
    return bool(a and b) and _registrable(a) == _registrable(b)


def _on_site(url, hosts):
    """whether `url` is on one of `hosts` or below one (www. aside): a
    result of the site, not of its parent domain or a partner."""
    h = _host(url).removeprefix("www.")
    return bool(h) and any(h == s or h.endswith("." + s) for s in hosts)


# -- charsets and templates -------------------------------------------------------------

_META_CHARSET = re.compile(r"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.I)
# what browsers encode a form's text with for these labels (the whatwg
# encoding standard's supersets)
_CHARSET_ALIASES = {"shift_jis": "cp932", "shift-jis": "cp932", "sjis": "cp932", "x-sjis": "cp932",
                    "windows-31j": "cp932", "gb2312": "gbk", "x-gbk": "gbk", "euc-kr": "cp949",
                    "ks_c_5601-1987": "cp949", "iso-8859-1": "cp1252", "latin1": "cp1252", "us-ascii": "utf-8",
                    "ascii": "utf-8"}


def _codec(label):
    """the python codec for a charset label, "" for utf-8, unknown labels and
    codecs that are no text encoding."""
    label = (label or "").strip().lower()
    if not label:
        return ""
    try:
        info = codecs.lookup(_CHARSET_ALIASES.get(label, label))
    except LookupError:
        return ""
    if not getattr(info, "_is_text_encoding", True) or info.name == "utf-8":
        return ""
    return info.name


def page_charset(html):
    """the charset a page declares in its first 4 kb, as a codec ("" for
    utf-8): a site in windows-1251 or shift_jis wants its search terms sent
    in that encoding (4pda, old vbulletin and discuz boards)."""
    m = _META_CHARSET.search(html[:4096])
    return _codec(m.group(1)) if m else ""


_PLACEHOLDER = re.compile(r"\{([A-Za-z_][\w.:-]*)(\?)?\}")


def fill(template, query, n=20, encoding="", lang="", offsets=(1, 1)):
    """a url template (opensearch's {searchTerms}, {count?}, {startPage?},
    {startIndex?}, {language?} ...) with the query in it, percent-encoded in
    `encoding`. a query parameter that held only an optional placeholder
    without a value is left out rather than sent empty."""
    codec = _codec(encoding) or "utf-8"

    def value(m):
        name, optional = m.group(1).rsplit(":", 1)[-1], bool(m.group(2))
        if name == "searchTerms":
            # a character the charset lacks goes out as a numeric reference,
            # as a browser sends it from a form
            return quote(query.encode(codec, "xmlcharrefreplace"), safe="")
        if name == "count":
            return str(n)
        if name == "startIndex":
            return str(offsets[0])
        if name == "startPage":
            return str(offsets[1])
        if name == "language":
            return "" if optional else (lang or "*")
        if name in ("inputEncoding", "outputEncoding"):
            return "" if optional else ("UTF-8" if codec == "utf-8" else codec)
        return ""

    p = urlsplit(template)
    pairs = []
    for pair in p.query.split("&") if p.query else []:
        filled = _PLACEHOLDER.sub(value, pair)
        marks = list(_PLACEHOLDER.finditer(pair))
        if marks and all(m.group(2) for m in marks) and filled.endswith("="):
            continue
        pairs.append(filled)
    return urlunsplit((p.scheme, p.netloc, _PLACEHOLDER.sub(value, p.path), "&".join(pairs),
                       _PLACEHOLDER.sub(value, p.fragment)))
