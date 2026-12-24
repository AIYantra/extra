"""
CP-06: report `no_interactive_desktop` (with a reason) instead of a raw GDI "Access is denied".
Windows APIs are mocked; the error type and MCP/relay mapping are platform-independent.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from typing import Any

import pytest

from extra.core.platform.base import (
    NO_INTERACTIVE_DESKTOP,
    NO_INTERACTIVE_DESKTOP_MESSAGES,
    MonitorInfo,
    NoInteractiveDesktopError,
)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows capture backend")

_RAW_GDI_ERROR = "Windows graphics function failed: BitBlt: Access is denied."


# ── Error type ────────────────────────────────────────────────────────────────


def test_error_payload_is_structured():
    err = NoInteractiveDesktopError("session_disconnected", detail=_RAW_GDI_ERROR)
    payload = err.to_dict()
    assert payload["success"] is False
    assert payload["error_code"] == NO_INTERACTIVE_DESKTOP
    assert payload["reason"] == "session_disconnected"
    assert payload["error"] == NO_INTERACTIVE_DESKTOP_MESSAGES["session_disconnected"]
    assert "tscon" in payload["error"]
    assert str(err).startswith("[no_interactive_desktop] ")


def test_unknown_reason_is_normalized():
    assert NoInteractiveDesktopError("something_else").reason == "unknown"


# ── Session state check (geometry) ─────────────────────────────────────────────


@windows_only
@pytest.mark.parametrize(
    ("connect_state", "desktop_name", "interactive", "reason"),
    [
        (4, "Default", False, "session_disconnected"),  # WTSDisconnected
        (0, "", False, "locked_or_secure_desktop"),  # input desktop can't be opened (Winlogon)
        (0, "Winlogon", False, "locked_or_secure_desktop"),
        (0, "Default", True, None),
        (None, None, True, None),  # APIs unavailable: fail open
    ],
)
def test_interactive_desktop_state(monkeypatch, connect_state, desktop_name, interactive, reason):
    from extra.core.platform.windows import geometry

    monkeypatch.setattr(geometry, "_wts_session_id_for_current_process", lambda: 2)
    monkeypatch.setattr(geometry, "_wts_connect_state", lambda sid: connect_state)
    monkeypatch.setattr(geometry, "_input_desktop_name", lambda: desktop_name)
    state = geometry.get_interactive_desktop_state()
    assert state["interactive"] is interactive
    assert state["reason"] == reason
    assert state["session_id"] == 2


@windows_only
def test_live_state_check_returns_shape():
    from extra.core.platform.windows import geometry

    state = geometry.get_interactive_desktop_state()
    assert set(state) >= {"interactive", "reason", "session_id", "input_desktop"}


# ── Capture engine ──────────────────────────────────────────────────────────────


@dataclass
class _FakeRawFrame:
    bgra: bytes
    size: tuple[int, int]


def _patch_capture_env(monkeypatch, cap_mod, grab_fn: Any, state: dict) -> None:
    mon = MonitorInfo(0, 0, 0, 100, 80, 100, 80, True, r"\\.\DISPLAY1", 96, 96, 1.0)
    monkeypatch.setattr(cap_mod, "ensure_dpi_aware", lambda: True)
    monkeypatch.setattr(cap_mod, "attach_input_desktop", lambda prefer_virtual=False: True)
    monkeypatch.setattr(cap_mod, "get_monitors_info", lambda: [mon])
    monkeypatch.setattr(cap_mod, "get_primary_monitor", lambda: mon)
    monkeypatch.setattr(cap_mod, "get_interactive_desktop_state", lambda: dict(state))

    class _FakeMSS:
        def grab(self, region):
            return grab_fn(region)

        def close(self):
            pass

    monkeypatch.setattr(cap_mod.mss, "MSS", _FakeMSS)


def _access_denied(_region):
    from mss.exception import ScreenShotError

    raise ScreenShotError(_RAW_GDI_ERROR, details={"error_code": 5, "error_msg": "Access is denied."})


@windows_only
def test_disconnected_session_blocks_capture_before_grab(monkeypatch):
    from extra.core.platform.windows import capture as cap_mod

    calls = []

    def _grab(region):
        calls.append(region)
        return _FakeRawFrame(b"\x00" * (100 * 80 * 4), (100, 80))

    _patch_capture_env(monkeypatch, cap_mod, _grab, {"interactive": False, "reason": "session_disconnected"})
    engine = cap_mod.ScreenCaptureEngine()
    try:
        with pytest.raises(NoInteractiveDesktopError) as info:
            engine.capture(0)
    finally:
        engine.close()
    assert info.value.reason == "session_disconnected"
    assert calls == []


@windows_only
def test_access_denied_capture_becomes_structured_error(monkeypatch):
    from extra.core.platform.windows import capture as cap_mod

    state = {"interactive": True, "reason": None}
    _patch_capture_env(monkeypatch, cap_mod, _access_denied, state)
    engine = cap_mod.ScreenCaptureEngine()
    try:
        with pytest.raises(NoInteractiveDesktopError) as info:
            engine.capture(0)
    finally:
        engine.close()
    assert info.value.reason == "unknown"
    assert info.value.detail == _RAW_GDI_ERROR
    assert "Access is denied" not in info.value.message


@windows_only
def test_access_denied_reports_reason_found_after_failure(monkeypatch):
    from extra.core.platform.windows import capture as cap_mod

    states = iter(
        [
            {"interactive": True, "reason": None},  # pre-check: desktop looked fine
            {"interactive": False, "reason": "locked_or_secure_desktop"},  # after BitBlt failed
        ]
    )
    _patch_capture_env(monkeypatch, cap_mod, _access_denied, {})
    monkeypatch.setattr(cap_mod, "get_interactive_desktop_state", lambda: next(states))
    engine = cap_mod.ScreenCaptureEngine()
    try:
        with pytest.raises(NoInteractiveDesktopError) as info:
            engine.capture(0)
    finally:
        engine.close()
    assert info.value.reason == "locked_or_secure_desktop"


@windows_only
def test_other_capture_errors_are_unchanged(monkeypatch):
    from extra.core.platform.windows import capture as cap_mod

    def _boom(_region):
        raise ValueError("unrelated failure")

    _patch_capture_env(monkeypatch, cap_mod, _boom, {"interactive": True, "reason": None})
    engine = cap_mod.ScreenCaptureEngine()
    try:
        with pytest.raises(ValueError, match="unrelated failure"):
            engine.capture(0)
    finally:
        engine.close()


@windows_only
def test_normal_capture_unchanged(monkeypatch):
    from extra.core.platform.windows import capture as cap_mod

    _patch_capture_env(
        monkeypatch,
        cap_mod,
        lambda region: _FakeRawFrame(b"\x10" * (100 * 80 * 4), (100, 80)),
        {"interactive": True, "reason": None},
    )
    engine = cap_mod.ScreenCaptureEngine()
    try:
        res = engine.capture(0)
    finally:
        engine.close()
    assert (res.width, res.height) == (100, 80)


# ── MCP tool and relay mapping ──────────────────────────────────────────────────


def test_screenshot_tool_returns_structured_error(monkeypatch):
    from extra.mcp import server as mcp_server

    def _raise(**_kwargs):
        raise NoInteractiveDesktopError("session_disconnected", detail=_RAW_GDI_ERROR)

    monkeypatch.setattr(mcp_server, "capture_screen", _raise)
    tool = getattr(mcp_server.extra_screenshot, "fn", mcp_server.extra_screenshot)
    res = tool(auto_distill=False)
    assert res["error_code"] == NO_INTERACTIVE_DESKTOP
    assert res["reason"] == "session_disconnected"
    assert res["success"] is False
    assert "Access is denied" not in res["error"]


def test_relay_maps_error_to_structured_outcome(monkeypatch):
    from extra.relay import client as relay_client

    def _executor(_name, _args):
        raise NoInteractiveDesktopError("locked_or_secure_desktop", detail=_RAW_GDI_ERROR)

    monkeypatch.setattr(relay_client, "_CUSTOM_TOOL_EXECUTOR", _executor)
    out = asyncio.run(relay_client.execute_local_tool("extra_screenshot", {}))
    assert out["success"] is False
    assert out["error_code"] == NO_INTERACTIVE_DESKTOP
    assert out["reason"] == "locked_or_secure_desktop"
