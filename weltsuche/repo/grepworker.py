"""the grep worker. grep.grep_isolated runs this file as a script,
`python -I <path>`: the job comes as json on stdin, the events go out as
json lines on stdout. it imports the standard library only: run as a
script it is no part of the package, and -I keeps this folder off
sys.path."""

import json
import re
import sys
import time
import zipfile
from collections import deque


def cut(text, width, m=None):
    """`text` cut to `width` characters, around the match `m` when given: a
    line of a grep's reply. grep.py cuts grep.app's lines with it too."""
    if len(text) <= width:
        return text
    if m is None:
        return text[:width] + " …"
    start = max(0, m.start() - width // 3)
    return ("… " if start else "") + text[start:start + width] + (" …" if start + width < len(text) else "")


def _grep_worker(job, read, emit):
    """the grep itself, with the standard library only: a child process runs
    it (grep_isolated), so that a regex which backtracks holds the gil of
    that process and not the server's. it ran in a thread before, and
    (a+)+$ over one line of 26 characters stopped the event loop, every tool
    call and every deadline of the session for 7 s (2026-11-24).
    grep_store runs it here (tests, and the fallback without a child).
    job: pattern, flags, files ([path, oid, [zip indexes]]), context, limit,
    per_file, budget, deadline_s, clip, clip_context. read(oid, zips) ->
    bytes or None. emit() gets ["at", index, searched] before each file,
    ["file", path, matching lines, hits] for a file with matching lines
    (a hit: [line, text, before, after]), ["done", totals] at the end. the
    lines are found one at a time, never split into a list (a file of 32
    million newlines would be gigabytes so); "\r\n" counts as one break."""

    rx = re.compile(job["pattern"], job["flags"])
    ends = time.monotonic() + job["deadline_s"]
    context, limit, per_file, budget = job["context"], job["limit"], job["per_file"], job["budget"]
    clip, clip_context = job["clip"], job["clip_context"]
    t = {"searched": 0, "not_kept": 0, "cross": 0, "chars": 0, "over": False, "stopped": ""}
    shown = 0
    for i, (path, oid, zips) in enumerate(job["files"]):
        if time.monotonic() > ends:
            t["stopped"] = path
            break
        emit(["at", i, t["searched"]])
        data = read(oid, zips)
        if data is None:
            t["not_kept"] += 1
            continue
        if data[:3] == b"\xef\xbb\xbf":
            text = data[3:].decode("utf-8", "replace")
        elif data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = data.decode("utf-16", "replace")
        else:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                # as read decodes (_decode_text), short of its charset guess:
                # read as utf-8 with replacement, a latin-1 file never matched
                # a word with an umlaut (2026-11-25)
                text = data.decode("cp1252", "replace")
        if "\r" in text:
            text = text.replace("\r\n", "\n")
        t["searched"] += 1
        if not rx.search(text):
            continue
        here, hits, waiting = 0, [], []
        before = deque(maxlen=context)
        pos, n, number = 0, len(text), 0
        while pos < n:
            nl = text.find("\n", pos)
            nl = n if nl < 0 else nl
            ln = text[pos:nl]
            pos, number = nl + 1, number + 1
            if waiting:
                for h in waiting:
                    h[3].append(cut(ln, clip_context))
                waiting = [h for h in waiting if len(h[3]) < context]
            m = rx.search(ln)
            if m:
                here += 1
                if shown < limit and here <= per_file and not t["over"]:
                    hit = [number, cut(ln, clip, m), [cut(x, clip_context) for x in before], []]
                    hits.append(hit)
                    shown += 1
                    if context:
                        waiting.append(hit)
            before.append(ln[:clip_context + 1])
        if not here:
            t["cross"] += 1
            continue
        kept = []
        for hit in hits:
            cost = len(path) + len(hit[1]) + sum(len(x) + 4 for x in hit[2] + hit[3]) + 40
            if t["over"] or t["chars"] + cost > budget:
                t["over"] = True
                shown -= 1
                continue
            t["chars"] += cost
            kept.append(hit)
        emit(["file", path, here, kept])
    emit(["done", t])


def _grep_child(job):
    """the child process's side of a grep: the store's zips opened by path,
    the events written to stdout as json lines."""

    zips, opened = job["zips"], {}

    def read(oid, where):
        for k in where:
            z = opened.get(k)
            if z is None:
                try:
                    z = zipfile.ZipFile(zips[k])
                except Exception:  # noqa: BLE001 - a zip replaced by fresh=true meanwhile: its files read as not kept
                    z = False
                opened[k] = z
            if z is False:
                continue
            try:
                return z.read(oid)
            except Exception:  # noqa: BLE001 - not in this zip, or a broken member: the next zip, else not kept
                continue
        return None

    def emit(event):
        sys.stdout.write(json.dumps(event) + "\n")
        sys.stdout.flush()  # each line at once: a kill keeps what was found

    _grep_worker(job, read, emit)


if __name__ == "__main__":
    _grep_child(json.loads(sys.stdin.buffer.read()))
