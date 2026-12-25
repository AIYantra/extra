"""
Project Extra — Win32 Geometry & Multi-Monitor DPI Normalization Engine
Hardware-level physical pixel coordinates, PerMonitorV2 awareness,
and normalized [0, 1000] bounding-box mathematics for Windows 10/11.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Any, Dict, List, Optional, Tuple, Union

from extra.core.platform.base import (
    AbstractGeometry,
    MonitorInfo,
    get_bbox_center,  # noqa: F401 (re-exported by windows/__init__.py)
)

# Win32 DPI Awareness Context Constants
DPI_AWARENESS_CONTEXT_UNAWARE = ctypes.c_void_p(-1)
DPI_AWARENESS_CONTEXT_SYSTEM_AWARE = ctypes.c_void_p(-2)
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE = ctypes.c_void_p(-3)
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

# Monitor Metrics Constants
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
MONITORINFOF_PRIMARY = 0x00000001
MDT_EFFECTIVE_DPI = 0

# Desktop Security Access Mask
DESKTOP_ALL = 0x01FF

if sys.platform == "win32":
    user32 = getattr(ctypes, "windll", None).user32 if hasattr(ctypes, "windll") else None
    shcore = getattr(getattr(ctypes, "windll", None), "shcore", None) if hasattr(ctypes, "windll") else None
    kernel32 = getattr(ctypes, "windll", None).kernel32 if hasattr(ctypes, "windll") else None
else:
    user32 = None
    shcore = None
    kernel32 = None


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class POINT(ctypes.Structure):
    _fields_ = [
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
    ]


# Monitor enumeration callback type
if sys.platform == "win32" and hasattr(ctypes, "WINFUNCTYPE"):
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(RECT),
        wintypes.LPARAM,
    )
else:
    MONITORENUMPROC = ctypes.CFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(RECT),
        wintypes.LPARAM,
    )


_dpi_initialized = False


def ensure_dpi_aware() -> bool:
    """
    Enforces Windows 10/11 PerMonitorV2 DPI awareness for the current process.
    Guarantees all Win32 coordinate queries and mouse inputs target exact
    physical display hardware pixels without virtualization distortion.
    """
    global _dpi_initialized
    if _dpi_initialized:
        return True

    # 1. Try Windows 10 (1703+) PerMonitorAwareV2 via user32
    if hasattr(user32, "SetProcessDpiAwarenessContext"):
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        try:
            if user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
                _dpi_initialized = True
                return True
        except Exception:
            pass

    # 2. Try Windows 8.1+ PROCESS_PER_MONITOR_DPI_AWARE (2) via shcore
    if shcore and hasattr(shcore, "SetProcessDpiAwareness"):
        try:
            shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
            shcore.SetProcessDpiAwareness.restype = getattr(ctypes, "HRESULT", ctypes.c_long)
            res = shcore.SetProcessDpiAwareness(2)
            if res == 0:  # S_OK
                _dpi_initialized = True
                return True
        except Exception:
            pass

    # 3. Fallback to legacy Vista/7 SetProcessDPIAware via user32
    if hasattr(user32, "SetProcessDPIAware"):
        user32.SetProcessDPIAware.restype = wintypes.BOOL
        try:
            if user32.SetProcessDPIAware():
                _dpi_initialized = True
                return True
        except Exception:
            pass

    _dpi_initialized = True
    return False


_DESKTOP_HANDLE_CACHE: Dict[str, int] = {}
_DESKTOP_CACHE_LOCK = threading.Lock()


def _wts_session_id_for_current_process() -> Optional[int]:
    """Returns current Win32 process WTS session ID or None if unavailable."""
    if kernel32 is None or not hasattr(kernel32, "ProcessIdToSessionId"):
        return None
    try:
        my_session = wintypes.DWORD()
        my_pid = kernel32.GetCurrentProcessId()
        if kernel32.ProcessIdToSessionId(my_pid, ctypes.byref(my_session)):
            return int(my_session.value)
    except Exception:
        pass
    return None


def is_current_session_active_console() -> bool:
    """
    Verifies that the current process belongs to the active console session.
    """
    if not hasattr(kernel32, "WTSGetActiveConsoleSessionId") or not hasattr(kernel32, "ProcessIdToSessionId"):
        return True
    try:
        active_session = int(kernel32.WTSGetActiveConsoleSessionId())
        if active_session == 0xFFFFFFFF:
            return True
        my_sid = _wts_session_id_for_current_process()
        if my_sid is None:
            return True
        return my_sid == active_session
    except Exception:
        return True


def _get_desktop_name(h_desk: Any) -> str:
    """Queries Win32 desktop object name via UOI_NAME (index 2)."""
    if not h_desk or user32 is None:
        return ""
    try:
        user32.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE,
            wintypes.INT,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        if user32.GetUserObjectInformationW(h_desk, 2, buf, 512, ctypes.byref(needed)):
            return str(buf.value or "")
    except Exception:
        pass
    return ""


def attach_input_desktop(prefer_virtual: bool = False) -> bool:
    """
    Attaches the current calling thread to the active interactive input desktop.
    """
    # Cross-session isolation check: prevent attaching to desktop from non-interactive sessions
    if not is_current_session_active_console():
        return False

    try:
        user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
        user32.SetThreadDesktop.restype = wintypes.BOOL
        user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user32.GetThreadDesktop.restype = wintypes.HANDLE
        user32.CloseDesktop.argtypes = [wintypes.HANDLE]
        user32.CloseDesktop.restype = wintypes.BOOL

        curDesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        cur_name = _get_desktop_name(curDesk)
        hDesk = user32.OpenInputDesktop(0, False, DESKTOP_ALL)
        if not hDesk:
            return False

        inp_name = _get_desktop_name(hDesk)
        if cur_name and inp_name and cur_name == inp_name:
            user32.CloseDesktop(hDesk)
            return True

        # Keep one live desktop handle per distinct desktop name so SetThreadDesktop
        # never retains a closed/reused handle slot while avoiding handle leaks across calls.
        target_handle: Optional[int] = None
        close_new = False
        if inp_name:
            with _DESKTOP_CACHE_LOCK:
                cached = _DESKTOP_HANDLE_CACHE.get(inp_name)
                if cached and _get_desktop_name(cached) == inp_name:
                    target_handle = cached
                    close_new = True
                else:
                    _DESKTOP_HANDLE_CACHE[inp_name] = int(hDesk)
                    target_handle = int(hDesk)
        else:
            target_handle = int(hDesk)

        res = bool(user32.SetThreadDesktop(target_handle))
        if close_new:
            user32.CloseDesktop(hDesk)
        elif not res and inp_name:
            with _DESKTOP_CACHE_LOCK:
                if _DESKTOP_HANDLE_CACHE.get(inp_name) == int(hDesk):
                    _DESKTOP_HANDLE_CACHE.pop(inp_name, None)
            user32.CloseDesktop(hDesk)
        return res
    except Exception:
        pass
    return False


# WTS session connect state (WTS_CONNECTSTATE_CLASS) and info class index
WTS_CURRENT_SERVER_HANDLE = 0
WTS_INFO_CONNECT_STATE = 8  # WTSConnectState
WTS_DISCONNECTED = 4
DESKTOP_READOBJECTS = 0x0001
# System input desktops that never show the user's session: the secure desktop (sign-in,
# lock screen, Administrator prompt), the screen saver and the disconnected-session screen.
_NON_INTERACTIVE_DESKTOP_NAMES = frozenset({"winlogon", "screen-saver", "disconnect"})


def _wts_connect_state(session_id: int) -> Optional[int]:
    """Returns the WTS connect state of a session (WTSActive=0 ... WTSDisconnected=4), or None."""
    windll = getattr(ctypes, "windll", None)
    wtsapi32 = getattr(windll, "wtsapi32", None) if windll is not None else None
    if wtsapi32 is None:
        return None
    try:
        wtsapi32.WTSQuerySessionInformationW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.DWORD),
        ]
        wtsapi32.WTSQuerySessionInformationW.restype = wintypes.BOOL
        wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        wtsapi32.WTSFreeMemory.restype = None
        buf = ctypes.c_void_p()
        returned = wintypes.DWORD(0)
        ok = wtsapi32.WTSQuerySessionInformationW(
            WTS_CURRENT_SERVER_HANDLE,
            int(session_id),
            WTS_INFO_CONNECT_STATE,
            ctypes.byref(buf),
            ctypes.byref(returned),
        )
        if not ok or not buf.value:
            return None
        try:
            if returned.value < ctypes.sizeof(ctypes.c_int):
                return None
            return int(ctypes.cast(buf, ctypes.POINTER(ctypes.c_int)).contents.value)
        finally:
            wtsapi32.WTSFreeMemory(buf)
    except Exception:
        return None


def _input_desktop_name() -> Optional[str]:
    """
    Name of the current input desktop ('Default' normally).

    Returns '' only when OpenInputDesktop returns NULL (the input desktop can't be opened,
    as on the secure desktop), and None when the state is unknown: the APIs are unavailable,
    a call raised, or the desktop opened but its name couldn't be read.
    """
    if user32 is None or not hasattr(user32, "OpenInputDesktop"):
        return None
    try:
        user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        user32.CloseDesktop.argtypes = [wintypes.HANDLE]
        user32.CloseDesktop.restype = wintypes.BOOL
        h_desk = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
        if not h_desk:
            return ""
        try:
            name = _get_desktop_name(h_desk)
        finally:
            user32.CloseDesktop(h_desk)
        # _get_desktop_name returns '' when the name query fails; the desktop did open, so that's unknown.
        return name or None
    except Exception:
        return None


def get_interactive_desktop_state() -> Dict[str, Any]:
    """
    Cheap check that this session has an interactive input desktop to capture and control.

    Returns ``{"interactive": bool, "reason": None | "session_disconnected" |
    "locked_or_secure_desktop", "session_id": int | None, "input_desktop": str | None}``.
    Reports a locked or secure desktop only when the input desktop can't be opened or is a
    known system desktop (Winlogon, Screen-saver, Disconnect). Fails open
    (``interactive=True``) whenever the state is unknown, including when the APIs are
    unavailable or the input desktop opened but its name couldn't be read.
    """
    state: Dict[str, Any] = {
        "interactive": True,
        "reason": None,
        "session_id": None,
        "input_desktop": None,
    }
    if sys.platform != "win32":
        return state
    session_id = _wts_session_id_for_current_process()
    state["session_id"] = session_id
    if session_id is not None and _wts_connect_state(session_id) == WTS_DISCONNECTED:
        state.update(interactive=False, reason="session_disconnected")
        return state
    desk_name = _input_desktop_name()
    state["input_desktop"] = desk_name
    if desk_name == "" or (desk_name is not None and desk_name.lower() in _NON_INTERACTIVE_DESKTOP_NAMES):
        # '' = OpenInputDesktop returned NULL (secure desktop); otherwise a known system desktop.
        state.update(interactive=False, reason="locked_or_secure_desktop")
    # Anything else ('Default', another named desktop, or None = unknown) fails open.
    return state


def get_monitors_info() -> List[MonitorInfo]:
    """
    Discovers all physical monitors with their bounding coordinates,
    primary status, and exact DPI scaling factors.
    """
    ensure_dpi_aware()
    monitors: List[MonitorInfo] = []

    def _enum_proc(hMonitor: int, hdc: int, lprcMonitor: Any, dwData: int) -> int:
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hMonitor, ctypes.byref(info)):
            left = int(info.rcMonitor.left)
            top = int(info.rcMonitor.top)
            right = int(info.rcMonitor.right)
            bottom = int(info.rcMonitor.bottom)
            width = right - left
            height = bottom - top
            is_primary = bool(info.dwFlags & MONITORINFOF_PRIMARY)
            device_name = str(info.szDevice)

            # Query per-monitor DPI if supported
            dpi_x = 96
            dpi_y = 96
            if shcore and hasattr(shcore, "GetDpiForMonitor"):
                try:
                    dpi_x_val = wintypes.UINT()
                    dpi_y_val = wintypes.UINT()
                    shcore.GetDpiForMonitor.argtypes = [
                        wintypes.HMONITOR,
                        ctypes.c_int,
                        ctypes.POINTER(wintypes.UINT),
                        ctypes.POINTER(wintypes.UINT),
                    ]
                    shcore.GetDpiForMonitor.restype = getattr(ctypes, "HRESULT", ctypes.c_long)
                    if (
                        shcore.GetDpiForMonitor(
                            hMonitor, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x_val), ctypes.byref(dpi_y_val)
                        )
                        == 0
                    ):
                        dpi_x = int(dpi_x_val.value)
                        dpi_y = int(dpi_y_val.value)
                except Exception:
                    pass

            scale_factor = round(dpi_x / 96.0, 2)
            monitors.append(
                MonitorInfo(
                    index=len(monitors),
                    left=left,
                    top=top,
                    right=right,
                    bottom=bottom,
                    width=width,
                    height=height,
                    is_primary=is_primary,
                    device_name=device_name,
                    dpi_x=dpi_x,
                    dpi_y=dpi_y,
                    scale_factor=scale_factor,
                )
            )
        return 1

    proc = MONITORENUMPROC(_enum_proc)
    user32.EnumDisplayMonitors(None, None, proc, 0)

    # Sort so that primary monitor is always index 0
    monitors.sort(key=lambda m: (not m.is_primary, m.left, m.top))
    # Re-index
    return [
        MonitorInfo(
            index=idx,
            left=m.left,
            top=m.top,
            right=m.right,
            bottom=m.bottom,
            width=m.width,
            height=m.height,
            is_primary=m.is_primary,
            device_name=m.device_name,
            dpi_x=m.dpi_x,
            dpi_y=m.dpi_y,
            scale_factor=m.scale_factor,
        )
        for idx, m in enumerate(monitors)
    ]


def get_virtual_screen_bounds() -> Tuple[int, int, int, int]:
    """
    Returns the bounding rectangle encompassing all connected monitors:
    (left, top, width, height).
    """
    ensure_dpi_aware()
    left = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    top = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    width = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    height = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    return (left, top, width, height)


def get_primary_monitor() -> MonitorInfo:
    """Returns the primary monitor's information."""
    monitors = get_monitors_info()
    for m in monitors:
        if m.is_primary:
            return m
    if monitors:
        return monitors[0]
    # Fallback to virtual screen if no monitors enumerated
    vx, vy, vw, vh = get_virtual_screen_bounds()
    return MonitorInfo(
        index=0,
        left=vx,
        top=vy,
        right=vx + vw,
        bottom=vy + vh,
        width=vw,
        height=vh,
        is_primary=True,
        device_name="Default",
        dpi_x=96,
        dpi_y=96,
        scale_factor=1.0,
    )


