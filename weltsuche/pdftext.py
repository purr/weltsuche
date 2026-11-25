"""the text of a pdf, page by page, within a time budget and bounded memory.
fetch and repo read pdfs through it."""

import io
import time

from pypdf import PdfReader, apply_configuration
from pypdf.errors import FileNotDecryptedError

# pypdf keeps every object it has read, the data of each image a page shows
# included: a 210 mb pdf of 200 scanned pages held 210 mb once read. its
# cache is emptied every this many pages, and what a later page needs again
# is read again from the file: 49 mb peak for that pdf, and no slower on the
# postgresql manual (600 pages in 66 s either way); emptied after every page,
# the manual took 7 to 65 percent longer (measured 2026-10-21)
PDF_CACHE_PAGES = 25


def pdf_text(source, deadline_s):
    """(text, title, notes, whether every page was read) of the pdf in
    `source`, bytes or a seekable binary file: every page, as long as
    `deadline_s` lasts (a page of a crafted pdf can take seconds, and the
    thread it runs in cannot be stopped from outside). FileNotDecryptedError
    for a pdf that needs a password; pypdf's own errors for a broken one."""
    ends = time.monotonic() + deadline_s
    # jbig2 is an image codec, which text never needs: with a jbig2dec binary
    # on PATH, pypdf writes such a stream to a temporary folder to decode it
    with apply_configuration(jbig2dec_binary=None):
        reader = PdfReader(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source)
        if reader.is_encrypted and not reader.decrypt(""):
            # most "encrypted" pdfs only restrict printing and open with an empty password
            raise FileNotDecryptedError("the pdf needs a password")
        total = len(reader.pages)
        parts, unreadable, timed_out = [], 0, False
        for number, page in enumerate(reader.pages, 1):
            if time.monotonic() > ends:
                timed_out = True
                break
            try:
                parts.append(page.extract_text() or "")
            except Exception as e:  # noqa: BLE001 - one unreadable page should not lose the document
                parts.append(f"[page unreadable: {type(e).__name__}]")
                unreadable += 1
            if number % PDF_CACHE_PAGES == 0:
                reader.resolved_objects.clear()
        notes = []
        if timed_out:
            notes.append(f"read the first {len(parts)} of {total} pages within {deadline_s:.0f} s; the rest took too long")
        if unreadable:
            notes.append(f"{unreadable} of {len(parts)} pages could not be read")
        try:
            title = str((reader.metadata or {}).get("/Title") or "").strip()
        except Exception as e:
            # a broken info dictionary raised here, after every page was
            # read, and the text was lost with it (review 2026-11-25); the
            # title is the only thing it gives
            title = ""
            notes.append(f"the pdf's title could not be read ({type(e).__name__})")
        return "\n\n".join(parts).strip(), title, notes, not timed_out
