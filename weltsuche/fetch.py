"""read a page the way a person would: load it with a browser fingerprint, keep
the readable text, page through it in chunks.

what goes wrong when reading arbitrary pages, and what this does about it
(each case measured 2026-09-29 unless dated otherwise):
- a url off the public web (file://, localhost, 192.168.x.x): refused, see
  net.vet_url. a fetched page can ask the model to fetch something.
- an anubis proof-of-work gate (bugs.winehq.org): paid, as a browser pays it.
- a toll a client can answer without a human (tolls.py: a javascript cookie
  check, akamai's bm-verify interstitial, amazon's continue-shopping page, a
  meta refresh or javascript redirect to the real page): answered through
  the session the page is loaded with, at most MAX_TOLLS per load, and the
  page loaded again (2026-11-24).
- any other bot wall served with http 200 (reddit's "prove your humanity"):
  reported as blocked and not cached, instead of returned as the article.
- a site that refuses a deep link to a client it has not seen: the front
  page first, then the page again with its cookies ("warmup", the first
  rescue; 2026-11-24).
- a charset declared only in <meta> (kakaku.com, shift_jis): decoded by that
  declaration, as a browser does, instead of as utf-8 mojibake.
- an extractor that keeps a fragment of a long document (rfc 9110: 5,220 of
  about 450,000 characters): the full visible text, with a note saying so.
- an extractor that takes a short line of running text with two links or
  more for a link farm (anond.hatelabo.jp links the words of its posts to
  keyword pages): the line's links are unwrapped to their text before the
  extractor reads the page (2026-11-28).
- a page built by javascript (smzdm): its meta description and a note; one
  of a few lines, or one that says it needs javascript (hn.algolia.com: 48
  characters, gitlab.gnome.org: 11), is rescued by the reader and the
  browser before it is settled for (2026-11-24).
- a link that ends on a front page (geocities' pages on yahoo.com's): gone,
  and looked for in the archives, the wayback machine's newest copy that
  its site served with http 200 first (2026-11-24).
- an archive whose newest copies are a soft error page (netscape's press
  release of 1998 under five captures of yahoo's "will be right back" of
  2019 to 2021, 106 characters): a thin copy is passed over, and with it the
  captures of about its size in the index, for the newest that is the page
  (2026-11-28).
- a site that walls off plain clients (reddit, x, youtube, instagram, tiktok,
  threads, bluesky, stack exchange): its routes in sites/table.py, raced
  here; a thin answer from them (instagram through kittygram: 106
  characters) is rescued like a failure before it is settled for.
- an extraction that runs away (trafilatura on a pathological page, a pdf
  that loops): a big page and every document is read in a worker process
  (extractworker.py), killed at EXTRACT_DEADLINE_S. in a thread it ran on
  after fetch stopped waiting at 40 s, and an e-stat.go.jp page of 680 kb
  failed so in a research call that read it next to other pages
  (2026-11-28); in a worker it came whole.
- an image (png, jpeg, webp, tiff, gif, bmp): its text, read by ocr in a
  worker process, which ends after it: ocr's models kept 504 mb of it
  (2026-11-28).
- a link that redirects to a sign-in form (guidetopharmacology.org's pages
  to /login.jsp at http 200, 2026-11-28): a wall, the archives asked first.
- a link that lands on the page of a site with routes of its own (a doi
  link on a pub2web article): read by those routes (2026-11-28).

every answer is a models.Page. a page that could not be read carries
`error`, a degraded one says so in `notes`, and routes that failed before
the answer are listed in `tried`. nothing that failed is cached. a reply
that is not the whole page says why in its notes (cut at max_chars or at
fetch_many's budget, an archived copy and its date, a reader or a browser).
"""

import asyncio
import base64
import contextlib
import contextvars
import hashlib
import html as html_lib
import html.entities as html_entities
import io
import json
import ipaddress
import logging
import posixpath
import random
import re
import socket
import time
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from itertools import pairwise
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

import trafilatura
from curl_cffi.requests.exceptions import DNSError, RequestException
from pydantic import ValidationError
from selectolax.parser import HTMLParser
from trafilatura.settings import Document

from . import anubis, browser, formats, forums, frontends, jsonshape, net, nextcalls, ocr, onion, pdftext, sites, tolls
from . import extractworker, papers
from .engines import github, google_news
from .engines.common import query_tokens
from .models import FetchReply, Page, reply_json
from .search import flight_owner, lang_code
from .text import (XML_CONTROL_CHARS, chars_for, decode_html, excerpt, head_meta, is_html, is_text, script_chars, tidy,
                   visible_text)
from .text import cut as slice_end

log = logging.getLogger("weltsuche.fetch")

_TLD_LANG = {
    "cn": "zh", "tw": "zh", "hk": "zh", "ru": "ru", "il": "he", "jp": "ja", "kr": "ko",
    "de": "de", "at": "de", "ch": "de", "fr": "fr", "es": "es", "it": "it", "br": "pt",
    "pt": "pt", "pl": "pl", "nl": "nl", "tr": "tr", "ua": "uk", "cz": "cs", "se": "sv",
}

# the article extractor is trusted unless it keeps less than this share of a
# page's visible text. measured: articles, docs and a forum thread kept 53 to
# 99 percent (vinilbox, headfonics, wikipedia, docs.python.org,
# audiosciencereview); rfc 9110 kept 1 percent, a winehq bugzilla page 3
# percent (the menu, not the bug). falling back costs some menu noise around
# the content; not falling back loses the content, so the floor is low.
FULLTEXT_MIN_CHARS = 1000
FULLTEXT_RATIO = 0.2

# an index or list page (a forum's index, a category, a link list) gives the
# extractor nothing to find, and what it keeps is menus and link lists. such
# a text is the page's visible text instead: a line of it counts as menu
# when it is short (MENU_SHORT_CHARS, table rows excepted) or mostly link
# text (formats.link_words), and the rule fires only when link text is
# MENU_LINKED of the characters too, which keeps a poem or a cheat sheet of
# code lines an article. measured on 55 pages (2026-10-31 copy): articles
# had at most 57 percent menu lines and 47 percent menu characters, index
# pages 72 to 100 percent of lines or 71 to 100 percent of characters; link
# share 0.00 to 0.02 for the poem and the cheat sheet, 0.17 to 1.00 for index
# pages
MENU_SHORT_CHARS = 30
MENU_LINES = 0.75
MENU_TEXT = 0.6
MENU_LINKED = 0.1

# trafilatura judges a paragraph of fewer than 30 characters (60 when it ends
# its block) by its links, and drops one with two links or more, nearly all
# short, as a link farm. anond.hatelabo.jp links the words of its posts to
# its keyword pages, so 6 of the 19 lines of the post 20160215171759 were in
# no slice of the page (2026-11-28). such a paragraph has its links unwrapped
# to their text first when it is running text, more of its letters outside
# its links than in them; a menu, a tag line or "Permalink | 記事への反応(0)"
# has more in its links and is judged as before. a longer paragraph keeps its
# links for the fallback extractors, which weigh them: with those unwrapped
# too, wordpress.org/news came back as its footer widgets. measured on nine
# pages (2026-11-28): lines came back on anond.hatelabo.jp, ja.wikipedia.org,
# dic.nicovideo.jp and docs.python.org, and no link list did
LINK_TEST_MAX_CHARS = 60

# past this much html the article extractor is not run, and the page is its
# whole visible text (3.6 s for 32 mb). measured 2026-10-20: trafilatura took
# about 2.1 s per mb up to 8 mb and 161 s for 32 mb, holding the gil up to
# 22.5 s at a time, so every tool call of the session stalled with it
EXTRACT_MAX_CHARS = 4_000_000
# a page's title, author, date and site name sit in its head and the start
# of its body; trafilatura reads them there in 0.16 s whatever the page's size
META_CHARS = 200_000
# no cap on a page's links: one of 60,000 "Reply | Quote" paragraphs took
# 80 s through trafilatura, and a cap of 5,000 links gave long wikipedia
# articles (5,300 to 6,800 links, 5 to 8 s through it) and forum threads
# their menus as text. the worker that extracts is killed at
# EXTRACT_DEADLINE_S, and such a page is its visible text (_extracted)
# the exhaustive date search took 9 of the 11 seconds on rfc 9110
_DATES = {"extensive_search": False, "original_date": True}
_WHOLE_TEXT = "no main text found: this is the page's whole visible text, menus included"

# a bot wall is a short page: reddit's had 124 characters of text, winehq's
# anubis page about 1,100, cloudflare's interstitial a few hundred. a longer
# page that says "just a moment" is an article. the weak markers ("captcha",
# "access denied") count only in the text of a page of a few lines, never in
# its source: a page may load a captcha script for its comment form.
WALL_MAX_CHARS = 2000
WEAK_WALL_MAX_CHARS = 600

# verification interstitials seen on frontend instances and imdb. too
# ordinary for a search results page, decisive on a page this short.
_WALL_PHRASES = (
    "checking you are not a bot", "verification process may take",
    "verify that you're not a robot", "verify that you are not a robot",
    # nitter instances behind "gandalf" (2026-11-24: read as the profile page)
    "is checking your connection", "gandalf_redir", "/.gandalf/check",
    "ddos protection by", "please wait while we verify", "enable javascript to continue",
    # the human check behind gitlab.freedesktop.org's anubis gate ("viewing
    # this content requires a quick verification. please type <word> in the
    # box", 2026-11-24). its forms are not filled: the check is meant for
    # people, and its own hidden text calls them honeypots
    "requires a quick verification", "<title>verification required", "/.within.website/api/register-bot",
    # fastly's client challenge: its assets under /_fs-ch-<id>/, its text in <noscript>, which the visible text
    # drops; jstor's came back as a 321-character article (2026-12-03). the path as the source quotes it, so a
    # short post that names it is no wall
    '"/_fs-ch-', "'/_fs-ch-",
    # imperva's "pardon our interruption" page: pokemoncenter.com's came back as 616 characters of text (2026-12-03)
    "made us think you were a bot",
)
# walls that count only in a short page's visible text, never in its
# source: an embed's script may carry the phrase for its own fallback.
# ncbi's cookie check (http 203) sets a cookie by script and reloads;
# idealo's interstitial showed only "powered and protected by / privacy"
# (2026-11-24). autoopt.ru's check, 1,770 characters, asks to "confirm that
# you are not a robot" and "подтвердить, что вы не робот" in ten languages
# (eval obscure-yazda-267-nozzle, 2026-11-28); text only, as a captcha
# widget's script may carry the words for a form's error message
_WALL_TEXT_PHRASES = ("cookies must be enabled", "powered and protected by", "confirm that you are not a robot",
                      "confirm that you're not a robot", "что вы не робот")
# the words of a captcha for a person (browser.CAPTCHA_MARKERS) count like
# the weak markers, in the text of a page of a few lines: jina's text of
# dxy.cn's captcha, 134 characters ending in "进行人机验证", came back as the
# page (2026-11-28), and "人机验证" names any captcha too (six times in the
# 926 characters of luosimao.com's product page, 2026-11-28). left out are
# the words a normal page shows in a form or a title: "验证码" (the login box
# of a zhihu article jina read as 1,814 characters, 2026-11-25), "введите
# символы" (a form's captcha field), "я не робот" (the russian title of a
# korean drama, and posts quote the captcha's button)
_FORM_WORDS = ("验证码", "введите символы", "я не робот")
_CAPTCHA_WORDS = tuple(m for m in browser.CAPTCHA_MARKERS if m not in _FORM_WORDS)

# a page that says it shows nothing without javascript: hn.algolia.com
# "this page will only work with javascript enabled", quora "please enable
# javascript and refresh the page to continue" (2026-11-24). looked for in
# the visible text of a page of a few lines only (an article may ask its
# readers to enable javascript for the comments), and as a link to
# enable-javascript.com in the source (substack's check page on
# garymarcus.substack.com links nowhere else)
_JS_NOTICE = re.compile(
    r"javascript\W{0,3}(?:\w+\W+){0,3}?(?:enabled?|activated?|aktiviert|aktivieren|eingeschaltet|erforderlich|"
    r"required|needed|disabled|deaktiviert|turned on|habilitado|attivato|включ[её]н)\b"
    r"|\b(?:enable|activate|aktivieren|aktiviere|einschalten|turn on|requires?|benötigt|needs?|habilita|attiva|"
    r"включите)\W+(?:\w+\W+){0,3}?javascript"
    # scripts without spaces between words: "javascriptを有効にして", "请启用javascript"
    r"|javascript.{0,12}(?:有効|启用|啟用|开启|開啟|활성화)|(?:启用|啟用|开启|開啟).{0,6}javascript", re.I)
_JS_SOURCE_MARKERS = ("enable-javascript.com",)

# pages that say at http 200 that the content is gone: bilibili's "视频去哪了呢?"
# page for a removed video, which goes back to the home page in three
# seconds (2026-11-24). a short page's visible text only
_GONE_PHRASES = ("视频去哪了呢", "视频不见了")

# less article text than this from a big html body means the text is built
# by javascript (smzdm: 349 characters of buttons out of 180 kb of html);
# so does a page of fewer than TINY_CHARS that runs scripts, whatever its
# size (gitlab.gnome.org's project page: "gtk / Loading", 11 characters of
# a small html, 2026-11-24). such a page is rescued like a failure, by the
# routes that run its javascript (_load)
THIN_CHARS = 500
THIN_HTML_BYTES = 20000
TINY_CHARS = 150
# the words of the note such a page carries, which _built_by_js looks for
_JS_BUILT = "the page is built by javascript"
# a text this short that mentions javascript is a page's "turn on
# javascript" notice, whatever its language: notices write the word in latin
# letters ("您需要允许该网站执行 JavaScript" came back as an article, 2026-10-30)
JS_NOTICE_CHARS = 300
# each part of the data a javascript page carries (formats.structured) is
# kept up to this many characters of json
DATA_PART_CHARS = 500_000
# json is parsed whole, and parsed json costs 24 to 39 times its text
# (measured 2026-10-30): json past this share of MEMORY_CAP_MB is shown as
# text, and a page's data blocks past it are left out
JSON_SHARE = 128

# a reader's text of a wall carries the site's menus and footer: amazon's
# continue-shopping page came back from jina as 2,437 characters, zeit.de's
# block page as 3,198 (2026-11-24); its walls are judged up to this length
READER_WALL_MAX_CHARS = 6000

# a pdf is read page by page (pdftext) for this long, under the bound of the
# extraction (EXTRACT_DEADLINE_S), so the reply says how far it read
PDF_DEADLINE_S = 35
# the extraction of a page (_document) runs in a worker process
# (extractworker.py) that is killed at this bound: a pdf stops itself at
# PDF_DEADLINE_S, and the rest is the time to send its text back
EXTRACT_DEADLINE_S = PDF_DEADLINE_S + 5
# the words of the note of a pdf read in part, by which a reply finds it (_reply)
_PDF_MORE = "more pages follow"
# an office document is read from disk member by member under formats' zip
# caps; one past this is refused, since a cut zip cannot be opened (its
# directory is at its end)
DOCUMENT_MAX_BYTES = 64 << 20

# the most feed items and sitemap urls one list holds
FEED_ITEMS = 50
SITEMAP_URLS = 1000

# the error of a text document without text (also the wayback index's answer
# when it lists no capture, see _wayback_capture)
_EMPTY_DOC = "the document is empty"
# the error of a pdf no page gave text of, here and in repo's read of one
PDF_NO_TEXT = "the pdf gave no text: no text layer, and ocr read none (the notes say why)"

# part of every cached page's key; raise it when the reply document changes,
# so pages cached by an older version are read again. 3: models.Page. 4:
# inline markup no longer splits words, <noframes> json is no page text, an
# author the page does not back is dropped, blocks the extractor glued are
# lines again (2026-11-24). 5: javascript shells, reader walls and front
# pages a deep link was sent to are no content, archive copies get a key of
# their own (2026-11-24). 6: forum threads post by post, the visible text
# past EXTRACT_MAX_CHARS and for menu pages, javascript notices and script
# pages, binary and gzip bodies judged by their bytes, office documents,
# feeds and sitemaps as lists, json as json, a javascript page's data, every
# page of a pdf, html at a file's address noted, and no page under an
# address that holds an onion address (2026-11-24). 7: short paragraphs of
# running text keep the words of their links, a captcha's words make a page
# of a few lines a wall, a publisher page whose script puts the article in
# (papers.SCRIPT_LOADED) is read as its open copy, or through the browser
# when there is none, and a pmc copy's jats text keeps its tables
# (2026-11-28). 8: a page's date is kept only when its metadata explicitly
# declares it; trafilatura's heuristic guess is dropped (2026-11-28). 9:
# pubmed records from efetch's xml with their pmc full text, pmc articles
# from their jats xml, pub2web articles with their tables in place
# (2026-11-28). 10: a redirect to a sign-in form is a wall (its form was
# kept as the page), a link that lands on a site's page is read by that
# site's routes, authors' entities are decoded, a doi link has no note that
# its page may be gone, images are read by ocr (2026-11-28). 11: a redirect
# to a check for robots and a page that asks to confirm one is not a robot
# are walls (autoopt.ru's captcha was kept as the page), a pdf read in part
# is not cached, a site route's page keeps what it tried, pub2web articles
# keep their authors and their references on one line (2026-11-28). 12: a
# page with many links goes through the article extractor, a pdf read in
# part holds its settled pages and is read on by the next fetch from the
# pages kept under _pdf_key (2026-11-30).
DOC_VERSION = 12

# an archived copy a rescue read is cached this long, under a key of its own
# that only a fetch with rescues reads: the live page is read again soon
# after it is back, and fetch(rescue=False) never gets a copy (review
# 2026-11-24: under the live key a 503 of one minute hid the page for a day)
ARCHIVE_CACHE_TTL_S = 3600

# route racing (see _race): the next route starts when one fails, or when
# the running ones have taken this long without an answer; at most this
# many run at once. a dead frontend fails in a second or two, a slow one
# holds a route for TIMEOUT_S, and a toll can take several seconds.
HEDGE_AFTER_S = 6.0
MAX_PARALLEL = 2

# focus (see _focus): the text is cut into passages of about this many
# characters, whole lines where the lines allow it
FOCUS_PASSAGE_CHARS = 600
# passages naming two or more words of a focus it takes before those naming
# only one of them (and no word of `then`) are left out
FOCUS_STRONG_MIN = 3

# tolls (tolls.py) answered in one page load, anubis aside: a cookie check
# can hand over to a meta refresh, a meta refresh to a page that sets a
# cookie. a third is a block
MAX_TOLLS = 2
# a gate (anubis, a toll) is a small page: meta refreshes, cookie checks and
# interstitials run from 1 to 40 kb. a bigger body is the page itself and is
# not decoded on the event loop just to look for one
GATE_MAX_BYTES = net.GATE_MAX_BYTES

# the time a fetch keeps for itself out of FETCH_DEADLINE_S: the rescues
# stop this long before it, so the reply can still say what was tried
# instead of "timed out". the site routes leave the rescues RESCUE_RESERVE_S
# of it (at most a quarter of what is left), and a rescue is not begun with
# less than RESCUE_MIN_LEFT_S left
DEADLINE_MARGIN_S = 3.0
RESCUE_RESERVE_S = 25.0
RESCUE_MIN_LEFT_S = 4.0
# a site route that bounds its slow part by the end of the race of routes
# (route_left) stops this long before it, to build its page and hand it back
ROUTE_MARGIN_S = 2.0

# the rescue by other browser profiles: at most PROFILE_RESCUES of them, each
# of another tls family than IMPERSONATE and than each other, in the order of
# IMPERSONATE_FALLBACKS (safari, then firefox), each after a pause of
# JITTER_S. the five went out back to back; safari won 56 of 70 profile
# rescues, the other four 14 together, and 176 urls tried all five in vain
# (log, 2026-11-30). a host on which every profile failed is not asked
# under them again for PROFILES_FAILED_TTL_S
PROFILE_RESCUES = 2
PROFILES_FAILED_TTL_S = 3600


def guess_lang(url):
    host = url.split("/")[2].lower() if "://" in url else ""
    tld = host.rsplit(".", 1)[-1] if "." in host else ""
    return _TLD_LANG.get(tld, "en")


# types a server sends when it does not know what it serves (octet-stream,
# zip, force-download): the first bytes tell. python's own feed came back as
# "not a text document (application/octet-stream)", and a document behind
# download.php?id=5 served as application/force-download was not downloaded
# at all (2026-10-30 trials). an undeclared type is read as text, as before
_SNIFFED = formats.GENERIC_TYPES - {""}
# gzip by its type: a sitemap.xml.gz, a packed feed; _document unpacks it
_GZIP_TYPES = ("application/gzip", "application/x-gzip", "application/x-gunzip", "application/gzip-compressed")
_READS = "fetch reads html, text, json, feeds, pdf, office documents and images (by ocr)"
_BINARY = "a binary file served as {}; " + _READS


def readable(ctype, url=""):
    """whether a body of this content type is worth downloading: html, xml,
    text, json, pdf, undeclared, an office document (formats.office_kind),
    an image ocr reads (ocr.IMAGE_TYPES), or a generic or gzip type, which
    _worth judges by its first bytes. audio, video and archives are not, nor
    an event stream: it never ends, and a download goes on while data keeps
    coming (net._read)."""
    if ctype == "text/event-stream":
        return False
    if ctype in _SNIFFED or ctype in _GZIP_TYPES:
        return True
    return (is_text(ctype) or is_html(ctype, b"") or "pdf" in ctype or ctype in ocr.IMAGE_TYPES
            or formats.office_kind(ctype, url, b"") is not None)


def _worth(ctype, url, head):
    """whether a body of a generic or gzip type is worth reading by its first
    bytes `head`: a pdf, an office document, an image ocr reads, or text,
    which holds no nul byte where other images, audio, video and archives
    do; gzip by what its start unpacks to, so a packed feed is read and a
    .tar.gz is not. a gzip type without gzip's magic number came unpacked
    already (see _document)."""
    if ctype not in _SNIFFED and ctype not in _GZIP_TYPES:
        return True
    if head.startswith(formats.GZIP_MAGIC):
        head = formats.gzip_start(head)
        if not head:
            return False
    return (b"\0" not in head or head.startswith(b"%PDF-") or ocr.is_image(head)
            or formats.office_kind(ctype, url, head) is not None)


def _max_bytes(config, ctype):
    """the most of a body of this content type that fetch downloads: a pdf
    up to PDF_MAX_BYTES (pdftext reads it from the spill file with bounded
    memory), an image up to ocr.IMAGE_MAX_BYTES, html and text up to
    FETCH_MAX_BYTES (parsed in memory), any other readable body (an office
    document, a generic or gzip type) up to DOCUMENT_MAX_BYTES; with the
    name the cut note gives it."""
    if "pdf" in ctype:
        return config.PDF_MAX_BYTES, "PDF_MAX_BYTES"
    if ctype in ocr.IMAGE_TYPES:
        return ocr.IMAGE_MAX_BYTES, "ocr.IMAGE_MAX_BYTES"
    if is_text(ctype) or is_html(ctype, b""):
        return config.FETCH_MAX_BYTES, "FETCH_MAX_BYTES"
    return DOCUMENT_MAX_BYTES, "DOCUMENT_MAX_BYTES, fixed in fetch.py"


def _spilled(ctype):
    """whether navigate keeps a body of this type in a spill file: anything
    that is no html or text may run to DOCUMENT_MAX_BYTES or PDF_MAX_BYTES."""
    return not (is_text(ctype) or is_html(ctype, b"")) or "pdf" in ctype


def _json_chars(config):
    """the most characters of json parsed for one page (JSON_SHARE)."""
    return int(config.MEMORY_CAP_MB * 1e6 / JSON_SHARE)


