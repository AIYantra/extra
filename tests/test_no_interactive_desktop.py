"""
CP-06: report `no_interactive_desktop` (with a reason) instead of a raw GDI "Access is denied".
Windows APIs are mocked; the error type and MCP/relay mapping are platform-independent.
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass
from types import SimpleNamespace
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
        (0, "Screen-saver", False, "locked_or_secure_desktop"),
        (0, "Disconnect", False, "locked_or_secure_desktop"),
        (0, "Default", True, None),
        (0, "CustomDesktop1", True, None),  # another named desktop: not known to be locked, fail open
        (0, None, True, None),  # desktop opened but its name couldn't be read: unknown, fail open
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


def _fake_user32(handle, closed):
    """Stand-in for ctypes.windll.user32 with OpenInputDesktop/CloseDesktop (argtypes are settable)."""

    def open_input_desktop(_flags, _inherit, _access):
        return handle

    def close_desktop(h_desk):
        closed.append(h_desk)
        return True

    return SimpleNamespace(OpenInputDesktop=open_input_desktop, CloseDesktop=close_desktop)


@windows_only
@pytest.mark.parametrize(
    ("handle", "queried_name", "expected"),
    [
        (0, "unused", ""),  # OpenInputDesktop returned NULL: can't open the input desktop
        (0x1234, "", None),  # opened, but the name query failed: unknown, not ''
        (0x1234, "Default", "Default"),
    ],
)
def test_input_desktop_name_separates_null_handle_from_failed_name_query(
    monkeypatch, handle, queried_name, expected
):
    from extra.core.platform.windows import geometry

    closed = []
    monkeypatch.setattr(geometry, "user32", _fake_user32(handle, closed))
    monkeypatch.setattr(geometry, "_get_desktop_name", lambda _h: queried_name)
    assert geometry._input_desktop_name() == expected
    assert closed == ([handle] if handle else [])


@windows_only
def test_failed_desktop_name_query_fails_open(monkeypatch):
    """D1: an input desktop that opened but whose name can't be read is not reported as locked."""
    from extra.core.platform.windows import geometry

    monkeypatch.setattr(geometry, "_wts_session_id_for_current_process", lambda: 1)
    monkeypatch.setattr(geometry, "_wts_connect_state", lambda sid: 0)  # WTSActive
    monkeypatch.setattr(geometry, "user32", _fake_user32(0x1234, []))
    monkeypatch.setattr(geometry, "_get_desktop_name", lambda _h: "")
    state = geometry.get_interactive_desktop_state()
    assert state["interactive"] is True
    assert state["reason"] is None
    assert state["input_desktop"] is None

    # A NULL handle from OpenInputDesktop still means the secure desktop is showing.
    monkeypatch.setattr(geometry, "user32", _fake_user32(0, []))
    state = geometry.get_interactive_desktop_state()
    assert state["interactive"] is False
    assert state["reason"] == "locked_or_secure_desktop"


# ── Capture engine ──────────────────────────────────────────────────────────────


@dataclass
class _FakeRawFrame:
    bgra: bytes
    size: tuple[int, int]


def _patch_capture_env(monkeypatch, cap_mod, grab_fn: Any, state: dict) -> list:
    """Mocks the capture backend. Returns a list that records each session-state probe."""
    mon = MonitorInfo(0, 0, 0, 100, 80, 100, 80, True, r"\\.\DISPLAY1", 96, 96, 1.0)
    monkeypatch.setattr(cap_mod, "ensure_dpi_aware", lambda: True)
    monkeypatch.setattr(cap_mod, "attach_input_desktop", lambda prefer_virtual=False: True)
    monkeypatch.setattr(cap_mod, "get_monitors_info", lambda: [mon])
    monkeypatch.setattr(cap_mod, "get_primary_monitor", lambda: mon)
    probes: list = []

    def _probe_state():
        probes.append(dict(state))
        return dict(state)

    monkeypatch.setattr(cap_mod, "get_interactive_desktop_state", _probe_state)

    class _FakeMSS:
        def grab(self, region):
            return grab_fn(region)

        def close(self):
            pass

    monkeypatch.setattr(cap_mod.mss, "MSS", _FakeMSS)
    return probes


