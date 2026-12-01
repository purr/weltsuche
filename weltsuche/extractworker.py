"""the extraction worker: a child process that fetch hands the pages it
reads (fetch._extracted), one at a time: trafilatura and the visible text of
an html page, pdftext's text of a pdf, formats' of an office document. a
page whose extraction runs away holds this process's gil and memory, not
the server's, and fetch kills the process at its bound. in a thread of the
server the extraction ran on after fetch stopped waiting for it at 40 s, a
pathological page for minutes, and every other call of the session waited
for the gil meanwhile.

the child runs `python -I -c START`: -I keeps PYTHONPATH, the user's site
and the working folder off sys.path, and START puts the folder that holds
the package at its end, for a checkout run without an install. both ways
the pipe carries frames, a 4-byte big-endian length and that many bytes.
out first: {"ready": true} once the child's imports are done. in: a job
(json: _document's arguments but the body, the body's size, whether the
body was a file, the spill folder, the ocr model folder), then the body.
out: the child's log records ({"log": [level, logger, text]}) and one
answer per job ({"page": the Page as json} or {"fault": [type, message,
traceback]}, with "retire": true once the child ran ocr, and the server
ends it, and "pdf": the pages of a pdf read in part, see fetch._pdf_page).
the child reads jobs until its stdin closes."""

import asyncio
import json
import logging
import os
import struct
import subprocess
import sys
import tempfile
import traceback
import weakref
from pathlib import Path

from . import fetch, net, ocr
from . import proc as proc_mod

log = logging.getLogger("weltsuche.extract")

FRAME = struct.Struct(">I")
# a body goes through the pipe in pieces of this size
CHUNK = 1 << 20
# the stderr a worker keeps, for the error of one that ended
ERR_KEEP = 65536
# how long a worker that was closed or killed is waited for
REAP_S = 5
# the folder that holds the package, appended to the child's sys.path
ROOT = str(Path(__file__).resolve().parent.parent)
START = f"import sys; sys.path.append({ROOT!r}); from weltsuche.extractworker import serve; serve()"


class NoWorker(Exception):
    """no worker process could be started here."""


class Stopped(Exception):
    """the worker was killed at its bound (`killed`), or ended by itself,
    before it answered; the message says how."""

    def __init__(self, message, killed):
        super().__init__(message)
        self.killed = killed


# -- the child ------------------------------------------------------------------------

def _read_exact(stream, n):
    """`n` bytes of `stream`; EOFError when it ends first."""
    parts, left = [], n
    while left:
        part = stream.read(min(left, CHUNK))
        if not part:
            raise EOFError(f"the pipe ended {left} bytes before the end of a frame")
        parts.append(part)
        left -= len(part)
    return b"".join(parts)


def _frame_in(stream):
    """the next frame's bytes, None when the pipe ended between frames."""
    head = stream.read(FRAME.size)
    if not head:
        return None
    if len(head) < FRAME.size:
        head += _read_exact(stream, FRAME.size - len(head))
    return _read_exact(stream, FRAME.unpack(head)[0])


def _body(stream, job):
    """the job's body as the server held it: bytes, or for a file a file of
    the spill folder (the first net.SPOOL_MEMORY_BYTES in memory)."""
    if not job["spilled"]:
        return _read_exact(stream, job["size"])
    sink = tempfile.SpooledTemporaryFile(net.SPOOL_MEMORY_BYTES, dir=job["spill"])  # noqa: SIM115 - _answer closes it
    left = job["size"]
    while left:
        part = stream.read(min(left, CHUNK))
        if not part:
            sink.close()
            raise EOFError(f"the pipe ended {left} bytes before the end of a body")
        sink.write(part)
        left -= len(part)
    sink.seek(0)
    return sink


def _encode(message):
    # a lone surrogate (in a broken pdf's text) passes both ways, so a page reads as it reads in the server
    data = json.dumps(message, ensure_ascii=False).encode("utf-8", "surrogatepass")
    return FRAME.pack(len(data)) + data


def _decode(data):
    return json.loads(data.decode("utf-8", "surrogatepass"))


class _Forward(logging.Handler):
    """the child's log records, sent to the server to be logged there."""

    def __init__(self, send):
        super().__init__(logging.WARNING)
        self.send = send
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record):
        try:
            self.send({"log": [record.levelno, record.name, self.format(record)]})
        except Exception:  # noqa: BLE001 - logging's own rule for a handler: a record it cannot send goes to stderr
            self.handleError(record)


