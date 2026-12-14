"""what more than one test file uses: the example config, a coroutine runner,
plain responses, caches and breakers that keep to themselves, a timing check,
and the pages and doubles two files share."""

import asyncio
import hashlib
import io
import json
import tarfile
import time
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from weltsuche import browser, settings
from weltsuche.engines.common import ParseError
from weltsuche.models import FetchReply
from weltsuche.repo.pack import git_id


def config(**over):
    # no jitter between requests, no `gh` login read from this machine, and no rescue order learned from an
    # earlier test's page (a test of the learning sets FETCH_LEARN_TTL_S)
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), "JITTER_S": (0, 0), "GITHUB_AUTH": "none",
                              "FETCH_LEARN_TTL_S": 0, **over})


def run(coro):
    return asyncio.run(coro)


def quick(fn, *args):
    """fn(*args), which must take less than a second of this process's cpu.
    cpu, not the clock: on a busy machine the clock read a fast parser as a
    slow one (review 2026-11-27)."""
    started = time.process_time()
    out = fn(*args)
    took = time.process_time() - started
    assert took < 1, f"{fn.__name__} took {took:.1f}s of cpu"
    return out


def resp(status=200, text="", url="https://e.org/", headers=None):
    h = {k.lower(): v for k, v in (headers or {}).items()}
    return SimpleNamespace(status_code=status, text=text, url=url, headers=SimpleNamespace(get=lambda k, d=None: h.get(k.lower(), d)))


class MemCache:
    """keeps what is put, as JSON, the way state.Cache stores it; `held` is
    what it starts with."""

    def __init__(self, held=None):
        self.data = dict(held or {})

    async def get(self, key, ttl):
        return self.data.get(key)

    async def put(self, key, value):
        self.data[key] = json.loads(json.dumps(value))


class NullCache:
    """holds nothing; records the keys asked for and put."""

    def __init__(self):
        self.gets, self.puts = [], []

    async def get(self, key, ttl):
        self.gets.append(key)

    async def put(self, key, value):
        self.puts.append(key)


class QuietBreakers:
    """nothing rests; every breaker opened is recorded."""

    def __init__(self):
        self.opened = []

    async def all(self):
        return {}

    async def status(self, name):
        return False, "", 0

    async def reserve(self, name, gap, limit=None):
        return 0.0

    async def open(self, name, seconds, reason):
        self.opened.append((name, seconds, reason))

    async def paces(self):
        return {}


# -- addresses, saved pages and documents ------------------------------------------------

PUBLIC_IP = "93.184.216.34"


PAGES = Path(__file__).parent / "pages"


# a link google news gave on 2026-11-26, in another edition (hl, gl, ceid)
# than the one it was read in
GN_ID = "CBMirgFBVV95cUxOZVM1UUNMYmlmcS1YYzByRnp3N2FPZjdhN284UTFUb3RwSHdVVkJrTEMw"


GN_LINK = f"https://news.google.com/rss/articles/{GN_ID}?oc=5&hl=de&gl=DE&ceid=DE:de"


HANDOFF = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>Weiterleitung auf de.airbnb.com</title></head>
<body onload="document.forms[0].submit()">
<form method="POST" action="https://de.airbnb.com/v2/domain_switch/handoff">
<input type="hidden" name="version" value="1">
<input type="hidden" name="payload" value="eyJjb29raWVzIjp7fX0.sig">
<noscript><button type="submit">Weiterleitung auf de.airbnb.com</button></noscript>
</form>
</body>
</html>"""


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def make_pdf(texts):
    """a pdf of one text line per page."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for t in texts:
        stream = f"BT /F1 12 Tf 72 720 Td ({t}) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objs)} 0 R "
                    f"/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for i, o in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n{o}\nendobj\n".encode())
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


# -- office documents --------------------------------------------------------------------

R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


PKG = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'


