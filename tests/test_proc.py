"""proc: memory cap and child ties. contain() is never run for real here: it
would cap pytest itself and tie it to a job."""

import ctypes
import os
import sys

import pytest

from weltsuche import proc

windows = pytest.mark.skipif(os.name != "nt", reason="windows job objects")


def _c_layout_size(types):
    """size of a c struct with these member types, by the usual alignment rules."""
    offset, widest = 0, 1
    for t in types:
        align = ctypes.alignment(t)
        widest = max(widest, align)
        offset = (offset + align - 1) // align * align + ctypes.sizeof(t)
    return (offset + widest - 1) // widest * widest


@windows
def test_job_structures_match_the_sdk():
    from ctypes import wintypes
    basic = [(n, t) for n, t in proc._JobBasicLimits._fields_]
    # JOBOBJECT_BASIC_LIMIT_INFORMATION in winnt.h
    assert basic == [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                     ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                     ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                     ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                     ("SchedulingClass", wintypes.DWORD)]
    names = [n for n, _ in proc._JobLimits._fields_]
    assert names == ["Basic", "Io", "ProcessMemoryLimit", "JobMemoryLimit", "PeakProcessMemoryUsed",
                     "PeakJobMemoryUsed"]
    io = dict(proc._JobLimits._fields_)["Io"]
    assert io._type_ is ctypes.c_ulonglong and io._length_ == 6
    assert ctypes.sizeof(proc._JobBasicLimits) == _c_layout_size([t for _, t in basic])
    assert ctypes.sizeof(proc._JobLimits) == _c_layout_size([proc._JobBasicLimits, io] + [ctypes.c_size_t] * 4)
    assert (proc._JOB_OBJECT_LIMIT_PROCESS_MEMORY, proc._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
            proc._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION) == (0x100, 0x2000, 9)


@windows
def test_child_options_refuses_without_a_job(monkeypatch):
    monkeypatch.setattr(proc, "_job", None)
    with pytest.raises(OSError, match="in no job"):
        proc.child_options()
    monkeypatch.setattr(proc, "_job", 1234)
    assert proc.child_options() == {}


class _FakeKernel32:
    """kernel32 stand-in: the job is made and limited, joining it fails."""

    def __init__(self):
        self.closed, self.limits = [], None
        k = self

        def create(attrs, name):
            return 77

        def set_info(job, cls, ptr, size):
            k.limits = (job, cls, ctypes.cast(ptr, ctypes.POINTER(proc._JobLimits)).contents.ProcessMemoryLimit,
                        ctypes.cast(ptr, ctypes.POINTER(proc._JobLimits)).contents.Basic.LimitFlags, size)
            return 1

        def assign(job, process):
            return 0

        def close(handle):
            k.closed.append(handle)
            return 1

        self.CreateJobObjectW, self.SetInformationJobObject = create, set_info
        self.AssignProcessToJobObject, self.CloseHandle = assign, close
        self.GetCurrentProcess = lambda: -1


@windows
def test_contain_names_the_failed_call_and_closes_the_job(monkeypatch):
    fake = _FakeKernel32()
    monkeypatch.setattr(proc.ctypes, "WinDLL", lambda name, use_last_error=False: fake)
    monkeypatch.setattr(proc, "_job", None)
    monkeypatch.setattr(proc, "_cap", None)
    with pytest.raises(OSError, match="AssignProcessToJobObject failed"):
        proc.contain(512)
    assert fake.limits == (77, 9, 512 * 1024 * 1024, 0x2100, ctypes.sizeof(proc._JobLimits))
    assert fake.closed == [77]
    assert proc._job is None
    assert proc.describe().startswith("no memory cap")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="linux PR_SET_PDEATHSIG")
def test_child_options_on_linux_gives_a_preexec_fn():
    assert callable(proc.child_options()["preexec_fn"])


@pytest.mark.skipif(os.name == "nt" or sys.platform.startswith("linux"), reason="windows and linux have a cap")
def test_contain_refuses_elsewhere():
    with pytest.raises(OSError):
        proc.contain(512)


def test_describe(monkeypatch):
    # nothing in the test process ever runs contain()
    assert proc.describe().startswith("no memory cap")
    monkeypatch.setattr(proc, "_cap", None)
    assert proc.describe() == "no memory cap (contain() never ran or failed)"
    monkeypatch.setattr(proc, "_cap", (4096, "job object"))
    assert proc.describe() == "memory cap: 4096 mb (job object)"


@pytest.mark.parametrize("mb", [0, -5, 2 ** 44, True, 4096.0, "4096", None])
def test_contain_refuses_a_limit_ctypes_would_wrap(monkeypatch, mb):
    created = []
    monkeypatch.setattr(proc.ctypes, "WinDLL", lambda name, use_last_error=False: created.append(name), raising=False)
    monkeypatch.setattr(proc, "_cap", None)
    with pytest.raises(ValueError, match="positive whole number"):
        proc.contain(mb)
    assert created == []
    assert proc._cap is None


class _FakeResource:
    RLIMIT_DATA, RLIM_INFINITY = 2, -1

    def __init__(self, soft, hard):
        self.limit = (soft, hard)

    def getrlimit(self, which):
        return self.limit

    def setrlimit(self, which, limit):
        self.limit = limit


@pytest.mark.parametrize("soft, hard, expected", [
    (-1, -1, ((4096 << 20, -1), "memory cap: 4096 mb (RLIMIT_DATA)")),
    (-1, 1024 << 20, ((1024 << 20, 1024 << 20), "memory cap: 1024 mb (RLIMIT_DATA)")),
    (512 << 20, -1, ((512 << 20, -1), "memory cap: 512 mb (RLIMIT_DATA)")),
])
def test_contain_on_linux_keeps_a_tighter_limit_and_reports_it(monkeypatch, soft, hard, expected):
    fake = _FakeResource(soft, hard)
    monkeypatch.setattr(proc, "os", type("os", (), {"name": "posix"}))
    monkeypatch.setattr(proc, "sys", type("sys", (), {"platform": "linux"}))
    monkeypatch.setattr(proc, "resource", fake, raising=False)
    monkeypatch.setattr(proc, "_cap", None)
    proc.contain(4096)
    assert (fake.limit, proc.describe()) == expected


@pytest.mark.parametrize("pid", [0, -1, 2**32, 99999999999])
def test_alive_is_false_for_a_pid_no_process_can_have(pid):
    assert proc.alive(pid) is False