# where a page names its author for the extractor to find: a byline element
# (rel or itemprop "author", an id or class with "author" or "byline" in it,
# "authority" excepted), and its metadata (meta tags, json-ld)
# no repeat reads past the next "<" (in a byline's value, past the next "="
# either): with [^>] and .*?, each of 24 kB of "<meta " read to the end, 2.8 s
# in a thread that holds the gil (review 2026-11-25)
_BYLINE = re.compile(r"""\b(?:rel|itemprop|class|id)\s*=\s*["']?[^"'<>=]*?(?:author(?!it)|byline)""", re.I)
_META_CONTENT = re.compile(r"""<meta\b[^<>]*?\bcontent\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
_JSON_LD = re.compile(r"""<script\b[^<>]*application/ld\+json[^<>]*>([^<]*(?:<(?!/?script\b)[^<]*)*)</script>""", re.I)
# citation_author tags declare authors verbatim; matched in both attribute orders
_CITATION_AUTHOR_RE = re.compile(
    r'<meta\b[^<>]*\bname\s*=\s*["\']citation_author["\'][^<>]*\bcontent\s*=\s*(?:"([^"]*)"|\'([^\']*)\')'
    r'|<meta\b[^<>]*\bcontent\s*=\s*(?:"([^"]*)"|\'([^\']*)\')\s*[^<>]*\bname\s*=\s*["\']citation_author["\']',
    re.I
)


# <time datetime="2023-11-10"> and <time datetime="2023-11-10T14:30Z"> are
# a common explicit date declaration on news and blog pages
_DATE_TIME_ELEM = re.compile(r'<time\b[^<>]*\bdatetime\s*=\s*(?:"([^"]*)"|\'([^\']*)\')[^<>]*>', re.I)


def _backed_date(date, html):
    """the extractor's date when the page explicitly declares it in metadata
    (meta tags, json-ld, or a <time datetime="..."> element). trafilatura
    guesses a date from body text when no metadata names one: wikipedia's
    world war ii article got 2001-11-10 (2026-10-05). a guess the page does
    not back is dropped."""
    if not date:
        return ""
    # trafilatura returns dates in YYYY-MM-DD form; take the date portion
    day = date[:10]
    if len(day) < 10 or not all(c.isdigit() or c == "-" for c in day):
        return ""
    head = html[:300_000]
    # all meta tag content values and json-ld blocks cover the common
    # explicit date meta properties (article:published_time, og:...,
    # datePublished, DC.Date, citation_publication_date, ...)
    declared = " ".join(a or b for a, b in _META_CONTENT.findall(head))
    declared += " " + " ".join(_JSON_LD.findall(head))
    declared += " " + " ".join(a or b for a, b in _DATE_TIME_ELEM.findall(head))
    return date if day in declared else ""


def _backed_author(author, html):
    """the extractor's author when the page backs it: named in its metadata
    or in an element marked as a byline. on a page without either, the
    extractor guesses from class names: wikipedia's world war ii article came
    back with the author "Authority control databases" (its
    authority-control box), a docs page with a navigation heading
    (2026-10-05). a guess the page does not back is dropped."""
    name = author.split(";")[0].strip().lower()
    if not name:
        return ""
    head = html[:300_000]
    low = head.lower()
    declared = " ".join(a or b for a, b in _META_CONTENT.findall(head)) + " " + " ".join(_JSON_LD.findall(head))
    if name in declared.lower():
        return author
    # the name inside, or right after, the element that marks the byline
    if any(name in low[m.start(): m.end() + 600] for m in _BYLINE.finditer(head)):
        return author
    return ""


# _unglue's bounds: the edge of a line it looks for, and how much work it
# takes on (lines times article characters) before it leaves a page as it is
UNGLUE_EDGE_CHARS = 24
UNGLUE_MAX_WORK = 400_000_000


def _unglue(article, visible):
    """the article with a line break back where two blocks of the page meet
    and the extractor left nothing between them. trafilatura merges the
    blocks of a card into one paragraph without a space: "3 hrs
    agoBusinessFaisal Islam" on bbc.com/news (80 such joins in 6,765
    characters), "Nov 11, 2017Software 2.0I sometimes" on a medium profile
    (2026-11-24). the visible text has those blocks on lines of their own, so
    where the end of one line and the start of the next stand glued in the
    article, they are put on two lines again. an edge of fewer than three
    characters, or one of digits only, is too common to look for; a line
    that short between two others (a list's number, a "·") goes with the
    line after it: "Most watched1Watch: ..." becomes "Most watched" and
    "1 Watch: ..."."""
    lines = [line.strip() for line in visible.split("\n") if line.strip()]
    if len(lines) < 2 or len(lines) * len(article) > UNGLUE_MAX_WORK:
        return article
    for i, (a, b) in enumerate(pairwise(lines)):
        tail, head, mid = a[-UNGLUE_EDGE_CHARS:].lstrip(), b[:UNGLUE_EDGE_CHARS], ""
        if len(head) < 3 and i + 2 < len(lines):
            mid, head = head, lines[i + 2][:UNGLUE_EDGE_CHARS]
        if len(tail) < 3 or len(head) < 3 or not any(c.isalpha() for c in tail + head):
            continue
        glued = tail + mid + head
        if glued in article:
            article = article.replace(glued, f"{tail}\n{mid} {head}" if mid else f"{tail}\n{head}")
    return article


def _meta(html, doc):
    """title and description from <head>, and whatever trafilatura's `doc`
    found over them, the author and date only when the page backs them."""
    meta = head_meta(html)
    if isinstance(doc, Document):
        for key in ("title", "author", "date", "sitename", "description"):
            meta[key] = getattr(doc, key, None) or meta.get(key, "")
        # citation_author tags are authoritative: take each value as written and
        # join with "; "; trafilatura splits "Last, First" on the comma so
        # "Vaswani, Ashish" and "Shazeer, Noam" came back as
        # "Vaswani; Ashish; Shazeer; Noam" (seen 2026-11-28)
        # an attribute's value as written, entities and all: springer's "M&#248;ller" (2026-11-28)
        authors = [html_lib.unescape(a or b or c or d) for a, b, c, d in _CITATION_AUTHOR_RE.findall(html[:200_000])
                   if (a or b or c or d)]
        meta["author"] = "; ".join(authors) if authors else _backed_author(meta.get("author") or "", html)
        # only keep the date when the page's metadata explicitly names it;
        # trafilatura guesses from body text when no metadata does, and those
        # guesses are wrong: wikipedia's world war ii article got 2001-11-10
        # (2026-10-05)
        meta["date"] = _backed_date(meta.get("date") or "", html)
    return meta


def _declared_body(html, tree):
    """the post body declared in the page's structured data: the text
    content of an element marked itemprop="text" (a blog or forum post's
    body, as schema.org marks it) or a json-ld articleBody; empty string
    when neither is found. used when trafilatura found no article text to
    recover short posts it dropped (anond.hatelabo.jp's two-line post, a
    div under 100 chars with a link in an h3 sibling, 2026-11-28)."""
    if tree is not None:
        nodes = tree.xpath("//*[@itemprop='text']")
        if nodes:
            text = nodes[0].text_content().strip()
            if text:
                return text
    for m in _JSON_LD.finditer(html[:META_CHARS]):
        try:
            data = json.loads(m.group(1))
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            body = data.get("articleBody") or ""
            if isinstance(body, str) and body.strip():
                return body.strip()
    return ""


def _inline_links_unwrapped(tree):
    """`tree` (from trafilatura.load_html) with the links of each short
    paragraph of running text unwrapped to their text, so that the
    extractor's link test does not take the paragraph for a link farm
    (LINK_TEST_MAX_CHARS). the text keeps no links anyway (include_links
    is off)."""
    for p in tree.xpath("//p[count(.//a) > 1]"):
        text = p.text_content()
        if len(" ".join(text.split())) >= LINK_TEST_MAX_CHARS:
            continue
        links = p.findall(".//a")
        linked = sum(c.isalnum() for a in links for c in a.text_content())
        if sum(c.isalnum() for c in text) - linked > linked:
            for a in links:
                a.drop_tag()
    return tree


# react's streaming render sends a suspended part last, hidden in <div hidden id="S:n">, with a script that puts it
# where <template id="B:n"> stands ($RC("B:n","S:n"), or $RR("B:n","S:n",[styles]) when it brings stylesheets) or
# a segment over its placeholder ($RS("S:n","P:n")); react's ReactFizzConfigDOM.js. the extractor saw the part at
# the page's end: lesswrong's tag pages came back without the tag's text (2026-12-03)
_STREAMED = re.compile(r'\$(RC|RR|RS)\("([^"]+)","([^"]+)"')


def _streamed_in_place(tree):
    """`tree` (from trafilatura.load_html) with react's streamed parts moved
    to where the page's own script puts them (_STREAMED)."""
    calls = [call for script in tree.iter("script") for call in _STREAMED.findall(script.text or "")]
    if not calls:
        return tree
    ids = {el.get("id"): el for el in tree.iter() if isinstance(el.tag, str) and el.get("id")}
    for call, first, second in calls:
        part, spot = (ids.get(first), ids.get(second)) if call == "RS" else (ids.get(second), ids.get(first))
        # react's spot is always a <template>; any other pair (one id twice, a spot inside its part) is not
        # react's, and moving it raised or emptied the part (2026-12-03)
        if (part is None or spot is None or spot.tag != "template" or part is spot or part.getparent() is None
                or spot.getparent() is None or any(a is part for a in spot.iterancestors())):
            continue
        if part.text and part.text.strip():
            previous = spot.getprevious()
            if previous is None:
                spot.getparent().text = (spot.getparent().text or "") + part.text
            else:
                previous.tail = (previous.tail or "") + part.text
        for child in list(part):
            spot.addprevious(child)
        part.drop_tree()
        # load_html drops comments, so an $RC fallback's end (<!--/$-->) is gone: the fallback, a skeleton or
        # "loading", stays behind the part
        spot.drop_tree()
    return tree


# the words of a page's title that name its subject: letters only, the part
# after its last separator (the site's name) left out
_TITLE_WORD = re.compile(r"[^\W\d_]{4,}")
_WORD = re.compile(r"\w+")
_TITLE_SEPARATOR = re.compile(r"\s[|\-–—·:]\s")
# scripts written without spaces between words have no words to look for
_UNSPACED = re.compile("[฀-໿က-႟ក-៿぀-ヿ㐀-䶿一-鿿]")


def _misses_title(article, visible, title):
    """whether the extractor took a block that is not the page's: its main
    text holds none of the title's words while the visible text holds at
    least two, and it is not shown below them. vinted's item pages came back
    as 13,816 characters of a cookie dialog that is not below the item's
    title (34 cached pages), rlsnet's search pages as the "are you a health professional"
    modal shown above the heading (2026-12-03)."""
    if not title or _UNSPACED.search(title):
        return False
    parts = _TITLE_SEPARATOR.split(title)
    words = {w.lower() for w in _TITLE_WORD.findall(" ".join(parts[:-1]) if len(parts) > 1 else title)}
    # words alone: the extractor and the visible text space and punctuate the same block differently
    article = " ".join(_WORD.findall(article.lower()))
    if len(words) < 2 or any(w in article for w in words):
        return False
    visible = " ".join(_WORD.findall(visible.lower()))
    found = [visible.find(w) for w in words if w in visible]
    if len(found) < 2:
        return False
    # a text under the heading is the page's even when it inflects the title's words or the title is the site's
    # name: an article after an <h1> outside it was swapped for the menus (2026-12-03)
    start = visible.find(article[:80])
    return start < 0 or start < min(found)


def _extract(html, url, main_text=True):
    """(text, meta, notes, visible, kind): a forum thread post by post when
    its software is known (forums.py, kind "thread"), else the article when
    the extractor found a sound one, otherwise the page's visible text, and
    a note saying which. the note leads with what the reply holds: "the
    article extractor kept 326 of 5462 characters" read as if 326 came back
    (weak-model trial 2026-10-30). `main_text=False`: the visible text, for a
    page whose extraction was stopped at EXTRACT_DEADLINE_S (_extracted)."""
    if not main_text:
        doc = trafilatura.extract_metadata(html[:META_CHARS], default_url=url, date_config=_DATES)
        visible = visible_text(html)
        note = f"{_WHOLE_TEXT}; the search for the main text was stopped after {EXTRACT_DEADLINE_S}s"
        return visible, _meta(html, doc), [note], visible, "article"
    forum = forums.thread(html, url)
    if forum is not None:
        text, meta, notes = forum
        return text, meta, notes, visible_text(html), "thread"
    visible = visible_text(html)
    if len(html) > EXTRACT_MAX_CHARS:
        doc = trafilatura.extract_metadata(html[:META_CHARS], default_url=url, date_config=_DATES)
        note = f"{_WHOLE_TEXT}; {len(html):,} characters of html are too many to look for the main text in"
        return visible, _meta(html, doc), [note], visible, "article"
    tree = trafilatura.load_html(html)
    # None for markup trafilatura cannot parse, to which bare_extraction answered None too
    doc = found = None
    if tree is not None:
        # the metadata before the unwrap, which drops a byline's <a rel="author"> and the author with it
        found = trafilatura.extract_metadata(tree, default_url=url, date_config=_DATES)
        doc = trafilatura.bare_extraction(_inline_links_unwrapped(_streamed_in_place(tree)), url=url,
                                          include_comments=False,
                                          include_tables=True, include_links=False, favor_recall=True)
    # isinstance, not "is not None": bare_extraction may answer with no Document at all
    article = tidy(doc.text or "") if isinstance(doc, Document) else ""
    # trafilatura's metadata with its Document only, as bare_extraction gave it: a page it found
    # no text in keeps what its <head> says
    meta = _meta(html, found if isinstance(doc, Document) else None)
    if not article:
        declared = _declared_body(html, tree)
        if declared:
            return declared, meta, ["(body from page metadata)"], visible, "article"
        return visible, meta, ["no article body found; this is the page's visible text"], visible, "article"
    if _misses_title(article, visible, meta.get("title")):
        note = f"{_WHOLE_TEXT} (what looked like the main text held no word of the page's title)"
        return visible, meta, [note], visible, "article"
    if len(visible) > FULLTEXT_MIN_CHARS and len(article) < FULLTEXT_RATIO * len(visible):
        note = (f"{_WHOLE_TEXT} (what looked like the main text was only {len(article):,} of its "
                f"{len(visible):,} characters)")
        return visible, meta, [note], visible, "article"
    lines, chars, linked = _menu_share(article, html)
    if visible.strip() and (lines >= MENU_LINES or chars >= MENU_TEXT) and linked >= MENU_LINKED:
        note = (f"{_WHOLE_TEXT}: what looked like the main text was menus and links ({lines:.0%} of its lines), an "
                f"index or list page; the links tool lists its links with their addresses")
        return visible, meta, [note], visible, "article"
    return _unglue(article, visible), meta, [], visible, "article"


def _menu_share(article, html):
    """(share of lines, share of characters) of `article` that are menu: a
    line that is short (MENU_SHORT_CHARS; a table row's cells are short by
    nature and count only by their links) or mostly link text, its words
    taken from the page's links as often as they stand there; and the share
    of its characters that are link text."""
    words = formats.link_words(html)
    lines = menu_lines = chars = menu_chars = all_linked = 0
    for line in article.split("\n"):
        row = line.lstrip().startswith("|")
        tokens = line.replace("|", " ").split() if row else line.strip(" \t-*#>").split()
        if not tokens or (row and all(set(t) <= set("-:") for t in tokens)):
            continue  # blank, or a table's |---| line
        size = linked = 0
        for token in tokens:
            size += len(token)
            if words[token] > 0:
                words[token] -= 1
                linked += len(token)
        lines += 1
        chars += size
        all_linked += linked
        if linked * 2 >= size or (not row and size < MENU_SHORT_CHARS):
            menu_lines += 1
            menu_chars += size
    return (menu_lines / lines, menu_chars / chars, all_linked / chars) if lines else (0.0, 0.0, 0.0)


def _plain_quotes(text):
    return text.replace("’", "'").replace("“", '"').replace("”", '"')


def _wall(html, visible, limit=WALL_MAX_CHARS):
    """the refusal phrase that makes a short page (up to `limit` characters
    of visible text) a bot wall, or None."""
    if len(visible) > limit:
        return None
    head, text = html[:20000].lower(), _plain_quotes(visible.lower())
    strong = (next((m for m in net.STRONG_MARKERS + _WALL_PHRASES if m in head or m in text), None)
              or next((m for m in _WALL_TEXT_PHRASES if m in text), None))
    if strong or len(visible) > WEAK_WALL_MAX_CHARS:
        return strong
    return next((m for m in net.WEAK_MARKERS + _CAPTCHA_WORDS if m in text), None)


def _needs_js(html, visible):
    """the words with which a short page says it needs javascript to show
    anything (see _JS_NOTICE), or None."""
    if len(visible) > WALL_MAX_CHARS:
        return None
    if len(visible) <= WEAK_WALL_MAX_CHARS:
        m = _JS_NOTICE.search(visible)
        if m:
            return " ".join(m.group(0).split())
    head = html[:20000].lower()
    marker = next((m for m in _JS_SOURCE_MARKERS if m in head), None)
    if marker is None and len(visible.strip()) < JS_NOTICE_CHARS and "javascript" in visible.lower():
        # the pattern above missed "您需要允许该网站执行 JavaScript" (no 启用 or 开启
        # next to it), which came back as an article (2026-10-30 copy's trials)
        return " ".join(visible.split())
    return marker


def _soft_404(visible):
    """the words with which a short page says its content is gone, or None."""
    if len(visible) > WEAK_WALL_MAX_CHARS:
        return None
    return next((p for p in _GONE_PHRASES if p in visible), None)


def _built_by_js(page):
    """whether a page read without error carries the note of a page built by
    javascript (see THIN_CHARS): too little text to be the page."""
    return not page.error and any(_JS_BUILT in n for n in page.notes)


def http_error(status, retry_after=None, marker=None):
    """the error text of an http status, saying when a retry can help."""
    text = f"http {status}" + (f" ({marker})" if marker and marker != f"http {status}" else "")
    if status == 429 or status >= 500:
        wait = f"retry in {retry_after}s" if retry_after is not None else "worth a retry later"
        return f"{text}: the server is busy or failing, {wait}"
    return text


def _incomplete(what, cut):
    """the error of a download a cut leaves unreadable: a stalled or broken
    one may pass, one past the size limit will not."""
    if net.slow_cut(cut):
        return f"network error, worth a retry later: the {what} is incomplete ({cut}); a cut one cannot be read"
    return f"too large: the {what} is incomplete ({cut}); a cut one cannot be read"


def _document(url, final, status, content_type, body, cut, raw, short=False, retry_after=None, headers=None,
              unpack_max=formats.XML_MAX_CHARS, json_chars=None, main_text=True, pdf_kept=None, pdf_out=None,
              djvu_included=None):
    """a loaded page as a models.Page, from `body`, bytes or a binary file
    (navigate's spill), and the response's `headers`. cpu-bound (extraction,
    pdf and document parsing), so it runs in a thread. `short`: the page is
    short by design (an embed), so little text is not a sign of a javascript
    page. without `raw` a feed or a sitemap is a list, json is json, an
    office document or a csv a document; a gzip body is read as what it
    unpacks to, up to `unpack_max` bytes. json past `json_chars` characters
    (None: no limit) is not parsed. `main_text=False` gives an html page its
    visible text without the article extractor. `pdf_kept` and `pdf_out`:
    a pdf read on from former reads (_pdf_page). `djvu_included`: name ->
    base64 of the files of its folder a djvu page includes (_djvu_files)."""
    headers = headers or {}
    ctype = content_type.split(";")[0].strip().lower()
    base = {"url": url, "via": "" if _same_page(final, url) else final, "status": status, "content_type": ctype,
            "partial": net.slow_cut(cut)}
    fh = io.BytesIO(body) if isinstance(body, (bytes, bytearray)) else body
    if status >= 400:
        text = fh.read(20000).decode("utf-8", "replace")
        # a frontend's own error page that blames the site behind it, served as a 404: the instance's
        # failure, which frontends.park_reason took for a post that is gone (redlib, 2026-11-28)
        marker = net.challenge_marker(status, final, text, headers=headers) or frontends.upstream_refused(text)
        return Page(**base, error=http_error(status, retry_after, marker))
    if not readable(ctype, final):
        return Page(**base, error=f"not a text document ({ctype}); {_READS}")
    notes = [cut] if cut else []
    head = fh.read(net.SNIFF_BYTES)
    fh.seek(0)
    if not _worth(ctype, final, head):
        return Page(**base, error=_BINARY.format(ctype))
    # a download's own file name, for an address without one (download.php?id=5)
    name = formats.disposition_name(headers.get("content-disposition") or "")
    packed = head.startswith(formats.GZIP_MAGIC)
    if packed or ctype in _GZIP_TYPES:
        # a gzip type without gzip's magic number was unpacked on the way:
        # apache's AddEncoding serves a .xml.gz as application/x-gzip with
        # Content-Encoding: x-gzip, which curl decodes (2026-10-31 copy)
        if packed:
            fh, why = formats.gunzip(fh, unpack_max)
            notes.append("unpacked from gzip" + (f"; {why}" if why else ""))
            head = fh.read(net.SNIFF_BYTES)
            fh.seek(0)
        if ctype in _GZIP_TYPES or ctype in _SNIFFED:
            ctype = content_type = ""  # what it unpacked to tells
        name = name or posixpath.basename(urlsplit(final).path)
        name = name[:-3] if name.lower().endswith(".gz") else name
    # by its bytes too: a scan served as application/octet-stream or as a pdf
    if ctype in ocr.IMAGE_TYPES or ocr.is_image(head):
        if not ocr.is_image(head):
            # an error page served as an image: told without loading ocr, which would run in the server's
            # thread for a small body (_extracted sends only images to the worker)
            return Page(**base, error=f"the image is not read: it is no png, jpeg, webp, tiff, gif or bmp file "
                                      f"(served as {ctype})")
        if cut:
            return Page(**base, error=_incomplete("image", cut))
        try:
            text, image_notes = ocr.image_text(fh, PDF_DEADLINE_S)
        except ocr.OcrError as e:
            return Page(**base, error=f"the image is not read: {e}")
        if not text.strip():
            return Page(**base, notes=[*notes, *image_notes], error="ocr found no text in the image")
        return Page(**base, kind="image", notes=["the text in the image, read by ocr; ocr can misread characters",
                                                 *notes, *image_notes], text=text)
    if _is_pdf(ctype, head):
        if cut:
            return Page(**base, error=_incomplete("pdf", cut))
        return _pdf_page(base, notes, fh, pdf_kept, pdf_out)
    office = formats.office_kind(ctype, final, head, name)
    if office:
        # a zip's directory is at its end, so a cut one cannot be opened; a
        # csv is read as far as it came, a djvu up to the page the cut is in
        if cut and office not in ("csv", "djvu"):
            return Page(**base, error=_incomplete(f"{office} document", cut))
        try:
            included = {name: base64.b64decode(data) for name, data in (djvu_included or {}).items()}
            text, title, doc_notes = formats.office_text(fh, office, formats.DOCUMENT_MAX_CHARS, content_type,
                                                         included=included)
        except formats.DocumentError as e:
            return Page(**base, error=f"the {office} document is unreadable: {e}")
        if not text.strip():
            return Page(**base, title=title, error=f"the {office} document holds no text")
        # a djvu is its text layer, or ocr of a page's mask where it has none (2026-11-29), an iwork document
        # its text: the generic "tables as markdown" said otherwise of both (2026-11-28)
        what = {"csv": "a csv table, as a markdown table",
                "djvu": "the text of the djvu document: its text layer, or ocr of a page's mask where it has none",
                "iwork": "the text of the pages, numbers or keynote document"}.get(
            office, f"the text of the {office} document, tables as markdown")
        return Page(**base, kind="document", title=title, notes=[what, *notes, *doc_notes], text=text)
    data = fh.read()
    size, html_doc = len(data), is_html("" if ctype in _SNIFFED else ctype, data)
    text = decode_html(data, content_type)
    del data  # the bytes are done with; on a big page they are memory the parse below needs
    if not raw:
        shaped = _shaped(base, notes, text, ctype, final, json_chars, bool(cut))
        if shaped is not None:
            return shaped
    if not html_doc:
        if not text.strip():
            return Page(**base, error=_EMPTY_DOC)
        return Page(**base, kind="text", notes=notes, text=text)
    return _html(base, notes, text, size, final, raw, short, main_text)


def _is_pdf(ctype, head):
    return "pdf" in ctype or head.startswith(b"%PDF-")


def _pdf_page(base, notes, fh, kept, out):
    """a pdf as a Page. with `kept` ({"pages", "notes"} of former reads, see
    _pdf_kept) its read goes on after the pages kept, its text holds the
    settled pages only (pdftext.read_pdf), a note says how to read on, and
    `out` gets the pages and notes for the next read: a long pdf was cut at
    PDF_DEADLINE_S on every call, so its back half was out of reach of
    offset and focus (a 600-page manual takes 66 s)."""
    try:
        if kept is None:
            text, title, pdf_notes, whole = pdftext.pdf_text(fh, PDF_DEADLINE_S)
            read = None
        else:
            read = pdftext.read_pdf(fh, PDF_DEADLINE_S, kept["pages"])
            text, title, whole = read.text, read.title, read.whole
            pdf_notes = list(dict.fromkeys([*kept["notes"], *read.notes]))
    # pypdf reports a malformed file with its own errors and, deeper in
    # the parser, with plain ones (IndexError, zlib.error, ...); whichever
    # it is, the file cannot be read, and the reply says so
    except Exception as e:  # noqa: BLE001
        return Page(**base, error=f"pdf unreadable: {type(e).__name__}: {e}")
    more = ""
    if read is not None:
        if out is not None:
            out["pdf"] = {"pages": read.pages, "notes": pdf_notes, "total": read.total}
        if len(read.pages) < read.total:
            n = len(read.pages)
            more = (f"pages 1-{n} of {read.total} read so far ({PDF_DEADLINE_S} s of reading a fetch); {_PDF_MORE}: "
                    f"each fetch of this url reads on from page {n + 1} and keeps what it read, so fetch it again "
                    f"(offset={len(text)} starts where this text ends; a focus searches the pages read by then)")
    if not text.strip():
        if more:
            return Page(**base, title=title, notes=[*notes, *pdf_notes],
                        error=f"the pdf gave no text on the pages read so far (the notes say why); {more}")
        # pdftext reads a scan by ocr: its notes say why no page gave text (ocr missing, out of time, blank)
        return Page(**base, title=title, notes=[*notes, *pdf_notes], error=PDF_NO_TEXT)
    # partial, so not cached: pages left for the clock, or read without a recognizer that failed to download,
    # may come out whole on the next read, and such a pdf was kept a day as it was (2026-11-28)
    return Page(**{**base, "partial": base["partial"] or not whole}, kind="pdf", title=title,
                notes=[*([more] if more else []), *notes, *pdf_notes], text=text)


# how a feed or a sitemap opens, with or without its xml declaration
_XML_OPENINGS = ("<?xml", "<rss", "<feed", "<rdf:rdf", "<urlset", "<sitemapindex")


def _opening(text):
    """the start of a document without its byte order mark and blank space:
    where json's { or [ and xml's <?xml are."""
    return text[:1000].lstrip("\ufeff \t\r\n")


def _shaped(base, notes, text, ctype, final, json_chars, cut=False):
    """a feed or a sitemap as kind "list", json as kind "json", or None for
    any other body; `notes` gets a line for json that is shown as text, and
    for a feed whose xml breaks before its first item. `cut`: the body is
    cut short, its last entry with it."""
    opening = _opening(text)
    if "xml" in ctype or opening.lower().startswith(_XML_OPENINGS):
        listing = _listing(text, final, cut)
        if listing is not None:
            why, lines, more = listing
            if lines:
                return Page(**base, kind="list", notes=[why, *notes, *more], text=lines)
            if not more:
                return Page(**base, error="the feed or sitemap lists nothing")
            # broken before its first entry: read as text, as every feed was
            # before feeds became lists, not as an empty list (2026-11-25)
            notes.extend(more)
    big = json_chars is not None and len(text) > json_chars
    if not big and ("feed+json" in ctype or (opening[:1] == "{" and formats.JSON_FEED in text[:4096])):
        try:
            items = formats.json_feed(jsonshape.loads(text), base_url=final, limit=FEED_ITEMS)
        except ValueError:
            items = None  # no json at all: the json branch below says what it is
        if items is not None:
            if not items:
                return Page(**base, error="the feed lists nothing")
            why, lines, more = _feed_lines(items)
            return Page(**base, kind="list", notes=[why, *notes, *more], text=lines)
    if "json" not in ctype and opening[:1] not in ("{", "["):
        return None
    if big:
        notes.append(f"{len(text):,} characters of json, more than the {json_chars:,} parsed for one page here: "
                     f"shown as text")
        return None
    try:
        jsonshape.parse_json(text)
    except ValueError as e:
        if "json" in ctype:
            notes.append(f"served as json, but it does not parse ({str(e)[:200]}); this is its text")
        return None
    why = [] if "json" in ctype else [f"json, though served as {ctype or 'no content type'}"]
    return Page(**base, kind="json", notes=[*why, *notes], text=text)


def _listing(xml, base_url, cut=False):
    """(why, one line per entry, notes) of a feed's items, relative links
    resolved against `base_url`, or a sitemap's urls; None for any other xml.
    xml that stops parsing before its end is read again mended
    (_xml_mended), and what still breaks is noted, except in a body that is
    `cut`, whose last entry breaks with it; nothing at all listed then is
    ("", "", [that note])."""
    items, stopped = _read_mended(lambda x, s: formats.feed(x, base_url=base_url, limit=FEED_ITEMS, stopped=s), xml,
                                  len)
    if items is not None:
        broke = _broke(len(items), stopped, "items", cut)
        if not items:
            return "", "", broke
        why, lines, more = _feed_lines(items)
        return why, lines, [*more, *broke]
    found, stopped = _read_mended(lambda x, s: formats.sitemap(x, limit=SITEMAP_URLS, stopped=s), xml,
                                  lambda f: len(f[1]))
    if found is None:
        return None
    root, urls = found
    broke = _broke(len(urls), stopped, "urls", cut)
    if not urls:
        return "", "", broke
    why = (f"a sitemap index: {len(urls)} sitemaps; fetch one to list its pages" if root == "sitemapindex"
           else f"a sitemap: {len(urls)} page urls")
    more = [f"the first {SITEMAP_URLS} urls; the sitemap may hold more"] if len(urls) >= SITEMAP_URLS else []
    return why, "\n".join(f"{loc} ({lastmod})" if lastmod else loc for loc, lastmod in urls), [*more, *broke]


def _read_mended(read, xml, size):
    """(what read(xml, stopped) gives, formats' stop reasons) for `xml`, or
    for it mended (_xml_mended) when the first read stopped early and the
    mended one lists more (`size`); (None, []) for xml of another kind."""
    stopped = []
    found = read(xml, stopped)
    if found is None or not stopped:
        return found, stopped
    again = []
    mended = read(_xml_mended(xml), again)
    return (mended, again) if mended is not None and size(mended) > size(found) else (found, stopped)


# what xml forbids and feeds carry all the same: a bare "&", html's named
# entities (&nbsp;), control characters. a feed with one &nbsp; in its first
# item listed nothing, one with it in its third item two items (2026-11-25)
_BARE_AMP = re.compile(r"&(?![A-Za-z][A-Za-z0-9]*;|#[0-9]+;|#[xX][0-9A-Fa-f]+;)")
_NAMED_ENTITY = re.compile(r"&([A-Za-z][A-Za-z0-9]*);")
_XML_ENTITIES = frozenset(("amp", "lt", "gt", "quot", "apos"))


def _broke(found, stopped, what, cut):
    """the note for xml that stopped after `found` entries (formats' reason
    in `stopped`); none for a cut body, which breaks where it was cut. the
    entries were counted with patterns before formats said why it stopped
    (review 2026-11-25)."""
    if not stopped or (cut and stopped[0].startswith("broken xml")):
        return []
    return [f"the xml stops after {found} {what}: {stopped[0]}; raw=true shows its source"]


def _xml_mended(xml):
    """`xml` with a bare "&" escaped, html's named entities as the
    characters they name, and control characters left out."""
    def named(m):
        name = m.group(1)
        if name in _XML_ENTITIES:
            return m.group(0)
        chars = html_entities.html5.get(name + ";")
        return "".join(f"&#{ord(c)};" for c in chars) if chars else f"&amp;{name};"
    return _NAMED_ENTITY.sub(named, _BARE_AMP.sub("&amp;", XML_CONTROL_CHARS.sub("", xml)))


def _feed_lines(items):
    """(why, one line per item and its summary indented below, notes)."""
    lines = []
    for item in items:
        lines.append(" - ".join(p for p in (item["title"], item["url"]) if p)
                     + (f" ({item['date']})" if item["date"] else ""))
        if item["summary"]:
            lines.append("   " + item["summary"])
    more = [f"the first {FEED_ITEMS} items; the feed may hold more"] if len(items) >= FEED_ITEMS else []
    return f"a feed: its {len(items)} items, as the feed lists them", "\n".join(lines), more


def _html(base, notes, html, size, final, raw, short, main_text=True):
    """an html page as a Page: its source with `raw`, else a forum thread or
    the article (_extract), after the checks for walls, javascript notices,
    shells and pages that say they are gone."""
    if raw:
        text, visible, meta, kind = html, visible_text(html), head_meta(html), "raw"
    else:
        text, meta, extract_notes, visible, kind = _extract(html, final, main_text)
        notes = notes + extract_notes
        ext = posixpath.splitext(urlsplit(base["url"]).path.lower())[1]
        if ext in formats.DOWNLOAD_EXTENSIONS:
            # file-examples.com's .xlsx and .docx addresses serve a page whose
            # script starts the download, and a model took that page for the
            # file's content (2026-10-31 copy's trials)
            notes.append(f"the address names a {ext} file but served an html page in its place, likely a download "
                         f"page; the file was not read; the links tool lists the page's links, the file's own if "
                         f"it is linked")
    meta = {k: meta.get(k) or "" for k in ("title", "author", "date", "sitename", "description")}
    # what the page showed, for a page nothing usable came out of
    seen = excerpt(visible)
    wall = _wall(html, visible)
    if wall:
        return Page(**base, **meta, raw_excerpt=seen, error=f"blocked: the page is a bot wall ({wall!r}), not the content")
    # raw asks for the source, which a javascript notice does not make useless
    js = None if raw else _needs_js(html, visible)
    if js:
        return Page(**base, **meta, raw_excerpt=seen,
                    error=f"no readable text: the page needs javascript ({js!r}) and shows nothing without it")
    if not text.strip():
        # an app shell or a script-only bot check (reddit served one: a form
        # its own script submits). an empty document cached for a day would
        # hide the page from every later try.
        return Page(**base, **meta, raw_excerpt=seen,
                    error="no readable text: the page is built by javascript, or is a javascript bot check")
    gone = _soft_404(visible)
    if gone:
        return Page(**base, **meta, raw_excerpt=seen,
                    error=f"gone: the page says its content is missing ({gone!r}); an archive may hold it")
    # a small page that is mostly script code is built by javascript too:
    # quotes.toscrape.com/js had 30 characters of text and 4,458 of its 5,807
    # bytes script, and came back as a whole article (2026-10-30 copy)
    if kind == "article" and not short and len(text) < THIN_CHARS and (
            size > THIN_HTML_BYTES or (len(text) < TINY_CHARS and "<script" in html[:200_000].lower())
            or script_chars(html) * 2 > len(html)):
        notes = [*notes, f"only {len(text)} characters of text in {size} bytes of html: {_JS_BUILT}; "
                         f"the description may carry its gist"]
    return Page(**base, **meta, kind=kind, notes=notes, text=text)


# a body up to this size is extracted in a thread of the server; a bigger one,
# a file (a pdf, an office document) and a pdf or gzip body of any size in a
# worker process. measured 2026-11-28 on a busy machine: a worker's start
# took 3.8 s (its imports), a page through a warm one 8 ms more than in a
# thread for a small page and 10 to 20 percent more for 0.2 to 1.4 mb, while
# pages of 25 and 30 kb took 0.1 to 0.2 s in a thread and one of 218 kb held
# the gil for 1.6 to 3 s. so a small page does not wait for a start, and a
# big one holds no gil of the server
EXTRACT_THREAD_BYTES = 64_000
# worker processes reading at once (about 70 mb of memory each, measured;
# one reading by ocr up to 863 mb, and it ends after the job), and how long
# one that is done waits for the next page before it ends
EXTRACT_WORKERS = 2
EXTRACT_IDLE_S = 300
# how long a worker may take to start (its imports)
EXTRACT_START_S = 60


async def _extracted(url, final, status, content_type, body, cut, raw, short=False, retry_after=None, headers=None,
                     unpack_max=formats.XML_MAX_CHARS, json_chars=None, *, spill=None, included=None):
    """_document's Page: in a worker process killed at EXTRACT_DEADLINE_S
    (extractworker.py), which keeps a body that is a file in the folder
    `spill` while it reads it, or in a thread for a small html or text body
    (EXTRACT_THREAD_BYTES), which a pathological page holds past the bound.
    a body that is a file is closed when the extraction is done with it.
    `included`: name -> bytes of the files a djvu page includes
    (_djvu_files), which go to the worker as base64 in its json job."""
    args = {"url": url, "final": final, "status": status, "content_type": content_type, "cut": cut, "raw": raw,
            "short": short, "retry_after": retry_after, "unpack_max": unpack_max, "json_chars": json_chars,
            "headers": {k.lower(): v for k, v in (headers or {}).items()}}
    if included:
        args["djvu_included"] = {name: base64.b64encode(data).decode("ascii") for name, data in included.items()}
    # an image is read by ocr, seconds of cpu and hundreds of mb, however small its file; so is a djvu
    # page's mask, which with its dictionary often fits in EXTRACT_THREAD_BYTES (2026-11-29). a pdf goes by
    # its type as well, as _document reads it: pypdf read one with a newline before its %PDF- in the server's
    # thread, 6.15 s past a 5 s deadline (review, 2026-11-29)
    if (isinstance(body, bytes) and len(body) <= EXTRACT_THREAD_BYTES
            and "pdf" not in content_type.split(";")[0].strip().lower()
            and not body.startswith((b"%PDF-", formats.GZIP_MAGIC, formats.DJVU_MAGIC))
            and not ocr.is_image(body[:16])):
        return await _in_thread(args, body)
    head = _head(body)
    store = _PDF_STORE.get()
    pdf_key = await _pdf_key(content_type, head, body) if store is not None and status < 400 and not cut else None
    if store is not None and pdf_key is not None:
        args["pdf_kept"] = await _pdf_kept(store, pdf_key)
    workers = extractworker.pool(EXTRACT_WORKERS, EXTRACT_IDLE_S, EXTRACT_START_S)
    threaded = False
    # the worker keeps the recognizers that download on first use where the server does: without the folder
    # a russian scan read 1,256 characters through the cli, 9,329 with it (2026-11-28)
    job = {"args": args, "spill": str(spill) if spill else None, "ocr": str(ocr.folder()) if ocr.folder() else None}
    try:
        try:
            answer = await workers.answer(job, body, EXTRACT_DEADLINE_S)
        except extractworker.Stopped as e:
            if not (e.killed and not raw and _html_body(content_type, head)):
                raise
            # the article extractor ran away on the page (60,000 link-heavy paragraphs took 80 s): its visible
            # text in a new worker, since neither its size nor its links tell such a page ahead
            answer = await workers.answer({**job, "args": {**args, "main_text": False}}, body, EXTRACT_DEADLINE_S)
    except extractworker.Stopped as e:
        # "extracting the text took" is what frontends.rest_s knows as no fault of a frontend instance
        what = (f"over {EXTRACT_DEADLINE_S}s, and its worker process was killed" if e.killed
                else f"its worker process down ({e})")
        return Page(url=url, status=status,
                    error=f"extracting the text took {what}; fetch with raw=true for the source")
    except extractworker.NoWorker as e:
        log.warning("fetch: %s; extracting %s in a thread", e, net.cut_onions(url))
        threaded = True
        out = {}
        page = await _in_thread(args, body, out)
        await _keep_pdf(store, pdf_key, args.get("pdf_kept"), out.get("pdf"))
        return page.with_note(f"the text was extracted inside the server ({e}): a page that runs away holds every "
                              f"other call up")
    finally:
        # _in_thread closes a file body itself, once its thread is done with it
        if not threaded and not isinstance(body, bytes):
            body.close()
    if "fault" in answer:
        kind, message, trace = answer["fault"]
        log.error("fetch: extracting %s failed in the worker process:\n%s", net.cut_onions(url), trace)
        raise RuntimeError(f"{kind} in the extraction worker: {message}")
    await _keep_pdf(store, pdf_key, args.get("pdf_kept"), answer.get("pdf"))
    return Page.model_validate(answer["page"])


def _head(body):
    """the first bytes of a body, bytes or a file, which a file is rewound to."""
    if isinstance(body, (bytes, bytearray)):
        return bytes(body[:net.SNIFF_BYTES])
    head = body.read(net.SNIFF_BYTES)
    body.seek(0)
    return head


def _html_body(content_type, head):
    """whether _document reads the body as an html page: no pdf, image,
    djvu or gzip by its type or its bytes."""
    ctype = content_type.split(";")[0].strip().lower()
    return (is_html("" if ctype in _SNIFFED else ctype, head) and not _is_pdf(ctype, head)
            and not ocr.is_image(head[:16]) and not head.startswith((formats.GZIP_MAGIC, formats.DJVU_MAGIC)))


# (cache, ttl) where the pages read so far of a long pdf are kept for the
# next fetch of it (_pdf_page), set by a fetch's read (_read_page); None
# outside one, where a pdf is read from its first page each time
_PDF_STORE = contextvars.ContextVar("weltsuche_fetch_pdf_store", default=None)


def _digest(body):
    if isinstance(body, (bytes, bytearray)):
        return hashlib.sha256(body).hexdigest()
    sha = hashlib.sha256()
    while chunk := body.read(1 << 20):
        sha.update(chunk)
    body.seek(0)
    return sha.hexdigest()


async def _pdf_key(content_type, head, body):
    """the cache key of the pages read so far of the pdf in `body`, by its
    bytes, so a pdf changed under its address is read anew; None for a body
    that is no pdf."""
    if not _is_pdf(content_type.split(";")[0].strip().lower(), head):
        return None
    return f"pdfpages|v{DOC_VERSION}|{await asyncio.to_thread(_digest, body)}"


async def _pdf_kept(store, key):
    """{"pages", "notes"} former reads kept under `key` in `store`
    (_PDF_STORE); none kept when it holds nothing or something of another
    shape."""
    cache, ttl = store
    try:
        found = await cache.get(key, ttl)
    except Exception as e:  # noqa: BLE001 - a cache that cannot be read costs the pages read before, not the read
        log.warning("fetch: the pages kept of a pdf could not be read (%s: %s)", type(e).__name__, e)
        found = None
    if (isinstance(found, dict) and isinstance(found.get("pages"), list) and isinstance(found.get("notes"), list)
            and all(isinstance(x, str) for x in [*found["pages"], *found["notes"]])):
        return {"pages": found["pages"], "notes": found["notes"]}
    return {"pages": [], "notes": []}


async def _keep_pdf(store, key, kept, read):
    """the pages of a pdf `read` settled, kept in `store` for the next fetch
    to go on from, when it settled more than were `kept` and not all of
    them (a pdf read whole is cached as a page)."""
    if store is None or key is None or not read or not len(kept["pages"]) < len(read["pages"]) < read["total"]:
        return
    cache, _ = store
    try:
        await cache.put(key, {"pages": read["pages"], "notes": read["notes"]})
    except Exception as e:  # noqa: BLE001 - the page is read; only the next fetch starts from its first page again
        log.warning("fetch: the pages read of a pdf could not be kept (%s: %s)", type(e).__name__, e)


async def _in_thread(args, body, pdf_out=None):
    """_document in a thread, waited for EXTRACT_DEADLINE_S at most; the
    thread runs on past it, and a file body is closed when it is done."""
    work = asyncio.ensure_future(asyncio.to_thread(lambda: _document(body=body, pdf_out=pdf_out, **args)))
    if not isinstance(body, bytes):
        work.add_done_callback(lambda _: body.close())
    try:
        return await asyncio.wait_for(asyncio.shield(work), timeout=EXTRACT_DEADLINE_S)
    except TimeoutError:
        return Page(url=args["url"], status=args["status"],
                    error=f"extracting the text took over {EXTRACT_DEADLINE_S}s; fetch with raw=true for the source")


def _document_on(loop):
    """_document as browser.read calls it, in a thread: the extraction runs
    on `loop`, the server's event loop (_extracted), and the thread waits."""
    def document(url, final, status, content_type, body, cut, raw):
        return asyncio.run_coroutine_threadsafe(_extracted(url, final, status, content_type, body, cut, raw),
                                                loop).result()
    return document


# -- one page load, gates answered ----------------------------------------------

def _host(url):
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        # "https://[x" (a bracket that holds no address): no host; the read
        # refuses it with its reason (_read), here it failed a whole fetch_many
        return ""


def _bucket(url):
    """the spacing bucket of a page load: one per host."""
    return f"fetch:{_host(url)}"


def _gate_html(resp, body):
    """the body as text when it may be a gate (anubis, a toll): html, or
    markup of no declared type, up to GATE_MAX_BYTES, and on google's consent
    host whatever its size (FETCH_MAX_BYTES at most); None otherwise. a
    Refresh header goes in front as the meta tag it stands for, as a browser
    treats the two alike (tolls.with_refresh)."""
    if not isinstance(body, bytes):
        return None  # a spilled body is a document, never a gate
    # the consent host serves its consent page and nothing else, and /c/o was
    # 877 kb (2026-11-28): grown past GATE_MAX_BYTES, it would read as the page
    if len(body) > GATE_MAX_BYTES and not tolls.consent_host(str(resp.url)):
        return None
    content_type = resp.headers.get("content-type") or ""
    ctype = content_type.split(";")[0].strip().lower()
    if not is_html(ctype, body) and (ctype or body.lstrip()[:1] != b"<"):
        return None
    html = decode_html(body, content_type)
    with_refresh = getattr(tolls, "with_refresh", None)
    return with_refresh(html, resp.headers.get("refresh")) if with_refresh else html


def _toll(resp, html):
    """the kind of toll (tolls.detect) the loaded page is, or None."""
    if html is None:
        return None
    try:
        return tolls.detect(resp.status_code, str(resp.url), html)
    except Exception:  # a fault in the detection must not lose the page; logged with its traceback
        log.exception("fetch: tolls.detect failed on %s; read as it is", resp.url)
        return None


def _describe(kind):
    describe = getattr(tolls, "describe", None)
    return describe(kind) if describe else f"{kind} toll"


async def _pay(http, session, url, html, lang, kind, bucket):
    """tolls.pay, its failures as net.Blocked naming the toll, so the
    rescues go on after it (an archive may still hold the page)."""
    try:
        return await tolls.pay(http, session, url, html, lang, kind, bucket=bucket)
    except net.Blocked as e:
        if kind in str(e) or _describe(kind) in str(e):
            raise
        raise net.Blocked(f"the {kind} toll could not be answered: {e}") from e
    except net.UnsafeUrl as e:
        raise net.Blocked(f"the {kind} toll leads off the public web; not followed: {e}") from e
    except (net.Resting, RequestException):
        raise
    except (net.RateLimited, net.Rejected) as e:
        raise net.Blocked(f"the {kind} toll was refused: {e}") from e
    except Exception as e:  # a fault in a toll must not end the rescues; logged with its traceback
        log.exception("fetch: answering the %s toll at %s failed", kind, url)
        raise net.Blocked(f"the {kind} toll could not be answered: {net.bug(e)}") from e


def _gate_failure(url, resp, error):
    final = str(resp.url)
    return Page(url=url, via="" if _same_page(final, url) else final, status=resp.status_code, error=error)


def _page_key(url):
    """a url as the page it names: scheme and host lower-cased, no fragment."""
    p = urlsplit(url)
    return p.scheme.lower(), p.netloc.lower(), p.path or "/", p.query


def _same_page(a, b):
    """whether two urls name one page, percent-encoding aside: a page asked
    for as /wiki/検索エンジン comes back as /wiki/%E6%A4%9C..., which is no
    other page to name in `via`."""
    return a == b or _page_key(unquote(a or "")) == _page_key(unquote(b or ""))


# paths that name a front page themselves: /index.html, /home, a language's
# front page (/en, /de-de)
_FRONT_ALIAS = re.compile(r"(?:index|default|home|start|main)(?:\.\w{2,5})?|[a-z]{2}(?:[-_][a-z]{2,4})?", re.I)


def _sent_to_front(asked, final, status):
    """whether a link to a page ended on a front page instead: a removed or
    moved page sends its visitors home (geocities' pages to yahoo.com's
    front page, 2026-11-24). a link to a front page, or to a path that names
    one (_FRONT_ALIAS), was not sent anywhere."""
    if status >= 400 or not _is_origin(final) or _same_page(asked, final):
        return False
    path = urlsplit(asked).path.strip("/")
    return bool(path) and not _FRONT_ALIAS.fullmatch(path)


# where a site sends a reader it wants signed in, in place of the page asked
# for, at http 200: guidetopharmacology.org's pages went to /login.jsp,
# titled "GtoPdb Login", and came back as the page (seen 2026-11-28). known
# by the form's address, or by a title (or one part of it, between "|", "·"
# or " - ") that is the words of signing in, alone, before "to ...", or after
# a site's name
_SIGN_IN_PATH = re.compile(r"(?:^|/)(?:wp-)?(?:log[-_]?in|log[-_]?on|sign[-_]?in|authenticate)(?:\.\w{2,5})?/?$", re.I)
_TITLE_PARTS = re.compile(r"\s+[|·–—:-]\s+|\s*[|·]\s*")
_SIGN_IN_WORDS = (r"log[ -]?in|sign[ -]?in|log[ -]?on|anmelden|anmeldung|connexion|se connecter|iniciar sesión|"
                  r"accedi|вход|войти|登录|登入|ログイン|로그인")
_SIGN_IN_TITLE = re.compile(rf"(?:{_SIGN_IN_WORDS})(?: to .{{1,40}})?|\S+ (?:{_SIGN_IN_WORDS})", re.I)
_SIGN_IN_WALL = "blocked: the link led to a sign-in page"


def _signed_out(asked, final, title):
    """whether a load of `asked` ended on a sign-in form at `final`, its
    address or its `title` says so: a wall, and an archive may hold the
    page behind it. a link to a sign-in page itself is none."""
    if _same_page(asked, final) or _SIGN_IN_PATH.search(urlsplit(asked).path):
        return False
    return (_SIGN_IN_PATH.search(urlsplit(final).path) is not None
            or any(_SIGN_IN_TITLE.fullmatch(part.strip()) for part in _TITLE_PARTS.split(title or "")))


# where a site sends a visitor it checks for robots, at http 200: autoopt.ru's
# pages went to /site/check?return_url=<the page's path>, a captcha titled
# "Проверка", and came back as the page (eval obscure-yazda-267-nozzle,
# 2026-11-28). known by an address that names a check and whose query names
# the page asked for, as where to send the visitor back. a word of the last
# part of the path, whole: "robot-vacuum" or "checkout" names no check
_CHECK_WORD = re.compile(r"(?:^|[-_.])(?:check|captcha|showcaptcha|checkcaptcha|challenge|verify|verification|antibot|"
                         r"botcheck)(?:$|[-_.])", re.I)
_CHECK_WALL = "blocked: the link led to a check for robots"


def _sent_to_check(asked, final):
    """whether a load of `asked` ended on a check for robots at `final`
    (_CHECK_WORD) that names `asked` as the page to send its visitor back to:
    a wall, and an archive may hold the page."""
    if _same_page(asked, final):
        return False
    check, back = urlsplit(final), urlsplit(asked)
    if not _CHECK_WORD.search(check.path.rstrip("/").rsplit("/", 1)[-1]):
        return False
    path = unquote(back.path) or "/"
    wanted = {path, f"{path}?{unquote(back.query)}" if back.query else path, unquote(asked)}
    return any(value in wanted for _, value in parse_qsl(check.query))


def _sent_away(page):
    """whether `page` failed as a link that led to a sign-in form or a check
    for robots in place of the page (_signed_out, _sent_to_check)."""
    return (page.error or "").startswith((_SIGN_IN_WALL, _CHECK_WALL))


def _sent_off_site(asked, final):
    """whether a link to a page of one site ended on a page of another. a
    doi link leads to its publisher's page by design: every one read got a
    note that its page may be gone (seen 2026-11-28)."""
    return (bool(urlsplit(asked).path.strip("/")) and _host(asked) not in _DOI_HOSTS
            and browser.site_of(asked) != browser.site_of(final))


async def _load_once(rt, url, lang, raw, short=False, profile=None, spaced=True, gone=None):
    """one page, loaded directly under one browser profile, with what stands
    in front of it answered on the way: an anubis proof of work, and up to
    MAX_TOLLS tolls (tolls.py), each through the session the page is loaded
    with, so the cookies it earns are there for the reload. a toll paid with
    something the server checks (tolls.PAID) that is back right after it, or
    a hop back to a page already seen, is a block, as in net.Http.request.
    a link to a page that a toll's answer left on the site's front page is
    asked once more with the cookies it earned (amazon's continue button
    landed there, 2026-11-24); one that ends on a front page all the same is
    "gone:" (_sent_to_front). `gone`: (html) -> the error of a page that
    answers 200 for a post that is gone (_gone_check), "" for the post.
    always a Page; one that passed a gate says so in its notes."""
    http, config = rt.http, rt.config
    lang = lang or guess_lang(url)
    session = http.session_name("fetch", profile)
    passed, paid, seen = [], [], set()
    paid_anubis = False

    async def load(target, spaced):
        return await http.navigate("fetch", target, lang=lang, bucket=_bucket(target),
                                   max_bytes=lambda ctype: _max_bytes(config, ctype), readable=readable,
                                   spaced=spaced, impersonate=profile, cookies=_COOKIES.get(), sniff=_worth,
                                   spill=_spilled)

    async def gates(resp, body, cut):
        """the answer once the gates in front of it are passed: (resp, body,
        cut, None), or with a Page naming the toll that still stands."""
        nonlocal paid_anubis
        html = _gate_html(resp, body)
        while html is not None:
            here = str(resp.url)
            kind = "anubis" if anubis.detect(html) else _toll(resp, html)
            if kind is None:
                break
            if kind not in (tolls.META_REFRESH, tolls.JS_REDIRECT) and _WAYBACK_RAW.match(here):
                # the archive kept the site's gate, not the page behind it:
                # gitlab.freedesktop.org's capture is its anubis page, which
                # was "paid" on web.archive.org (2026-11-24). a redirect in a
                # copy is followed inside the archive (_in_archive)
                what = "anubis gate" if kind == "anubis" else _describe(kind)
                return resp, body, cut, _gate_failure(url, resp, f"blocked: the archived copy is the site's {what}, not the page")
            if kind == "anubis":
                if paid_anubis:
                    raise net.Blocked("anubis challenge again right after paying it")
                # through the session of this profile: its reload has to
                # carry the cookie (it went to the default one before
                # 2026-11-24, so a profile retry paid in vain)
                await anubis.pay(http, session, here, html, lang)
                target, paid_anubis = here, True
                passed.append("passed an anubis proof-of-work gate on the way")
            else:
                if paid and ((kind in getattr(tolls, "PAID", ()) and kind == paid[-1]) or _page_key(here) in seen):
                    done = "paid" if kind in getattr(tolls, "PAID", ()) else "followed"
                    return resp, body, cut, _gate_failure(url, resp, f"blocked: {kind} toll not accepted (the "
                                                                     f"{_describe(kind)} came back right after it was {done})")
                if len(paid) >= MAX_TOLLS:
                    return resp, body, cut, _gate_failure(url, resp, f"blocked: a {kind} toll still stands after "
                                                                     f"{MAX_TOLLS} were answered ({', '.join(paid)})")
                seen.add(_page_key(here))
                nxt = await _pay(http, session, here, html, lang, kind, _bucket(here))
                paid.append(kind)
                target = _in_archive(here, urljoin(here, nxt)) if nxt else here
            # through navigate, so every hop is vetted. the same host's
            # reload follows at once, as a browser's does; a hop to another
            # host waits for that host's own slot
            resp, body, cut = await load(target, _host(target) != _host(here))
            html = _gate_html(resp, body)
        return resp, body, cut, None

    asked_again = False
    try:
        resp, body, cut, failure = await gates(*await load(url, spaced))
        if failure is None and (passed or paid) and _sent_to_front(url, str(resp.url), resp.status_code):
            asked_again = True
            resp, body, cut, failure = await gates(*await load(url, False))
        if failure is not None:
            return failure
    except (net.UnsafeUrl, net.Blocked, net.Resting, RequestException) as e:
        # the gates passed before the failure stay on record
        notes = passed + [f"answered a {_describe(k)} on the way ({k})" for k in paid]
        if isinstance(e, net.UnsafeUrl):
            return Page(url=url, notes=notes, error=f"refused: {e}")
        if isinstance(e, net.Blocked):
            return Page(url=url, notes=notes, error=f"blocked: {e}")
        if isinstance(e, net.Resting):
            return Page(url=url, notes=notes, error=str(e))
        return Page(url=url, notes=notes, error=network_error(e))
    passed += [f"answered a {_describe(k)} on the way ({k})" for k in paid]
    final = str(resp.url)
    if _sent_to_front(url, final, resp.status_code):
        again = ", also when asked again after the tolls on the way" if asked_again else ""
        return Page(url=url, via=final, status=resp.status_code, notes=passed,
                    error=f"gone: the link leads to the front page {final}{again}, not to the page: it was removed "
                          f"or moved (an archive may hold it)")
    if _sent_to_check(url, final):
        return Page(url=url, via=final, status=resp.status_code, notes=passed,
                    error=f"{_CHECK_WALL}, {final[:160]}, not the page: the site sends its visitors back to the page "
                          f"after its check; an archive may hold the page")
    if _sent_off_site(url, final):
        # a note, not a verdict: a short link or a doi leads to another site
        # by design (plus.google.com/+google to a 2023 post on
        # workspaceupdates.googleblog.com, 2026-11-24)
        passed.append(f"the link led to a page of another site, {final[:160]}: if it is not the page asked for, "
                      f"the page is gone, and route='wayback' reads its archived copy")
    content_type = resp.headers.get("content-type") or ""
    if gone is not None and resp.status_code < 400:
        # a deleted post's embed answers http 200 with an error box, which
        # came back as the post (review 2026-11-25)
        html = body if isinstance(body, bytes) else body.read()
        if not isinstance(body, bytes):
            body.seek(0)
        error = gone(decode_html(html, content_type))
        if error:
            return Page(url=url, status=404, notes=passed, error=error)
    included = await _djvu_files(load, final, body, passed) if resp.status_code < 400 and not raw else {}
    page = await _extracted(url, final, resp.status_code, content_type, body, cut, raw, short,
                            net.retry_after_s(resp.headers.get("retry-after")), resp.headers, config.FETCH_MAX_BYTES,
                            _json_chars(config), spill=getattr(http, "spill_dir", None), included=included)
    if not page.error and _signed_out(url, final, page.title):
        return Page(url=url, via=final, status=resp.status_code, title=page.title, notes=passed,
                    error=f"{_SIGN_IN_WALL}, {final[:160]}, not the page: the site wants its readers signed in; an "
                          f"archive may hold the page")
    if _built_by_js(page) and isinstance(body, bytes):
        await _keep_data(url, page, body, content_type, config)
    return page.model_copy(update={"notes": [*passed, *page.notes]}) if passed else page


# a dictionary file a djvu page includes is loaded up to this size: dlibra's
# p0010.djbz files hold the marks of a few pages, tens of kb (2026-11-29)
DJVU_INCLUDED_MAX_BYTES = 4 << 20


async def _djvu_files(load, final, body, notes):
    """name -> bytes of the files a djvu page alone includes
    (formats.djvu_includes), each loaded through `load` from the page's
    folder: an indirect document's page keeps the marks its mask is built
    on in a dictionary file of its own (dlibra's p0010.djbz), and was not
    read by ocr without it (2026-11-30). a file that cannot be loaded is
    noted in `notes`, and the page's reading says what it lacks."""
    files = {}
    for name in formats.djvu_includes(body):
        target = urljoin(final, quote(name))
        try:
            resp, data, cut = await load(target, False)
        except (net.UnsafeUrl, net.Blocked, net.Resting, RequestException) as e:
            said = network_error(e) if isinstance(e, RequestException) else str(e)
            notes.append(f"the file {name} the djvu page includes could not be loaded: {said}")
            continue
        if not isinstance(data, (bytes, bytearray)):
            with data:
                data = data.read(DJVU_INCLUDED_MAX_BYTES + 1)
        why = (f"http {resp.status_code}" if resp.status_code >= 400 else f"it came cut ({cut})" if cut
               else f"it is past {DJVU_INCLUDED_MAX_BYTES >> 20} mb" if len(data) > DJVU_INCLUDED_MAX_BYTES
               else "it is no djvu file" if not data.startswith(formats.DJVU_MAGIC) else "")
        if why:
            notes.append(f"the file {name} the djvu page includes could not be loaded: {why}")
            continue
        files[name] = bytes(data)
    return files


async def _keep_data(url, page, body, content_type, config):
    """put the data the html of a page built by javascript carries (json-ld,
    a framework's state: formats.structured) where _load finds it once no
    rescue read more of the page (_DATA); nothing when it carries none."""
    found = _DATA.get()
    if found is None:
        return
    data = await asyncio.to_thread(lambda: formats.structured(decode_html(body, content_type), DATA_PART_CHARS,
                                                              _json_chars(config)))
    if data.get("jsonld") or data.get("embedded"):
        why = (f"built by javascript ({len(page.text.strip())} characters of text in {len(body):,} bytes of html): "
               f"the data the page carries")
        meta = {k: getattr(page, k) for k in ("title", "author", "date", "sitename", "description")}
        found[url] = Page(url=url, via=page.via, status=page.status, content_type=page.content_type, kind="data",
                          notes=[why], partial=True, text=jsonshape.dumps(data), **meta)


def network_error(e):
    """the error text of a network failure (timeout, dns, reset, redirect
    loop): it may pass, so a later retry is worth it; a host that does not
    resolve will not be back in a minute."""
    said = net.describe(e)
    cause = getattr(e, "__cause__", None)
    errno = getattr(cause, "errno", None)
    if isinstance(e, DNSError) and errno == socket.EAI_AGAIN:
        # the resolver itself says the lookup failed for now: no sign of a
        # dead site, so the archives are not asked first (kept out of
        # _DEAD_HOST: no "resolve" in the text; 2026-10-31 copy)
        return f"network error, worth a retry later: {_LOOKUP_FAILED} ({cause})"
    if isinstance(e, DNSError) and errno == _WSAHOST_NOT_FOUND:
        # windows gives this one error for a name that does not exist and
        # for a lookup that failed: only the answers of other hosts tell
        # them apart (net.network_state)
        if net.network_state()[0] == "ok":
            return f"{_NO_SUCH_NAME} ({said}){_NAME_PROVEN}"
        return f"network error, worth a retry later: {_LOOKUP_FAILED} ({said}){_NAME_UNPROVEN}"
    if "resolve" in said.lower():
        return f"{_NO_SUCH_NAME} ({said}); the site is gone or the name is wrong, an archive may hold its pages"
    return f"network error, worth a retry later: {said}"


# the name lookup errors of network_error
_LOOKUP_FAILED = "the site's name could not be looked up for now"
_NO_SUCH_NAME = "network error: the host does not resolve"
_NAME_PROVEN = "; this machine's network works, so the name does not exist; an archive may hold its pages"
_NAME_UNPROVEN = ("; no other host has answered yet, so the name may not exist or this machine's name lookup is "
                  "down")
# windows' getaddrinfo error for a name it could not find (WSAHOST_NOT_FOUND)
_WSAHOST_NOT_FOUND = 11001


def _proven_missing(page):
    """`page`'s failure once an answer from another host (archive.org's, a
    429 included, during the rescues) shows this machine's network works: a
    name windows could not look up then does not exist. three dead links in
    one call read as a name lookup that was down and lost their archived
    copies (2026-10-30 copy's review)."""
    e = page.error or ""
    if not e.endswith(_NAME_UNPROVEN) or net.network_state()[0] != "ok":
        return page
    said = e[len(f"network error, worth a retry later: {_LOOKUP_FAILED} ("):-len(_NAME_UNPROVEN) - 1]
    return page.model_copy(update={"error": f"{_NO_SUCH_NAME} ({said}){_NAME_PROVEN}"})


# -- rescues ---------------------------------------------------------------------

async def _load(rt, url, lang, raw, short=False, rescue=True, thin=True, gone=None):
    """one page, loaded directly, then rescued when that failed (_rescued).
    `gone` as in _load_once."""
    page = await _load_once(rt, url, lang, raw, short, gone=gone)
    return await _rescued(rt, url, lang, raw, short, page, rescue, thin)


def _full(page):
    """whether a page read in a race is the text itself: no error, not thin."""
    return not page.error and len(page.text.strip()) >= THIN_CHARS


async def _article_race(rt, url, lang, first):
    """a publisher's article page or doi link that refused this client: its
    rescues and the search for the paper's open copy run side by side, and
    the first that reads the text wins. one after the other, cloudflare's
    walls on jto.org, doi.org and sciencedirect.com took the whole of a
    research page's 45 s, and no open copy was looked for (2026-11-30). a
    rescue that reads only a paywalled abstract waits for the copy."""
    rescue = asyncio.ensure_future(_rescued(rt, url, lang, False, False, first))
    copy = asyncio.ensure_future(papers.open_copy(rt, url, lang, first, _time_left()))
    pending = {rescue, copy}
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            if copy in done and _full(copy.result()):
                return copy.result()
            if rescue in done and _full(rescue.result()) and not papers.wants_copy(url, rescue.result()):
                return rescue.result()
        read, found = rescue.result(), copy.result()
        if _full(read):
            # the page itself, paywalled, as no open copy was found
            return read.model_copy(update={"tried": [*read.tried, *found.tried]})
        return found.model_copy(update={"tried": list(dict.fromkeys([*read.tried, *found.tried]))})
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


async def _rescued(rt, url, lang, raw, short, page, rescue=True, thin=True):
    """`page`, the direct load of `url`; when it failed for a reason another
    way may get around (a wall, a 403, a javascript page, a dead host), the
    rescues of FETCH_RESCUE run in turn. so they do, with `thin`, for a page
    that came back without an error but built by javascript (_built_by_js):
    a direct load answered hn.algolia.com, gitlab.gnome.org and idealo with
    11 to 48 characters of an app shell, which were cached for a day
    (2026-11-24). always a Page; failures are in its `error`, every rescue
    that failed in `tried`; a thin page nothing beat is partial."""
    if not rescue or not _RESCUE.get():
        # not rescued now, so not cached either: a later fetch with rescues
        # would otherwise get the shell from the cache for a day. a site
        # route's own load (rescue=False) keeps the shell: data in its place
        # would win the race as a whole answer
        if not (thin and _built_by_js(page)):
            return page
        page = page.model_copy(update={"partial": True})
        return _data_instead(page) if rescue else page
    direct = f"direct ({rt.config.IMPERSONATE})"
    if rescuable(page):
        return await _rescue(rt, url, lang, raw, short, page, [f"{direct}: {page.error}"])
    if not thin or not _built_by_js(page):
        return page
    size = len(page.text.strip())
    better = await _rescue(rt, url, lang, raw, short, page, [f"{direct}: thin: {size} characters, built by javascript"],
                           beat=page)
    if not better.error and len(better.text.strip()) > size:
        return better
    # not cached: a later try may find a route that runs its javascript
    return _data_instead(page.model_copy(update={"tried": better.tried, "partial": True,
                                                 "notes": [*page.notes, "no other route read more of it"]}))


def _data_instead(page):
    """the data the html of a thin javascript page carries (_keep_data), as
    kind "data" and partial, in place of the shell; the shell without it."""
    found = _DATA.get()
    data = found.get(page.url) if found else None
    if data is None:
        return page
    return data.model_copy(update={"tried": page.tried,
                                   "notes": [*data.notes, *(n for n in page.notes if _JS_BUILT not in n)]})


# fetch(rescue=False) turns the rescues off for one call, through every route
_RESCUE = contextvars.ContextVar("weltsuche_rescue", default=True)
# A viewer's file is read anonymously, but can still carry a private repository path.
_PRIVATE_VIEWER = contextvars.ContextVar("weltsuche_private_viewer", default=False)
# the event loop's clock time by which this fetch's routes and rescues stop
# (see DEADLINE_MARGIN_S); None outside a fetch (tests, direct calls)
_DEADLINE = contextvars.ContextVar("weltsuche_fetch_deadline", default=None)
# what set _DEADLINE, as the messages of the read name it (limit_name)
_DEADLINE_NAME = contextvars.ContextVar("weltsuche_fetch_deadline_name", default="FETCH_DEADLINE_S")
# url -> the data page of a page built by javascript (_keep_data), one dict
# per read (_read_page); None outside a read
_DATA = contextvars.ContextVar("weltsuche_fetch_data", default=None)
# cookies a site route's frontend sends with every hop of its load
# (_through): a context variable, so the rescues of the original url, which
# run outside _through, never carry them
_COOKIES = contextvars.ContextVar("weltsuche_fetch_cookies", default=None)
# the event loop's clock time by which the race of a site's routes ends
# (_race), set for its routes (route_left); None outside a race. estimated
# by the routes as half of what the fetch had left, it gave one the race
# began past half of that more time than the race had (2026-11-28)
_ROUTES_END = contextvars.ContextVar("weltsuche_fetch_routes_end", default=None)

# routes `fetch(route=...)` can force, skipping the site routes and rescues
ROUTES = ("auto", "direct", "wayback", "archive_today", "jina", "browser")

# the rescues FETCH_RESCUE can name, in the default order
RESCUES = ("warmup", "profiles", "jina", "browser", "wayback", "archive_today")

# errors a rescue can get around. a 404 or 410 also goes to the archives
# (a page that is gone may live on there), not to other profiles. a 412 is
# a refusal: ruishu's javascript challenge on chinese government sites
# (nhc.gov.cn, 2026-11-28, which then got no rescue at all) and bilibili's
# answer to a session without its cookies
_RESCUE_STATUSES = {401, 403, 404, 405, 406, 410, 412, 418, 429, 451, 500, 502, 503, 520, 521, 522, 523, 524, 525, 526, 999}

# refusals of this client that a session cookie from the front page may get
# past (bilibili's 412 once its home page set buvid3, sites/bilibili.py). a
# 429 is a pace, which more requests only lengthen. ruishu's 412 answered
# the front page and all five other profiles as well, and the reader read
# the page after them (nhc.gov.cn, 2026-11-28): tolls.RUISHU names that
# challenge, and a javascript challenge gets neither (_rescue_routes)
_REFUSED_STATUSES = {401, 403, 405, 406, 412, 418, 451, 999}

# network errors that say the host cannot be reached at all: another
# profile or a warm-up meets the same silence; a reset or a tls failure can
# be a fingerprint refused, and another profile may pass
_DEAD_HOST = ("could not resolve", "couldn't resolve", "does not resolve", "timed out", "timeout", "couldn't connect",
              "could not connect", "connection refused", "no route to host")
# ... and those of a host this machine cannot reach, whose pages the browser
# (on this machine too) cannot load either: for dmoz.org it showed firefox's
# own error page, which read as a page built by javascript (2026-11-24)
_UNREACHABLE = ("could not resolve", "couldn't resolve", "does not resolve", "connection refused", "no route to host")

# a rescue's answer shorter than this is no page; one shorter than
# THIN_CHARS counts only where a shell is likely (see _rescue)
RESCUE_MIN_CHARS = 80

_warned = set()


def rescuable(page):
    if not page.error or page.error.startswith("refused:"):
        return False
    if page.status in _RESCUE_STATUSES:
        return True
    e = page.error
    return e.startswith(("blocked", "no readable text", "network error", "resting", "gone")) or "javascript" in e


def _refused(page):
    """whether the failure is this client being turned away (a wall, a 403
    and its kin, an error page that is a wall), not a page that is gone or a
    host that is down."""
    e = page.error or ""
    if e.startswith("blocked"):
        return True
    if page.status in _REFUSED_STATUSES:
        return True
    # an error page that carried a wall marker: "http 503 (just a moment):
    # ...", which is no page that is gone. amazon's "http 404
    # (api-services-support@amazon.com)" of 2026-11-24 was its own not-found
    # page, which net.challenge_marker tells apart since 2026-11-29. a 429 is
    # a pace whatever its page says
    return page.status is not None and page.status >= 400 and page.status != 429 and e.startswith(f"http {page.status} (")


def _gone(page):
    """a page that is no more: a 404 or a 410 that is not a wall, or one
    that says so ("gone:", see _document and _sent_to_front)."""
    return (page.status in (404, 410) or (page.error or "").startswith("gone:")) and not _refused(page)


def _server_failure(page):
    """a 5xx without a wall marker: the origin failing, as it fails every
    client and fingerprint (cloudflare's 522 for nowsecure.nl: 117 s of
    profile retries, then no time for the archives, 2026-11-24)."""
    return page.status is not None and page.status >= 500 and not _refused(page)


def _js_page(page):
    return "javascript" in (page.error or "")


def _dead(page):
    e = (page.error or "").lower()
    return e.startswith("network error") and any(w in e for w in _DEAD_HOST)


def _unreachable(page):
    e = (page.error or "").lower()
    return e.startswith("network error") and any(w in e for w in _UNREACHABLE)


def _is_origin(url):
    parts = urlsplit(url)
    return parts.path in ("", "/") and not parts.query


def _origin(url):
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/"


def _rescue_routes(rt, url, lang, raw, short, first, thin=False):
    """(label, coroutine factory) per rescue of FETCH_RESCUE that applies.
    other profiles are for a refusal of this client (a wall, a 403, an error
    page with a wall marker) and a network fault that may be a fingerprint
    refused (a reset, tls), and the warm-up for a refusal of a page that is
    not the front page itself; a 429 (a pace) and a server failure get
    neither. a page that is gone (404, 410, "gone:") is only looked for in
    the archives; a page built by javascript, and a thin answer (`thin`),
    gets no other profile and no warm-up (the same empty shell would come
    back), only the reader, the browser and the archives. a server failure
    and a host that cannot be reached go to the archives first, and a host
    this machine cannot reach gets no browser."""
    out = []
    host = _host(url)
    refused, gone, dead = _refused(first), _gone(first), _dead(first)
    js = thin or _js_page(first)
    network = (first.error or "").startswith("network error")
    # never sent out to a third party: a name only a local network knows,
    # which would tell archive.org and jina about it for nothing, nor an
    # address that holds an onion address (archive.org held old gateways'
    # copies of flagged onion pages; 2026-10-31 copy's review)
    onion = net.holds_onion(url)
    # nor a github address read with the login (github.pinned): a private repo's path went to
    # jina and the archives when its signed-in read failed (review 2026-12-17)
    private = onion or _local_name(host) or _PRIVATE_VIEWER.get()
    # the stand-in says so in tried: a signed-in user lost the archives of a deleted public repo
    # without a word (fix review 2026-12-17)
    signed = not private and _github(url) and bool(github.current(rt.config))
    private = private or signed
    for name in rt.config.FETCH_RESCUE:
        if name == "warmup":
            if refused and not js and not dead and not _is_origin(url):
                out.append(("warmup", lambda: _warmup(rt, url, lang, raw, short)))
        elif name == "profiles":
            if (refused or (network and not dead)) and not js:
                failed = _profiles_failed(rt, host)
                if failed:
                    out.append(("profiles", lambda why=failed: _given_page(Page(url=url, error=why))))
                for profile in [] if failed else _rescue_profiles(rt):
                    out.append((f"profile {profile}", lambda p=profile: _profile_load(rt, url, lang, raw, short, p)))
        elif name == "wayback":
            if signed:
                out.append(("wayback", _kept_back(url, "web.archive.org", route="wayback")))
            elif "archive.org" not in host and not private:
                # asked_as leaves out a secret query parameter, never a token in the path (security review 2026-12-01)
                out.append(("wayback", _kept_back(url, "web.archive.org") if _token_path(url)
                            else lambda captures=None: _wayback(rt, url, raw, captures)))
        elif name == "archive_today":
            if signed:
                out.append(("archive.today", _kept_back(url, "archive.today", route="archive_today")))
            elif not host.startswith("archive.") and not private:
                out.append(("archive.today", _kept_back(url, "archive.today") if _token_path(url)
                            else lambda: _archive_today(rt, url, raw)))
        elif name == "jina":
            # jina needs a token in the address to load the page, and is not
            # handed one: such an address is not sent there at all
            if signed and not raw and not gone:
                out.append(("jina reader", _kept_back(url, "the jina reader", route="jina")))
            elif not raw and "jina.ai" not in host and not gone and not private:
                out.append(("jina reader", _kept_back(url, "the jina reader") if _holds_secret(url)
                            else lambda: _jina(rt, url)))
        elif name == "browser":
            if not gone and not onion and not _unreachable(first):
                out.append(("browser", lambda: browser.read(rt, url, lang, raw,
                                                            _document_on(asyncio.get_running_loop()))))
        elif name not in _warned:
            _warned.add(name)
            log.warning("fetch: FETCH_RESCUE names %r, which is no rescue (known: %s); left out", name, ", ".join(RESCUES))
    if _archives_first(first):
        archived = [r for r in out if r[0] in ("wayback", "archive.today")]
        out = archived + [r for r in out if r[0] not in ("wayback", "archive.today")]
    return out


def _archives_first(first):
    """the origin fails, cannot be reached, or sends every client to its
    sign-in form or its check for robots: what an archive kept goes first."""
    return _server_failure(first) or _dead(first) or _sent_away(first)


def _tls_family(profile):
    """the tls stack a curl_cffi profile copies: chrome, edge and their
    android builds share chromium's, safari on mac and ios share apple's,
    firefox and tor share nss. a wall that judges the handshake refuses a
    whole family alike."""
    name = profile.lower()
    if name.startswith("safari"):
        return "apple"
    if name.startswith(("firefox", "tor")):
        return "nss"
    return "chromium"


def _rescue_profiles(rt):
    """the profiles a refused page is asked under again: the first of each
    tls family other than IMPERSONATE's, at most PROFILE_RESCUES."""
    families, out = {_tls_family(rt.config.IMPERSONATE)}, []
    for profile in rt.http.profiles()[1:]:
        if _tls_family(profile) not in families:
            families.add(_tls_family(profile))
            out.append(profile)
    return out[:PROFILE_RESCUES]


async def _profile_load(rt, url, lang, raw, short, profile):
    """the page under `profile`, after a pause of JITTER_S: a second
    fingerprint right after the first one's refusal looks like a bot."""
    await asyncio.sleep(random.uniform(*rt.config.JITTER_S))
    return await _load_once(rt, url, lang, raw, short, profile=profile, spaced=False)


async def _given_page(page):
    return page


def _kept_back(url, to, route=None):
    """a rescue's stand-in for a url `to` is never sent: its error, in
    tried, says why it was not asked. `route` marks a GitHub url read with
    the login, which the caller may still send there on purpose."""
    why = (f"it was read with the GitHub login, so its path goes to {to} only when asked: "
           f'fetch it with route "{route}"') if route else (
          "the url carries a login, a parameter named like a secret or a token in "
          f"its path, which {to} is never sent")
    page = Page(url=url, error=f"not asked: {why}")

    def stand_in(captures=None):
        return _given_page(page)

    # never learned or put first (_learned_first): it reads nothing
    stand_in.kept_back = True
    return stand_in


# hosts on which every rescue profile failed, by monotonic time, per client
_PROFILES_FAILED = weakref.WeakKeyDictionary()  # net.Http -> {host: when}


def _profiles_failed(rt, host):
    """why the profiles are not asked on `host` now: every one failed there
    within PROFILES_FAILED_TTL_S; "" when they are asked."""
    when = _PROFILES_FAILED.get(rt.http, {}).get(host)
    if when is None or time.monotonic() - when > PROFILES_FAILED_TTL_S:
        return ""
    return (f"not asked: every other browser profile failed on {host} {time.monotonic() - when:.0f}s ago, "
            f"within PROFILES_FAILED_TTL_S")


def _time_left():
    """seconds until this fetch's deadline (_DEADLINE), None without one."""
    deadline = _DEADLINE.get()
    return None if deadline is None else deadline - asyncio.get_running_loop().time()


def route_left(limit):
    """the seconds a site route may give its slow part (the pubmed reader's
    pmc full text): `limit` at most, and what is left of the race of the
    site's routes (_race), less ROUTE_MARGIN_S to hand its page back: the
    race cancels a route still running at its end, and what it had read is
    lost. `limit` outside a race."""
    end = _ROUTES_END.get()
    if end is None:
        return float(limit)
    return max(0.0, min(float(limit), end - asyncio.get_running_loop().time() - ROUTE_MARGIN_S))


def limit_name(config, name):
    """what a message names the setting `name` by: the setting itself, or
    the words of what lowered it for this call (search.with_limits' why)."""
    return (getattr(config, "limited_by", None) or {}).get(name) or name


# rescues that never send this machine to the origin: begun ahead of their
# turn once the route running took HEDGE_AFTER_S, as _race hedges a site's
# routes. of the wayback machine only its index lookup (cdx) is begun early,
# its copies are read in turn. the chain ran one after another, the reader
# only after warmup and five profiles (2026-11-30)
_OFF_ORIGIN = ("jina reader", "wayback")


async def _rescue(rt, url, lang, raw, short, first, tried, beat=None):
    """the rescue routes, one after the other, until one reads the page;
    every one that failed is listed in `tried` with its reason. a profile
    retry answers with the page itself, an archive or a reader with a copy
    whose note says so. the reader and the wayback machine's index are
    begun early while a route ahead of them is slow (_OFF_ORIGIN), and the
    reader's page wins as soon as it reads the page.

    `beat`: a thin answer to do better than (a site route's weak page, a
    direct page built by javascript, passed as `first` too): a rescue counts
    only with more text than it and at least THIN_CHARS. so it does after a
    refusal, a wall or a javascript page, where another profile can bring
    back the same shell (bilibili's 84 characters of "the video is gone",
    quora's 118 of "something went wrong", 2026-11-24); otherwise at least
    RESCUE_MIN_CHARS. every answer is judged again by its text (_wall), and
    one built by javascript is no answer on its own. the fullest answer
    that is still thin is returned when nothing does better, partial. once a
    profile read the page thin, the other profiles are not asked for it. a
    rescue is not begun when the fetch's deadline is too close, and one
    still running at the deadline is stopped; both are named in `tried`.
    a host on which every profile failed is remembered (_profiles_failed).
    the rescue that read a host's page is tried first on that host's next
    refused page, for FETCH_LEARN_TTL_S (_learned_first)."""
    routes = _rescue_routes(rt, url, lang, raw, short, first, thin=beat is not None)
    routes, learned = await _learned_first(rt, url, routes, first)
    learned_failed = False
    if beat is not None:
        floor = max(THIN_CHARS, len(beat.text.strip()) + 1)
    else:
        floor = THIN_CHARS if _refused(first) or _js_page(first) else RESCUE_MIN_CHARS
    best, thin_profile = beat, ""
    profiles = sum(1 for label, _ in routes if label.startswith("profile "))
    profiles_failed = 0
    early = {}

    def judged(page):
        """(page, its text's size, built by javascript, whether it reads the
        page): a page whose text is a bot wall gets that error."""
        if not page.error and page.kind != "raw":
            wall = _wall(page.text, page.text)
            if wall:
                page = page.model_copy(update={"error": f"blocked: its text is a bot wall ({wall!r}), not the content"})
        size = len(page.text.strip())
        built = _built_by_js(page)
        return page, size, built, not page.error and size >= floor and not built

    def head_start(after):
        for label, run in routes[after:]:
            # a stand-in (kept_back) asks nobody: the head start called wayback's index itself, so a signed-in
            # github path or a token path went to archive.org whenever an earlier route ran past HEDGE_AFTER_S
            # (follow-up review 2026-12-17)
            if label in _OFF_ORIGIN and label not in early and not getattr(run, "kept_back", False):
                early[label] = asyncio.ensure_future(_wayback_captures(rt, url) if label == "wayback" else run())

    async def turn(i, label, run):
        """(label, page) of route i, or of the reader begun early when it read
        the page while route i was still running."""
        if label in early:
            begun = early.pop(label)
            return label, await (run(begun) if label == "wayback" else begun)
        task = asyncio.ensure_future(run())
        try:
            done, _ = await asyncio.wait({task}, timeout=HEDGE_AFTER_S)
            if not done:
                head_start(i + 1)
            rival = early.get("jina reader")
            while rival is not None and not task.done():
                await asyncio.wait({task, rival}, return_when=asyncio.FIRST_COMPLETED)
                if task.done():
                    break
                # judged once: a reader that failed waits for its turn in tried
                if not rival.cancelled() and rival.exception() is None and judged(rival.result())[3]:
                    early.pop("jina reader")
                    return "jina reader", rival.result()
                rival = None
            return label, await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    try:
        for i, (label, run) in enumerate(routes):
            if thin_profile and label.startswith("profile "):
                tried.append(f"{label}: not asked, {thin_profile} read the same page thin")
                continue
            left = _time_left()
            if left is not None and left < RESCUE_MIN_LEFT_S:
                tried.append(f"not tried, the fetch ran out of time ({_DEADLINE_NAME.get()}): "
                             f"{', '.join(lbl for lbl, _ in routes[i:])}")
                break
            bound = asyncio.timeout(left) if left is not None else contextlib.nullcontext()
            try:
                async with bound:
                    label, page = await turn(i, label, run)
            except TimeoutError as e:
                if left is None or not bound.expired():
                    log.exception("fetch: rescue %s timed out on its own for %s", label, url)
                    tried.append(f"{label}: {net.bug(e)}")
                    learned_failed = learned_failed or label == learned
                    continue
                tried.append(f"{label}: stopped at the fetch's deadline ({_DEADLINE_NAME.get()})")
                continue
            except Exception as e:  # a bug in one rescue must not lose the others; logged with its traceback
                log.exception("fetch: rescue %s failed for %s", label, url)
                tried.append(f"{label}: {net.bug(e)}")
                learned_failed = learned_failed or label == learned
                continue
            page, size, built, reads = judged(page)
            if reads:
                notes = await _learn(rt, url, label, learned)
                return page.model_copy(update={"tried": [*tried, *page.tried], "notes": [*page.notes, *notes]})
            learned_failed = learned_failed or label == learned
            if not page.error and size >= RESCUE_MIN_CHARS and size > (len(best.text.strip()) if best else 0):
                best = page
            if label.startswith("profile "):
                if page.error:
                    profiles_failed += 1
                else:
                    thin_profile = label
            tried.append(f"{label}: {page.error or f'only {size} characters' + (', built by javascript' if built else '')}")
    finally:
        for task in early.values():
            task.cancel()
        if early:
            await asyncio.gather(*early.values(), return_exceptions=True)
    if profiles and profiles_failed == profiles:
        _PROFILES_FAILED.setdefault(rt.http, {})[_host(url)] = time.monotonic()
    if learned_failed:
        # it ran and failed with the rest: the next refused page of the host takes the default order again.
        # one stopped at the deadline or never begun proved nothing and is kept
        await rt.cache.put(_learned_key(url), "")
    if best is not None and best is not beat:
        return best.model_copy(update={"tried": [*tried, *best.tried], "partial": True,
                                       "notes": [*best.notes, "the fullest of the thin answers; no route read more of the page"]})
    return _proven_missing(first.model_copy(update={"tried": tried}))


def _learned_key(url):
    return f"rescue-route:{_host(url)}"


async def _learned_first(rt, url, routes, first):
    """(`routes` with the rescue that last read a page of the url's host
    first, that rescue's label or ""): sites change their walls, so what is
    learned lasts FETCH_LEARN_TTL_S (0 learns nothing), and a learned rescue
    that fails is forgotten (_learn); the rest keep their order. a failure
    that sends the archives first (_archives_first) keeps that order, and a
    stand-in that sends nothing (_kept_back) is not put first."""
    ttl = rt.config.FETCH_LEARN_TTL_S
    if ttl <= 0 or _archives_first(first):
        return routes, ""
    label = await rt.cache.get(_learned_key(url), ttl)
    run = dict(routes).get(label) if label else None
    if run is None or getattr(run, "kept_back", False):
        return routes, ""
    return [r for r in routes if r[0] == label] + [r for r in routes if r[0] != label], label


async def _learn(rt, url, label, learned):
    """remember `label`, the rescue that read the url's page, for its host,
    and answer the notes for the page: which rescue went first and why. an
    archive's copy is old and says nothing about how the host's next live
    page is read: it is not learned, and a learned rescue it stood in for is
    forgotten."""
    if rt.config.FETCH_LEARN_TTL_S <= 0:
        return []
    live = label not in ("wayback", "archive.today")
    if live or learned:
        # put again on every read, so a rescue that keeps reading the host is not forgotten at the ttl
        await rt.cache.put(_learned_key(url), label if live else "")
    if not learned:
        return []
    if label == learned:
        return [f"rescue: {label} went first, as it read {_host(url)} before (FETCH_LEARN_TTL_S; route forces "
                f"another)"]
    return [f"rescue: {learned}, which read {_host(url)} before, did not read it this time"
            + (f"; {label} read it and goes first next" if live else "; forgotten")]


async def _warmup(rt, url, lang, raw, short):
    """the site's front page first, through the same session, then the page
    again: a site that refuses a deep link to a client it has never seen (no
    session cookie yet) lets in one that came from its front page, as a
    person does. the owner's rule (2026-11-24): first the main page, its
    cookies, then the page. both loads are spaced like any other of the
    host, and a toll on the front page is answered too.

    net.Http.warm_up does the front page when it is there: it remembers per
    session and host that it warmed up (WARM_UP_EVERY_S), so ten refused
    pages of one site in a fetch_many open its front page once, and a
    front page that refused is not asked again at once."""
    origin = _origin(url)
    warm_up = getattr(rt.http, "warm_up", None)
    if warm_up is not None:
        try:
            warm = await warm_up("fetch", url, lang)
        except (net.Blocked, net.UnsafeUrl, net.Resting, RequestException) as e:
            warm, why = False, net.describe(e) if isinstance(e, RequestException) else str(e)
        else:
            why = "refused or failed (the log has its answer)"
        if not warm:
            return Page(url=url, error=f"the front page {origin} {why}, now or within WARM_UP_EVERY_S; "
                                       f"the page was not asked again")
        front = "the front page loaded"
    else:
        home = await _load_once(rt, origin, lang, True, True)
        front = f"the front page answered {home.error}" if home.error else "the front page loaded"
    page = await _load_once(rt, url, lang, raw, short)
    if page.error:
        return page.model_copy(update={"error": f"{page.error} ({front}; the page refused again after it)"})
    return page.with_note(f"read after loading the front page {origin} first, for its cookies; the direct read was refused")


def _snapshot_date(final):
    m = re.search(r"/web/(\d{4})(\d{2})(\d{2})", final or "")
    return f"{m[1]}-{m[2]}-{m[3]}" if m else ""


# archive.today's own header line on a copy: "archived 24 Nov 2026 10:12:33 UTC"
_ARCHIVE_TODAY_DATE = re.compile(r"\barchived\s+(\d{1,2}\s+[A-Z][a-z]{2}\s+\d{4})", re.I)


async def _archived(rt, url, target, raw, label, spaced=True):
    page = await _load_once(rt, target, "en", raw, False, spaced=spaced)
    if page.error:
        return page
    when = _snapshot_date(page.via or target)
    if not when:
        m = _ARCHIVE_TODAY_DATE.search(page.text[:3000])
        when = m[1] if m else ""
    note = (f"read from an archived copy on {label}" + (f" of {when}" if when else " (its date not found)")
            + "; the live page refused or failed, and the copy may be older than it")
    return page.model_copy(update={"url": url, "via": page.via or target, "notes": [note, *page.notes]})


def asked_as(url):
    """`url` as an archive is asked for it: without a login in the address
    (user:pass@), the fragment, and query parameters named like a secret
    (net.secret_param). a
    query with nothing taken out keeps its own spelling: re-encoded, it may
    name another capture than the one archive.org keeps under it."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    netloc = (f"[{host}]" if ":" in host else host) + (f":{parts.port}" if parts.port else "")
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(k, v) for k, v in pairs if not net.secret_param(k, host)]
    query = parts.query if len(kept) == len(pairs) else urlencode(kept)
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def _holds_secret(url):
    """whether `url` carries a login, a query parameter named like a secret
    or a token in its path (_token_path)."""
    return _named_secret(url) or _token_path(url)


def _named_secret(url):
    """whether `url` carries a login or a query parameter named like a secret."""
    parts = urlsplit(url)
    return "@" in parts.netloc or any(net.secret_param(k, parts.hostname)
                                      for k, _ in parse_qsl(parts.query, keep_blank_values=True))


# a random token's shape in a path segment: 16 characters and more, letters and digits both
_TOKEN_SEGMENT = re.compile(r"(?=[^/]*\d)(?=[^/]*[A-Za-z])[\w.~%-]{16,}")
# hyphen-joined words and numbers (getting-started-2024-guide) have a token's
# shape too; a word is one case run, with a vowel once it is 4 letters long.
# no re.I: it let a mixed-case token (QwErTyUiOpAsD) pass as one word (review 2026-12-01)
_SLUG_WORD = re.compile(r"(?=.{0,3}$|.*[aeiouyAEIOUY])(?:[a-z]+|[A-Z][a-z]*|[A-Z]+)", re.S)
_NOT_HEX = re.compile(r"[g-z]", re.I)
# a part number or model code (DLLA150P1566, STM32F103C8T6, 6ES7214) or a number behind a short
# prefix (t20241017, ky19382) reads as a word; capitals at most 14, so a 16-character base32 token
# alone stays a token.
# shortcut: a token split by hyphens into parts of 6 characters at most and unequal length passes as a
# slug; upgrade when a capability link of that shape turns up
_PART_NO = re.compile(r"[A-Z0-9]{1,14}|[A-Za-z]{1,3}\d+")
_LOWER_HEX = re.compile(r"(?=.*[a-f])[0-9a-f]{8,}")
# a doi's suffix (s12903-026-08107-x, j.1600-0722.1989.tb01458.x) follows its 10.<registrant> segment
_DOI_SEGMENT = re.compile(r"10\.\d{4,9}(?:\.\d+)*")
# public ids of a token's shape: a wayback stamp with its flag (20090312000000id_), a pii
# (S0022283609001234) or another number with a letter at an end
_PUBLIC_ID = re.compile(r"\d{1,14}(?:id|im|js|cs|if|fw)_|[A-Z]?\d+[A-Z]?")
# a git commit behind a code host's blob, tree or commit view is public
_GIT_SHA = re.compile(r"[0-9a-f]{40}")
_SHA_VIEWS = frozenset({"blob", "tree", "commit", "commits", "raw", "blame"})
_DIGIT = re.compile(r"\d")
_LETTER = re.compile(r"[A-Za-z]")
# the path segment a one-time link puts its code after, words included (/invite/happy-tiger-42)
_ONE_TIME = re.compile(r"invites?|invitations?|reset|magic(?:[-_]?link)?|verify|verification|confirm(?:ation)?|"
                       r"activat(?:e|ion)|unsubscribe", re.I)
# share links whose key the token shape can miss: dropbox's /s/<key> (15
# characters), google docs' and drive's /d/<id>, a discord webhook's token
_SHARE_PATH = re.compile(r"(?:^|\.)(?:dropbox\.com/(?:s|sh|scl/fi)/|(?:docs|drive)\.google\.com/(?:.*/)?d/|"
                         r"discord(?:app)?\.com/api/(?:v\d+/)?webhooks/)", re.I)


def _plain(word):
    """whether `word` reads as a word: 3 characters at most (v2, mp3), a part
    number, or letters in one case run in any script (Bedienungsanleitung, 数据手册)."""
    return len(word) <= 3 or bool(_PART_NO.fullmatch(word)) or word.isalpha() and (
        word == word.lower() or word == word.upper() or word[1:] == word[1:].lower())


def _key_groups(segment):
    """whether `segment` is a licence key's shape: 3 hyphen groups and more of
    one length (4 to 8), each with letters and digits (ABCD1-EFGH2-JKLM3)."""
    groups = segment.split("-")
    return len(groups) >= 3 and len({len(g) for g in groups}) == 1 and 4 <= len(groups[0]) <= 8 and all(
        _DIGIT.search(g) and _LETTER.search(g) for g in groups)


def _slug(segment):
    """whether `segment` is words and numbers joined by - _ . or ~, not a
    random token: two parts and more, no part past 6 characters that reads as
    no word (or a title's words around few of them), no hex run and no
    licence key."""
    parts = [p for p in re.split(r"[-_.~]+", segment) if p]
    if len(parts) < 2 or _key_groups(segment):
        return False
    words = [p for p in parts if not p.isdigit()]
    # short mixed parts (rev3, b650e, 00v4) were ids too, so a datasheet's or a reddit thread's address
    # counted as a token and lost the archives and the reader (audit 2026-12-08: 909 of 943 real addresses)
    odd = [w for w in words if len(w) > 6 and not _plain(w)]
    if not odd:
        return not any(_LOWER_HEX.fullmatch(w) for w in words)
    strong = [w for w in words if len(w) > 3 and _SLUG_WORD.fullmatch(w) and _NOT_HEX.search(w)]
    # a title's words with one id at its end (medium's how-to-read-pdfs-1a2b3c4d5e6f) are a slug too: as a
    # token it lost the archive and reader rescues (2026-12-01)
    trailing_id = len(odd) == 1 and parts[-1] == odd[0] and len(words) >= 3
    return bool(strong) and (trailing_id or len(strong) >= 2 * len(odd))


def _token_segment(segment, before):
    """whether one path segment (percent-decoded) is a token; `before` is the
    segment ahead of it."""
    return bool(_TOKEN_SEGMENT.fullmatch(segment)) and not _PUBLIC_ID.fullmatch(segment) and not (
        before.lower() in _SHA_VIEWS and _GIT_SHA.fullmatch(segment)) and not _slug(segment)


def _token_path(url):
    """whether the path of `url` holds a token: a segment of a token's shape
    that is no slug or public id, any segment after one a one-time link names,
    or a known share link's key. archives and readers were sent such capability
    links whole (google docs' /d/<id>, /reset/<token>; security review 2026-12-01)."""
    parts = urlsplit(url)
    # decoded, so a percent-encoded title (%E6%95%B0...) is judged by its words
    segments = [unquote(s) for s in parts.path.split("/") if s]
    doi = next((i for i, s in enumerate(segments) if _DOI_SEGMENT.fullmatch(s)), len(segments))
    return bool(_SHARE_PATH.search(f"{parts.hostname or ''}{parts.path}")) or any(
        _ONE_TIME.fullmatch(name) for name in segments[:-1]) or any(
        _token_segment(s, before) for before, s in zip(["", *segments[:doi]], segments[:doi]))


def _local_name(host):
    """whether `host` is a name only a local network knows: a single label
    (intranet, printer) or one under net.LOCAL_SUFFIXES, or an address off
    the public web in any form curl reads (net.numeric_host): a forced
    route="wayback" skips vet_url and told archive.org about 192.168.1.1
    (review 2026-11-25)."""
    host = host.rstrip(".")
    try:
        return not ipaddress.ip_address(net.numeric_host(host) or host).is_global
    except ValueError:
        return net.local_name(host)


WAYBACK = "https://web.archive.org"
_WAYBACK_RAW = re.compile(r"^https?://web\.archive\.org/web/(\d{1,14})id_/", re.I)
_CDX_LINE = re.compile(r"(\d{14}) (https?://\S+) (\d+|-)")


# copies read, newest first, while a copy is the site's own wall, a shell or
# thin rather than the page: amazon.com's newest capture of a product is its
# continue-shopping page, an older one the product (2026-11-24)
WAYBACK_TRIES = 3
# the captures the walk picks from: five of yahoo's "will be right back" page
# of 2019 to 2021 stood in front of netscape's press release of 1998, so the
# newest three were all that page (cdx, 2026-11-28). 200 lines came back in
# 1.7 s, as fast as 3 (zeit.de/index, 2026-11-28)
# shortcut: the newest WAYBACK_INDEX_DEPTH captures only, ask further back when a template outlasts them
WAYBACK_INDEX_DEPTH = 200
# a capture whose record (its cdx length) is within this factor of a copy
# passed over is taken for the same template and not read: yahoo's page was
# 1,925 to 2,887 bytes there, the release 4,626 to 4,683 (cdx, 2026-11-28)
WAYBACK_SAME_SIZE = 1.5


async def _wayback_captures(rt, url):
    """([(timestamp, original, length), ...] of the newest
    WAYBACK_INDEX_DEPTH captures of `url` the wayback machine took with http
    200, newest first and each of another content, ""), from its cdx index;
    length is the size of the capture's record, None where the index does
    not know it. ([], "") when the index lists none, ([], why) when it did
    not answer. its plain newest capture (/web/2id_/) is often a 404 or a
    redirect the site answered later: dmoz's newest is a 404 of 2026-09,
    geocities' a 301 to yahoo.com, while 200 captures of both exist
    (2026-11-24). fastLatest: 0.9 s for zeit.de's index page where the full
    scan took 2.2 s."""
    query = urlencode({"url": asked_as(url), "filter": "statuscode:200", "collapse": "digest",
                       "limit": f"-{WAYBACK_INDEX_DEPTH}", "fastLatest": "true", "fl": "timestamp,original,length"})
    page = await _load_once(rt, f"{WAYBACK}/cdx/search/cdx?{query}", "en", True)
    if page.error == _EMPTY_DOC:
        return [], ""
    if page.error:
        return [], f"its index (cdx) answered {page.error}"
    found = [(m[1], m[2], None if m[3] == "-" else int(m[3]))
             for m in map(_CDX_LINE.fullmatch, page.text.split("\n")) if m]
    if not found:
        return [], f"its index (cdx) answered something else ({page.text.strip()[:60]!r})"
    return found[::-1], ""


# what a copy that is not the page fails with: a wall, a gate, a shell, a
# page that says its content is gone. an older copy may be the page
_NOT_THE_PAGE = ("blocked", "gone", "no readable text")


def _passed_over(passed, skipped, unread=0):
    """the wayback walk's copies passed over, each with its date and why, and
    the captures it did not read."""
    parts = list(passed)
    if skipped:
        dates = sorted({_snapshot_date(f"/web/{stamp}") for stamp in skipped})
        span = dates[0] if len(dates) == 1 else f"{dates[0]} to {dates[-1]}"
        parts.append(f"{len(skipped)} more of about the same size ({span}) taken for the same and not read")
    if unread:
        parts.append(f"{unread} older in the index not read")
    return "; ".join(parts)


async def _wayback(rt, url, raw, captures=None):
    """the newest copy of `url` on the wayback machine that its site served
    with http 200 (_wayback_captures) and that is the page, in its original
    markup; the newest copy of any status when the index does not answer,
    saying so. a copy that is the site's wall or shell or says it is gone
    is passed over, and so is an html copy thinner than THIN_CHARS with
    every capture of about its size (WAYBACK_SAME_SIZE), up to WAYBACK_TRIES
    copies read; when none was the page, the newest thin one, saying so,
    partial when the archive failed or the fetch's deadline came too close
    for another read. `captures`: the index lookup already begun
    (_wayback_captures), when _rescue began it early."""
    found, why = await (captures if captures is not None else _wayback_captures(rt, url))
    if not found and not why:
        return Page(url=url, error="wayback: the archive holds no copy the site served with http 200 (its index lists none)")
    if not found:
        page = await _archived(rt, url, f"{WAYBACK}/web/2id_/{asked_as(url)}", raw, "web.archive.org", spaced=False)
        return page if page.error else page.with_note(f"the archive's newest copy, whatever the site answered then: {why}")
    passed, sizes, skipped, thin, failed = [], [], [], None, False
    for stamp, original, length in found:
        if len(passed) == WAYBACK_TRIES:
            break
        # the same soft error page captured again: yahoo's outage page stood
        # five times over netscape's release (evals general-wayback-netscape-1998)
        if length and any(max(length, size) <= WAYBACK_SAME_SIZE * min(length, size) for size in sizes):
            skipped.append(stamp)
            continue
        left = _time_left()
        # a read takes up to TIMEOUT_S; one the fetch's deadline cuts cancels the walk and the thin copy in hand
        if thin is not None and left is not None and left < float(rt.config.TIMEOUT_S):
            passed.append(f"{_snapshot_date('/web/' + stamp)} (not read, too close to the fetch's deadline "
                          f"({_DEADLINE_NAME.get()}))")
            failed = True
            break
        page = await _archived(rt, url, f"{WAYBACK}/web/{stamp}id_/{original}", raw, "web.archive.org", spaced=False)
        # raw=True: page.text is html markup; visible_text strips tags so an outage page's
        # html kilobytes do not hide its tiny visible text from the thinness check
        chars = len(visible_text(page.text)) if page.kind == "raw" else len(page.text.strip())
        # a thin copy is passed over too: the walk stopped at yahoo's 106
        # characters of "will be right back" (the same eval). such a page is
        # an article; a short file, feed, json answer or forum thread is the
        # resource itself, and its older copies are older versions of it
        if not page.error and (chars >= THIN_CHARS or page.kind not in ("article", "raw")):
            return page.with_note(f"newer copies were not the page: {_passed_over(passed, skipped)}" if passed else "")
        built = ", built by javascript" if _built_by_js(page) else ""
        passed.append(f"{_snapshot_date('/web/' + stamp)} ({page.error[:80] or f'only {chars} characters{built}'})")
        if page.error and not page.error.startswith(_NOT_THE_PAGE):
            failed = True
            break
        # a thin copy's size only: a wall's hid an older copy of about its size that was the page
        if length and not page.error:
            sizes.append(length)
        if thin is None and not page.error:
            thin = page
    unread = len(found) - len(passed) - len(skipped)
    if thin is not None:
        said = _passed_over(passed, skipped, unread)
        # a failure may pass: the thin copy is not cached for the page then
        return thin.model_copy(update={"partial": thin.partial or failed, "notes": [
            *thin.notes, f"every copy read was thin or failed; this is the newest thin one, maybe a placeholder: {said}"]})
    # `page` is the last copy read. an archive failure is no copy that was not
    # the page: it names the copies passed over before it
    others = passed[:-1]
    if failed and others:
        lead = f"newer copies were not the page: {'; '.join(others)}"
    else:
        lead = f"and so were the copies of {', '.join(p.split(' ')[0] for p in others)}" if others else ""
    # the captures left unread are named too: the index lists up to WAYBACK_INDEX_DEPTH
    tail = "; ".join(part for part in (lead, _passed_over([], skipped, unread)) if part)
    return page.model_copy(update={"error": f"{page.error} ({tail})"}) if tail else page


# archive.today answers under several names, and a resolver need not know
# each: archive.ph, archive.is and archive.today did not resolve here while
# archive.li and archive.md did (2026-11-24)
ARCHIVE_TODAY_HOSTS = ("archive.ph", "archive.li", "archive.md", "archive.is", "archive.vn", "archive.fo")
# every name it answers under, the one that redirects to them too
ARCHIVE_TODAY_NAMES = ("archive.today", *ARCHIVE_TODAY_HOSTS)
# a resolver that does not know them asks dns.google (net.DOH_NAMES)
net.DOH_NAMES.update(ARCHIVE_TODAY_NAMES)
_ARCHIVE_HOSTS = ("web.archive.org", *ARCHIVE_TODAY_NAMES)


async def _archive_today(rt, url, raw):
    """archive.today's newest copy of `url`, through the first of its names
    that this machine can reach; the names that could not be reached are
    named in the notes (or the error)."""
    missed = []
    for host in ARCHIVE_TODAY_HOSTS:
        page = await _archived(rt, url, f"https://{host}/newest/{asked_as(url)}", raw, host)
        if not _unreachable(page):
            break
        missed.append(host)
    else:
        return page.model_copy(update={"error": f"none of archive.today's names could be reached ({', '.join(missed)}): {page.error}"})
    resolver = net.FOUND_OVER_DOH.get(host)
    if resolver and not page.error:
        page = page.with_note(f"{host} was looked up through {resolver} over dns-over-https: this machine's "
                              f"resolver did not find the name")
    if not missed:
        return page
    if page.error:
        return page.model_copy(update={"error": f"{page.error} (through {host}; {', '.join(missed)} could not be reached)"})
    return page.with_note(f"archive.today read through {host}: {', '.join(missed)} could not be reached")


def _in_archive(here, target):
    """`target` as the wayback machine's copy of it, when a toll of a raw
    copy (/web/<stamp>id_/, whose links are the live site's) points out of
    the archive: the geocities page of 2006 that refreshes to mirc.com is
    read as mirc.com's page of 2006, not as today's (2026-11-24)."""
    m = _WAYBACK_RAW.match(here)
    if m is None or _host(target) == "web.archive.org":
        return target
    return f"{WAYBACK}/web/{m.group(1)}id_/{target}"


async def _jina(rt, url):
    """the page as text through r.jina.ai, which loads it in a real browser
    (javascript run) and returns readable text. spaced as its own host.

    asked for its json answer, which says what the site answered its
    browser (httpStatus, finalUrl, a warning when the page asks for a
    captcha): its plain text passed cloudflare's challenge, zeit.de's block
    page and amazon's checkpoint page as content (2026-11-24). its walls are
    judged up to READER_WALL_MAX_CHARS, and X-Timeout stays under TIMEOUT_S,
    so jina answers before curl gives up (X-Timeout 30 timed out at 25 s)."""
    wait = max(5, int(rt.config.TIMEOUT_S) - 5)
    try:
        resp = await rt.http.get("fetch", f"https://r.jina.ai/{url}", lang="en", document=False,
                                 bucket="fetch:r.jina.ai", gap=3.2, rotate=False,
                                 extra_headers={"Accept": "application/json", "X-Return-Format": "text",
                                                "X-Timeout": str(wait)})
    except (net.Blocked, net.RateLimited, net.Rejected) as e:
        return Page(url=url, error=f"jina: {e}")
    except net.Resting as e:
        return Page(url=url, error=str(e))
    except RequestException as e:
        return Page(url=url, error=network_error(e))
    try:
        data = resp.json().get("data")
    except (ValueError, AttributeError):
        data = None
    if not isinstance(data, dict):
        return Page(url=url, error=f"jina: answered http {resp.status_code} without its json ({(resp.text or '')[:80]!r})")
    title = " ".join(str(data.get("title") or "").split())
    text = tidy(str(data.get("text") or data.get("content") or ""))
    status = data.get("httpStatus") if isinstance(data.get("httpStatus"), int) else None
    final = str(data.get("finalUrl") or "")
    warning = str(data.get("warning") or "")
    if status is not None and status >= 400:
        return Page(url=url, status=status, error=f"jina: the site answered its browser with http {status}"
                                                    + (f" ({title[:80]})" if title else ""))
    if "captcha" in warning.lower():
        return Page(url=url, error=f"jina: the page it rendered asks for a captcha ({' '.join(warning.split())[:160]})")
    if not text.strip():
        return Page(url=url, error="jina: empty answer")
    wall = _wall(text, f"{title}\n{text}", READER_WALL_MAX_CHARS) or _needs_js(text, text)
    if wall:
        return Page(url=url, error=f"jina: the page it rendered is a bot wall ({wall!r})")
    gone = _soft_404(text)
    if gone:
        return Page(url=url, error=f"gone: the page jina rendered says its content is missing ({gone!r})")
    if final and browser.login_redirect(url, final):
        return Page(url=url, error=f"jina: the site sent its browser to {final[:120]}, a sign-in or check page")
    if final and _sent_to_front(url, final, status or 200):
        return Page(url=url, via=final, error=f"gone: the link leads jina's browser to the front page {final}, not to the page")
    return Page(url=url, via=f"https://r.jina.ai/{url}", status=status or resp.status_code, content_type="text/plain",
                kind="text", title=title, text=text,
                notes=["read through the jina reader (a real browser ran the page's javascript); the live page refused a plain read"])


# -- routes -------------------------------------------------------------------

@dataclass
class _Attempt:
    label: str
    run: Callable[[], Awaitable[Page]]
    # (verdict, reason): "ok" wins, "weak" is kept as a last resort, "fail"
    # is recorded in `tried`
    judge: Callable[[Page], tuple[str, str]]
    on_fail: Callable[[Page, str], Awaitable[None]] | None = None


def _judge_answer(page):
    return ("fail", page.error) if page.error else ("ok", "")


async def _api(rt, route, url, lang):
    try:
        return await route.read(rt, url, lang)
    except sites.ApiError as e:
        return Page(url=url, status=e.status, error=str(e))
    except net.Resting as e:
        return Page(url=url, error=str(e))
    # a route that goes through an engine's session (amazon) meets that
    # engine's refusals; they are its answer, not a weltsuche bug
    except net.Blocked as e:
        return Page(url=url, error=f"blocked: {e}")
    except net.RateLimited as e:
        wait = f"retry in {e.retry_after}s" if e.retry_after is not None else "worth a retry later"
        return Page(url=url, error=f"{e}: {wait}")
    except net.Rejected as e:
        # its status kept: a 404 an engine's session met is a page that is gone (_gone), no failed route to rescue
        return Page(url=url, status=e.status, error=str(e))
    except RequestException as e:
        return Page(url=url, error=network_error(e))


async def _through(rt, url, target, lang, raw, note, short=False, cookies=None, gone=None):
    """`target` loaded in place of `url`: cited as `url`, read `via` target,
    `cookies` (a frontend's settings) sent with every hop, `gone` as in
    _load_once. no rescue here:
    an archive of a frontend instance is not the page; the rescue runs on
    the original url once every route failed (_read)."""
    token = _COOKIES.set(cookies or None)
    try:
        page = await _load(rt, target, lang, raw, short, rescue=False, gone=gone)
    finally:
        _COOKIES.reset(token)
    if page.error:
        return page
    return page.model_copy(update={"url": url, "via": page.via or target, "notes": [note, *page.notes]})


async def _attempts(rt, site, url, lang, raw):
    """the site's routes for this url as attempts, in order, and notes about
    routes that have nothing to try (an instance list that failed to load)."""
    parts = urlsplit(url)
    out, notes = [], []
    for route in sites.applicable(site, url):
        if isinstance(route, sites.Api):
            if not raw:
                out.append(_Attempt(route.label, lambda r=route: _api(rt, r, url, lang), _judge_answer))
        elif isinstance(route, sites.Load):
            try:
                target = route.url(parts)
            except sites.ApiError as e:
                notes.append(f"{route.label}: {e}")
                continue
            if target == url:
                # a page built by javascript is judged weak (_judge_load), and
                # _read rescues the weak answer once, after every route ran.
                # rescue=False as in _through: with the rescues here, browser, wayback and archive.today ran inside
                # the race and again in _read once it was lost (repro 2026-11-30)
                out.append(_Attempt(route.label, lambda: _load(rt, url, lang, raw, rescue=False, thin=False),
                                    _judge_load(route)))
            else:
                out.append(_Attempt(route.label, lambda t=target, r=route: _through(rt, url, t, lang, raw, f"read through {r.label}", r.short,
                                                                                    gone=_gone_check(r)),
                                    _judge_load(route)))
        else:
            if _holds_secret(url):
                # a share key (medium's sk, reddit's share_id and token) went
                # to every public frontend instance tried (review 2026-11-25)
                notes.append(f"{route.key}: not tried, the url carries a login, a parameter named like a secret or a "
                             "token in its path, which no public frontend is sent")
                continue
            try:
                ready, note = await frontends.instances(rt, route.key)
            except (RequestException, net.UnsafeUrl) as e:
                # the list's own hops are vetted too; one that leads off the
                # public web is a list that could not be loaded
                said = net.describe(e) if isinstance(e, RequestException) else str(e)
                ready, note = [], (f"the list of public {route.key} servers, another way into {site.name}, could not "
                                   f"be loaded ({said})")
            notes.append(note)
            # the settings every request to the frontend carries; the
            # unfiltered ones only when the caller turned safe search off
            cookies = dict(route.cookies)
            if rt.config.SAFE_SEARCH == "off":
                cookies.update(route.unfiltered_cookies)
            for instance in ready[:frontends.MAX_TRIES]:
                host = urlsplit(instance).hostname
                target = instance + route.path(parts)
                out.append(_Attempt(
                    f"{route.key} {host}",
                    lambda t=target, h=host, k=route.key, c=cookies: _through(
                        rt, url, t, lang, raw, f"read through {h}, a public {k} frontend for {site.name}", cookies=c),
                    _judge_frontend(site, url, raw),
                    on_fail=lambda page, reason, i=instance: _park(rt, i, page, reason),
                ))
    return out, [n for n in notes if n]


def _gone_check(route):
    """a Load's `gone` as _load_once takes it: the error for a page that is
    the embed of a deleted post; None for a route without one."""
    if route.gone is None:
        return None

    def check(html):
        why = route.gone(html)
        return f"{route.label}: the post is gone ({why})" if why else ""
    return check


def _judge_load(route):
    def judge(page):
        if page.error:
            return "fail", page.error
        if (route.thin_is_weak and len(page.text) < THIN_CHARS) or _built_by_js(page):
            return "weak", f"thin: {len(page.text)} characters"
        return "ok", ""
    return judge


def _judge_frontend(site, url, raw):
    tokens = frontends.expected_tokens(url) if site.words_in_text and not raw else set()

    def judge(page):
        if page.error:
            return "fail", page.error
        if not frontends.relevant(page, tokens):
            return "fail", "an unrelated page (the instance answers every path with the same page)"
        if not raw and len(page.text.strip()) < 200:
            # kittygram answered an instagram profile with "@natgeo" alone
            # (2026-11-24): kept only when no other route does better
            return "weak", f"thin: {len(page.text.strip())} characters"
        return "ok", ""
    return judge


async def _park(rt, instance, page, reason):
    if page.error and frontends.park_reason(page) is None:
        return
    await frontends.park(rt, instance, reason)


async def _race(url, attempts, reserve=0.0, failed=None):
    """run attempts in order: the next one starts when one fails, or when the
    running ones took HEDGE_AFTER_S without an answer (at most MAX_PARALLEL
    at once). the first good answer wins and the rest are cancelled.
    returns (page or None, failures as "label: reason", weak fallback); the
    pages that failed go into the list `failed` when one is given.
    within a fetch the race ends `reserve` seconds before its deadline, the
    routes still running and those never started named in the failures, so
    the rescues get that time; a race inside a route (an open copy's
    candidate on a site of its own) ends with the race around it. its
    routes are told the end (_ROUTES_END, route_left)."""
    queue = list(attempts)
    running = {}
    tried, weak = [], None
    loop = asyncio.get_running_loop()
    deadline, outer = _DEADLINE.get(), _ROUTES_END.get()
    end = None if deadline is None else deadline - reserve
    if outer is not None:
        end = outer if end is None else min(end, outer)
    # set before the first route starts: each route's task takes the context it is created in
    token = _ROUTES_END.set(end)

    def start():
        if queue:
            attempt = queue.pop(0)
            running[asyncio.create_task(attempt.run())] = attempt

    start()
    try:
        while running:
            left = None if end is None else end - loop.time()
            if left is not None and left <= 0:
                tried.extend(f"{a.label}: stopped, the fetch's time was running out ({_DEADLINE_NAME.get()})"
                             for a in running.values())
                if queue:
                    tried.append(f"not tried, out of time: {', '.join(a.label for a in queue)}")
                return None, tried, weak
            wait = HEDGE_AFTER_S if left is None else min(HEDGE_AFTER_S, left)
            done, _ = await asyncio.wait(running, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                if len(running) < MAX_PARALLEL and (left is None or left > HEDGE_AFTER_S):
                    start()
                continue
            for task in done:
                attempt = running.pop(task)
                try:
                    page = task.result()
                except Exception as e:  # a bug in one route must not lose the others; logged with its traceback
                    log.exception("fetch: route %s failed for %s", attempt.label, url)
                    page = Page(url=url, error=net.bug(e))
                verdict, reason = attempt.judge(page)
                if verdict == "ok":
                    return page, tried, weak
                tried.append(f"{attempt.label}: {reason}")
                if verdict == "weak":
                    weak = weak or page
                else:
                    if failed is not None:
                        failed.append(page)
                    if attempt.on_fail:
                        await attempt.on_fail(page, reason)
                start()
        return None, tried, weak
    finally:
        for task in running:
            task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
        _ROUTES_END.reset(token)


# pdf.js's viewer, which open journal systems embeds for its articles'
# galleys (.../pdfJsViewer/pdf.js/web/viewer.html?file=<the pdf>): its page
# is the viewer's own buttons and labels, the browser read only those
# (2026-11-28); the pdf is the one its file parameter names
_PDFJS_VIEWER = re.compile(r"/viewer\.html?$", re.I)


def _viewed_pdf(url):
    """the address of the pdf a pdf.js viewer address shows, its file
    parameter resolved against the viewer's; "" for any other address."""
    parts = urlsplit(url)
    if not _PDFJS_VIEWER.search(parts.path):
        return ""
    file = dict(parse_qsl(parts.query)).get("file", "").strip()
    return urljoin(url, file) if file else ""


async def _handed_over(rt, url, first, lang):
    """the page a link led to, read by the routes of the site it is on and
    cited as the link: a doi link that lands on a pub2web article, read
    directly as the shell its script fills, gets that site's reader and its
    tables (2026-11-28). None when `first`, the link's direct load, ended on
    no site with routes of its own for that page, or on a page that is gone,
    a sign-in form or a check for robots. before any rescue: a site's routes
    are the better way into it, and the rescues of the page it is on follow
    them."""
    final = first.via
    if not final.startswith(("http://", "https://")) or _gone(first) or _sent_away(first):
        return None
    site = sites.match(final)
    if site is None or not sites.applicable(site, final):
        return None
    page = await _read(rt, final, lang, False)
    return page.model_copy(update={"url": url, "via": page.via or final, "notes": [
        f"the link led to {final[:160]}, read as {site.name} pages are", *page.notes]})


async def _read(rt, url, lang, raw):
    """the page, by whichever route reads it."""
    if net.holds_onion(url):
        return await _onion(rt, url, lang, raw, "auto")
    refused = _unreadable(url)
    if refused is not None:
        return refused
    if google_news.article_id(url):
        return await _google_news(rt, url, lang, raw)
    if _brave_link(url):
        return await _brave_redirect(rt, url, lang, raw)
    viewed = _viewed_pdf(url)
    if viewed:
        protected = _PRIVATE_VIEWER.get() or (_github(url) and bool(github.current(rt.config)))
        token = _PRIVATE_VIEWER.set(protected)
        try:
            with github.pinned(""):
                page = await _read(rt, viewed, lang, raw)
        finally:
            _PRIVATE_VIEWER.reset(token)
        return page.model_copy(update={"url": url, "via": page.via or viewed, "notes": [
            f"the pdf that the pdf.js viewer at this address shows, read from {viewed[:160]}", *page.notes]})
    site = sites.match(url)
    if site is None:
        first = await _load_once(rt, url, lang, raw)
        # a raw read asks for the source of the page it lands on
        handed = None if raw else await _handed_over(rt, url, first, lang)
        if handed is not None:
            return handed
        if not raw and not _PRIVATE_VIEWER.get() and _RESCUE.get() and rescuable(first) and papers.wants_copy(url, first):
            return await _article_race(rt, url, lang, first)
        page = await _rescued(rt, url, lang, raw, False, first)
        # a paywalled, thin or script-shell article page (a doi link, a
        # publisher's page): a copy of the paper in its place (an open one,
        # else a shadow library's), when there is one. it gets what the load
        # left of the fetch's time: past the deadline, the page the load had
        # read gave way to "timed out" (review 2026-11-27)
        if not raw and not _PRIVATE_VIEWER.get() and papers.wants_copy(url, page):
            left = _time_left()
            if left is not None and left < RESCUE_MIN_LEFT_S:
                # partial, so not cached: such a page was kept a day without its open copy (review 2026-11-28)
                return page.model_copy(update={"partial": True}).with_note(
                    f"no open copy was looked for: the page's own routes took the fetch's time ({_DEADLINE_NAME.get()})")
            return await papers.open_copy(rt, url, lang, page, left)
        return page
    attempts, notes = await _attempts(rt, site, url, lang, raw)
    if not attempts:
        page = await _load(rt, url, lang, raw)
        return page.with_note(f"read directly: weltsuche's own ways into {site.name} do not cover this kind of address",
                              *notes)
    # the rescues' share of the time: RESCUE_RESERVE_S, at most a quarter of
    # what is left, so a short FETCH_DEADLINE_S still runs the site's routes
    left = _time_left()
    reserve = min(RESCUE_RESERVE_S, left / 4) if left is not None and _RESCUE.get() else 0.0
    failures = []
    page, tried, weak = await _race(url, attempts, reserve, failures)
    if page is not None:
        # the routes that failed before it, and its own: a pub2web article's open copy named every route it asked in
        # tried, and its reply said "see tried" over an empty list (seen live 2026-11-28)
        return page.model_copy(update={"tried": [*tried, *page.tried], "notes": [*page.notes, *notes]})
    if weak is not None:
        if _RESCUE.get():
            # a thin answer is not settled for while a rescue may read the
            # whole page: the reader and the browser run its javascript
            better = await _rescue(rt, url, lang, raw, False, weak, list(tried), beat=weak)
            if not better.error and len(better.text.strip()) > len(weak.text.strip()):
                return better.model_copy(update={"notes": [*better.notes, *notes]})
            tried = better.tried
        # a thin answer for want of a better one: not cached, a later try
        # may find a route that reads the whole page
        weak = weak.model_copy(update={"tried": tried, "partial": True,
                                       "notes": [*weak.notes, "no other route did better", *notes]})
        return _data_instead(weak) if weak.url == url else weak
    log.info("fetch: %s: every %s route failed: %s", url, site.name, "; ".join(tried))
    # every route saying the page is gone (bilibili's view api: code -404)
    # sends the rescues to the archives, not to readers that show the
    # site's "video missing" page (2026-11-24)
    every_gone = len(failures) == len(attempts) and all(p.status in (404, 410) for p in failures)
    failed = Page(url=url, status=failures[0].status if every_gone else None,
                  error=f"{site.name}: no route could read it (see tried)", tried=tried, notes=notes)
    # the site's own routes are spent: the generic rescues (profiles,
    # archives, the reader) on the original url
    if not _RESCUE.get():
        return failed
    return await _rescue(rt, url, lang, raw, False, failed, list(tried))


def _brave_link(url):
    """whether `url` is one of brave's /go/v1/ result links."""
    parts = urlsplit(url)
    return (parts.hostname or "").lower() == "search.brave.com" and parts.path.startswith("/go/v1/")


async def _brave_redirect(rt, url, lang, raw):
    """a brave result link read as the page it leads to, cited by that page's
    url. the brave engine keeps its hits' /go/v1/ links (engines/brave.py):
    fetched as they are, they answered a 21 kb "check this link" page, and
    fetch went on to jina and the archives (54 times on 2026-11-29). asked
    in brave's session with its results page as referer, one answers 302 to
    the target (2026-11-30); the interstitial names it too (a.destination)."""
    try:
        resp = await rt.http.request("brave", "GET", url, lang=lang or "en", referer="https://search.brave.com/search",
                                     check=False, allow_redirects=False, rotate=False)
        location = (resp.headers.get("location") or "").strip()
        if resp.status_code in (301, 302, 303, 307, 308) and location:
            target = urljoin(url, location)
        else:
            found = HTMLParser(resp.text or "").css_first("a.destination[href]")
            target = (found.attributes.get("href") or "") if found is not None else ""
    except (net.Blocked, net.RateLimited, net.Resting, net.UnsafeUrl, RequestException) as e:
        said = net.describe(e) if isinstance(e, RequestException) else str(e)
        return Page(url=url, error=f"brave's result link was not resolved ({said}); the other engines' hits carry "
                                   f"the page's own address")
    if not target.startswith(("http://", "https://")) or _brave_link(target):
        return Page(url=url, error=f"brave's result link answered http {resp.status_code} without a target")
    if net.holds_onion(target):
        # an engine's answer never leads to an onion read, as for google news links (review 2026-12-01)
        return Page(url=url, error="refused: brave's result link leads to an onion address, which is read through "
                                   "tor only when it is asked for itself")
    target, _, _ = _normalized(target, None, None)
    page = await _read(rt, target, lang, raw)
    return page.with_note(f"the page behind brave's result link {url}")


async def _google_news(rt, url, lang, raw):
    """a google news link read as the publisher's page it leads to, cited by
    the publisher's url. the link itself answered fetch with http 503, so
    research's read=N could not open a google_news hit (2026-11-26). when the
    link cannot be decoded it is read as any page, rescues and all."""
    try:
        target = await google_news.publisher_url(rt.http, url, lang or "en")
        if google_news.article_id(target):
            raise google_news.NotDecoded("it leads to another google news link")
        target, _, _ = _normalized(target, None, None)
    except (google_news.NotDecoded, net.Blocked, net.RateLimited, net.Rejected, net.Resting, net.UnsafeUrl,
            RequestException) as e:
        said = net.describe(e) if isinstance(e, RequestException) else str(e)
        page = await _load(rt, url, lang, raw)
        return page.with_note(f"the google news link was not decoded to its publisher's page ({said}); read as it is")
    if net.holds_onion(target):
        # an engine's answer never leads to an onion read (net.vet_url): the
        # decoded address went through tor, and its page into the cache under
        # the google news link (review 2026-11-27). not named, as vet_url names none
        return Page(url=url, error="refused: the google news link leads to an onion address, which is read through "
                                   "tor only when it is asked for itself")
    if private_url(target):
        return Page(url=url, error="refused: the google news link leads to a private or sensitive address")
    page = await _read(rt, target, lang, raw)
    return page.with_note(f"the publisher's page behind the google news link {url}")


# what an onion read leaves of the fetch's deadline for the page itself once
# tor is up: a request to an onion service builds its circuits first
ONION_PAGE_S = 30


async def _onion(rt, url, lang, raw, route):
    """an onion page (onion.py), and any address that holds an onion address:
    through tor and only so, before any resolver, route, archive or cache
    sees it. read as a clear-web page is read (_document), every text of it
    judged by the csam filter and the abuse list (onion.Onion.cleaned)."""
    if not rt.config.TORRENTS_AND_ONION:
        return Page(url=url, error="refused: onion addresses are switched off (TORRENTS_AND_ONION in config.py, or the "
                                   "plugin's setting \"torrents and onion\"); no other route reads one")
    if route not in ("auto", "direct"):
        return Page(url=url, error=f"refused: an onion address is read through tor only, never by route={route!r}: "
                                   f"no archive, reader or browser is shown one; leave route out")
    left = _time_left()
    try:
        # an onion page's media is never downloaded (onion.MEDIA_REFUSED): images go to ocr on the clear web only
        resp, body, cut, final = await rt.onion.load(
            url, lang, lambda ctype, final: readable(ctype, final) and ctype not in ocr.IMAGE_TYPES, _worth,
            lambda ctype: _max_bytes(rt.config, ctype)[0], wait_s=None if left is None else max(1.0, left - ONION_PAGE_S))
    except onion.Refusal as e:
        return Page(url=url, error=str(e))
    except RequestException as e:
        return Page(url=url, error=onion.network_error(e))
    page = await _extracted(url, final, resp.status_code, resp.headers.get("content-type") or "", body, cut, raw, False,
                            net.retry_after_s(resp.headers.get("retry-after")), resp.headers, onion.MAX_BYTES,
                            _json_chars(rt.config), spill=getattr(rt.http, "spill_dir", None))
    page, refused = await rt.onion.cleaned(page)
    if refused:
        return Page(url=url, error=refused)
    return page.with_note("read through tor", rt.onion.tor.take_notice())


def _unreadable(url):
    """the refusal of a url no route may start from, or None. before the
    site routes, which mostly build their own api urls and so skip the
    direct load's vetting: none may start from a url that vetting refuses
    (file://airbnb.x/rooms/1, found in review 2026-10-03)."""
    try:
        net.check_scheme(url)
    except net.UnsafeUrl as e:
        return Page(url=url, error=f"refused: {e}")
    except ValueError as e:
        # a netloc urlsplit cannot read ("https://[x"): a refusal, not an internal error
        return Page(url=url, error=f"refused: {url[:200]}: not a url that can be read ({e})")
    return None


async def _forced(rt, url, lang, raw, route):
    """the page by exactly the route the caller named."""
    if net.holds_onion(url):
        return await _onion(rt, url, lang, raw, route)
    refused = _unreadable(url)
    if refused is not None:
        return refused
    if route in ("wayback", "archive_today", "jina") and _local_name(_host(url)):
        return Page(url=url, error=f"refused: {_host(url) or 'the address'} is a name or address only a local "
                                   f"network knows; asking {route} about it would tell it about the name for nothing")
    if route in ("wayback", "archive_today") and _token_path(url):
        return Page(url=url, error=f"refused: the url holds a token in its path, which is never sent to {route}; "
                                   f"route='direct' or 'browser' reads it here")
    if route == "direct":
        return await _load_once(rt, url, lang, raw)
    if route == "wayback":
        return await _wayback(rt, url, raw)
    if route == "archive_today":
        return await _archive_today(rt, url, raw)
    if route == "jina":
        # the forced route keeps the rescue's two promises (README): it sent
        # logins and token parameters on to r.jina.ai (review 2026-11-25)
        if _holds_secret(url):
            return Page(url=url, error="refused: the url carries a login, a parameter named like a secret or a "
                                       "token in its path, which is never sent to the jina reader; route='direct' or "
                                       "'browser' reads it here")
        if "jina" not in rt.config.FETCH_RESCUE:
            return Page(url=url, error="refused: FETCH_RESCUE leaves out \"jina\", so no url goes to the jina reader; "
                                       "route='direct', 'browser' or an archive instead")
        return await _jina(rt, url)
    if route == "browser":
        return await browser.read(rt, url, lang, raw, _document_on(asyncio.get_running_loop()))
    return Page(url=url, error=f"unknown route {route!r}; one of {', '.join(ROUTES)}")


# -- focus ----------------------------------------------------------------------

# the first line of an entry of a reference list, numbered or a list item:
# "1. Smith, J. &", din's "[19] FINK, CHRISTIAN:" and "[18] FINK, C ;", or
# three names and more with a year or "et al" ("7. Corman, Müller,
# Costabel", "Corman VM, Müller MA"). the entries carry the authors,
# universities and title words a query names, and a bibliography outranked
# the passage that answered (evals
# science-de-rostock-nozzle-geometry-dissertation and
# science-corman-drosten-egene-primers). a numbered step ("1. First, mix"), a
# table row ("1. Verstappen, Red Bull") and cjk text take none of the shapes,
# and din's wants its surname in capitals: with any capitalized word there, a
# list of places ("1. Alpha, QX: 1,000 people") was taken for one.
# the names repeat possessively: given back one by one in the search for a
# year, they cost 8 s of cpu on a megabyte of name lists (measured 2026-11-28).
# so do the cjk names, and the first "//" or "[J]" of a line is the one
# looked at: each other split or mark tried again was a search for a year.
# the other shapes (TODO, 2026-11-28): "(1)" and "1)" numbering, and "- " or
# "• " items: the extractor writes an html page's list that way, and nature's
# and mdpi's reference lists matched no shape as "- Kelly, F. E., Fong, K."
# (seen 2026-11-28); ieee's initials first, two authors ("[1] V. M. Corman,
# O. Landt, and"); cyrillic names, and gost's initials after the surname
# with a second author or a "//" before the journal ("1. Иванов И. И.,
# Петров П. П."), not one name alone: "Смирнов А. А. — директор" is how a
# staff list writes its names; gb/t 7714's "[J]" marks ("[1] 王明, 李华. 标题[J].
# 期刊, 2020"); japanese names before a colon, two at least ("1) 山田太郎,
# 鈴木一郎: 題名"); apa's "(2019)" after the authors, also unnumbered and after
# cjk names followed by a period or a comma ("홍길동, 김철수 (2019)."):
# "令和元年（2019年）" and "東京（2020）、" are no entries. a year may stand on the
# next line, where a pdf wraps a vancouver entry (eurosurveillance's
# 2000045 pdf, seen 2026-11-28). mla, chicago and harvard entries, also
# unnumbered (TODO, 2026-11-28): a surname and a given name, then within a
# line's first 150 characters chicago's ". 2020. " or an article's quoted
# title with a year after it ("Corman, Victor M., et al. “Detection ...”
# ..., 2020,"); a surname and initials with harvard's ", 2020. " ("Corman,
# V.M., Landt, O. and Drosten, C., 2020. Detection"). a list of towns
# ("Springfield, Illinois. Founded in 1821") or of lives ("Darwin, Charles,
# naturalist, 1809–1882.") takes none of them
_REF_UPPER = "A-ZÀ-ÖØ-ÞА-ЯЁІЇЄҐЎ"
_REF_NAME = rf"[{_REF_UPPER}](?:[^\W\d_]|['’-])+"
_REF_CAPS = rf"[{_REF_UPPER}][{_REF_UPPER}'’.-]*"
_REF_INITIALS = rf"(?:[{_REF_UPPER}]\.[ \t-]*){{1,3}}"
_REF_CJK = r"[\u3005\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]"
_REF_CJK_NAME = rf"{_REF_CJK}(?:[ \t\u3000]?{_REF_CJK}){{1,11}}+"
_REF_CJK_AND = r"[ \t]*[,，、・][ \t]*"
_REF_NUMBER = r"(?:\[\d{1,3}\]|\(\d{1,3}\)|\d{1,3}[.)]|[-•])[ \t]*"
# the rest of the line and the next, for a year that wrapped
_REF_ON = r"[^\n]*?(?:\n[^\n]*?)?"
_REF_YEAR = r"(?<!\d)(?:1[89]|20)\d\d(?!\d)"
_REFERENCE = re.compile(
    rf"^[ \t]*(?:{_REF_NUMBER}"
    rf"(?:[{_REF_UPPER}][{_REF_UPPER}'’-]*[{_REF_UPPER}],[ \t]*{_REF_CAPS}(?:[ \t]+{_REF_CAPS})*[ \t]*[;:]"
    rf"|{_REF_NAME}(?:,[ \t]*{_REF_INITIALS}[,;:&]"
    rf"|(?:[ \t]+[{_REF_UPPER}]{{1,3}})?(?:,[ \t]*{_REF_NAME}(?:[ \t]+[{_REF_UPPER}]{{1,3}})?){{2,}}+"
    rf"{_REF_ON}(?:{_REF_YEAR}|\bet al\b))"
    rf"|{_REF_INITIALS}{_REF_NAME}(?:,[ \t]*(?:and[ \t]+)?|[ \t]+and[ \t]+){_REF_INITIALS}{_REF_NAME}"
    rf"{_REF_ON}{_REF_YEAR}"
    rf"|{_REF_NAME},?[ \t]+{_REF_INITIALS}(?:,[ \t]*{_REF_NAME},?[ \t]+[{_REF_UPPER}]\.|(?>[^\n]*?//))"
    rf"{_REF_ON}{_REF_YEAR}"
    rf"|(?>[^\n]{{0,200}}?\[(?:[JMCDNRSPAZGK]|EB|DB|CP)(?:/(?:OL|DK|CD|MT))?\]){_REF_ON}{_REF_YEAR}"
    rf"|{_REF_CJK_NAME}(?:{_REF_CJK_AND}{_REF_CJK_NAME})++(?:[ \t]*[,，、][ \t]*(?:他|ほか))?[ \t]*[:：]"
    rf"{_REF_ON}{_REF_YEAR})"
    rf"|(?:{_REF_NUMBER})?(?:{_REF_NAME},[ \t]*{_REF_INITIALS}{_REF_ON}\({_REF_YEAR}[a-z]?\)"
    rf"|{_REF_CJK_NAME}(?:{_REF_CJK_AND}{_REF_CJK_NAME})*+[ \t]*[(（]{_REF_YEAR}[a-z]?[)）][.．,，]"
    rf"|{_REF_NAME},[ \t]+{_REF_NAME}[^\n]{{0,150}}?\.[ \t]+(?:{_REF_YEAR}[a-z]?\.(?:[ \t]|$)|[“\"]{_REF_ON}{_REF_YEAR})"
    rf"|{_REF_NAME},[ \t]*{_REF_INITIALS}(?:[^\n]{{0,150}}?,[ \t]+)?{_REF_YEAR}[a-z]?\.(?:[ \t]|$)))", re.M)


def _identifiers(text):
    """the words of `text` joined by underscores ("e_sarbeco_f", "max_chars"),
    lowercased: query_tokens cuts them into the pieces between the
    underscores, which every mention of the gene or the setting shares."""
    return {w for w in re.findall(r"\w+", text.lower()) if "_" in w and w.strip("_")}


def focus_tokens(focus):
    """the words _focus counts in `focus`; research builds its refocus from
    the same words (research._untitled)."""
    # "E_Sarbeco_F" counts as a word too: query_tokens keeps only "sarbeco" of it, and the
    # table that names the primers ranked 16th of 29 (eval science-corman-drosten-egene-primers)
    return query_tokens(focus) | _identifiers(focus)


def _passages(text):
    """(offset, passage) pieces of `text` of about FOCUS_PASSAGE_CHARS, cut
    at line ends; a longer line (a pdf paragraph, a minified page) is cut at
    spaces. one pass with an index: re-slicing the rest of a long line at
    every cut took 15 s for one line of 8 million characters."""
    out, start, end = [], 0, 0
    for line in text.splitlines(keepends=True):
        pos = 0
        while len(line) - pos > FOCUS_PASSAGE_CHARS:
            space = line.rfind(" ", pos, pos + FOCUS_PASSAGE_CHARS)
            cut = space + 1 if space > pos else pos + FOCUS_PASSAGE_CHARS
            if end > start:
                out.append((start, text[start:end]))
            out.append((end, line[pos:cut]))
            end += cut - pos
            start, pos = end, cut
        rest = len(line) - pos
        if end - start + rest > FOCUS_PASSAGE_CHARS and end > start:
            out.append((start, text[start:end]))
            start = end
        end += rest
    if end > start:
        out.append((start, text[start:end]))
    return out


def _between(text, shown):
    """the passages (_passages) of `text` outside the (start, end) ranges
    `shown`, each at its offset in `text`: cut in the text between them, so
    that none holds a part of one."""
    out, at = [], 0
    for start, end in [*sorted(shown), (len(text), len(text))]:
        if start > at:
            out += [(at + offset, passage) for offset, passage in _passages(text[at:start])]
        at = max(at, end)
    return out


def _focus(text, focus, max_chars, then=None, shown=()):
    """(the passages of `text` that mention the most words of `focus`, in
    page order and within max_chars, each opened with its offset; whether
    matching passages were left out; a note), or (None, False, note) when no
    passage matches. a long page or a pdf costs its relevant part, not its
    first slice. passages that mention as many words of `focus` rank by the
    words of `then` they mention, then by their place on the page; one that
    mentions words of `then` only comes after every one that mentions
    `focus`. the passages of a reference list come after all others.
    `shown`: (start, end) ranges of `text` that the reply holds already
    (research's lead of a thread): the passages come from the text outside
    them, and come as passages when every one of them mentions the focus."""
    tokens = focus_tokens(focus)
    if not tokens:
        return None, False, f"focus {focus!r} has no word of three letters or more; the page follows as without focus"
    second = focus_tokens(then) if then else set()
    what = f"{focus!r}" + (f" (then {then!r})" if second else "")
    scored = []
    passages = _between(text, shown) if shown else _passages(text)
    for offset, passage in passages:
        low = passage.lower()
        hits = sum(t in low for t in tokens)
        later = sum(t in low for t in second)
        if hits or later:
            # two entries make a passage of a reference list (see _REFERENCE)
            listed = len(_REFERENCE.findall(passage)) >= 2
            scored.append((listed, hits, later, offset, passage))
    if not scored:
        return None, False, f"focus: no passage mentions {what}; the page follows as without focus"
    matching = len(scored)
    # "spark plug gap" filled its room with passages on fuel and batteries that
    # named "plug" or "gap" alone, after the few that named the gap (fresh-agent trial 2026-12-06)
    if sum(s[1] >= 2 for s in scored) >= FOCUS_STRONG_MIN:
        scored = [s for s in scored if s[1] >= 2 or s[2]]
    # equal counts go by page order: by the sum of mentions, the tables of a
    # survey report that repeat the focus words outranked the passage with the
    # average asked for, which then did not fit (eval science-ja-salt-intake-2019-mhlw)
    ranked = sorted(scored, key=lambda s: (s[0], -s[1], -s[2], s[3]))
    picked, size = [], 0
    for _, _, _, offset, passage in ranked:
        piece = f"[at {offset}] {passage.strip()}"
        if not picked and len(piece) > max_chars:
            # the best passage does not fit: its start, rather than weaker
            # passages that do
            picked = [(offset, piece[:max_chars])]
            break
        if size + len(piece) <= max_chars:
            picked.append((offset, piece))
            size += len(piece) + 2
    if len(picked) == len(passages) and not shown:
        # every passage mentions it: the passages are the page, and "10 of
        # 10 matching passages" over the whole page read as a cut that did
        # not happen (weak-model trial 2026-10-30). past a lead the page from
        # its start would repeat the lead
        return None, False, f"focus {what}: every part of the page mentions it; the page follows from its start"
    weak = matching - len(scored)
    note = (f"focus {what}: {len(picked)} of the {matching} passages that mention it"
            + (f" ({weak} that name only one of its words left out)" if weak else "")
            + "; [at N] is where one starts in the page: fetch again with offset N and no focus to read on "
              "from there")
    return "\n\n".join(p for _, p in sorted(picked)), len(picked) < matching, note


# -- the page: cache, one read for identical requests ------------------------------

# a scheme at the start of an address; "example.com:8080/a" has none, the
# digits after its colon are a port
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:(?!\d)", re.I)


def _with_scheme(url):
    """`url` with https:// in front when it has no scheme: a model writes
    "example.com/a" as readily as the whole address; http:// for localhost,
    an address off the public web and an onion host, where https is rare
    (the read refuses the first two, and onion addresses without tor). any
    scheme it has is kept, and the read refuses all but http and https.
    "//example.com/x" was refused as a bad scheme (2026-10-31 copy)."""
    if not url or "://" in url or _SCHEME.match(url):
        return url
    url = url.lstrip("/")
    try:
        host = urlsplit("//" + url).hostname or ""
    except ValueError:
        # a host urlsplit cannot read: the read refuses it with its reason
        # (_unreadable); raised here it failed the whole call
        host = ""
    try:
        local = not ipaddress.ip_address(host).is_global
    except ValueError:
        local = host == "localhost" or host.endswith(".localhost")
    return ("http://" if local or net.onion_host("//" + url) else "https://") + url


def _normalized(url, lang, route):
    """(url, lang, route) as fetch reads them: "example.com/x" gets a scheme
    (_with_scheme); lang may be a language's name ("chinese"), falls back to
    the domain's language and keeps the letters of its language part only:
    it goes into the cache key and the routes' requests."""
    url = _with_scheme(str(url or "").strip())
    lang = lang_code(lang) if lang else guess_lang(url)
    lang = re.sub(r"[^a-z]", "", lang.strip().lower().replace("_", "-").split("-")[0])[:3] or "en"
    route = (route or "auto").strip().lower()
    return url, lang, route


def _github(url):
    return _host(url) in {"github.com", "www.github.com", "api.github.com"}


def _share_page(url, page=None):
    # a github url's key carries the login it was read with (_cache_key). a
    # redirect or a viewer can put a github answer, private content too, under
    # another url, whose key carries none, and older caches did so too
    return _github(url) or page is None or not (_github(page.url) or _github(page.via))


# how the cache scope of a github page read with a login starts (github.cache_scope):
# never served to an anonymous read or to another login
_MEMBER = "member-"


def _cache_key(url, lang, raw, route, login=""):
    key = f"fetch|v{DOC_VERSION}|{int(bool(raw))}|{lang}|{route if route != 'auto' else ''}|{url}"
    # scoped by the login sent: kept out of the cache, every github page read repeated its api calls.
    # by which login, not whether one: an account switch served the previous account's private pages
    return github.cache_scope(login) + "|" + key if _github(url) else key


def _archive_key(key):
    """where an archived copy read by a rescue is cached (ARCHIVE_CACHE_TTL_S)."""
    return key + "|archived"


def _archive_copy(page):
    return (urlsplit(page.via).hostname or "").lower() in _ARCHIVE_HOSTS


async def _cached(cache, key, ttl):
    """the cached page, or None: also when the cache cannot be read, which
    costs a read of the page, never the answer."""
    try:
        raw = await cache.get(key, ttl)
    except Exception as e:  # noqa: BLE001 - any fault of the cache is a miss; logged
        log.warning("fetch: the cache could not be read for %s (%s: %s); reading the page", key[:80], type(e).__name__, e)
        return None
    if raw is None:
        return None
    try:
        return Page.model_validate(raw)
    except ValidationError as e:
        log.warning("fetch: cached page %s does not fit the model (%s); reading again", key[:80], e.errors()[:1])
        return None


async def _read_page(rt, key, url, lang, raw, route, rescue, waited_s=0.0):
    """the page read now, by every route and rescue within FETCH_DEADLINE_S,
    less the `waited_s` it waited for its turn, and cached when it is whole.
    never raises."""
    config = rt.config
    deadline = float(config.FETCH_DEADLINE_S)
    # the limit a caller lowered by its own name: papers rewrote "within 40s (FETCH_DEADLINE_S)" itself while
    # FETCH_DEADLINE_S was 120 (2026-11-28)
    named = limit_name(config, "FETCH_DEADLINE_S")
    left = max(1.0, deadline - waited_s)
    tokens = (_RESCUE.set(bool(rescue)),
              _DEADLINE.set(asyncio.get_running_loop().time() + max(1.0, left - DEADLINE_MARGIN_S)),
              _DATA.set({}), _DEADLINE_NAME.set(named), _PDF_STORE.set((rt.cache, float(config.CACHE_TTL_S))))
    try:
        async with asyncio.timeout(left):
            page = await (_read(rt, url, lang, raw) if route == "auto" else _forced(rt, url, lang, raw, route))
    except TimeoutError:
        hint = "worth one retry"
        if _suggest_external(config, url, rescue, route):
            hint += ", or route='wayback' / 'jina' / 'browser', or another source"
        page = Page(url=url, error=f"timed out: no route answered within {deadline:.0f}s ({named}); {hint}")
    except Exception as e:  # the tool reply names the failure; the log keeps the traceback
        log.exception("fetch: %s", net.cut_onions(url))
        page = Page(url=url, error=net.bug(e))
    finally:
        _PDF_STORE.reset(tokens[4])
        _DEADLINE_NAME.reset(tokens[3])
        _DATA.reset(tokens[2])
        _DEADLINE.reset(tokens[1])
        _RESCUE.reset(tokens[0])
    if page.error:
        # an onion address by its first letters only: the log named every
        # onion address asked for, flagged ones included (2026-10-31 copy)
        log.info("fetch: %s: %s", net.cut_onions(url), net.cut_onions(page.error))
    elif net.holds_onion(url) or net.holds_onion(page.url):
        # never cached: an onion page is read anew each time and kept nowhere.
        # judged by the page's own address too: a link that led to an onion
        # page was cached under the link (review 2026-11-27)
        pass
    elif not page.partial and _share_page(url, page):
        # not cached when it failed or came back incomplete for a reason
        # that may pass (a slow download, a failed side request): a
        # refusal, a wall or a network error is worth trying again later,
        # and a degraded page kept for a day would hide the whole one. a
        # rescue's archived copy goes under a key of its own (ARCHIVE_CACHE_TTL_S)
        if route == "auto" and _archive_copy(page):
            key = _archive_key(key)
        try:
            retrieved = time.time()
            stored = await rt.cache.put(key, page.model_dump())
            # a page read with the github login stays out of the local index
            if (stored is not False and not raw and page.url == url and route in ("auto", "direct")
                    and not key.startswith(_MEMBER) and getattr(rt, "corpus", None) is not None):
                await rt.corpus.remember(page, lang, stamp=retrieved)
        except Exception as e:  # noqa: BLE001 - the page is read; only the next call misses it
            log.warning("fetch: %s could not be cached (%s: %s)", url, type(e).__name__, e)
    return page


# reads running now, by (runtime, cache key, rescue, GitHub login mode): a second request for a
# page that is being read waits for that read instead of reading it again.
# two slices of one long page asked together were two reads of it, neither
# finding the other's page in the cache yet (found in review 2026-10-05)
_INFLIGHT = {}

# past this many times PAGES_IN_FLIGHT reads running or waiting for a turn, a
# new page read is refused for now: a read goes on after the call that asked
# for it gave up, so without a bound a client gone wrong could queue reads
# faster than they finish (2026-10-31 copy)
PAGES_QUEUED = 4


@dataclass
class _Turns:
    """the page reads of one event loop (one process): at most `size` run at
    once, `pending` are running or waiting."""
    size: int
    semaphore: asyncio.Semaphore
    pending: int = 0


_TURNS = weakref.WeakKeyDictionary()  # event loop -> _Turns


def _turns(rt):
    loop = asyncio.get_running_loop()
    turns = _TURNS.get(loop)
    if turns is None:
        size = max(1, int(rt.config.PAGES_IN_FLIGHT))
        turns = _TURNS[loop] = _Turns(size, asyncio.Semaphore(size))
    return turns


async def _in_turn(rt, turns, url, read):
    """hold the slot through cleanup. time spent waiting counts against the fetch deadline,
    and the wait ends while a read still has at least TIMEOUT_S (a quarter of the deadline
    at most) left: waiting until the deadline, a queued read began with 1 s and timed out
    behind slow pages that held every turn (review 2026-12-17)."""
    loop = asyncio.get_running_loop()
    asked = loop.time()
    deadline = float(rt.config.FETCH_DEADLINE_S)
    wait = deadline - min(float(rt.config.TIMEOUT_S), deadline / 4)
    try:
        async with asyncio.timeout(wait):
            await turns.semaphore.acquire()
    except TimeoutError:
        return Page(url=url, error=f"rate limited: all {turns.size} turns for page reads (PAGES_IN_FLIGHT) stayed "
                                   f"taken for {wait:.0f}s of the {deadline:.0f}s a read has "
                                   f"({limit_name(rt.config, 'FETCH_DEADLINE_S')}); call again later, with fewer pages")
    try:
        return await read(loop.time() - asked)
    finally:
        turns.semaphore.release()


# the pages one tool call read (one_call), by (cache key, rescue, GitHub login mode): a page
# asked again within the call is not read again. a page that failed is not
# cached, so one paper call read a publisher's walled page three times, and
# 435 reads of a url came within 90 s of a read of it (log, 2026-11-30)
_CALL_PAGES = contextvars.ContextVar("weltsuche_call_pages", default=None)


def in_call():
    """whether a tool call's scope (one_call) is open: a page read in it is
    read again from the call's own pages, partial ones too."""
    return _CALL_PAGES.get() is not None


@contextlib.contextmanager
def one_call():
    """the scope of one tool call: a page it reads twice is read once."""
    token = _CALL_PAGES.set({})
    try:
        yield
    finally:
        _CALL_PAGES.reset(token)


async def _page(rt, url, lang, raw, route, rescue, fresh):
    """(page, from the cache) for a normalized request. `fresh` skips the
    cache; it still joins a read already running, which is fresh too, and
    takes a page this tool call read before (one_call)."""
    # only a direct GitHub address may select a login. a viewer or redirect cannot choose it.
    login = await github.token(rt.config) if _github(url) else ""
    key = _cache_key(url, lang, raw, route, login)
    scope = (key, bool(rescue), rt.config.GITHUB_AUTH)
    called = _CALL_PAGES.get()
    if called is not None and scope in called:
        return called[scope], False
    with github.pinned(login):
        page, cached = await _page_once(rt, url, lang, raw, route, rescue, fresh, key)
    # a turn not given now is no answer about the page; an onion page is kept nowhere (_read_page)
    if (called is not None and not page.error.startswith("rate limited: ") and not net.holds_onion(url)
            and not net.holds_onion(page.url)):
        called[scope] = page
    return page, cached


async def _page_once(rt, url, lang, raw, route, rescue, fresh, key):
    """_page without the call's own pages."""
    # an onion page is never cached, nor one under an address that holds an
    # onion address: an archive's copy of a flagged onion page, cached before
    # such addresses were refused, was served (2026-10-31 copy's review)
    if not fresh and not net.holds_onion(url):
        page = await _cached(rt.cache, key, rt.config.CACHE_TTL_S)
        if page is None and route == "auto" and rescue:
            page = await _cached(rt.cache, _archive_key(key), ARCHIVE_CACHE_TTL_S)
        if page is not None and _share_page(url, page):
            return page, True
    flight = (flight_owner(rt), key, bool(rescue), rt.config.GITHUB_AUTH)
    task = _INFLIGHT.get(flight)
    if task is None or task.get_loop() is not asyncio.get_running_loop():
        turns = _turns(rt)
        if turns.pending >= PAGES_QUEUED * turns.size:
            return Page(url=url, error=f"rate limited: {turns.pending} page reads are running or waiting in this "
                                       f"process; call again later, with fewer pages"), False
        # counted when it is started, not when it runs: the reads one call
        # starts together all pass the check before the first of them runs
        turns.pending += 1
        task = asyncio.ensure_future(_in_turn(rt, turns, url, lambda waited_s: _read_page(
            rt, key, url, lang, raw, route, rescue, waited_s)))
        _INFLIGHT[flight] = task

        def landed(t, f=flight):
            turns.pending -= 1
            if _INFLIGHT.get(f) is t:
                del _INFLIGHT[f]
        task.add_done_callback(landed)
    # shielded: a caller that gives up (fetch_many's deadline) does not
    # cancel the read another caller waits for; a read nobody waits for any
    # more still lands in the cache
    return await asyncio.shield(task), False


# -- slicing ------------------------------------------------------------------------

_PAGE_FIELDS = frozenset(Page.model_fields)


def _as_page(page):
    return page if type(page) is Page else Page(**page.model_dump(include=_PAGE_FIELDS))


def _reply(page, cached, offset, max_chars, focused=None, limit=None):
    """one slice of `page` (a Page, or a FetchReply that carries its whole
    text) as a FetchReply: `focused` is _focus's answer for a focus request,
    else max_chars from offset. a reply that is not the whole text says why
    (`limit`: what set max_chars) and where to read on."""
    page = _as_page(page)
    text = page.text
    limit = limit or f"max_chars {max_chars}"
    if holds_json(page) and not page.error:
        shaped, why = _shaped_reply(page, cached, offset, max_chars, focused, limit)
        if shaped is not None:
            return shaped
        page = page.with_note(why)
    # a pdf read in part goes on in the next fetch: a reply that reached the end of its text said nothing of
    # the pages after it, and had no next_offset
    pending = next((n for n in page.notes if _PDF_MORE in n), "") if page.kind == "pdf" and page.partial else ""
    if focused is not None:
        piece, truncated, note = focused
        page = page.with_note(note)
        if pending:
            page = page.with_note("focus searched the pages read so far; the same fetch again reads on and searches "
                                  "the pages after them")
        if piece is not None:
            if truncated:
                page = page.with_note(f"passages left out to fit {limit}")
            return FetchReply(**{**_header(page, 0), "text": piece}, chars_total=len(text), offset=0,
                              chars_returned=len(piece), truncated=truncated, cached=cached)
    end = slice_end(text, offset, max_chars) if offset < len(text) else offset
    piece = text[offset:end]
    more = end < len(text)
    reply = _header(page, offset)
    if more:
        reply["notes"] = [*reply["notes"], f"cut at {limit}: {offset}-{end} of {len(text)} characters; offset={end} reads on"]
    elif pending:
        # a later part's notes are left out (_header), this one too
        reply["notes"] = list(dict.fromkeys([*reply["notes"], pending]))
        end = len(text)
    return FetchReply(**{**reply, "text": piece}, chars_total=len(text), offset=offset, chars_returned=len(piece),
                      truncated=more or bool(pending), next_offset=end if more or pending else None, cached=cached)


# a page's description is shown when its text is shorter than this: then it
# carries a javascript page's gist; next to a long text it costs tokens for
# nothing (2026-10-31 copy)
DESCRIPTION_WHEN = 1000

# kinds whose text is json, shaped to the reply as a whole (jsonshape)
# instead of sliced at an offset
_SHAPED = ("json", "data")


def holds_json(page):
    """whether the text of a page (or of a reply) is json, fitted to a reply
    whole (_shaped_reply): kind "json", and kind "data" when it holds json.
    the data pages of the sites are prose (sites.common.data_page): every
    instagram, tiktok, youtube, quora or kinopoisk page cut to fit got "the
    json does not parse again" (2026-11-28), and no focus."""
    return page.kind in _SHAPED and (page.kind == "json" or _opening(page.text)[:1] in ("{", "["))


def _header(page, offset):
    """the fields of a reply besides its slice. a later part (offset > 0)
    carries no notes, tried or description: the first part's reply had
    them, and repeated they cost every part their tokens (2026-10-31 copy)."""
    fields = page.model_dump(exclude={"text"})
    if offset > 0:
        fields.update(notes=[], tried=[], description="")
    # a raw reply keeps it: find_projects reads a homepage's source and
    # takes the description fetch found in it (projects._seed_page, 2026-11-25)
    elif len(page.text) >= DESCRIPTION_WHEN and page.kind != "raw":
        fields["description"] = ""
    return fields


def _shaped_reply(page, cached, offset, max_chars, focused, limit):
    """a json or data page fitted whole to max_chars (jsonshape.shape: lists
    and strings cut where marked, each cut naming the json_path that reads
    on), and "": or (None, why) when it cannot be (it no longer parses, or
    no trim fits): then it is sliced as text."""
    try:
        value, _ = jsonshape.parse_json(page.text)
    except ValueError as e:
        return None, f"the json does not parse again ({str(e)[:200]}); paged as text"
    fitted, was_cut, note = jsonshape.shape(value, max_chars, "")
    if fitted is None:
        return None, f"{note} (max_chars {max_chars}); a bigger max_chars shows it shaped"
    piece = jsonshape.dumps(fitted)
    notes = list(page.notes)
    if was_cut:
        where = jsonshape.example(value)
        notes.append(f"{note} (to fit {limit}); http_request on this url with json_path "
                     f"{where or '<a path>'!r} reads one part whole")
    if offset or focused is not None:
        notes.append("offset and focus do not apply to json: it comes whole or shaped; http_request's json_path "
                     "reads a part")
    return FetchReply(**{**_header(page.model_copy(update={"notes": notes}), 0), "text": piece},
                      chars_total=len(page.text), offset=0, chars_returned=len(piece), truncated=was_cut,
                      cached=cached), ""


async def _replied(page, *args):
    """_reply, in a thread for a json page: parsing and shaping a big one
    would hold up the event loop and every other tool call."""
    if net.holds_onion(page.url):
        # the slice an onion page's reply shows is judged on its own too: a cut
        # can make a word boundary the whole page did not have
        return await asyncio.to_thread(lambda: onion.judged_reply(_reply(page, *args)))
    if holds_json(page):
        return await asyncio.to_thread(_reply, page, *args)
    return _reply(page, *args)


def _default_chars(config, text):
    """the characters a reply holds when the caller names none: FETCH_MAX_CHARS
    of english, fewer of a dense script, so a chinese page (about 3,000) costs
    the tokens of 12,000 english characters (text.chars_for)."""
    cap = int(config.FETCH_MAX_CHARS)
    n = chars_for(text, cap // 4) if text else cap
    # english comes out a token's rounding under the cap (999 of 1,000): that is the cap
    return cap if n >= cap * 0.99 else n


async def _focused(text, focus, max_chars, until=None, then=None, until_name="FETCH_MANY_DEADLINE_S", shown=()):
    """_focus in a thread (cpu-bound on a long page: the other tool calls
    of the session go on meanwhile); a fault in it is a note, and the page
    follows as without focus. `until` (the loop's clock) bounds the wait:
    fetch_many's passes ran one after another past FETCH_MANY_DEADLINE_S
    (review 2026-11-25); past it the page follows without focus, and the
    thread's search ends on its own, the note naming `until_name` as what
    set it. `then` and `shown` as in _focus."""
    try:
        work = asyncio.to_thread(_focus, text, focus, max_chars, then, shown)
        if until is None:
            return await work
        return await asyncio.wait_for(work, max(0.0, until - asyncio.get_running_loop().time()))
    except TimeoutError:
        return None, False, (f"focus not applied: the call's time ({until_name}) ran out before its passages were "
                             f"picked; the page follows as without focus")
    except Exception as e:  # the page is read; logged with its traceback
        log.exception("fetch: focus %r failed", focus)
        return None, False, f"focus failed: {net.bug(e)}; the page follows as without focus"


def private_url(url):
    """whether `url` must reach no third party (an archive, a reader, a
    search engine): it holds a secret, an onion address or a local name,
    or cannot be read as a url at all."""
    try:
        return _holds_secret(url) or net.holds_onion(url) or _local_name(_host(url))
    except ValueError:
        return True


def _suggest_external(config, url, rescue, route):
    # A queued or cancelled GitHub read may have no login context left.
    return (rescue and route == "auto" and not _github(url) and not private_url(url)
            and "jina" in config.FETCH_RESCUE and "wayback" in config.FETCH_RESCUE)


def _with_next(rt, page, rescue, route, signed_in=False):
    """`page` with the calls worth making after it (nextcalls.for_page).
    `signed_in`: read with the github login, so its path goes to no third party."""
    # Both the transport and the outer deadline can time out on a direct-only read.
    if route == "direct" or (not rescue and (_github(page.url) or page.error.startswith(("timed out:", "network error")))):
        return page.model_copy(update={"next": []})
    return page.model_copy(update={"next": nextcalls.for_page(page, rescue=rescue, route=route,
                                                              private=signed_in or private_url(page.url),
                                                              jina="jina" in rt.config.FETCH_RESCUE)})


async def fetch(rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True, route=None,
                fresh=False, focus_then=None, focus_shown=()):
    """one slice of a page's text as a FetchReply, or with `focus` the
    passages that mention it, those with as many of its words ranked by the
    words of `focus_then`, none from the ranges `focus_shown` (see _focus).
    `rescue=False` answers with the first failure instead of trying
    profiles, archives and the reader; `route` forces one way of reading
    (see ROUTES); `fresh` skips the cache. never raises: a failure,
    including a bug in weltsuche or a cache that cannot be read or written,
    comes back in `error` or passes with a line in the log."""
    try:
        url, lang, route = _normalized(url, lang, route)
        if focus and net.holds_onion(url) and onion.address_refused(url, focus):
            return FetchReply(url=url, error=onion.address_refused(url, focus))
        offset = max(0, int(offset or 0))
        # looked up once: a 401 during the read clears the login (github.reject), and a private repo's
        # failed read then suggested wayback, archive_today and jina for its path (review 2026-12-17)
        login = await github.token(rt.config) if _github(url) else ""
        with github.pinned(login):
            page, cached = await _page(rt, url, lang, raw, route, rescue, fresh)
        # a caller's max_chars is a hard cap in characters; without one a
        # page in a dense script gets fewer (_default_chars)
        max_chars = max(200, int(max_chars)) if max_chars else max(200, _default_chars(rt.config, page.text))
        shaped = holds_json(page)
        focused = (await _focused(page.text, focus, max_chars, then=focus_then, shown=focus_shown)
                   if focus and page.text and not shaped else None)
        if shaped and focus:
            focused = (None, False, "")
        if page.error or not page.text.strip():
            page = _with_next(rt, page, rescue, route, signed_in=bool(login))
        return await _replied(page, cached, offset, max_chars, focused)
    except Exception as e:  # the tool reply names the failure; the log keeps the traceback
        log.exception("fetch: %s", net.cut_onions(str(url)))
        return FetchReply(url=str(url or ""), error=net.bug(e),
                          chars_total=0, offset=0, chars_returned=0, truncated=False)


# -- fetch_many ------------------------------------------------------------------------

# the page text one fetch call of several pages returns by default: about
# ten pages of the default FETCH_MAX_CHARS (raised from 48,000 on 2026-12-09:
# ten pages got about 4,800 characters each). the tool exists because a tool shaped as a list
# gets batched and an instruction to call a single-url tool repeatedly does
# not (found in review 2026-10-05: every past fetch call across real sessions
# asked for one url, never several in one tool call, despite the skill
# telling the model to send them together; search_many, which takes a list
# directly, was always used correctly)
FETCH_MANY_BUDGET_CHARS = 130_000

# the longest fetch_many reply claude code shows inline; server.py declares
# it on the tool. the budget above counts page text only: each page's
# envelope (url, title, notes: about 400 characters) and the json escaping
# come on top, here with room for about 50 pages. without the declaration
# claude code saves a tool's reply to a file once it is longer than 50,000
# characters, whatever its token count, and shows the model a 2 kb preview
# instead. measured 2026-10-05 with long wikipedia pages: 49,652 characters
# for 4 urls, 51,179 for 8, and of those 8 pages none arrived. the 25,000
# tokens of MAX_MCP_OUTPUT_TOKENS were not what cut it: 48,000 characters of
# chinese came through inline
FETCH_MANY_REPLY_MAX_CHARS = 150_000
# the reply is measured as sent (reply_json) and the budget lowered until it
# fits this far under FETCH_MANY_REPLY_MAX_CHARS
FETCH_MANY_REPLY_MARGIN = 2000

# a page's share of the budget never goes below this (a short page needs
# less and gets what it needs): under it a page is no use to read. 120 urls
# fill the budget at this share
FETCH_MANY_MIN_CHARS = 400

# pages read at once. one host is read one page at a time (its pages wait
# for each other's ENGINE_GAP_S anyway, and would hold the slots of other
# hosts meanwhile), so the slots go to different hosts
FETCH_MANY_CONCURRENCY = 5

# max_chars of the one read of a page fetch_many slices itself
_WHOLE = 1 << 62


# doi.org sends each doi link on to its publisher, one of hundreds: keyed by
# that host, fetch_many read the doi links of a research call one at a time,
# and two papers were "not started within the call's 228s (FETCH_MANY_DEADLINE_S):
# 3 other pages of doi.org came first" (2026-11-28). a doi's registrant prefix
# (10.1056 is nejm's, 10.1200 asco's) stands for its publisher
_DOI_HOSTS = frozenset(("doi.org", "dx.doi.org", "www.doi.org"))
_DOI_PREFIX = re.compile(r"/*(?:doi:)?(10\.\d{4,9}(?:\.\d+)*)/", re.I)


def host_key(url):
    """the site a page counts for when pages are read one per site at a
    time (fetch_many's queue): its host, lowercased, and for a doi link
    "doi.org/" and the doi's registrant prefix ("doi.org/10.1056"), each
    prefix leading to a publisher of its own; "" for an address without a
    host."""
    host = _host(url)
    if host in _DOI_HOSTS:
        m = _DOI_PREFIX.match(unquote(urlsplit(url).path))
        if m:
            return f"doi.org/{m[1].lower()}"
    return host


@dataclass
class _Job:
    """one read fetch_many makes: the requests that ask for the same page
    (url, lang, raw, route, rescue) share it, each with its own slice."""
    url: str
    lang: str
    raw: bool
    route: str
    rescue: bool
    fresh: bool = False
    state: str = "pending"
    reply: FetchReply | None = None
    host: str = field(init=False)

    def __post_init__(self):
        self.host = host_key(self.url)


# a page that needs at most this much more than its share is given all of
# it, out of the shares of the pages that are cut anyway: whole, it needs no
# second call (2026-11-24: mdn's page of 2,095 characters came back as 1,904)
FETCH_MANY_NEAR_WHOLE = 1.5


def _fill(needs, budget, floor):
    alloc = [0] * len(needs)
    left = budget
    order = sorted(range(len(needs)), key=lambda i: needs[i])
    for k, i in enumerate(order):
        fair = left // (len(needs) - k)
        alloc[i] = min(needs[i], max(fair, floor))
        left -= alloc[i]
    return alloc


def _shares(needs, budget, floor=FETCH_MANY_MIN_CHARS):
    """the characters each page gets of `budget`: what it needs while that
    fits, the rest split evenly over the pages that need more (a short or
    failed page leaves its share to the long ones), never under `floor`
    unless a page needs less. a page that needs little more than that even
    share gets all it needs (FETCH_MANY_NEAR_WHOLE), as long as the pages
    cut anyway keep four fifths of their share."""
    alloc = _fill(needs, budget, floor)
    cut = [i for i, n in enumerate(needs) if alloc[i] < n]
    if not cut:
        return alloc
    level = max(alloc[i] for i in cut)
    near = [i for i in cut if needs[i] <= level * FETCH_MANY_NEAR_WHOLE]
    rest = [i for i in cut if needs[i] > level * FETCH_MANY_NEAR_WHOLE]
    if not near or not rest:
        return alloc
    spare = sum(alloc[i] for i in rest) - sum(needs[i] - alloc[i] for i in near)
    refill = _fill([needs[i] for i in rest], spare, floor)
    if min(refill) < max(floor, 0.8 * level):
        return alloc
    for i in near:
        alloc[i] = needs[i]
    for i, a in zip(rest, refill):
        alloc[i] = a
    return alloc


async def _run_jobs(rt, jobs, concurrency, deadline, landed=None):
    """read every job's page: `concurrency` at once, one at a time per host
    (host_key), within `deadline` seconds. a job still running then, or never
    started, keeps its state for the reply to say so. `landed(job)`, called
    as each job's page comes back, gives the jobs to read in its place (a
    page that failed, or the caller's own reason): they go to the front of
    the queue, so they take the slot it freed unless their host is being
    read."""
    loop = asyncio.get_running_loop()
    end = loop.time() + deadline
    pending, running, busy = list(jobs), {}, set()

    async def run(job):
        try:
            return await fetch(rt, job.url, job.lang, _WHOLE, 0, job.raw, None, rescue=job.rescue,
                               route=job.route, fresh=job.fresh)
        except Exception as e:  # one url's failure must not lose the others' pages; logged with its traceback
            log.exception("fetch_many: %s", job.url)
            return FetchReply(url=job.url, error=net.bug(e),
                              chars_total=0, offset=0, chars_returned=0, truncated=False)

    try:
        while pending or running:
            while pending and len(running) < concurrency:
                job = next((j for j in pending if j.host not in busy), None)
                if job is None:
                    break
                pending.remove(job)
                busy.add(job.host)
                job.state = "running"
                running[asyncio.ensure_future(run(job))] = job
            left = end - loop.time()
            if not running or left <= 0:
                break
            done, _ = await asyncio.wait(running, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                job = running.pop(task)
                busy.discard(job.host)
                job.reply, job.state = task.result(), "done"
                if landed is not None:
                    again = [j for j in landed(job) if j.state == "pending"]
                    pending = again + [p for p in pending if all(p is not j for j in again)]
    finally:
        for task in running:
            task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)


def _unfinished(r, job, deadline, jobs, named, config):
    """the reply of a request whose page was not read within `deadline`
    seconds, which `named` names (limit_name)."""
    if job.state == "running":
        why = (f"not finished within the call's {deadline:.0f}s ({named}): still loading when the others were done; "
               "fetch it again on its own")
        if _suggest_external(config, job.url, job.rescue, job.route):
            why += ", or with route='jina' / 'wayback'"
    else:
        same = sum(1 for j in jobs if j.host == job.host and j is not job)
        why = (f"not started within the call's {deadline:.0f}s ({named}): {same} other pages of {job.host} came "
               f"first, read one at a time; fetch it again")
    retry = {"url": r.url}
    # A 401 can discard the login before the retry, leaving a private path unprotected.
    if not job.rescue or (job.route == "auto" and _github(job.url)):
        retry["rescue"] = False
    if job.route != "auto":
        retry["route"] = job.route
    return FetchReply(url=r.url, error=why, chars_total=0, offset=0, chars_returned=0, truncated=False,
                      next=nextcalls.calls(("fetch", retry)))


# how often fetch_many measures its reply and cuts it again: the shares go
# down to FETCH_MANY_MIN_CHARS first, then the pages' own sizes (cut_own),
# each in a pass or two
FETCH_MANY_PASSES = 6


async def _cut_to(page, r, cached, offset, size, focused, until, limit, until_name):
    """the reply of `page` for request `r` at `size` characters: fewer of its
    passages, or a shorter slice; a focus that matched nothing stays as it
    was (the page follows without it)."""
    matched = focused is not None and focused[0] is not None
    again = (await _focused(page.text, r.focus, size, until, getattr(r, "focus_then", None), until_name) if matched
             else focused)
    return await _replied(page, cached, offset, size, again, limit)


def _scaled(need, scale):
    """a page's own size at `scale` of what it needs, never under
    FETCH_MANY_MIN_CHARS unless it needs less."""
    return need if scale >= 1 else max(min(need, FETCH_MANY_MIN_CHARS), int(need * scale))


async def fetch_many(rt, requests, concurrency=FETCH_MANY_CONCURRENCY, replace=None, cut_own=False):
    """requests: a list of models.FetchRequest objects (or anything with the
    same attributes). requests for the same page share one read, each with
    its own slice. `concurrency` pages are read at once, one site at a time
    each (host_key). a request without its own `max_chars` gets a share of
    FETCH_MANY_BUDGET_CHARS, never more than FETCH_MAX_CHARS and never less
    than FETCH_MANY_MIN_CHARS: what it needs while that fits, and the share
    a short or failed page leaves goes to the long ones. the whole reply is
    kept under FETCH_MANY_REPLY_MAX_CHARS, and a page cut to fit says so,
    with the offset to read on from. the requests' own max_chars stand, as
    research and site_search size their pages for replies of their own;
    with `cut_own` (the fetch_many tool, whose reply goes out as it is) they
    are cut in proportion when the shares cannot keep the reply there. a
    request's passages (focus) are picked as soon as its page is in.

    `replace(request, page)`, called for each request as its page comes
    back, gives a request to read in its place (research's for a page that
    failed, or that it read under another address), or None: it is read at
    once, in the slot the page freed, within the same deadline, concurrency
    and queue, and its page comes after the requests' pages, in the order
    replace gave them."""
    config = rt.config
    deadline = float(config.FETCH_MANY_DEADLINE_S)
    named = limit_name(config, "FETCH_MANY_DEADLINE_S")
    cap = int(config.FETCH_MAX_CHARS)
    jobs = {}

    def job_of(r):
        url, lang, route = _normalized(r.url, r.lang, getattr(r, "route", None))
        key = (url, lang, bool(r.raw), route, bool(getattr(r, "rescue", True)))
        job = jobs.get(key)
        if job is None:
            job = jobs[key] = _Job(url, lang, bool(r.raw), route, key[4])
        job.fresh = job.fresh or bool(getattr(r, "fresh", False))
        return job

    asked = [(r, job_of(r)) for r in requests]
    # (request, job) of the replacements, as replace gave them: the reply keeps that order, so a caller pairs
    # them with what they replace by place. in the order their reads started, two pages that failed together or a
    # host still being read put them out of it, and research matched them by address (2026-11-28)
    instead = []

    def in_place(job):
        found = []
        for r, j in [*asked, *instead]:
            if j is not job:
                continue
            try:
                again = replace(r, job.reply)
                if again is not None:
                    instead.append((again, job_of(again)))
                    found.append(instead[-1][1])
            except Exception:  # a bug in the caller's callback must not lose the pages read; logged
                log.exception("fetch_many: replace failed for %s", r.url)
        return found

    until = asyncio.get_running_loop().time() + deadline

    def own_of(r):
        return max(200, int(r.max_chars)) if r.max_chars else None

    def default_of(page):
        return max(200, _default_chars(config, page.text))

    # each request's passages at its size, picked as soon as its page is in:
    # picked only once every read was done, they had no time left when one
    # read ran to the deadline, and the 8 pages of an erdafitinib research
    # call came back "focus not applied" (2026-11-28)
    passages = {}

    def picking(r, job):
        """the task that picks the passages of `job`'s page for `r`, or None
        for a request without focus or a json page."""
        page = job.reply
        if not r.focus or holds_json(page):
            return None
        task = passages.get((id(r), id(job)))
        if task is None:
            task = passages[id(r), id(job)] = asyncio.ensure_future(
                _focused(page.text, r.focus, own_of(r) or default_of(page), until, getattr(r, "focus_then", None),
                         named))
        return task

    def landed(job):
        if not job.reply.error and job.reply.text:
            for r, j in [*asked, *instead]:
                if j is job:
                    picking(r, job)
        return [] if replace is None else in_place(job)

    try:
        await _run_jobs(rt, list(jobs.values()), concurrency, deadline, landed)
        every, all_jobs = [*asked, *instead], list(jobs.values())

        # what each request needs at most: its slice at FETCH_MAX_CHARS (or its
        # own max_chars), its passages for a focus request
        # (request, job, offset, max_chars or None, focused at that size, need,
        # the page's default size, its weight). a page in a dense script weighs
        # more per character (_default_chars), so the shares are in the tokens
        # of english characters, not in characters
        plan = []
        for r, job in every:
            offset = max(0, int(r.offset or 0))
            own = own_of(r)
            page = job.reply
            if page is None or page.error or not page.text:
                plan.append((r, job, offset, own, None, 0, cap, 1.0))
                continue
            default = default_of(page)
            task = picking(r, job)
            focused = await task if task is not None else None
            if focused is not None and focused[0] is not None:
                need = len(focused[0])
            else:
                need = min(own or default, max(0, len(page.text) - offset))
            plan.append((r, job, offset, own, focused, need, default, cap / default))
    finally:
        # a call that is given up (research's own deadline) leaves no task behind
        for task in passages.values():
            task.cancel()

    auto = [i for i, p in enumerate(plan) if p[3] is None and p[5]]
    owned = [i for i, p in enumerate(plan) if p[3] is not None and p[5]] if cut_own else []
    budget = max(FETCH_MANY_MIN_CHARS * len(auto), FETCH_MANY_BUDGET_CHARS - sum(p[5] * p[7] for p in plan if p[3]))
    limit = f"the budget of this fetch ({len(every)} pages; alone, a page gets more)"
    cut = (f"FETCH_MANY_REPLY_MAX_CHARS ({FETCH_MANY_REPLY_MAX_CHARS:,} for the {len(every)} pages of this "
           f"fetch; their own max_chars cut in proportion)")
    scale, out = 1.0, []
    for _ in range(FETCH_MANY_PASSES):
        alloc = dict(zip(auto, _shares([int(plan[i][5] * plan[i][7]) for i in auto], budget)))
        out = []
        for i, (r, job, offset, own, focused, need, default, weight) in enumerate(plan):
            if job.reply is None:
                out.append(_unfinished(r, job, deadline, all_jobs, named, config))
                continue
            cached = job.reply.cached
            if own is not None:
                size = _scaled(need, scale) if i in owned else need
                if size < need:
                    out.append(await _cut_to(job.reply, r, cached, offset, size, focused, until, cut, named))
                else:
                    out.append(await _replied(job.reply, cached, offset, own, focused))
                continue
            if i not in alloc:
                out.append(await _replied(job.reply, cached, offset, default, focused))
                continue
            give = int(alloc[i] / weight)
            if give >= need:
                # what it needs: the whole page from offset, or cut at its default size
                out.append(await _replied(job.reply, cached, offset, default, focused,
                                          f"max_chars {default} (FETCH_MAX_CHARS"
                                          + (", fewer for a dense script)" if default < cap else ")")))
            else:
                out.append(await _cut_to(job.reply, r, cached, offset, give, focused, until, limit, named))
        if not auto and not owned:
            break
        over = len(reply_json(out)) - (FETCH_MANY_REPLY_MAX_CHARS - FETCH_MANY_REPLY_MARGIN)
        if over <= 0:
            break
        floor = FETCH_MANY_MIN_CHARS * len(auto)
        if auto and budget > floor:
            # the envelopes (titles, notes, tried) and the json escaping take
            # their room out of the text
            budget = max(floor, budget - over - over // 10)
            continue
        # ten pages asked with max_chars 20,000 each made a reply of 202,521
        # characters, which claude code saves to a file instead of showing it
        # (offline run 2026-11-27)
        text = sum(_scaled(plan[i][5], scale) for i in owned)
        least = sum(min(plan[i][5], FETCH_MANY_MIN_CHARS) for i in owned)
        if text <= least:
            log.warning("fetch_many: %d pages make a reply of %d characters even at %d each",
                        len(every), over + FETCH_MANY_REPLY_MAX_CHARS - FETCH_MANY_REPLY_MARGIN, FETCH_MANY_MIN_CHARS)
            break
        scale *= max(least, text - over - over // 10) / text
    return out