S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def _zip(members, method=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf


def _rels(*rels):
    lines = "".join(f'<Relationship Id="{i}" Type="{REL}/{kind}" Target="{target}"/>' for i, kind, target in rels)
    return f"<Relationships {PKG}>{lines}</Relationships>"


def _p(text, props=""):
    return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"


def _docx():
    body = (_p("Intro", '<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>')
            + _p("first item", '<w:pPr><w:numPr><w:ilvl w:val="0"/></w:numPr></w:pPr>')
            + '<w:p><w:r><w:t>see note</w:t></w:r><w:r><w:footnoteReference w:id="1"/></w:r>'
              '<w:r><w:commentReference w:id="3"/></w:r></w:p>'
            + "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{_p(c)}</w:tc>" for c in row) + "</w:tr>"
                                  for row in (("a", "b"), ("c", "d"))) + "</w:tbl>")
    header = f"<w:hdr {W}>{_p('Running head')}</w:hdr>"
    return _zip({
        "word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>",
        "word/_rels/document.xml.rels": _rels(("r1", "footnotes", "footnotes.xml"), ("r2", "comments", "comments.xml"),
                                              ("r3", "header", "header1.xml"), ("r4", "header", "header2.xml")),
        "word/footnotes.xml": f'<w:footnotes {W}><w:footnote w:type="separator" w:id="-1">{_p("---")}</w:footnote>'
                              f'<w:footnote w:id="1">{_p("the footnote")}</w:footnote></w:footnotes>',
        "word/comments.xml": f'<w:comments {W}><w:comment w:id="3" w:author="alice">{_p("a remark")}</w:comment>'
                             "</w:comments>",
        "word/header1.xml": header,
        "word/header2.xml": header,
    })


def _xlsx(cells, date1904=False):
    pr = '<workbookPr date1904="1"/>' if date1904 else ""
    return _zip({
        "xl/workbook.xml": f'<workbook {S} {R}>{pr}<sheets><sheet name="data" sheetId="1" r:id="rId1"/></sheets>'
                           "</workbook>",
        "xl/_rels/workbook.xml.rels": _rels(("rId1", "worksheet", "worksheets/sheet1.xml"),
                                            ("rId2", "sharedStrings", "sharedStrings.xml"),
                                            ("rId3", "styles", "styles.xml")),
        "xl/sharedStrings.xml": f"<sst {S}><si><t>when</t></si><si><r><t>wh</t></r><r><t>at</t></r></si></sst>",
        "xl/styles.xml": f'<styleSheet {S}><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs>'
                         "</styleSheet>",
        "xl/worksheets/sheet1.xml": f"<worksheet {S}><sheetData>{cells}</sheetData></worksheet>",
    })


_DATE_ROWS = ('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
              '<row r="2"><c r="A2" s="1"><v>45000</v></c><c r="B2" t="b"><v>1</v></c></row>')


# -- git objects, packs and archives -----------------------------------------------------

def _obj_header(kind, size):
    c, size, out = (kind << 4) | (size & 0x0F), size >> 4, bytearray()
    while size:
        out.append(c | 0x80)
        c, size = size & 0x7F, size >> 7
    out.append(c)
    return bytes(out)


def _ofs(n):
    out = [n & 0x7F]
    n >>= 7
    while n:
        n -= 1
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def _varint(n):
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def make_delta(base, ops):
    """ops: ("copy", offset, size) or ("insert", bytes)."""
    target = b"".join(base[o[1]:o[1] + o[2]] if o[0] == "copy" else o[1] for o in ops)
    out = bytearray(_varint(len(base)) + _varint(len(target)))
    for o in ops:
        if o[0] == "copy":
            out += bytes([0x80 | 0x0F | 0x70]) + o[1].to_bytes(4, "little") + o[2].to_bytes(3, "little")
        else:
            out += bytes([len(o[1])]) + o[1]
    return bytes(out), target


def make_pack(items):
    """items: ("obj", type, data), ("ofs", index of the base item, delta),
    ("ref", base id, delta)."""
    body = bytearray(b"PACK" + (2).to_bytes(4, "big") + len(items).to_bytes(4, "big"))
    offsets = []
    for item in items:
        offsets.append(len(body))
        if item[0] == "obj":
            body += _obj_header(item[1], len(item[2])) + zlib.compress(item[2])
        elif item[0] == "ofs":
            body += _obj_header(6, len(item[2])) + _ofs(offsets[-1] - offsets[item[1]]) + zlib.compress(item[2])
        else:
            body += _obj_header(7, len(item[2])) + bytes.fromhex(item[1]) + zlib.compress(item[2])
    body += hashlib.sha1(body).digest()
    return bytes(body)


def tree(*entries):
    return b"".join(m + b" " + n.encode() + b"\0" + bytes.fromhex(h) for m, n, h in entries)


def commit_obj(tree_id, subject="add things"):
    return (f"tree {tree_id}\nauthor A U Thor <a@example.org> 1700000000 -0500\n"
            f"committer A U Thor <a@example.org> 1700000000 -0500\n\n{subject}\n\nbody\n").encode()


