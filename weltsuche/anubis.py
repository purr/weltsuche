"""anubis, the sha-256 proof-of-work gate in front of startpage and a growing
number of sites (winehq's bugzilla, many software forges).

a browser pays it in javascript: it reads a challenge, finds a nonce whose
sha256(challenge + nonce) starts with `difficulty` hex zeros, and calls
pass-challenge, which hands out an auth cookie. this module pays it the same
way, once per page load that asks for it. it asks for compute, not for a
human, so paying it is what every visitor does; a proof of work past
MAX_DIFFICULTY, or a challenge kind not listed below, is refused as a block.
the protocol is the one searxng's startpage engine implements.

the challenge kinds ("algorithm" in the rules), as anubis's source checks
them (lib/challenge/*, read 2026-11-24):
- "fast" and "slow": the proof of work above (slow is the same sum, done
  slower in the browser)
- "metarefresh", anubis's challenge for clients without javascript (its
  default policy gives it to mildly suspicious ones): the page refreshes to
  pass-challenge?challenge=<randomData> after difficulty + 1 seconds, and
  anubis accepts it after difficulty x 0.8 s
- "preact": a little script that waits difficulty x 80 ms and sends
  result=hex(sha256(randomData))

two generations are live, both read from their own client script 2026-09-29:
- v1.26 (startpage): the challenge rides in the page as
  <script id="anubis_challenge">{"challenge": {"id", "randomData", ...},
  "rules"}</script> and pass-challenge wants the `id` back. the page also
  sets a `*-cookie-verification` cookie that pass-challenge checks, which is
  why clock skew broke it (see net.SKEW_TOLERANCE_S).
- v1.15 (bugs.winehq.org): the page only loads the script, which POSTs
  api/make-challenge for {"challenge": "<hex>", "rules"}; pass-challenge
  takes no id.

success is not judged by a cookie name (startpage's has changed before): the
caller loads the page again and checks `detect` on what comes back.

one payment per origin at a time in this process, and none by a request
whose session paid while it waited (`pay` returns False: reload first). two
requests that met the challenge together each paid one, the later payment
voided the earlier, and the reload met the challenge again, which rested
startpage an hour: all three such rests in the logs of 2026-10-12 followed
two tolls whose solving overlapped.
"""

import asyncio
import hashlib
import json
import logging
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

from . import net
from . import proc as proc_mod

log = logging.getLogger("weltsuche.anubis")

API = "/.within.website/x/cmd/anubis/api/"

# tolls this process has paid, per (session, origin): every browser profile
# is a session with a cookie jar of its own, so one profile's payment does
# nothing for another's
_paid = {}

#: startpage has served 4 and 5. 6 averages 17 million hashes, some 50 seconds
#: at the 0.35 million a second python managed here in a thread (the child
#: process of _solved hashes faster), bearable now and then; 7 would be many
#: minutes and is not meant to be paid by a client like this one.
MAX_DIFFICULTY = 6

#: the longest wait a challenge without a proof of work (metarefresh,
#: preact) may ask for, seconds; anubis's default policy asks metarefresh
#: difficulty 1, two seconds
MAX_WAIT_S = 30

#: the challenge kinds this client answers (see above)
ALGORITHMS = ("fast", "slow", "metarefresh", "preact")

# the challenge json (v1.2x) or the anubis script tag (every version). an
# article that merely talks about anubis shows these escaped, never as tags.
# read with str.find, tag by tag: the regex this was (<script[^>]+...)
# backtracked over "<script <script ..." and took 12 s for 50 kB on the
# event loop (review 2026-11-25)
_CHALLENGE_ID = 'id="anubis_challenge"'
_SCRIPT_PATH = "/.within.website/x/cmd/anubis/"


def detect(html):
    """true when `html` is an anubis challenge page."""
    low = (html or "")[:50000].lower()
    at = low.find("<script")
    while at != -1:
        end = low.find(">", at)
        tag = low[at:] if end == -1 else low[at:end]
        if _CHALLENGE_ID in tag or _src_holds(tag, _SCRIPT_PATH):
            return True
        if end == -1:
            return False
        at = low.find("<script", end)
    return False


def _src_holds(tag, path):
    """whether a src="..." value in `tag` holds `path`."""
    at = tag.find('src="')
    while at != -1:
        close = tag.find('"', at + 5)
        if path in (tag[at + 5:] if close == -1 else tag[at + 5:close]):
            return True
        if close == -1:
            return False
        at = tag.find('src="', close)
    return False


