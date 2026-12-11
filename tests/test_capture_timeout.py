"""
Tests for bounded ScreenCaptureEngine capture timeouts and hung executor recycling.
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass
from typing import Any

import pytest

if sys.platform != "win32":
    pytest.skip("Windows-only ScreenCaptureEngine timeout suite", allow_module_level=True)

from extra.core.platform.base import MonitorInfo
from extra.core.platform.windows import capture as cap_mod


@dataclass
class _FakeRawFrame:
    bgra: bytes
    size: tuple[int, int]


def _patch_capture_env(monkeypatch: pytest.MonkeyPatch, grab_fn: Any) -> None:
    mon = MonitorInfo(0, 0, 0, 100, 80, 100, 80, True, r"\\.\DISPLAY1", 96, 96, 1.0)
    monkeypatch.setattr(cap_mod, "ensure_dpi_aware", lambda: True)
    monkeypatch.setattr(cap_mod, "attach_input_desktop", lambda prefer_virtual=False: True)
    monkeypatch.setattr(cap_mod, "get_monitors_info", lambda: [mon])
    monkeypatch.setattr(cap_mod, "get_primary_monitor", lambda: mon)

    class _FakeMSS:
        def grab(self, region: dict[str, int]) -> _FakeRawFrame:
            return grab_fn(region)

        def close(self) -> None:
            pass

    monkeypatch.setattr(cap_mod.mss, "MSS", _FakeMSS)


def test_capture_engine_recovers_from_executor_timeout(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Simulates a hung capture future in ScreenCaptureEngine:
      - capture() enforces the bounded timeout (< 3s, monkeypatched to 0.1s)
      - recycles _executor without blocking on shutdown(wait=True)
      - subsequent capture() succeeds cleanly on the recycled executor.
    """
    monkeypatch.setattr(cap_mod, "DEFAULT_CAPTURE_TIMEOUT_SEC", 0.1)

    hang_gate = threading.Event()
    grab_calls = {"n": 0}

    def _grab(region: dict[str, int]) -> _FakeRawFrame:
        grab_calls["n"] += 1
        if grab_calls["n"] == 1:
            hang_gate.wait(timeout=5.0)
        w, h = region["width"], region["height"]
        return _FakeRawFrame(bgra=b"\x11\x22\x33\xff" * (w * h), size=(w, h))

    _patch_capture_env(monkeypatch, _grab)

    eng = cap_mod.ScreenCaptureEngine()
    try:
        old_executor = eng._executor
        caplog.clear()
        t0 = time.perf_counter()
        with pytest.raises(TimeoutError, match="timed out"):
            eng.capture(monitor_index=0)
        elapsed = time.perf_counter() - t0

        assert elapsed < 1.0
        assert eng._executor is not None
        assert eng._executor is not old_executor
        assert eng._sct is None
        assert any("timed out" in rec.message.lower() for rec in caplog.records)

        # Subsequent capture recovers on the recycled executor immediately
        res = eng.capture(monitor_index=0)
        assert res.width == 100
        assert res.height == 80
        assert res.image.size == (100, 80)
    finally:
        hang_gate.set()
        eng.close()
