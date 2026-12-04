"""The Windows job object: caps apply, and children never outlive the core."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import textwrap

import pytest

from fvs.limits import confine, fit_memory_gb, installed_memory_gb

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")

SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0

CHILD = textwrap.dedent("""
    import subprocess, sys, time
    from fvs.limits import confine
    limits = confine(40, 4)
    assert limits is not None
    grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    print("@", grandchild.pid, flush=True)
    time.sleep(120)
""")


def _exits_within(pid: int, ms: int) -> bool:
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    k.OpenProcess.restype = ctypes.c_void_p
    handle = k.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return True  # already gone
    try:
        return k.WaitForSingleObject(ctypes.c_void_p(handle), ms) == WAIT_OBJECT_0
    finally:
        k.CloseHandle(ctypes.c_void_p(handle))


def test_children_end_when_the_core_ends() -> None:
    child = subprocess.Popen([sys.executable, "-c", CHILD], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout is not None
        line = child.stdout.readline()
        while not line.startswith("@"):  # skip log lines
            line = child.stdout.readline()
        grandchild = int(line[1:])
        assert not _exits_within(grandchild, 200)  # running while the "core" runs
        child.kill()  # a crash: no clean shutdown
        child.wait(10)
        assert _exits_within(grandchild, 10_000)
    finally:
        if child.poll() is None:
            child.kill()


def test_caps_can_change_while_running() -> None:
    # Run in a child: confining the test process itself would slow the whole suite.
    code = textwrap.dedent("""
        import ctypes
        from fvs.limits import confine, _CpuRate
        limits = confine(30, 4)
        def rate():
            info = _CpuRate()
            limits.kernel32.QueryInformationJobObject(
                limits.handle, 15, ctypes.byref(info),
                ctypes.sizeof(info), None)
            return info.ControlFlags, info.CpuRate
        print("@", rate())
        limits.apply(100, 4)
        print("@", rate())
        block = bytearray(300 * 1024 * 1024)
        print("@", limits.peak_memory_gb() >= 0.25)
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60, check=True).stdout
    out = [line[2:] for line in out.splitlines() if line.startswith("@ ")]
    assert out[0] == "(5, 3000)"  # enabled + hard cap, 30 %
    assert out[1] == "(0, 0)"     # 100 %: no cap
    assert out[2] == "True"


def test_confine_is_a_no_op_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert confine(50, 8) is None


def test_the_memory_cap_fits_the_computer() -> None:
    """Half the RAM at most: a 4 or 8 GB laptop is not asked for the 8 GB default."""
    assert [fit_memory_gb(8, ram) for ram in (3.9, 7.8, 15.9, 31.9)] == [2, 3, 7, 8]
    assert fit_memory_gb(4, 63.9) == 4 and fit_memory_gb(8, None) == 8
    assert (installed_memory_gb() or 0) > 1