def _answer(job, body):
    """the answer to one job: its page, or the fault it raised; with
    "retire" when it ran ocr, whose packages, models and drawn pages this
    process keeps: a worker of 65 mb of commit went to 863 at its peak on
    a scanned pdf of two pages and stayed at 504 while it waited for the
    next page (measured 2026-11-28), in each of the pool's workers. the job
    names the folder the recognizers that download on first use are kept
    in, the server's (ocr.use_folder)."""
    if job.get("ocr"):
        ocr.use_folder(job["ocr"])
    try:
        out = {}
        answer = {"page": fetch._document(body=body, pdf_out=out, **job["args"]).model_dump(mode="json")}
        # the pages of a pdf read in part, which the server keeps for the next fetch to go on from
        if "pdf" in out:
            answer["pdf"] = out["pdf"]
    except Exception as e:  # noqa: BLE001 - the server names it in its reply and logs the traceback; the next job is read
        answer = {"fault": [type(e).__name__, str(e), traceback.format_exc()]}
    finally:
        if not isinstance(body, bytes):
            body.close()
    if ocr.loaded():
        answer["retire"] = True
    return answer


def serve():
    """the child's side: each job's answer, until stdin closes."""
    read = sys.stdin.buffer
    # the frames get stdout's pipe to themselves: a library that prints,
    # from python or from c, prints to stderr, which the server drains
    write = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr

    def send(message):
        write.write(_encode(message))
        write.flush()

    logging.basicConfig(handlers=[_Forward(send)], level=logging.WARNING, force=True)
    # as the server has them (app._setup_logging)
    for noisy in ("trafilatura", "htmldate", "charset_normalizer"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    send({"ready": True})
    while (raw := _frame_in(read)) is not None:
        job = _decode(raw)
        send(_answer(job, _body(read, job)))


# -- the server's side ------------------------------------------------------------------

# the reaping of workers that were closed or killed, held so it runs to its end
_REAPING = set()


class _Worker:
    """one child process, its pipes, and the end of its stderr."""

    def __init__(self, proc):
        self.proc = proc
        self.err = bytearray()
        self.drain = asyncio.ensure_future(self._drain())

    @classmethod
    async def start(cls):
        """a worker whose child has done its imports; NoWorker with its
        last words when it ended before (a package that does not import)."""
        if not sys.executable:
            raise OSError("sys.executable is empty")
        try:
            # tied to the server's life like every child of weltsuche: one on
            # a pathological page would run on after a crash
            tie = proc_mod.child_options()
        except OSError as e:
            # untied it still ends: its stdin closes with the server
            log.warning("extract: the worker is not tied to the server's life (%s)", e)
            tie = {}
        proc = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", START, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    # no console window when the server runs without one
                                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **tie)
        worker = cls(proc)
        try:
            ready = await worker._message()
        except asyncio.IncompleteReadError:
            await asyncio.wait({worker.drain}, timeout=1)
            await worker.end(kill=True)
            raise NoWorker(f"the worker process ended at its start (exit {proc.returncode}): "
                           f"{worker.last_words()}") from None
        except BaseException:
            worker.end(kill=True)
            raise
        if ready != {"ready": True}:
            worker.end(kill=True)
            raise NoWorker(f"the worker process started with {str(ready)[:200]!r} in place of its ready line")
        return worker

    @property
    def alive(self):
        return self.proc.returncode is None

    async def _drain(self):
        while chunk := await self.proc.stderr.read(65536):
            self.err = (self.err + chunk)[-ERR_KEEP:]

    def last_words(self):
        lines = self.err.decode("utf-8", "replace").strip().splitlines()
        return lines[-1][:300] if lines else "no message"

    async def _message(self):
        """the child's next message, its log records logged here on the way."""
        while True:
            head = await self.proc.stdout.readexactly(FRAME.size)
            message = _decode(await self.proc.stdout.readexactly(FRAME.unpack(head)[0]))
            if "log" not in message:
                return message
            level, name, text = message["log"]
            logging.getLogger(name).log(level, "%s (in the extraction worker)", text)

    async def send(self, job, body):
        """`job` and its `body` to the child, which reads the body whole
        before it starts on it; Stopped when the child ended first."""
        size = len(body) if isinstance(body, bytes) else body.seek(0, 2)
        try:
            pipe = self.proc.stdin
            pipe.write(_encode({**job, "size": size, "spilled": not isinstance(body, bytes)}))
            if isinstance(body, bytes):
                pipe.write(body)
            else:
                body.seek(0)
                while chunk := body.read(CHUNK):
                    pipe.write(chunk)
                    await pipe.drain()
            await pipe.drain()
        except (BrokenPipeError, ConnectionResetError) as e:
            raise await self._ended(e) from e

    async def receive(self):
        """the child's answer to the job sent; Stopped when it ended first."""
        try:
            return await self._message()
        except (asyncio.IncompleteReadError, BrokenPipeError, ConnectionResetError) as e:
            raise await self._ended(e) from e

    async def _ended(self, e):
        await asyncio.wait({self.drain}, timeout=1)
        return Stopped(f"exit {self.proc.returncode}, {type(e).__name__}: {self.last_words()}", killed=False)

    def end(self, kill):
        """close the child's stdin, which ends it, or kill it; reaped in the
        background, and the task that reaps it returned."""
        if self.alive:
            if kill:
                try:
                    self.proc.kill()
                except ProcessLookupError:
                    pass  # it ended by itself in the meantime
            else:
                self.proc.stdin.close()
        task = asyncio.ensure_future(self._reap())
        _REAPING.add(task)
        task.add_done_callback(_REAPING.discard)
        return task

    async def _reap(self):
        try:
            async with asyncio.timeout(REAP_S):
                await self.proc.wait()
        except TimeoutError:
            log.warning("extract: the worker (pid %s) did not end within %d s; killed", self.proc.pid, REAP_S)
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass  # it ended by itself in the meantime
            await self.proc.wait()
        # its last words arrive before the pipe closes
        await asyncio.wait({self.drain}, timeout=1)
        self.drain.cancel()


