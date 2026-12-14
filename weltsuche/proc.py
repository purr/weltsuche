"""this process and the processes it starts: a memory cap, and children that
end with it.

`contain(mb)` runs once at start. c code that runs away with the gil held
cannot be stopped from python: on 2026-10-20 a parser did and one server
took 52 gb, the machine's memory. under the cap an allocation fails instead,
a MemoryError in the one tool call that ran away.

- windows: the process puts itself into a job object that caps the memory
  each of its processes commits and kills every process in it when its last
  handle closes: this process's exit, crash or kill. children join the job
  on their own, so one started by weltsuche cannot outlive it (killing
  wsl.exe this way ends what it started, checked 2026-10-30).
- linux: RLIMIT_DATA, the kernel's count of private writable memory, the
  closest thing to windows' commit. children inherit it. RLIMIT_AS would
  count reserved address space too (every thread's malloc arena reserves 64
  mb), so a quiet process could hit it.

a child is started with `**child_options()` passed to
asyncio.create_subprocess_exec or subprocess.Popen: on windows the job ends
it, on linux PR_SET_PDEATHSIG has the kernel send it SIGKILL when weltsuche
ends.
"""

import ctypes
import os
import signal
import sys

if os.name == "nt":
    from ctypes import wintypes

    class _JobBasicLimits(ctypes.Structure):
        # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class _JobLimits(ctypes.Structure):
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION; IO_COUNTERS is six ULONGLONGs
        _fields_ = [("Basic", _JobBasicLimits), ("Io", ctypes.c_ulonglong * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    _JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x100
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
elif sys.platform.startswith("linux"):
    import resource

    # loaded here, not in the forked child: the child of a threaded process
    # should do as little as it can before exec
    _libc = ctypes.CDLL(None, use_errno=True)
    _PR_SET_PDEATHSIG = 1

# the job of this process (windows), once `contain` made it. its handle stays
# open for the process's life: closing it would kill the process
_job = None
# what contain() set, for describe(): (mb, how) or None
_cap = None


def _win_contain(mb):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    def failed(call):
        err = ctypes.get_last_error()
        return OSError(0, f"proc.contain: {call} failed: {ctypes.FormatError(err).strip()}", None, err)

    limits = _JobLimits()
    limits.Basic.LimitFlags = _JOB_OBJECT_LIMIT_PROCESS_MEMORY | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    limits.ProcessMemoryLimit = mb * 1024 * 1024
    # not inheritable (no security attributes): a child holding the handle
    # would keep the job, and itself, alive after this process
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise failed("CreateJobObjectW")
    if not k32.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits),
                                       ctypes.sizeof(limits)):
        error = failed("SetInformationJobObject")
        k32.CloseHandle(job)
        raise error
    # fails when a job this process already sits in (claude code may hold it
    # in one) refuses nesting; nested jobs need windows 8 or later
    if not k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()):
        error = failed("AssignProcessToJobObject")
        k32.CloseHandle(job)
        raise error
    return job


def contain(mb):
    """cap the memory of this process (and of each child) at `mb` mb and, on
    windows, tie its children to it. OSError naming the failed call when that
    cannot be done; ValueError for an mb that is no positive whole number."""
    global _job, _cap
    # ctypes wraps a negative or oversized limit without a word (-5 became
    # about 16 eb, i.e. no cap; 2**44 mb became 0), checked 2026-11-24
    if isinstance(mb, bool) or not isinstance(mb, int) or not 0 < mb < 2 ** (8 * ctypes.sizeof(ctypes.c_size_t) - 20):
        raise ValueError(f"proc.contain: mb must be a positive whole number of mb that fits a size_t, got {mb!r}")
    if os.name == "nt":
        _job = _win_contain(mb)
        _cap = (mb, "job object")
        return
    if sys.platform.startswith("linux"):
        soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
        # never loosen a tighter limit already in force, and report the one
        # set: describe() named the asked mb above a lower hard limit (2026-11-24)
        cap = min([mb * 1024 * 1024] + [n for n in (soft, hard) if n != resource.RLIM_INFINITY])
        try:
            resource.setrlimit(resource.RLIMIT_DATA, (cap, hard))
        except (OSError, ValueError) as e:
            raise OSError(f"proc.contain: setrlimit(RLIMIT_DATA, {cap // 1048576} mb) failed: {e}") from e
        _cap = (cap // 1048576, "RLIMIT_DATA")
        return
    # shortcut: windows and linux only. macos does not enforce RLIMIT_DATA;
    # upgrade when weltsuche is run on macos
    raise OSError(f"proc.contain: no memory cap on {sys.platform}")


def describe():
    """one line for the check command: the cap in force, or why there is none."""
    if _cap is None:
        return "no memory cap (contain() never ran or failed)"
    mb, how = _cap
    return f"memory cap: {mb} mb ({how})"


def child_options():
    """keyword arguments for asyncio.create_subprocess_exec or
    subprocess.Popen that end the child with this process. call it, and
    start the child, on the event loop's thread: linux sends the signal when
    the thread that started the child ends, and asyncio.to_thread's workers
    end on their own. OSError when no such tie exists here."""
    if os.name == "nt":
        if _job is None:
            raise OSError("this process is in no job (proc.contain() failed or never ran), so a child would outlive it")
        return {}
    if sys.platform.startswith("linux"):
        parent = os.getpid()

        def die_with_parent():
            if _libc.prctl(_PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0) != 0:
                raise OSError(ctypes.get_errno(), "prctl(PR_SET_PDEATHSIG) failed")
            # the parent ended between the fork and the prctl: no signal comes
            if os.getppid() != parent:
                os._exit(1)

        return {"preexec_fn": die_with_parent}
    # shortcut: no tie on macos (no PR_SET_PDEATHSIG); upgrade with a kqueue
    # NOTE_EXIT watcher when weltsuche is run on macos
    raise OSError(f"a child cannot be tied to this process on {sys.platform}")


def alive(pid):
    """whether process `pid` still runs (a pid reused since counts too)."""
    # a stray name like 99999999999-abcd0123-1.png made ctypes (windows, a dword) or os.kill (posix, a signed pid_t) raise into clear_shots and the server start (2026-12-11)
    if not isinstance(pid, int) or not 0 < pid < (2**32 if os.name == "nt" else 2**31):
        return False
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = wintypes.DWORD()
        try:
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it runs under another user
    return True
