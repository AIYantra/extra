"""
Project Extra — Win32 Screen Capture Engine
High-speed screen buffer capture via hardware-accelerated and GDI pipelines,
supporting sub-30ms frame grabs, multi-monitor selection, ROI cropping,
and base64 encoding.
"""

from __future__ import annotations

import concurrent.futures
import logging
import threading
import time
from typing import Any, Optional, Tuple

import mss
from PIL import Image

from extra.core.platform.base import (
    AbstractCaptureEngine,
    CaptureResult,
    NoInteractiveDesktopError,
)
from extra.core.platform.windows.geometry import (
    attach_input_desktop,
    ensure_dpi_aware,
    get_interactive_desktop_state,
    get_monitors_info,
    get_primary_monitor,
)

logger = logging.getLogger("extra.core.platform.windows.capture")

DEFAULT_CAPTURE_TIMEOUT_SEC: float = 2.5

ERROR_ACCESS_DENIED = 5


def _is_access_denied_error(ex: BaseException) -> bool:
    """True for GDI capture failures with ERROR_ACCESS_DENIED (e.g. mss "BitBlt: Access is denied")."""
    for candidate in (ex, getattr(ex, "__cause__", None)):
        if candidate is None:
            continue
        if getattr(candidate, "winerror", None) == ERROR_ACCESS_DENIED:
            return True
        details = getattr(candidate, "details", None)
        if isinstance(details, dict) and details.get("error_code") == ERROR_ACCESS_DENIED:
            return True
    return "access is denied" in str(ex).lower()


def _raise_if_no_interactive_desktop() -> None:
    """Raises NoInteractiveDesktopError when the session is disconnected, locked or on a secure desktop."""
    try:
        state = get_interactive_desktop_state()
    except Exception:
        return
    if not state.get("interactive", True):
        raise NoInteractiveDesktopError(state.get("reason") or "unknown")


def _shutdown_executor_nonblocking(
    executor: concurrent.futures.ThreadPoolExecutor,
) -> None:
    """Shuts down a ThreadPoolExecutor without blocking on hung worker threads."""
    try:
        executor.shutdown(wait=False, cancel_futures=True)
    except TypeError:
        executor.shutdown(wait=False)


