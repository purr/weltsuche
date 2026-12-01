"""what bounds one repo call: sizes, counts, deadlines and reply budgets,
and the current call's deadline (_left)."""

import contextvars
import time


SESSION = "repo"
STORE_VERSION = 1
ACTIONS = ("overview", "tree", "files", "read", "grep")

# a stored copy answers this long without a request to the host; after it
# the host is asked whether the ref moved (one small request), and an
# unmoved copy is kept
REUSE_S = 86400
# a stored copy unused this long is deleted at the next download, and all of
# them together are kept under DISK_BUDGET_BYTES, least recently used first
KEEP_S = 7 * 86400
DISK_BUDGET_BYTES = 4_000_000_000
PRUNE_EVERY_S = 3600

# what one download may bring: the compressed archive or pack, the unpacked
# contents kept, the files listed, one file's size (a bigger one is listed
# and fetched on its own when read)
MAX_DOWNLOAD_BYTES = 300_000_000
MAX_STORE_BYTES = 1_200_000_000
MAX_FILES = 200_000
MAX_BLOB_BYTES = 32_000_000
# git's partial fetch leaves bigger files out at the source (datasets,
# videos, firmware); sqlite's amalgamation (9 mb) is about the largest
# source file there is
GIT_BLOB_LIMIT = 16_000_000
# more objects than this in the first pack's header: a big repository,
# listed first and fetched file by file (linux: 103,033 on 2026-11-24;
# gitee's mindspore, 31,692 objects and 84 mb, is read whole)
BIG_OBJECTS = 80_000
# objects one pack may hold, from any host and for any fetch: the reader
# keeps about 520 bytes for each, and a 300 mb pack of tiny objects holds
# 23 million of them, 12 gb (2026-11-24). a shallow pack is one commit, its
# trees and its files; more than this is more than any listing keeps
MAX_PACK_OBJECTS = 500_000
MAX_LISTING_BYTES = 64_000_000
# files one action on a big repository may fetch by blob id
ON_DEMAND_MAX_FILES = 3000
WANTS_PER_FETCH = 1000

# objects of a pack are kept in memory up to this size (MAX_BLOB_BYTES); a
# bigger one is inflated only to find its end. a file fetched on its own by
# blob id may be bigger (a 34 mb pdf was read so on 2026-11-24)
MAX_OBJECT_BYTES = MAX_BLOB_BYTES
MAX_FETCH_BLOB_BYTES = 64_000_000
# what one pack may inflate to in all (its deltas re-read included): a
# real pack inflates to a few times its size, a crafted one (zeros, or a
# delta that copies one 64 kb block a million times) to hundreds of
# gigabytes; a 655-byte pack took 197 mb before its size check (2026-11-24)
INFLATE_RATIO = 24
INFLATE_MIN_BUDGET = 2_000_000_000
# what a tar may unpack to, and the most its headers (pax, gnu long names)
# may take between two members: a 1.9 mb .tar.gz with a 200 mb pax header
# held 400 mb, a 19 mb one with a 2 gb member took 20 s to skip (2026-11-24)
MAX_UNPACKED_BYTES = 3_000_000_000
TAR_HEADER_MAX_BYTES = 4_000_000
# a listing's limits: a path longer than this cannot be checked out on
# linux (PATH_MAX 4096) and no real project has one; a folder deeper than
# MAX_TREE_DEPTH is left out; MAX_TREE_VISITS counts folders too, so a tree
# of folders only (git-bomb's shape) ends; MAX_LISTING_CHARS bounds the
# index and the work of every listing (each said in a note)
MAX_PATH_CHARS = 2048
MAX_TREE_DEPTH = 64
MAX_TREE_VISITS = 2 * MAX_FILES
MAX_LISTING_CHARS = 64_000_000

