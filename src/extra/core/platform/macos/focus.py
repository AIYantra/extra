"""
Project Extra — macOS Window Focus & NSWorkspace Management
Enumerates top-level macOS application windows via CGWindowListCopyWindowInfo and
forces foreground activation using NSRunningApplication, AXUIElement, and AppleScript.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple, Union

from extra.core.platform.base import AbstractFocusManager, WindowInfo

try:
    import Quartz.CoreGraphics as CG
    from AppKit import (
        NSApplicationActivateIgnoringOtherApps,
        NSRunningApplication,
        NSWorkspace,
    )
except ImportError:
    CG = None
    NSWorkspace = None
    NSRunningApplication = None
    NSApplicationActivateIgnoringOtherApps = 2

try:
    import ApplicationServices as AX
except ImportError:
    AX = None


def list_windows(visible_only: bool = True) -> List[WindowInfo]:
    """Enumerates top-level application windows on macOS."""
    if CG is None:
        return []

    opts = CG.kCGWindowListOptionOnScreenOnly if visible_only else CG.kCGWindowListOptionAll
    opts |= CG.kCGWindowListExcludeDesktopElements
    window_list = CG.CGWindowListCopyWindowInfo(opts, CG.kCGNullWindowID)
    if not window_list:
        return []

    results: List[WindowInfo] = []
    for win in window_list:
        layer = win.get("kCGWindowLayer", 0)
        # Standard user app windows live on layer 0
        if layer != 0:
            continue

        hwnd = int(win.get("kCGWindowNumber", 0))
        title = str(win.get("kCGWindowName") or "").strip()
        owner = str(win.get("kCGWindowOwnerName") or "").strip()
        pid = int(win.get("kCGWindowOwnerPID", 0))
        bounds = win.get("kCGWindowBounds", {})
        is_onscreen = bool(win.get("kCGWindowIsOnscreen", True))

        x = int(bounds.get("X", 0))
        y = int(bounds.get("Y", 0))
        w = int(bounds.get("Width", 0))
        h = int(bounds.get("Height", 0))

        if visible_only and (w <= 10 or h <= 10 or not is_onscreen):
            continue

        display_title = title if title else owner
        results.append(
            WindowInfo(
                hwnd=hwnd,
                title=display_title,
                class_name="NSWindow",
                process_id=pid,
                process_name=owner,
                rect=(x, y, x + w, y + h),
                is_visible=is_onscreen,
                is_minimized=not is_onscreen,
            )
        )

    return results


_RUNLOOP_PUMP_MIN_INTERVAL_SEC = 0.25
_last_runloop_pump = 0.0


def _pump_runloop(force: bool = False) -> None:
    """Lets CoreFoundation deliver pending events so NSWorkspace reports the current frontmost app.

    Headless callers (MCP stdio servers) have no running run loop, so the cached value can go stale.
    The pump is non-blocking (0 s timeout, return after one source) and rate-limited, so hot paths
    such as batch evaluation do not pay for it on every call.
    """
    global _last_runloop_pump
    now = time.monotonic()
    if not force and now - _last_runloop_pump < _RUNLOOP_PUMP_MIN_INTERVAL_SEC:
        return
    _last_runloop_pump = now
    try:
        from CoreFoundation import CFRunLoopRunInMode, kCFRunLoopDefaultMode

        CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.0, True)
    except Exception:
        pass


def get_foreground_window() -> Optional[WindowInfo]:
    """Returns the frontmost application window on macOS.

    NSWorkspace's frontmost app can be stale without a run loop, so it is cross-checked
    against the WindowServer z-order (the top normal window is the ground truth).
    """
    if NSWorkspace is None:
        return None
    _pump_runloop()
    try:
        active_app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if not active_app:
            return None
        pid = int(active_app.processIdentifier())
    except Exception:
        return None
    windows = list_windows(visible_only=True)
    owns_window = any(w.process_id == pid for w in windows)
    if owns_window and windows[0].process_id != pid and windows[0].process_id > 0:
        # The reported app has windows but another app's window is on top: NSWorkspace is stale.
        # (An app with no windows, e.g. Finder showing only the desktop, is never overridden.)
        return windows[0]
    for win in windows:
        if win.process_id == pid:
            return win
    # If no window on layer 0 is visible yet, return basic window info
    app_name = str(active_app.localizedName() or "Unknown")
    return WindowInfo(
        hwnd=0,
        title=app_name,
        class_name="NSApplication",
        process_id=pid,
        process_name=app_name,
        rect=(0, 0, 0, 0),
        is_visible=True,
        is_minimized=False,
    )


def get_window_info(hwnd: int) -> Optional[WindowInfo]:
    """Retrieves detailed WindowInfo for a specific window ID (hwnd)."""
    windows = list_windows(visible_only=False)
    for win in windows:
        if win.hwnd == hwnd:
            return win
    return None


def find_window_by_title(
    query: str, exact: bool = False, visible_only: bool = True, timeout: float = 0.0
) -> Optional[WindowInfo]:
    """Finds the first window matching query in title or process name, optionally polling up to timeout seconds."""
    deadline = time.perf_counter() + max(0.0, timeout)
    q = query.strip().lower()

    while True:
        for win in list_windows(visible_only=visible_only):
            title = win.title.lower()
            proc = win.process_name.lower()
            if exact:
                if title == q or proc == q:
                    return win
            else:
                if q in title or q in proc:
                    return win

        if time.perf_counter() >= deadline:
            break
        time.sleep(0.1)

    return None


def find_windows_by_process(process_name: str, visible_only: bool = True) -> List[WindowInfo]:
    """Finds all windows belonging to an owner app name."""
    p = process_name.lower().removesuffix(".app")
    results: List[WindowInfo] = []
    for w in list_windows(visible_only=visible_only):
        w_proc = w.process_name.lower().removesuffix(".app")
        if w_proc == p or p in w_proc:
            results.append(w)
    return results


def force_activate_window(hwnd: int) -> bool:
    """
    Activates the application owning the given window number with high-priority focus.
    Uses NSRunningApplication activateWithOptions, with AXUIElement window raise
    and AppleScript activation fallback.
    """
    win = get_window_info(hwnd)
    if not win:
        return False

    success = False

    # 1. Primary: NSRunningApplication
    if NSRunningApplication is not None and win.process_id > 0:
        try:
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(win.process_id)
            if app:
                success = bool(app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps))
        except Exception:
            success = False

    # 2. Secondary: Raise specific window via Accessibility API if available
    if AX is not None and win.process_id > 0:
        try:
            app_elem = AX.AXUIElementCreateApplication(win.process_id)
            err, windows = AX.AXUIElementCopyAttributeValue(app_elem, "AXWindows", None)
            if err == 0 and windows:
                w = _match_ax_window(windows, win)
                if w is not None:
                    AX.AXUIElementPerformAction(w, "AXRaise")
                    AX.AXUIElementSetAttributeValue(w, "AXMain", True)
                    success = True
        except Exception:
            pass

    # 3. Verify: NSRunningApplication reports True even when macOS 15 ignores the
    # cooperative activation request, so trust only the actual frontmost app.
    def _is_front() -> bool:
        deadline = time.perf_counter() + 0.4
        while True:
            _pump_runloop(force=True)
            fg = get_foreground_window()
            if fg is not None and fg.process_id == win.process_id:
                return True
            if time.perf_counter() >= deadline:
                return False
            time.sleep(0.05)

    if success and _is_front():
        return True

    # 4. Fallback: AppleScript activation, preferring the bundle identifier (unambiguous) over the name.
    script = ""
    try:
        app = (
            NSRunningApplication.runningApplicationWithProcessIdentifier_(win.process_id)
            if NSRunningApplication
            else None
        )
        bundle_id = str(app.bundleIdentifier() or "").strip() if app else ""
    except Exception:
        bundle_id = ""
    if bundle_id and re.fullmatch(r"[A-Za-z0-9._-]+", bundle_id):
        # Bundle ids come from the target app's Info.plist, so only a strict charset is interpolated.
        script = f'tell application id "{bundle_id}" to activate'
    elif win.process_name:
        safe_name = win.process_name.replace("\\", "\\\\").replace('"', '\\"')
        script = f'tell application "{safe_name}" to activate'
    if script:
        try:
            subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=1.5)
        except Exception:
            pass
    return _is_front()


def get_work_area(monitor_index: int = 0) -> Tuple[int, int, int, int]:
    """Returns the usable work area (left, top, right, bottom) in points, top-left origin.

    Uses NSScreen.visibleFrame(), which already excludes the menu bar and Dock.
    """
    try:
        from AppKit import NSScreen

        screens = list(NSScreen.screens())
        if screens:
            primary_h = float(screens[0].frame().size.height)
            idx = monitor_index if 0 <= monitor_index < len(screens) else 0
            vf = screens[idx].visibleFrame()
            left = int(vf.origin.x)
            top = int(primary_h - (vf.origin.y + vf.size.height))
            return (left, top, left + int(vf.size.width), top + int(vf.size.height))
    except Exception:
        pass
    return (0, 25, 1920, 1055)


def compute_snap_rect(position: str, area: Tuple[int, int, int, int]) -> Optional[Tuple[int, int, int, int]]:
    """Pure geometry: returns (x, y, width, height) for a named snap position inside `area`."""
    left, top, right, bottom = area
    w, h = right - left, bottom - top
    hw, hh = w // 2, h // 2
    t = w // 3
    pos = position.lower().strip()
    table = {
        "left": (left, top, hw, h),
        "right": (left + hw, top, w - hw, h),
        "top": (left, top, w, hh),
        "bottom": (left, top + hh, w, h - hh),
        "maximize": (left, top, w, h),
        "max": (left, top, w, h),
        "fullscreen": (left, top, w, h),
        "full": (left, top, w, h),
        "center": (left + w // 10, top + h // 10, w * 8 // 10, h * 8 // 10),
        "centered": (left + w // 10, top + h // 10, w * 8 // 10, h * 8 // 10),
        "third_left": (left, top, t, h),
        "third_center": (left + t, top, t, h),
        "third_right": (left + 2 * t, top, w - 2 * t, h),
        "top_left": (left, top, hw, hh),
        "top_right": (left + hw, top, w - hw, hh),
        "bottom_left": (left, top + hh, hw, h - hh),
        "bottom_right": (left + hw, top + hh, w - hw, h - hh),
    }
    return table.get(pos)


def _ax_rect(ax_win: Any) -> Optional[Tuple[float, float, float, float]]:
    """Returns (x, y, w, h) in points for an AX window element, or None."""
    try:
        e1, pos = AX.AXUIElementCopyAttributeValue(ax_win, "AXPosition", None)
        e2, size = AX.AXUIElementCopyAttributeValue(ax_win, "AXSize", None)
        if e1 != 0 or e2 != 0:
            return None
        ok_p, pt = AX.AXValueGetValue(pos, AX.kAXValueCGPointType, None)
        ok_s, sz = AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)
        if ok_p and ok_s:
            return float(pt.x), float(pt.y), float(sz.width), float(sz.height)
    except Exception:
        pass
    return None


def _match_ax_window(ax_windows: Any, win: WindowInfo) -> Optional[Any]:
    """Picks the AX window that corresponds to `win`: by title, then by frame, else only if unambiguous."""
    candidates = list(ax_windows)
    if win.title:
        for cand in candidates:
            e, title = AX.AXUIElementCopyAttributeValue(cand, "AXTitle", None)
            if e == 0 and str(title or "") == win.title:
                return cand
    left, top, right, bottom = win.rect
    for cand in candidates:
        rect = _ax_rect(cand)
        if rect and abs(rect[0] - left) <= 3 and abs(rect[1] - top) <= 3:
            if abs(rect[2] - (right - left)) <= 3 and abs(rect[3] - (bottom - top)) <= 3:
                return cand
    return candidates[0] if len(candidates) == 1 else None


def _ax_set_frame(win: WindowInfo, rect: Tuple[int, int, int, int]) -> bool:
    """Moves and resizes the AX window matching `win` using AXPosition / AXSize."""
    if AX is None or CG is None or win.process_id <= 0:
        return False
    x, y, w, h = rect
    app_elem = AX.AXUIElementCreateApplication(win.process_id)
    err, ax_windows = AX.AXUIElementCopyAttributeValue(app_elem, "AXWindows", None)
    if err != 0 or not ax_windows:
        return False
    target = _match_ax_window(ax_windows, win)
    if target is None:
        return False
    pos_val = AX.AXValueCreate(AX.kAXValueCGPointType, CG.CGPoint(x, y))
    size_val = AX.AXValueCreate(AX.kAXValueCGSizeType, CG.CGSize(w, h))
    # Size, position, size again: some apps clamp size against the old origin.
    ok = AX.AXUIElementSetAttributeValue(target, "AXSize", size_val) == 0
    ok = AX.AXUIElementSetAttributeValue(target, "AXPosition", pos_val) == 0 and ok
    AX.AXUIElementSetAttributeValue(target, "AXSize", size_val)
    return ok


def snap_window(hwnd: int, position: str = "left", monitor_index: int = 0) -> bool:
    """Snaps a window to a named screen region via the Accessibility API."""
    win = get_window_info(hwnd)
    if win is None:
        return False
    rect = compute_snap_rect(position, get_work_area(monitor_index))
    if rect is None:
        return False
    try:
        return _ax_set_frame(win, rect)
    except Exception:
        return False


_SNAP_LAYOUT_SLOTS = {
    "side_by_side": [("left", "left"), ("right", "right")],
    "split_horizontal": [("left", "left"), ("right", "right")],
    "split": [("left", "left"), ("right", "right")],
    "top_bottom": [("top", "left"), ("bottom", "right")],
    "split_vertical": [("top", "left"), ("bottom", "right")],
    "thirds": [("third_left", "left"), ("third_center", "center"), ("third_right", "right")],
    "side_by_side_3": [("third_left", "left"), ("third_center", "center"), ("third_right", "right")],
    "three_columns": [("third_left", "left"), ("third_center", "center"), ("third_right", "right")],
    "split_3": [("third_left", "left"), ("third_center", "center"), ("third_right", "right")],
}


def snap_layout(
    layout: str = "side_by_side",
    left_window: Optional[Union[str, int]] = None,
    right_window: Optional[Union[str, int]] = None,
    window: Optional[Union[str, int]] = None,
    center_window: Optional[Union[str, int]] = None,
    windows: Optional[List[Union[str, int]]] = None,
    monitor_index: int = 0,
) -> Dict[str, Any]:
    """Arranges windows into half, third, grid, center or maximize layouts (same contract as Windows)."""

    def _resolve(target: Optional[Union[str, int]]) -> Optional[int]:
        if target is None:
            return None
        if isinstance(target, int):
            return target if get_window_info(target) else None
        found = find_window_by_title(str(target), timeout=2.0)
        return found.hwnd if found else None

    layout_norm = layout.lower().strip()
    if windows:
        if len(windows) == 3 and layout_norm in ("side_by_side", "thirds", "three_columns", "side_by_side_3"):
            layout_norm = "thirds"
            left_window, center_window, right_window = windows[0], windows[1], windows[2]
        elif len(windows) == 2:
            left_window, right_window = windows[0], windows[1]
        elif len(windows) >= 4:
            layout_norm = "grid"

    # Build (label, target, position) assignments.
    assignments: List[Tuple[str, Optional[Union[str, int]], str]] = []
    main = window if window is not None else left_window
    if layout_norm in ("maximize", "max", "fullscreen", "full"):
        assignments = [("main", main, "maximize")]
    elif layout_norm in ("center", "centered"):
        assignments = [("main", main, "center")]
    elif layout_norm in ("grid", "quad", "2x2"):
        wl = list(windows) if windows else [left_window, right_window, center_window, window]
        wl += [None] * (4 - len(wl))
        assignments = [
            ("top_left", wl[0], "top_left"),
            ("top_right", wl[1], "top_right"),
            ("bottom_left", wl[2], "bottom_left"),
            ("bottom_right", wl[3], "bottom_right"),
        ]
    elif layout_norm in _SNAP_LAYOUT_SLOTS:
        by_slot = {"left": left_window, "center": center_window, "right": right_window}
        assignments = [(slot, by_slot[slot], pos) for pos, slot in _SNAP_LAYOUT_SLOTS[layout_norm]]
    else:
        assignments = [("main", main, layout_norm)]

    results: Dict[str, Any] = {}
    missing: List[str] = []
    for label, target, pos in assignments:
        if target is None:
            continue
        hwnd = _resolve(target)
        if hwnd is None:
            missing.append(f"{label} '{target}'")
            continue
        results[label] = {
            "target": target,
            "hwnd": hwnd,
            "success": snap_window(hwnd, pos, monitor_index),
        }

    success = not missing and bool(results) and all(r["success"] for r in results.values())
    resp: Dict[str, Any] = {"success": success, "layout": layout, "results": results}
    if missing:
        resp["error"] = "Could not find: " + ", ".join(missing)
        try:
            resp["available_windows"] = [w.title for w in list_windows(visible_only=True) if w.title.strip()]
        except Exception:
            resp["available_windows"] = []
    elif not results:
        resp["error"] = "No window targets were provided for this layout."
    elif not success:
        resp["error"] = (
            "Accessibility API refused the move. Grant Accessibility permission to the host terminal/app."
        )
    return resp


def get_window_executable_path(hwnd: int) -> Optional[str]:
    """Retrieves the full executable file path for the process hosting the window handle."""
    windows = list_windows(visible_only=False)
    for win in windows:
        if win.hwnd == hwnd and win.process_id:
            try:
                import psutil

                proc = psutil.Process(win.process_id)
                exe = proc.exe()
                if exe and os.path.exists(exe):
                    return exe
            except Exception:
                pass
    return None


class MacFocusManager(AbstractFocusManager):
    """macOS implementation of the AbstractFocusManager interface."""

    def get_window_executable_path(self, hwnd: int) -> Optional[str]:
        return get_window_executable_path(hwnd)

    def get_window_info(self, hwnd: int) -> Optional[WindowInfo]:
        return get_window_info(hwnd)

    def get_foreground_window(self) -> Optional[WindowInfo]:
        return get_foreground_window()

    def list_windows(self, visible_only: bool = True) -> List[WindowInfo]:
        return list_windows(visible_only=visible_only)

    def find_window_by_title(
        self, query: str, exact: bool = False, visible_only: bool = True, timeout: float = 0.0
    ) -> Optional[WindowInfo]:
        return find_window_by_title(query, exact, visible_only, timeout=timeout)

    def find_windows_by_process(self, process_name: str, visible_only: bool = True) -> List[WindowInfo]:
        return find_windows_by_process(process_name, visible_only)

    def force_activate_window(self, hwnd: int) -> bool:
        return force_activate_window(hwnd)

    def snap_window(self, hwnd: int, position: str = "left", monitor_index: int = 0) -> bool:
        return snap_window(hwnd, position, monitor_index)

    def snap_layout(
        self,
        layout: str = "side_by_side",
        left_window: Optional[Union[str, int]] = None,
        right_window: Optional[Union[str, int]] = None,
        window: Optional[Union[str, int]] = None,
        center_window: Optional[Union[str, int]] = None,
        windows: Optional[List[Union[str, int]]] = None,
        monitor_index: int = 0,
    ) -> Dict[str, Any]:
        return snap_layout(
            layout=layout,
            left_window=left_window,
            right_window=right_window,
            window=window,
            center_window=center_window,
            windows=windows,
            monitor_index=monitor_index,
        )