def _access_denied(_region):
    from mss.exception import ScreenShotError

    raise ScreenShotError(_RAW_GDI_ERROR, details={"error_code": 5, "error_msg": "Access is denied."})


@windows_only
def test_disconnected_session_reported_after_denied_grab(monkeypatch):
    """D17: the session is probed once, after the grab is denied, and supplies the reason."""
    from extra.core.platform.windows import capture as cap_mod

    calls = []

    def _grab(region):
        calls.append(region)
        _access_denied(region)

    probes = _patch_capture_env(
        monkeypatch, cap_mod, _grab, {"interactive": False, "reason": "session_disconnected"}
    )
    engine = cap_mod.ScreenCaptureEngine()
    try:
        with pytest.raises(NoInteractiveDesktopError) as info:
            engine.capture(0)
    finally:
        engine.close()
    assert info.value.reason == "session_disconnected"
    assert info.value.detail == _RAW_GDI_ERROR
    assert len(calls) == 1
    assert len(probes) == 1


@windows_only
def test_successful_grab_does_not_probe_session(monkeypatch):
    """D17: no WTS / input-desktop probe runs on the normal capture path."""
    from extra.core.platform.windows import capture as cap_mod

    probes = _patch_capture_env(
        monkeypatch,
        cap_mod,
        lambda region: _FakeRawFrame(b"\x10" * (100 * 80 * 4), (100, 80)),
        {"interactive": False, "reason": "session_disconnected"},
    )
    engine = cap_mod.ScreenCaptureEngine()
    try:
        for _ in range(3):
            res = engine.capture(0)
            assert (res.width, res.height) == (100, 80)
    finally:
        engine.close()
    assert probes == []


@windows_only
def test_unrelated_access_denied_text_is_not_rewritten(monkeypatch):
    """D16: only Win32 ERROR_ACCESS_DENIED (or mss's own error text) becomes no_interactive_desktop."""
    from extra.core.platform.windows import capture as cap_mod

    def _unrelated(_region):
        raise RuntimeError("Access is denied: could not read the capture settings file")

    probes = _patch_capture_env(
        monkeypatch, cap_mod, _unrelated, {"interactive": False, "reason": "session_disconnected"}
    )
    engine = cap_mod.ScreenCaptureEngine()
    try:
        with pytest.raises(RuntimeError, match="capture settings file"):
            engine.capture(0)
    finally:
        engine.close()
    assert probes == []


@windows_only
def test_access_denied_detection_uses_error_codes():
    from mss.exception import ScreenShotError

    from extra.core.platform.windows.capture import _is_access_denied_error

    assert _is_access_denied_error(ScreenShotError(_RAW_GDI_ERROR, details={"error_code": 5}))
    assert _is_access_denied_error(ScreenShotError(_RAW_GDI_ERROR))  # mss text without details
    assert not _is_access_denied_error(ScreenShotError("BitBlt failed.", details={"error_code": 6}))
    win_err = OSError(13, "Access is denied", None, 5)
    assert win_err.winerror == 5
    assert _is_access_denied_error(win_err)
    assert not _is_access_denied_error(RuntimeError("Access is denied"))
    assert not _is_access_denied_error(PermissionError("access is denied"))
    wrapped = RuntimeError("capture failed")
    wrapped.__cause__ = ScreenShotError(_RAW_GDI_ERROR)
    assert _is_access_denied_error(wrapped)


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

    # The only probe runs after BitBlt failed (there is no pre-capture check).
    probes = _patch_capture_env(
        monkeypatch, cap_mod, _access_denied, {"interactive": False, "reason": "locked_or_secure_desktop"}
    )
    engine = cap_mod.ScreenCaptureEngine()
    try:
        with pytest.raises(NoInteractiveDesktopError) as info:
            engine.capture(0)
    finally:
        engine.close()
    assert info.value.reason == "locked_or_secure_desktop"
    assert len(probes) == 1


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