def _embedded(html, element_id):
    m = re.search(rf'<script id="{element_id}" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else None


# the anubis "fast" rule, sha256(data + str(nonce)) with `difficulty` leading
# hex zeros, as a child python process works it out (_solved), the standard
# library only: the job as json on stdin, [nonce, hex digest] or null as json
# on stdout. the challenge's hash state is copied for each nonce, not hashed
# again, and the zeros are compared as bytes: 1.7 times the hashes a second
# of hexdigest().startswith (measured 2026-11-28). the budget is 8 times the
# expected search; the miss chance is e^-8
_SOLVER = """
import hashlib, json, sys
job = json.loads(sys.stdin.read())
whole, half = divmod(job["difficulty"], 2)
zeros = bytes(whole)
copy = hashlib.sha256(job["data"].encode()).copy
found = None
for nonce in range(16 ** job["difficulty"] * 8):
    h = copy()
    h.update(b"%d" % nonce)
    digest = h.digest()
    if digest[:whole] == zeros and (not half or digest[whole] < 16):
        found = [nonce, h.hexdigest()]
        break
sys.stdout.write(json.dumps(found))
"""


async def _solved(data, difficulty):
    """(nonce, hex digest) of the "fast" rule for `data`, worked out in a
    child python process (_SOLVER), whose search holds that process's gil:
    in a worker thread it held the server's. measured back to back at
    difficulty 6 on 2026-11-28, the event loop's own work took 1.6 to 3.1
    times as long during the thread's search and 1.0 to 1.2 times during
    the child's, its 10 ms sleeps came back up to 215 to 694 ms late
    against 104 to 191 ms, and the child's search was the faster one. the
    child is killed when the wait for it ends (a deadline, a read given up)
    and ends with the server (proc.child_options). net.Blocked when it finds
    no nonce within its budget or cannot run."""
    try:
        tie = proc_mod.child_options()
    except OSError as e:
        # untied it still ends: at the end of its budget, or by the kill below while the server runs
        log.warning("anubis: the proof-of-work process is not tied to the server's life (%s)", e)
        tie = {}
    try:
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-c", _SOLVER, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # no console window when the server runs without one
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **tie)
    except (OSError, NotImplementedError, ValueError) as e:
        raise net.Blocked(f"anubis: no child process to work out the proof of work in "
                          f"({type(e).__name__}: {e})") from e
    try:
        out, err = await child.communicate(json.dumps({"data": data, "difficulty": difficulty}).encode())
    except BaseException:
        # the wait was given up: the search ends with it. read to the end, which closes the pipes
        # a cancelled read leaves open (and their transport warned as unclosed, 2026-11-28)
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass  # it ended by itself in the meantime
        try:
            async with asyncio.timeout(5):
                await child.communicate()
        except TimeoutError:
            log.warning("anubis: the proof-of-work process (pid %s) did not end within 5 s of its kill", child.pid)
        raise
    if child.returncode:
        last = (err.decode("utf-8", "replace").strip().splitlines() or ["no message"])[-1][:200]
        raise net.Blocked(f"anubis: the proof-of-work process failed (exit {child.returncode}): {last}")
    found = json.loads(out)
    if found is None:
        raise net.Blocked("anubis: no nonce found within the search budget")
    return found[0], found[1]


# the base prefix is a path on the page's own origin. anything else in it
# ("@192.168.1.1/x", "//evil") would turn the toll request into a request to
# another host (found in review 2026-09-29), so it is refused.
_PREFIX = re.compile(r"(/[A-Za-z0-9._~/-]*)?")


def _challenge(payload, origin):
    """(data, challenge id or None, algorithm, difficulty) from a challenge
    payload; net.Blocked for a kind this client does not answer or one that
    asks too much."""
    if not isinstance(payload, dict):
        raise net.Blocked(f"anubis at {origin}: the challenge is a json {type(payload).__name__}, not an object")
    challenge, rules = payload.get("challenge"), payload.get("rules")
    rules = rules if isinstance(rules, dict) else {}
    data, cid = (challenge.get("randomData"), challenge.get("id")) if isinstance(challenge, dict) else (challenge, None)
    algorithm = rules.get("algorithm", "")
    try:
        difficulty = int(rules.get("difficulty", 0))
    except (TypeError, ValueError) as e:
        raise net.Blocked(f"anubis at {origin}: difficulty {rules.get('difficulty')!r} is not a number") from e
    if not isinstance(data, str) or not data:
        raise net.Blocked(f"anubis at {origin}: the challenge carries no data to answer")
    if algorithm not in ALGORITHMS:
        raise net.Blocked(f"anubis at {origin}: a {algorithm!r} challenge, not one this client answers "
                          f"({', '.join(ALGORITHMS)})")
    if difficulty < 0 or (algorithm in ("fast", "slow") and difficulty > MAX_DIFFICULTY) or _wait_s(algorithm, difficulty) > MAX_WAIT_S:
        raise net.Blocked(f"anubis at {origin}: {algorithm!r} difficulty {difficulty} is more than this client pays")
    return data, cid, algorithm, difficulty