def normalize_coordinates(phys_x: int, phys_y: int, monitor_index: int = 0) -> Tuple[int, int]:
    """
    Converts physical hardware screen pixel coordinates into normalized [0, 1000] scale.
    Standardized for vision models (Sonnet, GPT-4o, frontier vision models).
    """
    monitors = get_monitors_info()
    target_mon = monitors[monitor_index] if 0 <= monitor_index < len(monitors) else get_primary_monitor()

    rel_x = phys_x - target_mon.left
    rel_y = phys_y - target_mon.top

    norm_x = int(round((rel_x / max(1, target_mon.width)) * 1000))
    norm_y = int(round((rel_y / max(1, target_mon.height)) * 1000))

    return (max(0, min(1000, norm_x)), max(0, min(1000, norm_y)))


def denormalize_coordinates(
    norm_x: int | float, norm_y: int | float, monitor_index: int = 0
) -> Tuple[int, int]:
    """
    Converts model-predicted normalized [0, 1000] (or [0.0, 1.0]) coordinates
    back to exact physical display pixels.
    """
    monitors = get_monitors_info()
    target_mon = monitors[monitor_index] if 0 <= monitor_index < len(monitors) else get_primary_monitor()

    # Support both [0.0, 1.0] and [0, 1000] scales
    scale = 1000.0 if (norm_x > 1.0 or norm_y > 1.0) else 1.0

    factor_x = float(norm_x) / scale
    factor_y = float(norm_y) / scale

    phys_x = int(round(target_mon.left + (factor_x * target_mon.width)))
    phys_y = int(round(target_mon.top + (factor_y * target_mon.height)))

    return clamp_coordinates(phys_x, phys_y, monitor_index)


