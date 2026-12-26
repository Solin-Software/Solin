"""Scheduling class of a process that delivers audio and video on a deadline."""

import ctypes
import logging
import sys

_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
_PROCESS_POWER_THROTTLING = 4
_EXECUTION_SPEED = 0x1
_IGNORE_TIMER_RESOLUTION = 0x4


class _PowerThrottling(ctypes.Structure):
    _fields_ = (
        ("version", ctypes.c_uint32),
        ("control_mask", ctypes.c_uint32),
        ("state_mask", ctypes.c_uint32),
    )


def prefer_deadlines() -> None:
    """Keep the current process on time while others compete for the CPU.

    The process has no visible window, so Windows may treat it as background
    work: efficiency cores, reduced clock and coalesced timers. Raising priority
    on Linux and macOS takes privileges, and neither throttles a plain child.
    """
    if sys.platform != "win32":
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    process = kernel.GetCurrentProcess()
    if not kernel.SetPriorityClass(process, _ABOVE_NORMAL_PRIORITY_CLASS):
        logging.warning("Cannot raise process priority: %d", ctypes.get_last_error())
    # A controlled bit with a clear state opts out instead of leaving the choice to the system.
    # Windows 10 rejects the timer bit, so request each policy on its own.
    for policy in (_EXECUTION_SPEED, _IGNORE_TIMER_RESOLUTION):
        state = _PowerThrottling(1, policy, 0)
        if not kernel.SetProcessInformation(
            process, _PROCESS_POWER_THROTTLING, ctypes.byref(state), ctypes.sizeof(state)
        ):
            logging.info("Power throttling policy %d unavailable: %d", policy, ctypes.get_last_error())
