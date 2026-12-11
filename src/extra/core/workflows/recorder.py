"""
Deterministic Record-Once Privacy-Safe Workflow Recorder (`P3.3`, `T5`, `R5`).

Captures native desktop input via zero-LGPL platform hooks (`SetWindowsHookExW`,
`Quartz`, `evdev`) with safe headless fallback, forwarding compact event tuples
over a bounded `queue.Queue` to a background worker thread that resolves OS
accessibility context (`UIA` / `AX` / `AT-SPI`) strictly OFF the hook thread.

Keystrokes inside `is_password=True` fields or `is_sensitive_window(...)` frames
are suppressed before persistence and replaced with `is_secret_placeholder=True`
markers containing zero plaintext characters.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from extra.core.metrics.sanitizer import ZeroPiiSanitizer
from extra.core.platform.base import UIElement, WindowInfo
from extra.core.security.screen_shield import get_privacy_shield_config, is_sensitive_window
from extra.core.workflows.models import WorkflowAnchor, WorkflowStep

logger = logging.getLogger("extra.workflows.recorder")

_DEFAULT_QUEUE_MAXSIZE = 2048
_DOUBLE_CLICK_MAX_GAP_SEC = 0.45
_DOUBLE_CLICK_MAX_DIST_PX = 8
_TYPE_BURST_MAX_GAP_SEC = 2.0
_SCROLL_BURST_MAX_GAP_SEC = 0.6

_SPECIAL_VK_MAP: Dict[int, str] = {
    0x08: "backspace",
    0x09: "tab",
    0x0D: "enter",
    0x1B: "esc",
    0x20: "space",
    0x25: "left",
    0x26: "up",
    0x27: "right",
    0x28: "down",
    0x2E: "delete",
    0x24: "home",
    0x23: "end",
    0x21: "pageup",
    0x22: "pagedown",
}
for _fn in range(1, 13):
    _SPECIAL_VK_MAP[0x6F + _fn] = f"f{_fn}"

_OEM_CHAR_MAP: Dict[int, Tuple[str, str]] = {
    0xBA: (";", ":"),
    0xBB: ("=", "+"),
    0xBC: (",", "<"),
    0xBD: ("-", "_"),
    0xBE: (".", ">"),
    0xBF: ("/", "?"),
    0xC0: ("`", "~"),
    0xDB: ("[", "{"),
    0xDC: ("\\", "|"),
    0xDD: ("]", "}"),
    0xDE: ("'", '"'),
}
_DIGIT_SHIFT_MAP = {
    "0": ")",
    "1": "!",
    "2": "@",
    "3": "#",
    "4": "$",
    "5": "%",
    "6": "^",
    "7": "&",
    "8": "*",
    "9": "(",
}


@dataclass(frozen=True)
class RawInputEvent:
    """Lightweight tuple queued from native OS hooks without calling UIA."""

    kind: str  # "key_down" | "mouse_click" | "mouse_scroll"
    ts: float
    mono: float
    x: int = 0
    y: int = 0
    button: str = "left"
    key_name: str = ""
    char: str = ""
    modifiers: Tuple[str, ...] = ()
    scroll_delta: int = 0


@dataclass
class ResolvedTraceEvent:
    """Worker-enriched, privacy-filtered interaction event ready for compilation."""

    kind: str
    ts: float
    mono: float
    window_title: str = ""
    process_name: str = ""
    hwnd: int = 0
    x: int = 0
    y: int = 0
    button: str = "left"
    key_name: str = ""
    char: str = ""
    modifiers: Tuple[str, ...] = ()
    scroll_delta: int = 0
    anchor: Optional[WorkflowAnchor] = None
    is_secret_placeholder: bool = False
    secret_reason: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ResolvedUIContext:
    """UI context resolved on the background worker thread (never hook thread)."""

    window_title: str = ""
    process_name: str = ""
    hwnd: int = 0
    element: Optional[UIElement] = None
    parent_name: str = ""
    sibling_index: int = -1


def _decode_win32_vk(vk_code: int, shift_down: bool, caps_on: bool) -> Tuple[str, str]:
    """Translates Win32 virtual-key code into `(key_name, printable_char)` without heavy Win32 state."""
    if vk_code in _SPECIAL_VK_MAP:
        name = _SPECIAL_VK_MAP[vk_code]
        return (name, " " if name == "space" else "")
    if 0x30 <= vk_code <= 0x39:
        d = chr(vk_code)
        return (d, _DIGIT_SHIFT_MAP[d] if shift_down else d)
    if 0x41 <= vk_code <= 0x5A:
        ch = chr(vk_code).lower()
        upper = shift_down ^ caps_on
        return (ch, ch.upper() if upper else ch)
    if vk_code in _OEM_CHAR_MAP:
        lo, hi = _OEM_CHAR_MAP[vk_code]
        return (lo, hi if shift_down else lo)
    return (f"vk_{vk_code:02x}", "")


_WIN32_APIS_LOCK = threading.Lock()
_WIN32_APIS: Optional[Tuple[Any, Any, Any]] = None


def _get_win32_hook_apis() -> Tuple[Any, Any, Any]:
    """Lazily configures 64-bit-safe Win32 hook & message-loop ctypes signatures."""
    global _WIN32_APIS
    with _WIN32_APIS_LOCK:
        if _WIN32_APIS is not None:
            return _WIN32_APIS
        import ctypes
        from ctypes import wintypes

        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = ctypes.c_ssize_t
        user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostThreadMessageW.restype = wintypes.BOOL
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = wintypes.SHORT
        user32.GetKeyState.argtypes = [ctypes.c_int]
        user32.GetKeyState.restype = wintypes.SHORT

        _WIN32_APIS = (user32, kernel32, HOOKPROC)
        return _WIN32_APIS


class _WindowsLLHookBackend:
    """Pure ctypes Windows WH_KEYBOARD_LL + WH_MOUSE_LL listener on a private pump thread."""

    WH_KEYBOARD_LL = 13
    WH_MOUSE_LL = 14
    WM_KEYDOWN = 0x0100
    WM_SYSKEYDOWN = 0x0104
    WM_LBUTTONDOWN = 0x0201
    WM_RBUTTONDOWN = 0x0204
    WM_MBUTTONDOWN = 0x0207
    WM_MOUSEWHEEL = 0x020A
    WM_QUIT = 0x0012

    def __init__(self, emit_cb: Callable[[RawInputEvent], None]) -> None:
        self._emit_cb = emit_cb
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._stop_requested = threading.Event()
        self._hook_ok = False
        self._thread_id: int = 0
        self._kb_hook: Any = None
        self._mouse_hook: Any = None
        self._kb_proc: Any = None
        self._mouse_proc: Any = None

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        self._ready.clear()
        self._stop_requested.clear()
        self._hook_ok = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="ExtraWin32HookPump")
        self._thread.start()
        ready = self._ready.wait(timeout=1.5)
        if not ready or not self._hook_ok:
            self.stop()
            return False
        return True

    def stop(self) -> None:
        self._stop_requested.set()
        if sys.platform == "win32" and self._thread_id:
            try:
                user32, _, _ = _get_win32_hook_apis()
                user32.PostThreadMessageW(self._thread_id, self.WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self._thread_id = 0

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        try:
            user32, kernel32, HOOKPROC = _get_win32_hook_apis()
        except Exception:
            self._hook_ok = False
            self._ready.set()
            return

        self._thread_id = int(kernel32.GetCurrentThreadId())

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("pt", POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        def _mod_tuple() -> Tuple[str, bool, bool]:
            ctrl = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
            alt = bool(user32.GetAsyncKeyState(0x12) & 0x8000)
            shift = bool(user32.GetAsyncKeyState(0x10) & 0x8000)
            win = bool((user32.GetAsyncKeyState(0x5B) & 0x8000) or (user32.GetAsyncKeyState(0x5C) & 0x8000))
            caps = bool(user32.GetKeyState(0x14) & 0x0001)
            mods: List[str] = []
            if ctrl:
                mods.append("ctrl")
            if alt:
                mods.append("alt")
            if shift:
                mods.append("shift")
            if win:
                mods.append("win")
            return (tuple(mods), shift, caps)

        @HOOKPROC
        def kb_callback(nCode: int, wParam: int, lParam: int) -> int:
            try:
                if nCode >= 0 and wParam in (self.WM_KEYDOWN, self.WM_SYSKEYDOWN):
                    kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    vk = int(kb.vkCode)
                    # Ignore standalone modifier key-down noise; capture when combined or on regular keys
                    if vk not in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C):
                        mods, shift_down, caps_on = _mod_tuple()
                        key_name, ch = _decode_win32_vk(vk, shift_down, caps_on)
                        if any(m in ("ctrl", "alt", "win") for m in mods):
                            ch = ""
                        self._emit_cb(
                            RawInputEvent(
                                kind="key_down",
                                ts=time.time(),
                                mono=time.monotonic(),
                                key_name=key_name,
                                char=ch,
                                modifiers=tuple(m for m in mods if m != "shift" or not ch),
                            )
                        )
            except Exception:
                pass
            return int(user32.CallNextHookEx(self._kb_hook, nCode, wParam, lParam))

        @HOOKPROC
        def mouse_callback(nCode: int, wParam: int, lParam: int) -> int:
            try:
                if nCode >= 0:
                    ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    px, py = int(ms.pt.x), int(ms.pt.y)
                    if wParam == self.WM_LBUTTONDOWN:
                        self._emit_cb(
                            RawInputEvent(
                                kind="mouse_click",
                                ts=time.time(),
                                mono=time.monotonic(),
                                x=px,
                                y=py,
                                button="left",
                            )
                        )
                    elif wParam == self.WM_RBUTTONDOWN:
                        self._emit_cb(
                            RawInputEvent(
                                kind="mouse_click",
                                ts=time.time(),
                                mono=time.monotonic(),
                                x=px,
                                y=py,
                                button="right",
                            )
                        )
                    elif wParam == self.WM_MBUTTONDOWN:
                        self._emit_cb(
                            RawInputEvent(
                                kind="mouse_click",
                                ts=time.time(),
                                mono=time.monotonic(),
                                x=px,
                                y=py,
                                button="middle",
                            )
                        )
                    elif wParam == self.WM_MOUSEWHEEL:
                        delta_hi = ctypes.c_short((int(ms.mouseData) >> 16) & 0xFFFF).value
                        self._emit_cb(
                            RawInputEvent(
                                kind="mouse_scroll",
                                ts=time.time(),
                                mono=time.monotonic(),
                                x=px,
                                y=py,
                                scroll_delta=int(delta_hi),
                            )
                        )
            except Exception:
                pass
            return int(user32.CallNextHookEx(self._mouse_hook, nCode, wParam, lParam))

        # Force creation of the thread message queue before hook setup / signaling readiness
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        self._kb_proc = kb_callback
        self._mouse_proc = mouse_callback
        hmod = kernel32.GetModuleHandleW(None)
        self._kb_hook = user32.SetWindowsHookExW(self.WH_KEYBOARD_LL, self._kb_proc, hmod, 0)
        self._mouse_hook = user32.SetWindowsHookExW(self.WH_MOUSE_LL, self._mouse_proc, hmod, 0)

        if self._stop_requested.is_set():
            if self._kb_hook:
                user32.UnhookWindowsHookEx(self._kb_hook)
                self._kb_hook = None
            if self._mouse_hook:
                user32.UnhookWindowsHookEx(self._mouse_hook)
                self._mouse_hook = None
            self._hook_ok = False
            self._ready.set()
            return

        self._hook_ok = bool(self._kb_hook or self._mouse_hook)
        self._ready.set()

        if not self._hook_ok:
            return

        try:
            while not self._stop_requested.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self._kb_hook:
                user32.UnhookWindowsHookEx(self._kb_hook)
                self._kb_hook = None
            if self._mouse_hook:
                user32.UnhookWindowsHookEx(self._mouse_hook)
                self._mouse_hook = None


def _default_context_resolver(raw: RawInputEvent) -> ResolvedUIContext:
    """
    Resolves foreground window and best UIA/AX/AT-SPI element OFF the hook thread.
    Degrades cleanly in headless or permission-restricted environments.
    """
    try:
        from extra.core.platform import UIAutomationPlane, get_foreground_window
    except Exception:
        return ResolvedUIContext()

    win: Optional[WindowInfo] = None
    try:
        win = get_foreground_window()
    except Exception:
        win = None

    hwnd = int(win.hwnd) if win else 0
    win_title = str(win.title or "") if win else ""
    proc_name = str(win.process_name or "") if win else ""

    # Never inspect accessibility elements inside protected windows if sensitive
    if win_title or proc_name:
        if is_sensitive_window(win_title, proc_name):
            return ResolvedUIContext(
                window_title=win_title,
                process_name=proc_name,
                hwnd=hwnd,
                element=None,
            )

    matched_el: Optional[UIElement] = None
    try:
        plane = UIAutomationPlane()
        if not raw.kind.startswith("mouse"):
            focus_getter = getattr(plane, "get_focused_element", None)
            if callable(focus_getter):
                matched_el = focus_getter()

        if matched_el is None:
            elements = plane.inspect_window(hwnd=hwnd or None, interactive_only=True, max_elements=80)
            if raw.kind.startswith("mouse"):
                # Hit-test smallest containing bounding box, falling back to nearest center
                candidates: List[Tuple[int, int, UIElement]] = []
                for el in elements or ():
                    x1, y1, x2, y2 = el.bounding_box
                    if x1 <= raw.x <= x2 and y1 <= raw.y <= y2:
                        area = max(1, (x2 - x1) * (y2 - y1))
                        candidates.append((0, area, el))
                if candidates:
                    candidates.sort(key=lambda item: (item[0], item[1]))
                    matched_el = candidates[0][2]
            else:
                # Never pick an unfocused preceding Edit box over a focused control or password input
                focused_els = [el for el in (elements or ()) if getattr(el, "has_focus", False)]
                for el in focused_els:
                    if el.is_password or "edit" in (el.control_type or "").lower():
                        matched_el = el
                        break
                if matched_el is None and focused_els:
                    matched_el = focused_els[0]
                if matched_el is None:
                    pw_els = [el for el in (elements or ()) if el.is_password]
                    edit_els = [el for el in (elements or ()) if "edit" in (el.control_type or "").lower()]
                    if pw_els and len(edit_els) <= 1:
                        matched_el = pw_els[0]
                    elif len(edit_els) == 1:
                        matched_el = edit_els[0]
    except Exception:
        matched_el = None

    return ResolvedUIContext(
        window_title=win_title,
        process_name=proc_name,
        hwnd=hwnd,
        element=matched_el,
    )


def _anchor_from_context(
    raw: RawInputEvent, ctx: ResolvedUIContext, redact_names: bool = False
) -> WorkflowAnchor:
    el = ctx.element
    clean_win = (
        "[REDACTED_WINDOW]"
        if redact_names
        else ZeroPiiSanitizer.sanitize_ui_text(ctx.window_title, redact_emails=False)
    )
    clean_proc = (
        "[REDACTED_APP]"
        if redact_names
        else ZeroPiiSanitizer.sanitize_ui_text(ctx.process_name, redact_emails=False)
    )
    if el is None:
        return WorkflowAnchor(
            window_title=clean_win,
            process_name=clean_proc,
            fallback_xy=(int(raw.x), int(raw.y)),
        )
    el_name = (
        "[REDACTED_SECRET]"
        if (el.is_password or redact_names)
        else ZeroPiiSanitizer.sanitize_ui_text(el.name or "", redact_emails=False)
    )
    return WorkflowAnchor(
        automation_id=str(el.automation_id or ""),
        name=el_name,
        control_type=str(el.control_type or ""),
        class_name=str(el.class_name or ""),
        window_title=clean_win,
        process_name=clean_proc,
        bounding_box=tuple(int(v) for v in el.bounding_box) if len(el.bounding_box) == 4 else (0, 0, 0, 0),
        fallback_xy=tuple(int(v) for v in el.center) if el.center != (0, 0) else (int(raw.x), int(raw.y)),
        sibling_index=int(ctx.sibling_index),
        parent_name=ZeroPiiSanitizer.sanitize_ui_text(ctx.parent_name or "", redact_emails=False),
    )


class WorkflowRecorder:
    """
    Bounded-queue, privacy-safe desktop interaction recorder.

    Hook callbacks push compact `RawInputEvent` tuples onto `_raw_queue` without
    blocking or querying UIA; a dedicated worker thread pops events and runs
    UIA/AX/AT-SPI context resolution + `is_password` / `is_sensitive_window`
    redaction before appending `ResolvedTraceEvent` records.
    """

    def __init__(
        self,
        context_resolver: Optional[Callable[[RawInputEvent], ResolvedUIContext]] = None,
        max_queue_size: int = _DEFAULT_QUEUE_MAXSIZE,
        install_os_hooks: bool = True,
        stop_hotkey: Tuple[str, ...] = ("ctrl", "alt", "shift", "r"),
    ) -> None:
        self._context_resolver = context_resolver or _default_context_resolver
        self._raw_queue: queue.Queue[Optional[RawInputEvent]] = queue.Queue(
            maxsize=max(16, int(max_queue_size))
        )
        self._install_os_hooks = install_os_hooks
        self._stop_hotkey = tuple(k.lower() for k in stop_hotkey)
        self._lock = threading.Lock()
        self._recording = False
        self._worker: Optional[threading.Thread] = None
        self._backend: Optional[Any] = None
        self._hook_mode: str = "idle"
        self._events: List[ResolvedTraceEvent] = []
        self._dropped_events: int = 0
        self._redacted_count: int = 0
        self._started_at: float = 0.0
        self._stopped_at: float = 0.0
        self._stop_requested_event = threading.Event()
        self._active_slug: str = ""
        self._active_name: str = ""
        self._active_description: str = ""
        self._last_click_secret: bool = False
        self._last_click_hwnd: int = 0
        self._last_click_window: str = ""

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    @property
    def hook_mode(self) -> str:
        return self._hook_mode

    @property
    def dropped_events(self) -> int:
        with self._lock:
            return self._dropped_events

    def get_redacted_event_count(self) -> int:
        with self._lock:
            return int(self._redacted_count)

    @property
    def suppressed_secret_events(self) -> int:
        with self._lock:
            return self._redacted_count

    def start(
        self,
        slug: str = "",
        name: str = "",
        description: str = "",
    ) -> Dict[str, Any]:
        with self._lock:
            if self._recording:
                raise RuntimeError(f"Recorder is already active for slug '{self._active_slug}'")
            if self._install_os_hooks and sys.platform != "win32":
                self._hook_mode = f"unsupported:{sys.platform}"
                raise RuntimeError(
                    f"Live OS input hooks are not supported on {sys.platform}; pass install_os_hooks=False or use the Playwright recorder."
                )
            self._events.clear()
            self._dropped_events = 0
            self._redacted_count = 0
            self._started_at = time.time()
            self._stopped_at = 0.0
            self._active_slug = slug
            self._active_name = name or slug
            self._active_description = description
            self._last_click_secret = False
            self._last_click_hwnd = 0
            self._last_click_window = ""
            self._stop_requested_event.clear()
            while not self._raw_queue.empty():
                try:
                    self._raw_queue.get_nowait()
                except queue.Empty:
                    break
            self._recording = True
            self._worker = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name="ExtraWorkflowRecorderWorker",
            )
            self._worker.start()

        if self._install_os_hooks:
            backend = _WindowsLLHookBackend(self._push_from_hook)
            if backend.start():
                with self._lock:
                    self._backend = backend
                    self._hook_mode = "win32_ll_hook"
            else:
                try:
                    backend.stop()
                except Exception:
                    pass
                with self._lock:
                    self._recording = False
                    self._hook_mode = "win32_hook_failed"
                    self._backend = None
                    worker = self._worker
                    self._worker = None
                if worker is not None:
                    try:
                        self._raw_queue.put_nowait(None)
                    except queue.Full:
                        pass
                    worker.join(timeout=1.5)
                raise RuntimeError(
                    "Failed to install Win32 low-level input hooks (hook registration failed or timed out)."
                )
        else:
            with self._lock:
                self._hook_mode = "headless_queue"

        return {
            "recording": True,
            "slug": self._active_slug,
            "hook_mode": self._hook_mode,
            "queue_maxsize": self._raw_queue.maxsize,
        }

    def _push_from_hook(self, raw: RawInputEvent) -> bool:
        """Non-blocking push used on OS hook callback threads; never touches UIA."""
        if not self._recording:
            return False
        if raw.kind == "key_down" and self._stop_hotkey:
            combo = set(m.lower() for m in raw.modifiers)
            if raw.key_name:
                combo.add(raw.key_name.lower())
            if set(self._stop_hotkey).issubset(combo):
                self._stop_requested_event.set()
                return False
        try:
            self._raw_queue.put_nowait(raw)
            return True
        except queue.Full:
            with self._lock:
                self._dropped_events += 1
            return False

    def enqueue_event(self, raw: RawInputEvent) -> bool:
        """Public non-blocking ingestion point for platform hooks or synthetic test events."""
        return self._push_from_hook(raw)

    def _process_raw_event(self, raw: RawInputEvent) -> ResolvedTraceEvent:
        """Resolves accessibility context off hook thread and enforces password/sensitive privacy."""
        try:
            ctx = self._context_resolver(raw)
        except Exception as exc:
            logger.debug("Context resolver failed cleanly: %s", exc)
            ctx = ResolvedUIContext()

        el = ctx.element
        is_pw = bool(el is not None and el.is_password)
        try:
            shield_cfg = get_privacy_shield_config()
            sensitive_win = bool(
                (ctx.window_title or ctx.process_name)
                and is_sensitive_window(ctx.window_title, ctx.process_name, config=shield_cfg)
            )
        except Exception:
            sensitive_win = False

        is_secret = is_pw or sensitive_win
        if raw.kind.startswith("mouse_click"):
            self._last_click_secret = bool(is_secret)
            self._last_click_hwnd = int(ctx.hwnd or 0)
            self._last_click_window = str(ctx.window_title or "")
        elif raw.kind == "key_down":
            if el is not None and getattr(el, "has_focus", False):
                self._last_click_secret = bool(is_secret)
                self._last_click_hwnd = int(ctx.hwnd or 0)
                self._last_click_window = str(ctx.window_title or "")
            elif not is_secret and self._last_click_secret:
                same_win = (ctx.hwnd and ctx.hwnd == self._last_click_hwnd) or (
                    ctx.window_title and ctx.window_title == self._last_click_window
                )
                if same_win:
                    is_secret = True
                    is_pw = True

        anchor = _anchor_from_context(raw, ctx, redact_names=sensitive_win)

        if is_secret and raw.kind == "key_down":
            with self._lock:
                self._redacted_count += 1
            reason = "password_field" if is_pw else "sensitive_window"
            return ResolvedTraceEvent(
                kind="secret_key",
                ts=raw.ts,
                mono=raw.mono,
                window_title=anchor.window_title,
                process_name=anchor.process_name,
                hwnd=ctx.hwnd,
                x=raw.x,
                y=raw.y,
                button=raw.button,
                key_name="",
                char="",
                modifiers=(),
                scroll_delta=0,
                anchor=anchor,
                is_secret_placeholder=True,
                secret_reason=reason,
            )

        clean_char = ZeroPiiSanitizer.sanitize_ui_text(raw.char, redact_emails=False) if raw.char else ""
        return ResolvedTraceEvent(
            kind=raw.kind,
            ts=raw.ts,
            mono=raw.mono,
            window_title=anchor.window_title,
            process_name=anchor.process_name,
            hwnd=ctx.hwnd,
            x=raw.x,
            y=raw.y,
            button=raw.button,
            key_name=raw.key_name,
            char=clean_char,
            modifiers=tuple(raw.modifiers),
            scroll_delta=int(raw.scroll_delta),
            anchor=anchor,
            is_secret_placeholder=is_secret,
            secret_reason="sensitive_window" if is_secret else "",
        )

    def _worker_loop(self) -> None:
        while True:
            item = self._raw_queue.get()
            try:
                if item is None:
                    return
                resolved = self._process_raw_event(item)
                with self._lock:
                    self._events.append(resolved)
            finally:
                self._raw_queue.task_done()

    def wait_until_stopped(self, timeout: Optional[float] = None) -> bool:
        """Waits until stop hotkey or `stop()` triggers."""
        return self._stop_requested_event.wait(timeout=timeout)

    def stop(self, drain_timeout_sec: float = 3.0) -> List[ResolvedTraceEvent]:
        """Tears down hooks, drains worker queue safely, and returns captured trace."""
        if self._backend is not None:
            try:
                self._backend.stop()
            except Exception as exc:
                logger.debug("Backend hook teardown notice: %s", exc)
            self._backend = None

        with self._lock:
            was_recording = self._recording
            self._recording = False
            self._stopped_at = time.time()
            worker = self._worker

        if was_recording and worker is not None:
            deadline = time.monotonic() + max(0.2, drain_timeout_sec)
            while True:
                try:
                    self._raw_queue.put_nowait(None)
                    break
                except queue.Full:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.01)
            worker.join(timeout=max(0.2, deadline - time.monotonic()))
        self._worker = None
        return self.get_events()

    def get_events(self) -> List[ResolvedTraceEvent]:
        with self._lock:
            return list(self._events)


def _anchor_key(anchor: Optional[WorkflowAnchor]) -> Tuple[str, str, str, str, str]:
    if anchor is None:
        return ("", "", "", "", "")
    return (
        anchor.process_name.lower(),
        anchor.window_title,
        anchor.automation_id,
        anchor.control_type,
        anchor.name,
    )


def collapse_trace_events(events: List[ResolvedTraceEvent]) -> List[WorkflowStep]:
    """
    Deterministically collapses raw captured events into compact `$0` replay steps:
    - Merges contiguous printable keystrokes on the same non-secret control into `type`.
    - Handles Backspace inside open text buffers cleanly.
    - Merges rapid double-clicks (`<= 450ms`, `<= 8px`) into `double_click`.
    - Coalesces scroll bursts and consecutive `secret_key` hits into a single
      `secret_input` step with zero plaintext characters.
    """
    steps: List[WorkflowStep] = []
    text_buffer: List[str] = []
    text_ctx_event: Optional[ResolvedTraceEvent] = None
    last_ts: Optional[float] = None

    def _compute_delay(ts: float) -> int:
        nonlocal last_ts
        if last_ts is None:
            last_ts = ts
            return 0
        delta = max(0, min(5000, int(round((ts - last_ts) * 1000))))
        last_ts = ts
        return delta

    def _next_step_id() -> str:
        return f"step_{len(steps) + 1:03d}"

    def _flush_text() -> None:
        nonlocal text_buffer, text_ctx_event
        if not text_buffer or text_ctx_event is None:
            text_buffer = []
            text_ctx_event = None
            return
        anchor = text_ctx_event.anchor
        steps.append(
            WorkflowStep(
                step_id=_next_step_id(),
                order=len(steps) + 1,
                action="type",
                target_app=anchor.process_name if anchor else text_ctx_event.process_name,
                target_window=anchor.window_title if anchor else text_ctx_event.window_title,
                anchor=anchor,
                text="".join(text_buffer),
                delay_ms=_compute_delay(text_ctx_event.ts),
                is_secret_placeholder=False,
            )
        )
        text_buffer = []
        text_ctx_event = None

    for ev in events:
        if ev.kind == "secret_key":
            _flush_text()
            # Collapse adjacent secret keystrokes into one placeholder (prevents length leakage)
            if (
                steps
                and steps[-1].action == "secret_input"
                and _anchor_key(steps[-1].anchor) == _anchor_key(ev.anchor)
            ):
                last_ts = ev.ts
                continue
            anchor = ev.anchor
            steps.append(
                WorkflowStep(
                    step_id=_next_step_id(),
                    order=len(steps) + 1,
                    action="secret_input",
                    target_app=anchor.process_name if anchor else ev.process_name,
                    target_window=anchor.window_title if anchor else ev.window_title,
                    anchor=anchor,
                    text="",
                    keys=[],
                    delay_ms=_compute_delay(ev.ts),
                    is_secret_placeholder=True,
                    metadata={"secret_reason": ev.secret_reason or "password_or_sensitive_window"},
                )
            )
            continue

        if ev.is_secret_placeholder and ev.kind not in ("mouse_click", "mouse_scroll"):
            _flush_text()
            continue

        if ev.kind == "key_down":
            has_combo_mod = any(m in ("ctrl", "alt", "win") for m in ev.modifiers)
            if ev.key_name == "backspace" and not has_combo_mod and text_buffer:
                text_buffer.pop()
                last_ts = ev.ts
                continue
            if ev.char and not has_combo_mod:
                same_target = (
                    text_ctx_event is not None
                    and _anchor_key(text_ctx_event.anchor) == _anchor_key(ev.anchor)
                    and (ev.mono - text_ctx_event.mono) <= _TYPE_BURST_MAX_GAP_SEC
                )
                if not same_target:
                    _flush_text()
                    text_ctx_event = ev
                else:
                    # keep advancing mono gap marker by mutating context ref timestamp safely
                    text_ctx_event = ResolvedTraceEvent(
                        kind=text_ctx_event.kind,
                        ts=text_ctx_event.ts,
                        mono=ev.mono,
                        window_title=text_ctx_event.window_title,
                        process_name=text_ctx_event.process_name,
                        hwnd=text_ctx_event.hwnd,
                        anchor=text_ctx_event.anchor,
                    )
                text_buffer.append(ev.char)
                continue

            _flush_text()
            combo = [m.lower() for m in ev.modifiers]
            if ev.key_name:
                combo.append(ev.key_name.lower())
            if not combo:
                continue
            steps.append(
                WorkflowStep(
                    step_id=_next_step_id(),
                    order=len(steps) + 1,
                    action="hotkey",
                    target_app=ev.anchor.process_name if ev.anchor else ev.process_name,
                    target_window=ev.anchor.window_title if ev.anchor else ev.window_title,
                    anchor=ev.anchor,
                    keys=combo,
                    delay_ms=_compute_delay(ev.ts),
                )
            )
            continue

        if ev.kind == "mouse_click":
            _flush_text()
            anchor = ev.anchor
            prev = steps[-1] if steps else None
            if (
                ev.button == "left"
                and prev is not None
                and prev.action == "click"
                and _anchor_key(prev.anchor) == _anchor_key(anchor)
                and (ev.ts - float(prev.metadata.get("_ts", 0.0))) <= _DOUBLE_CLICK_MAX_GAP_SEC
                and abs(ev.x - (prev.anchor.fallback_xy[0] if prev.anchor else ev.x))
                <= _DOUBLE_CLICK_MAX_DIST_PX
                and abs(ev.y - (prev.anchor.fallback_xy[1] if prev.anchor else ev.y))
                <= _DOUBLE_CLICK_MAX_DIST_PX
            ):
                prev.action = "double_click"
                prev.metadata["_ts"] = ev.ts
                last_ts = ev.ts
                continue

            action_name = "right_click" if ev.button == "right" else "click"
            steps.append(
                WorkflowStep(
                    step_id=_next_step_id(),
                    order=len(steps) + 1,
                    action=action_name,
                    target_app=anchor.process_name if anchor else ev.process_name,
                    target_window=anchor.window_title if anchor else ev.window_title,
                    anchor=anchor,
                    delay_ms=_compute_delay(ev.ts),
                    is_secret_placeholder=bool(ev.is_secret_placeholder),
                    metadata={
                        "_ts": ev.ts,
                        "button": ev.button,
                        **({"secret_reason": ev.secret_reason} if ev.secret_reason else {}),
                    },
                )
            )
            continue

        if ev.kind == "mouse_scroll":
            _flush_text()
            anchor = ev.anchor
            prev = steps[-1] if steps else None
            if (
                prev is not None
                and prev.action == "scroll"
                and _anchor_key(prev.anchor) == _anchor_key(anchor)
                and (ev.mono - float(prev.metadata.get("_mono", 0.0))) <= _SCROLL_BURST_MAX_GAP_SEC
            ):
                prev.scroll_delta += int(ev.scroll_delta)
                prev.metadata["_mono"] = ev.mono
                last_ts = ev.ts
                continue
            steps.append(
                WorkflowStep(
                    step_id=_next_step_id(),
                    order=len(steps) + 1,
                    action="scroll",
                    target_app=anchor.process_name if anchor else ev.process_name,
                    target_window=anchor.window_title if anchor else ev.window_title,
                    anchor=anchor,
                    scroll_delta=int(ev.scroll_delta),
                    delay_ms=_compute_delay(ev.ts),
                    metadata={"_mono": ev.mono},
                )
            )

    _flush_text()
    for idx, step in enumerate(steps, start=1):
        step.order = idx
        step.step_id = f"step_{idx:03d}"
        step.metadata.pop("_ts", None)
        step.metadata.pop("_mono", None)
    return steps