class ScreenCaptureEngine(AbstractCaptureEngine):
    """
    High-performance Windows screen capture engine.
    Uses an isolated background capture worker thread to avoid Win32 desktop
    security context contamination from COM apartments or UI message loops.
    """

    def __init__(self, capture_timeout_sec: Optional[float] = None) -> None:
        ensure_dpi_aware()
        self._capture_timeout_sec = capture_timeout_sec
        self._executor_lock = threading.Lock()
        self._executor: Optional[concurrent.futures.ThreadPoolExecutor] = self._create_executor()
        self._sct: Optional[mss.MSS] = None
        self._last_mon_signature: Optional[Tuple[Any, ...]] = None

    @staticmethod
    def _create_executor(
        prefix: str = "ExtraCaptureWorker",
    ) -> concurrent.futures.ThreadPoolExecutor:
        return concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix=prefix)

    def _get_executor(self) -> concurrent.futures.ThreadPoolExecutor:
        with self._executor_lock:
            if self._executor is None:
                self._executor = self._create_executor()
            return self._executor

    def _recycle_executor(self, old_executor: Optional[concurrent.futures.ThreadPoolExecutor] = None) -> None:
        """Replaces a stalled capture executor without blocking on shutdown(wait=True)."""
        with self._executor_lock:
            if old_executor is None or self._executor is old_executor:
                victim = self._executor
                self._executor = self._create_executor()
                self._sct = None
                self._last_mon_signature = None
            else:
                victim = old_executor
        if victim is not None:
            try:
                _shutdown_executor_nonblocking(victim)
            except Exception as ex:
                logger.debug("Error shutting down stalled capture executor: %s", ex)

    def _resolve_target_region(
        self,
        monitor_index: int,
        crop_box: Optional[Tuple[int, int, int, int]],
    ) -> Tuple[dict, Tuple[Any, ...]]:
        """Resolves sorted MonitorInfo region by physical bounds instead of unsorted mss index."""
        monitors = get_monitors_info()
        sig = tuple((m.left, m.top, m.width, m.height, m.device_name) for m in monitors)
        target_mon = monitors[monitor_index] if 0 <= monitor_index < len(monitors) else get_primary_monitor()
        mon_region = {
            "left": int(target_mon.left),
            "top": int(target_mon.top),
            "width": max(1, int(target_mon.width)),
            "height": max(1, int(target_mon.height)),
        }
        if crop_box:
            left, top, right, bottom = (int(v) for v in crop_box)
            mon_left = mon_region["left"]
            mon_top = mon_region["top"]
            mon_right = mon_left + mon_region["width"]
            mon_bottom = mon_top + mon_region["height"]
            c_left = max(mon_left, min(mon_right - 1, left))
            c_top = max(mon_top, min(mon_bottom - 1, top))
            c_right = max(c_left + 1, min(mon_right, right))
            c_bottom = max(c_top + 1, min(mon_bottom, bottom))
            if c_right > c_left and c_bottom > c_top:
                return (
                    {"left": c_left, "top": c_top, "width": c_right - c_left, "height": c_bottom - c_top},
                    sig,
                )
        return (mon_region, sig)

    def _worker_grab(
        self,
        monitor_index: int,
        crop_box: Optional[Tuple[int, int, int, int]],
    ) -> Tuple[bytes, Tuple[int, int], str]:
        attach_input_desktop()

        region, mon_sig = self._resolve_target_region(monitor_index, crop_box)
        if self._sct is None or self._last_mon_signature != mon_sig:
            if self._sct is not None:
                try:
                    self._sct.close()
                except Exception:
                    pass
            self._sct = mss.MSS()
            self._last_mon_signature = mon_sig

        raw_frame = self._sct.grab(region)
        return (bytes(raw_frame.bgra), raw_frame.size, "BGRX")

    def capture(
        self,
        monitor_index: int = 0,
        crop_box: Optional[Tuple[int, int, int, int]] = None,
        timeout_sec: Optional[float] = None,
    ) -> CaptureResult:
        """
        Captures a screen frame from the specified monitor.

        Args:
            monitor_index: 0-based index of monitor (0 = primary).
            crop_box: Optional (left, top, right, bottom) physical pixel bounding box.
            timeout_sec: Optional bounded timeout (defaults to ``DEFAULT_CAPTURE_TIMEOUT_SEC``).

        Returns:
            CaptureResult with PIL Image and latency stats.
        """
        ensure_dpi_aware()
        t_start = time.perf_counter()
        effective_timeout = float(
            timeout_sec
            if timeout_sec is not None
            else (
                self._capture_timeout_sec
                if self._capture_timeout_sec is not None
                else DEFAULT_CAPTURE_TIMEOUT_SEC
            )
        )

        _raise_if_no_interactive_desktop()

        executor = self._get_executor()
        future = executor.submit(self._worker_grab, monitor_index, crop_box)
        try:
            bgra_bytes, size, raw_mode = future.result(timeout=effective_timeout)
        except (concurrent.futures.TimeoutError, TimeoutError) as ex:
            self._recycle_executor(old_executor=executor)
            logger.warning(
                "ScreenCaptureEngine worker timed out after %.2fs; recycled capture executor.",
                effective_timeout,
            )
            raise TimeoutError(
                f"Screen capture timed out after {effective_timeout:.2f}s; capture worker recycled."
            ) from ex
        except Exception as ex:
            if not _is_access_denied_error(ex):
                raise
            # GDI BitBlt fails with ERROR_ACCESS_DENIED when there's no interactive input desktop.
            try:
                reason = get_interactive_desktop_state().get("reason") or "unknown"
            except Exception:
                reason = "unknown"
            logger.warning("Screen capture denied (%s); reporting no_interactive_desktop/%s.", ex, reason)
            raise NoInteractiveDesktopError(reason, detail=str(ex)) from ex

        img = Image.frombytes("RGB", size, bgra_bytes, "raw", raw_mode)
        duration_ms = (time.perf_counter() - t_start) * 1000.0

        return CaptureResult(
            image=img,
            duration_ms=round(duration_ms, 2),
            monitor_index=monitor_index,
            width=img.width,
            height=img.height,
            crop_box=crop_box,
        )

    def close(self) -> None:
        """Releases capture worker thread and resources."""

        def _cleanup() -> None:
            if self._sct is not None:
                try:
                    self._sct.close()
                except Exception as ex:
                    logger.debug("Error closing mss instance during ScreenCaptureEngine close: %s", ex)
                self._sct = None

        with self._executor_lock:
            executor = self._executor
            self._executor = None

        if executor is not None:
            try:
                executor.submit(_cleanup).result(timeout=1.0)
            except Exception as ex:
                logger.debug("ScreenCaptureEngine cleanup task ended with note: %s", ex)
            _shutdown_executor_nonblocking(executor)


_default_engine: Optional[ScreenCaptureEngine] = None


def get_capture_engine() -> ScreenCaptureEngine:
    """Returns or initializes the shared ScreenCaptureEngine."""
    global _default_engine
    if _default_engine is None:
        _default_engine = ScreenCaptureEngine()
    return _default_engine


def capture_screen(
    monitor_index: int = 0,
    crop_box: Optional[Tuple[int, int, int, int]] = None,
) -> CaptureResult:
    """Convenience function to capture screen via default engine."""
    return get_capture_engine().capture(monitor_index=monitor_index, crop_box=crop_box)


def capture_roi(left: int, top: int, right: int, bottom: int, monitor_index: int = 0) -> CaptureResult:
    """Convenience function to capture a specific region of interest."""
    return capture_screen(monitor_index=monitor_index, crop_box=(left, top, right, bottom))