def normalize_bbox(rect: Tuple[int, int, int, int], monitor_index: int = 0) -> Tuple[int, int, int, int]:
    """
    Converts physical pixel bounding box (left, top, right, bottom)
    to normalized [0, 1000] bounding box (x1, y1, x2, y2).
    """
    left, top, right, bottom = rect
    x1, y1 = normalize_coordinates(left, top, monitor_index)
    x2, y2 = normalize_coordinates(right, bottom, monitor_index)
    return (x1, y1, x2, y2)


def denormalize_bbox(
    bbox: Tuple[int | float, int | float, int | float, int | float],
    monitor_index: int = 0,
) -> Tuple[int, int, int, int]:
    """
    Converts normalized bounding box (x1, y1, x2, y2)
    back to physical pixel bounding box (left, top, right, bottom).
    """
    x1, y1, x2, y2 = bbox
    left, top = denormalize_coordinates(x1, y1, monitor_index)
    right, bottom = denormalize_coordinates(x2, y2, monitor_index)
    return (left, top, right, bottom)


def clamp_coordinates(phys_x: int, phys_y: int, monitor_index: int = 0) -> Tuple[int, int]:
    """Clamps physical coordinates to ensure they reside strictly within monitor bounds."""
    monitors = get_monitors_info()
    target_mon = monitors[monitor_index] if 0 <= monitor_index < len(monitors) else get_primary_monitor()

    clamped_x = max(target_mon.left, min(target_mon.right - 1, phys_x))
    clamped_y = max(target_mon.top, min(target_mon.bottom - 1, phys_y))
    return (clamped_x, clamped_y)