@pytest.mark.parametrize("is_async", [False, True])
def test_registered_executor_structured_result_is_the_outcome(monkeypatch, is_async):
    """D2: a structured no_interactive_desktop result from a registered executor isn't wrapped as success."""
    from extra.relay import client as relay_client

    payload = NoInteractiveDesktopError("session_disconnected", detail=_RAW_GDI_ERROR).to_dict()

    def _sync_executor(_name, _args):
        return dict(payload)

    async def _async_executor(_name, _args):
        return dict(payload)

    monkeypatch.setattr(
        relay_client, "_CUSTOM_TOOL_EXECUTOR", _async_executor if is_async else _sync_executor
    )
    out = asyncio.run(relay_client.execute_local_tool("extra_screenshot", {}))
    assert out == payload
    assert "result" not in out


def test_registered_executor_normal_result_still_wrapped(monkeypatch):
    from extra.relay import client as relay_client

    monkeypatch.setattr(relay_client, "_CUSTOM_TOOL_EXECUTOR", lambda _name, _args: {"pressed": True})
    out = asyncio.run(relay_client.execute_local_tool("extra_hotkey", {"keys": ["ctrl", "s"]}))
    assert out == {"success": True, "result": {"pressed": True}}


def _patch_click_path(monkeypatch, mcp_server, clicks: list) -> None:
    """Mocks extra_click's environment so its first capture raises NoInteractiveDesktopError."""

    def _raise(**_kwargs):
        raise NoInteractiveDesktopError("session_disconnected", detail=_RAW_GDI_ERROR)

    monkeypatch.setattr(mcp_server, "capture_screen", _raise)
    monkeypatch.setattr(mcp_server, "ensure_dpi_aware", lambda *a, **k: True)
    monkeypatch.setattr(mcp_server, "attach_input_desktop", lambda *a, **k: True)
    monkeypatch.setattr(mcp_server, "_firewall_block_response", lambda *a, **k: None)
    monkeypatch.setattr(mcp_server, "get_foreground_window", lambda *a, **k: None)
    monkeypatch.setattr(mcp_server, "mouse_click", lambda *a, **k: clicks.append((a, k)))
    monkeypatch.setattr(mcp_server._stall_breaker, "check_safety_abort", lambda: None)


def test_click_verify_path_returns_structured_error(monkeypatch):
    """D18: a capture inside click verification returns the structured error through the MCP tool path."""
    from extra.mcp import server as mcp_server
    from extra.mcp.tool_profiles import apply_tool_profile, call_catalog_tool

    clicks: list = []
    _patch_click_path(monkeypatch, mcp_server, clicks)
    if mcp_server.server._tool_manager.get_tool("extra_click") is None:
        apply_tool_profile(mcp_server.server, "core")

    result = asyncio.run(mcp_server.server.call_tool("extra_click", {"x": 10, "y": 20, "human_like": False}))
    assert result.is_error is False
    structured = result.structured_content
    # The SDK wraps Dict[str, Any] tool output as {"result": ...}; the text block carries the dict itself.
    payload = structured["result"] if set(structured) == {"result"} else structured
    assert payload["error_code"] == NO_INTERACTIVE_DESKTOP
    assert payload["reason"] == "session_disconnected"
    assert payload["success"] is False
    assert "Access is denied" not in payload["error"]
    assert json.loads(result.content[0].text) == payload

    # The progressive-disclosure path (extra_call_tool) uses the same registered tool.
    via_catalog = asyncio.run(
        call_catalog_tool(
            "extra_click", {"x": 10, "y": 20, "human_like": False}, mcp_server=mcp_server.server
        )
    )
    assert via_catalog["error_code"] == NO_INTERACTIVE_DESKTOP
    # The pre-click capture failed, so no input was sent.
    assert clicks == []