async def _sleep(seconds):
    """the wait of a challenge without a proof of work (tests make it instant)."""
    await asyncio.sleep(seconds)


def _wait_s(algorithm, difficulty):
    """how long a browser waits before it answers a challenge without a proof
    of work: metarefresh's own refresh delay (anubis accepts it from
    difficulty x 0.8 s), preact's difficulty x 80 ms with a little margin."""
    if algorithm == "metarefresh":
        return difficulty + 1.0
    if algorithm == "preact":
        return difficulty * 0.08 + 0.25
    return 0.0


async def pay(http, name, page_url, html, lang):
    """pay the toll the challenge page `html` (served at `page_url`) asks for
    through the session `name`: a proof of work, or the wait of a challenge
    without one. True when it paid; False, without paying, when another
    request of the session paid for the origin while this one waited for its
    turn: the caller reloads, and pays on a challenge it meets then. raises
    net.Blocked when anubis asks for a kind this client does not answer, or
    too much, or refuses the payment; net.UnsafeUrl when the toll would leave
    the public web; curl_cffi's DNSError (a network error, as the toll's own
    request would have raised) when its host does not resolve here."""
    parts = urlsplit(page_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    key = (name, origin)
    seen = _paid.get(key, 0)
    async with http._lock(f"anubis:{origin}"):
        if _paid.get(key, 0) != seen:
            log.info("anubis: %s paid for %s while this request waited; reloading first", name, origin)
            return False
        await _pay(http, name, page_url, html, lang, origin)
        _paid[key] = _paid.get(key, 0) + 1
    return True


async def _pay(http, name, page_url, html, lang, origin):
    """the payment itself (see pay)."""
    try:
        prefix = _embedded(html, "anubis_base_prefix") or ""
        embedded = _embedded(html, "anubis_challenge")
    except ValueError as e:
        raise net.Blocked(f"anubis at {origin}: the challenge page carries broken json ({e})") from e
    if not isinstance(prefix, str) or not _PREFIX.fullmatch(prefix):
        raise net.Blocked(f"anubis at {origin}: base prefix {prefix!r} is not a path; not following it")
    api = origin + prefix.rstrip("/") + API
    await net.vet_url(api)
    # the toll's own requests are part of paying it: no toll is looked for
    # in their answers, and no warm-up runs for them
    quiet = {"check": False, "allow_redirects": False, "spaced": False, "pay_tolls": False, "warm": False}
    if embedded is None:
        resp = await http.request(name, "POST", api + "make-challenge", lang=lang, referer=page_url,
                                  document=False, **quiet)
        try:
            embedded = resp.json()
        except ValueError as e:
            raise net.Blocked(f"anubis at {origin}: make-challenge answered http {resp.status_code} without json") from e
    data, cid, algorithm, difficulty = _challenge(embedded, origin)

    started = time.monotonic()
    if algorithm in ("fast", "slow"):
        nonce, digest = await _solved(data, difficulty)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        params = {"response": digest, "nonce": nonce, "redir": page_url, "elapsedTime": elapsed_ms}
        work = f"{nonce + 1} hashes in {elapsed_ms}ms"
    else:
        # no proof of work, only a wait the server times (see the module
        # docstring); answered before the wait would leave "insufficient time"
        await _sleep(_wait_s(algorithm, difficulty))
        if algorithm == "metarefresh":
            params = {"challenge": data, "redir": page_url}
        else:
            params = {"result": hashlib.sha256(data.encode()).hexdigest(), "redir": page_url}
        work = f"waited {time.monotonic() - started:.1f}s"
    if cid:
        params = {"id": cid, **params}
    resp = await http.request(name, "GET", api + "pass-challenge", lang=lang, referer=page_url, params=params, **quiet)
    log.info("anubis: %s toll, %s difficulty %d, %s -> http %d", origin, algorithm, difficulty, work, resp.status_code)
    if resp.status_code >= 400:
        raise net.Blocked(f"anubis at {origin} refused the toll: http {resp.status_code}")