# git hosts get a short gap: a git client sends its requests back to back
GIT_GAP_S = 1.0
API_GAP_S = 1.0
GREPAPP_GAP_S = 3.0
# the whole call answers within REPO_DEADLINE_S (a setting, as are
# REPO_DOWNLOAD_DEADLINE_S, REPO_GREP_DEADLINE_S and REPO_PDF_DEADLINE_S):
# nothing may run past about two minutes (the call looks hung, and the
# session's other calls wait). a download takes what is left (deadline); a
# full fetch that runs out of time on a host that can leave files out is
# listed by a tree-only fetch instead, which keeps LISTING_RESERVE_S for
# itself (2026-11-24; it was 300 s, with 240 s for one download)
LISTING_RESERVE_S = 30
# grep runs in a child process, stopped this long after its own deadline
# when a regex holds it inside one file
GREP_KILL_GRACE_S = 2
# how long a cancelled download waits for its reader thread to stop
WORKER_STOP_WAIT_S = 5
REFS_TTL_S = 600
FACTS_TTL_S = 86400
# github's rate limit window is an hour: a reset further ahead is a clock
# that is off, and must not rest the bucket for decades (2026-11-24: 32 years)
API_REST_MAX_S = 3600
# an error page is kept only as far as a reply shows it
ERROR_BODY_BYTES = 64_000
# a move into the store is retried this long: on windows a virus scanner
# opens a new file at once, and os.replace fails while it reads
REPLACE_RETRY_S = 3.0

GREP_DEFAULT, GREP_MAX = 50, 500
TREE_DEFAULT, TREE_MAX = 200, 2000
FILES_DEFAULT, FILES_MAX = 300, 5000
MAX_PER_FILE = 10
LINE_CLIP = 300
CONTEXT_CLIP = 200
# a pattern longer than this is refused (it is compiled on the event loop)
MAX_PATTERN_CHARS = 10_000
# longer arguments are refused: a 5 mb url came back as a 5 mb error, and a
# 5 mb ref went out in a request (2026-11-24); browsers stop near 8,000
MAX_URL_CHARS = 8000
MAX_REF_CHARS = 1000
# globs a brace expansion may make: "{a,b}" twenty times is a million
MAX_GLOBS = 256
# repository texts the overview parses: a manifest bigger than this is
# named, not read; of a readme only the start is looked at
MANIFEST_MAX_BYTES = 512_000
README_SCAN_CHARS = 64_000
# the characters of matches or listing entries one reply carries: claude
# code moves a tool reply past 50,000 characters into a file unless the
# tool declares more (see fetch.FETCH_MANY_REPLY_MAX_CHARS)
REPLY_BUDGET_CHARS = 40_000
README_CHARS = 3000
# one read's slice at most: a reply stays inline under a declared 64,000
READ_MAX_CHARS = 60_000

# when the current repo() call must have answered (time.monotonic()), and
# its settings (rt.config, which names its deadlines). every download, grep
# and pdf inside it takes what is left (_left); worker threads see both,
# asyncio.to_thread copies the context. the parts called on their own (the
# tests) set CONFIG themselves; read without it, LookupError
_ENDS = contextvars.ContextVar("weltsuche_repo_ends", default=None)
CONFIG = contextvars.ContextVar("weltsuche_repo_config")


def setting(key):
    """the setting `key` of the current call (REPO_GREP_DEADLINE_S, say)."""
    return float(getattr(CONFIG.get(), key))


def _left(reserve=0.0):
    """seconds left of the current call, less `reserve`, at least 1 (a step
    that starts gets a moment); REPO_DEADLINE_S outside a call (the parts
    called on their own, as the tests do)."""
    ends = _ENDS.get()
    if ends is None:
        return setting("REPO_DEADLINE_S")
    return max(1.0, ends - time.monotonic() - reserve)


def deadline(key, reserve=0.0):
    """the deadline setting `key`, at most what is left of the call less
    `reserve`."""
    return min(setting(key), _left(reserve))
