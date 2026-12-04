"""Keeps FVS from overloading the computer (Windows only).

``fvs serve`` puts the core in a Windows job object. Every FFmpeg and Whisper process
the core starts joins the same job, so the limits hold for the whole tree:

- a hard cap on CPU, in percent of the whole computer, so long analyses and renders
  never run every core flat out (heat and power draw stay lower);
- a cap on the memory the tree may commit, so a runaway process fails on its own
  instead of starving the computer;
- below-normal priority, so the desktop stays responsive;
- when the core ends, even by crashing, Windows ends every process it started: no
  FFmpeg or Whisper process is ever left running.

Elsewhere ``confine`` returns None and nothing is limited.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from fvs.logs import get_logger

log = get_logger("fvs.limits")

_EXTENDED_LIMIT_INFORMATION = 9
_CPU_RATE_CONTROL_INFORMATION = 15
_LIMIT_PRIORITY_CLASS = 0x20
_LIMIT_JOB_MEMORY = 0x200
_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_CPU_RATE_ENABLE = 0x1
_CPU_RATE_HARD_CAP = 0x4
_BELOW_NORMAL_PRIORITY_CLASS = 0x4000
GB = 1024 ** 3


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _BasicLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimits),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _CpuRate(ctypes.Structure):
    _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]


def _kernel32() -> Any:
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD]
    k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            wintypes.DWORD, ctypes.c_void_p]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.GetCurrentProcess.restype = wintypes.HANDLE
    return k


@dataclass
class Limits:
    """The job object holding the core and everything it starts."""

    handle: int
    kernel32: Any

    def apply(self, cpu_percent: int, memory_gb: int) -> None:
        """Set the caps; callable again at any time (a settings change)."""
        memory_gb = fit_memory_gb(memory_gb, installed_memory_gb())
        ext = _ExtendedLimits()
        ext.BasicLimitInformation.LimitFlags = (
            _LIMIT_KILL_ON_JOB_CLOSE | _LIMIT_PRIORITY_CLASS | _LIMIT_JOB_MEMORY)
        ext.BasicLimitInformation.PriorityClass = _BELOW_NORMAL_PRIORITY_CLASS
        ext.JobMemoryLimit = memory_gb * GB
        self._set(_EXTENDED_LIMIT_INFORMATION, ext)
        rate = _CpuRate()
        if cpu_percent < 100:
            rate.ControlFlags = _CPU_RATE_ENABLE | _CPU_RATE_HARD_CAP
            rate.CpuRate = cpu_percent * 100  # in hundredths of a percent
        self._set(_CPU_RATE_CONTROL_INFORMATION, rate)

    def peak_memory_gb(self) -> float:
        ext = _ExtendedLimits()
        if not self.kernel32.QueryInformationJobObject(
                self.handle, _EXTENDED_LIMIT_INFORMATION, ctypes.byref(ext),
                ctypes.sizeof(ext), None):
            return 0.0
        return round(ext.PeakJobMemoryUsed / GB, 2)

    def _set(self, kind: int, info: ctypes.Structure) -> None:
        if not self.kernel32.SetInformationJobObject(self.handle, kind, ctypes.byref(info),
                                                     ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                *((name, ctypes.c_ulonglong) for name in (
                    "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                    "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual"))]


def installed_memory_gb() -> float | None:
    """The computer's RAM, or None where it cannot be read."""
    if sys.platform != "win32":
        return None
    status = _MemoryStatus(dwLength=ctypes.sizeof(_MemoryStatus))
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.ullTotalPhys / GB


def fit_memory_gb(wanted_gb: int, installed_gb: float | None) -> int:
    """The memory cap to apply: never more than half the computer's RAM (and at least
    2 GB), so the default of 8 GB does not hand a small laptop's whole memory to FVS."""
    if installed_gb is None:
        return wanted_gb
    return max(2, min(wanted_gb, int(installed_gb // 2)))


def confine(cpu_percent: int, memory_gb: int) -> Limits | None:
    """Put this process (and so all its future children) under the caps."""
    if sys.platform != "win32":
        return None
    try:
        k = _kernel32()
        handle = k.CreateJobObjectW(None, None)
        if not handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        limits = Limits(handle, k)
        limits.apply(cpu_percent, memory_gb)
        if not k.AssignProcessToJobObject(handle, k.GetCurrentProcess()):
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
    except OSError as exc:
        log.warning("limits_unavailable", error=str(exc))
        return None
    log.info("limits_set", cpu_percent=cpu_percent, memory_gb=memory_gb)
    return limits