class FakeRepo:
    """a tiny repository as git objects, and its packs."""

    def __init__(self, files, sub=None):
        self.blobs = {}
        root, src = [], []
        for path, data in files.items():
            oid = git_id(3, data)
            self.blobs[oid] = data
            mode = b"120000" if path == "link" else b"100644"
            (src if path.startswith("src/") else root).append((mode, path.removeprefix("src/"), oid))
        src_id = git_id(2, tree(*src))
        self.trees = {src_id: tree(*src)}
        entries = root + [(b"40000", "src", src_id)]
        if sub:
            entries.append((b"160000", "lib", sub))
            # git never writes a slash into a tree entry; the walker drops one
            entries.append((b"100644", "../evil", git_id(3, b"x")))
        self.root = tree(*entries)
        self.trees[git_id(2, self.root)] = self.root
        self.commit = commit_obj(git_id(2, self.root))
        self.sha = git_id(1, self.commit)

    def pack(self, blobs=True, only=None):
        items = [("obj", 1, self.commit)] if only is None else []
        if only is None:
            items += [("obj", 2, t) for t in self.trees.values()]
        for oid, data in self.blobs.items():
            if (only is None and blobs) or (only is not None and oid in only):
                items.append(("obj", 3, data))
        return make_pack(items)


def _tar(members, pax=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers=pax or {}) as tar:
        for name, kind, data in members:
            info = tarfile.TarInfo(name)
            info.mtime = 1700000000
            if kind == "file":
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            else:
                info.type = {"link": tarfile.SYMTYPE, "dir": tarfile.DIRTYPE, "dev": tarfile.CHRTYPE,
                             "fifo": tarfile.FIFOTYPE}[kind]
                info.linkname = data.decode() if kind == "link" else ""
                tar.addfile(info)
    return buf.getvalue()


# -- directory listings and a site to crawl ----------------------------------------------

APACHE = """<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 3.2 Final//EN">
<html><head><title>Index of /pub/manuals</title></head><body>
<h1>Index of /pub/manuals</h1>
<table>
<tr><th valign="top"><img src="/icons/blank.gif" alt="[ICO]"></th><th><a href="?C=N;O=D">Name</a></th><th><a href="?C=M;O=A">Last modified</a></th><th><a href="?C=S;O=A">Size</a></th><th><a href="?C=D;O=A">Description</a></th></tr>
<tr><th colspan="5"><hr></th></tr>
<tr><td valign="top"><img src="/icons/back.gif" alt="[PARENTDIR]"></td><td><a href="/pub/">Parent Directory</a></td><td>&nbsp;</td><td align="right">  - </td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/folder.gif" alt="[DIR]"></td><td><a href="bosch/">bosch/</a></td><td align="right">2019-05-13 10:22  </td><td align="right">  - </td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/layout.gif" alt="[   ]"></td><td><a href="DLLA_nozzle_table.pdf">DLLA_nozzle_table.pdf</a></td><td align="right">2019-05-13 10:22  </td><td align="right">1.2M</td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/unknown.gif" alt="[   ]"></td><td><a href="2019">2019</a></td><td align="right">2019-05-14 10:22  </td><td align="right">345K</td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/text.gif" alt="[TXT]"></td><td><a href=".env">.env</a></td><td align="right">2019-05-14 10:22  </td><td align="right">1K</td><td>&nbsp;</td></tr>
<tr><td valign="top"><img src="/icons/folder.gif" alt="[DIR]"></td><td><a href=".git/">.git/</a></td><td align="right">2019-05-14 10:22  </td><td align="right">  - </td><td>&nbsp;</td></tr>
<tr><th colspan="5"><hr></th></tr>
</table>
<address>Apache/2.4.41 (Ubuntu) Server at files.example.org Port 443</address>
</body></html>"""


NGINX = """<html>
<head><title>Index of /pub/manuals/bosch/</title></head>
<body>
<h1>Index of /pub/manuals/bosch/</h1><hr><pre><a href="../">../</a>
<a href="cri/">cri/</a>                                               13-May-2019 10:22                   -
<a href="0445110183.pdf">0445110183.pdf</a>                                     13-May-2019 10:22             1234567
<a href="a_very_long_file_name_that_nginx_truncates_in_its_listing.pdf">a_very_long_file_name_that_nginx_tru..&gt;</a> 14-May-2019 11:00                2048
</pre><hr></body>
</html>"""


PYTHON = """<!DOCTYPE HTML><html lang="en"><head><meta charset="utf-8"><title>Directory listing for /</title></head>
<body><h1>Directory listing for /</h1><hr><ul>
<li><a href="manuals/">manuals/</a></li>
<li><a href="price%20list.pdf">price list.pdf</a></li>
<li><a href="0445110184_DLLA.pdf">0445110184_DLLA.pdf</a></li>
</ul><hr></body></html>"""