class Pool:
    """the workers of one event loop: at most `size` read at once, and one
    that is done stays for the next page (a start costs the imports,
    seconds) until it was idle for `idle_s`; one whose job ran ocr ends
    after it (_answer's "retire")."""

    def __init__(self, size, idle_s, start_s):
        self.slots = asyncio.Semaphore(size)
        self.idle_s, self.start_s = idle_s, start_s
        self.idle = {}  # worker -> the timer that ends it

    async def _take(self):
        while self.idle:
            worker, timer = self.idle.popitem()
            timer.cancel()
            if worker.alive:
                return worker
            worker.end(kill=True)
        try:
            async with asyncio.timeout(self.start_s):
                return await _Worker.start()
        except TimeoutError:
            raise NoWorker(f"the worker process did not start within {self.start_s:.0f}s") from None
        except (OSError, NotImplementedError, ValueError) as e:
            raise NoWorker(f"no worker process ({type(e).__name__}: {e})") from e

    def _keep(self, worker):
        if not worker.alive:
            worker.end(kill=True)
            return
        self.idle[worker] = asyncio.get_running_loop().call_later(self.idle_s, self._retire, worker)

    def _retire(self, worker):
        if self.idle.pop(worker, None) is not None:
            worker.end(kill=False)

    async def answer(self, job, body, bound_s):
        """a worker's answer to `job` with its `body`, the worker killed when
        it takes over `bound_s` once it has the body (a pdf keeps its
        PDF_DEADLINE_S, however long a big one took to send) or the call is
        given up: Stopped then, NoWorker when no worker can be started."""
        async with self.slots:
            worker = await self._take()
            try:
                await worker.send(job, body)
                async with asyncio.timeout(bound_s):
                    answer = await worker.receive()
            except TimeoutError:
                worker.end(kill=True)
                raise Stopped(f"killed after {bound_s:.0f}s", killed=True) from None
            except BaseException:
                # given up (the fetch's deadline) or ended: a worker half way
                # through a page cannot take the next one
                worker.end(kill=True)
                raise
            if answer.pop("retire", False):
                # its memory goes back now, not after idle_s: the ocr it ran kept 504 mb of commit (_answer).
                # waited for, 0.4 s (measured 2026-11-28): reaped in the background, a cli run that ended right
                # after it left the worker's pipes to the garbage collector, which warned of them at exit
                await asyncio.shield(worker.end(kill=False))
            else:
                self._keep(worker)
            return answer

    async def close(self):
        """end the idle workers, and wait until every worker of the loop
        has ended."""
        for worker, timer in list(self.idle.items()):
            timer.cancel()
            worker.end(kill=False)
        self.idle.clear()
        loop = asyncio.get_running_loop()
        mine = [t for t in _REAPING if t.get_loop() is loop]
        if mine:
            await asyncio.gather(*mine)


_POOLS = weakref.WeakKeyDictionary()  # event loop -> Pool


def pool(size, idle_s, start_s):
    """this event loop's Pool, made with these bounds on first use."""
    loop = asyncio.get_running_loop()
    found = _POOLS.get(loop)
    if found is None:
        found = _POOLS[loop] = Pool(size, idle_s, start_s)
    return found


async def close_pool():
    """end this event loop's workers, if it has a pool (Runtime.close)."""
    found = _POOLS.pop(asyncio.get_running_loop(), None)
    if found is not None:
        await found.close()