def get_cursor_position() -> Tuple[int, int]:
    """Returns the current mouse cursor physical coordinates (x, y)."""
    ensure_dpi_aware()
    attach_input_desktop()
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return (int(pt.x), int(pt.y))


class WindowsGeometry(AbstractGeometry):
    """Windows implementation of the AbstractGeometry interface."""

    def ensure_dpi_aware(self) -> bool:
        return ensure_dpi_aware()

    def attach_input_desktop(self) -> bool:
        return attach_input_desktop()

    def get_monitors_info(self) -> List[MonitorInfo]:
        return get_monitors_info()

    def get_primary_monitor(self) -> MonitorInfo:
        return get_primary_monitor()

    def get_virtual_screen_bounds(self) -> Tuple[int, int, int, int]:
        return get_virtual_screen_bounds()

    def get_cursor_position(self) -> Tuple[int, int]:
        return get_cursor_position()

    def normalize_coordinates(self, phys_x: int, phys_y: int, monitor_index: int = 0) -> Tuple[int, int]:
        return normalize_coordinates(phys_x, phys_y, monitor_index)

    def denormalize_coordinates(
        self, norm_x: Union[int, float], norm_y: Union[int, float], monitor_index: int = 0
    ) -> Tuple[int, int]:
        return denormalize_coordinates(norm_x, norm_y, monitor_index)

    def normalize_bbox(
        self, rect: Tuple[int, int, int, int], monitor_index: int = 0
    ) -> Tuple[int, int, int, int]:
        return normalize_bbox(rect, monitor_index)

    def denormalize_bbox(
        self,
        bbox: Tuple[Union[int, float], Union[int, float], Union[int, float], Union[int, float]],
        monitor_index: int = 0,
    ) -> Tuple[int, int, int, int]:
        return denormalize_bbox(bbox, monitor_index)

    def clamp_coordinates(self, phys_x: int, phys_y: int, monitor_index: int = 0) -> Tuple[int, int]:
        return clamp_coordinates(phys_x, phys_y, monitor_index)


# DPI awareness and desktop attachment are initialized lazily by public geometry calls
# so importing `geometry` has no side effects on process/desktop state.