LISTING_SITE = {
    "https://files.example.org/pub/manuals/": APACHE,
    "https://files.example.org/pub/manuals/bosch/": NGINX,
    "https://files.example.org/pub/manuals/bosch/cri/": NGINX.replace("/bosch/", "/bosch/cri/"),
}


class FakeSite:
    """fetch for a dict of url -> html (or (html, via), or a FetchReply)."""

    def __init__(self, pages, delay=0.0):
        self.pages = pages
        self.delay = delay
        self.calls = []

    async def fetch(self, rt, url, lang=None, max_chars=None, offset=0, raw=False, focus=None, rescue=True,
                    route=None, fresh=False):
        self.calls.append((url, rescue))
        if self.delay:
            await asyncio.sleep(self.delay)
        spec = self.pages.get(url)
        if spec is None:
            return FetchReply(url=url, status=404, error="http 404", chars_total=0, offset=0, chars_returned=0,
                              truncated=False)
        if isinstance(spec, FetchReply):
            return spec
        html, via = spec if isinstance(spec, tuple) else (spec, "")
        title = html.split("<title>", 1)[1].split("</title>", 1)[0] if "<title>" in html else ""
        return FetchReply(url=url, via=via, status=200, kind="raw", title=title, text=html, chars_total=len(html),
                          offset=0, chars_returned=len(html), truncated=False)


def mem_rt(**over):
    return SimpleNamespace(config=config(**over), cache=MemCache(), http=None)


# -- responses, http, the browser and breakers -------------------------------------------

class PageResp:
    def __init__(self, status=200, body="", url="https://e.org/", headers=None, data=None):
        self.status_code, self.url, self.text = status, url, body
        self.content = body.encode("utf-8")
        self.headers = {"content-type": "text/html; charset=utf-8", **(headers or {})}
        self._data = data

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data


class JsonResp:
    def __init__(self, body, status=200):
        self.status_code, self.url, self.headers = status, "https://api.example.com/x", {"content-type": "application/json"}
        self.text = json.dumps(body)
        self._body = body

    def json(self):
        return self._body


class Http:
    """records each request and answers with `answer` (a resp, or a callable
    of the url)."""

    def __init__(self, answer):
        self.answer, self.sent = answer, []
        self.config = config()

    async def request(self, name, method, url, **kw):
        self.sent.append((url, kw))
        return self.answer(url) if callable(self.answer) else self.answer

    async def get(self, name, url, **kw):
        return await self.request(name, "GET", url, **kw)

    async def has_cookie(self, name, cookie, domain=None):
        # the signature of net.Http.has_cookie: sites/common.py passes the
        # domain, amazon.py as domain= (review 2026-11-27)
        return True


def rendered(**over):
    base = dict(url="https://e.org/s?q=x", final_url="https://e.org/s?q=x", status=200, html="", cookies=[],
                user_agent="ua", notes=[])
    return browser.Rendered(**{**base, **over})


class OpenBreakers:
    def __init__(self, open_=None, paced=()):
        self.open_ = dict(open_ or {})
        self.paced = set(paced)
        self.opened = []

    async def status(self, name):
        return (True, self.open_[name], 500) if name in self.open_ else (False, "", 0)

    async def paces(self):
        return dict.fromkeys(self.paced)

    async def reserve(self, name, gap, limit=None):
        return 0.0

    async def open(self, name, seconds, reason):
        self.opened.append(name)


# -- replies -----------------------------------------------------------------------------

def calls_of(reply_next):
    return [(c.tool, c.args) for c in reply_next]


def json_resp(status, text, content=None):
    return SimpleNamespace(status_code=status, text=text, url="https://e.example/", content=content,
                           headers=SimpleNamespace(get=lambda k, d=None: d), json=lambda: json.loads(text))


class QueueHttp:
    """answers each request with the next of `answers`, recording the urls
    and the queue each request is spaced in (net.Http: its bucket, by default
    the engine's name)."""

    def __init__(self, *answers):
        self.answers, self.sent, self.buckets = list(answers), [], []
        self.config = config()

    async def request(self, name, method, url, **kw):
        self.sent.append((url, kw.get("params")))
        self.buckets.append(kw.get("bucket") or name)
        return self.answers.pop(0)

    async def get(self, name, url, **kw):
        return await self.request(name, "GET", url, **kw)


def check_renamed_and_empty(mod, renamed, empty):
    """an answer whose result list went under another key is drift, and the
    answer the api gives a query without a match is no results."""
    with pytest.raises(ParseError, match="another shape than its api documents"):
        run(mod.search(QueueHttp(json_resp(200, json.dumps(renamed))), "x", "de", None, 5))
    assert run(mod.search(QueueHttp(json_resp(200, json.dumps(empty))), "x", "de", None, 5)) == []
