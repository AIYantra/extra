"""Regression tests verifying Batch 1 Ghost Mode & PiP removal and control-plane fixes."""

from __future__ import annotations

import http.client
import json
import re
import sys
import threading
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from extra.core.mode import ExecutionMode, get_execution_mode, set_execution_mode
from extra.core.platform.base import UIElement, WindowInfo
from extra.mcp import server as mcp_server_mod


def _load_run_app_module():
    import importlib.util

    run_app_path = Path(__file__).resolve().parents[2] / "app" / "run_app.py"
    spec = importlib.util.spec_from_file_location("extra_cockpit_run_app", run_app_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_removed_ghost_and_pip_routes_return_404_json_on_mcp_and_cockpit(monkeypatch) -> None:
    monkeypatch.setenv("EXTRA_AUTH_TOKEN", "audit-secret-token")
    app = mcp_server_mod.create_unified_mcp_app()
    authed = mcp_server_mod.BearerAuthASGIMiddleware(app, token="audit-secret-token")
    client = TestClient(authed)
    headers = {"Authorization": "Bearer audit-secret-token", "Host": "127.0.0.1:8000"}

    for removed_path in ("/api/ghost/status", "/api/extra/ghost/status", "/api/pip/status"):
        resp = client.get(removed_path, headers=headers)
        assert resp.status_code == 404
        assert resp.headers.get("content-type", "").startswith("application/json")
        assert resp.json()["status"] == "error"

    run_app = _load_run_app_module()
    httpd = HTTPServer(("127.0.0.1", 0), run_app.SPAHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        for removed_path in ("/api/ghost/status", "/api/extra/ghost/status", "/api/pip/status"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request("GET", removed_path, headers={"Host": f"127.0.0.1:{port}"})
            res = conn.getresponse()
            body = json.loads(res.read().decode("utf-8"))
            conn.close()
            assert res.status == 404
            assert body["status"] == "error"

        # Verify panic-stop / resume fail closed (503) instead of faking 200 OK when :8000 is down
        with patch.object(run_app, "_proxy_engine_json", return_value=(None, None)):
            for control_path in ("/api/extra/panic-stop", "/api/extra/resume"):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request(
                    "POST",
                    control_path,
                    body=b"{}",
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": f"http://127.0.0.1:{port}",
                        "Content-Type": "application/json",
                        "Content-Length": "2",
                    },
                )
                res = conn.getresponse()
                body = json.loads(res.read().decode("utf-8"))
                conn.close()
                assert res.status == 503
                assert body["status"] == "error"
                assert body["engine_online"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_panic_stop_resume_telemetry_and_speed_mode_sync(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("EXTRA_AUTH_TOKEN", "audit-secret-token")
    fake_home = tmp_path / "home"
    (fake_home / ".extra").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    prev_mode = get_execution_mode()
    prev_engine_paused = mcp_server_mod._is_engine_paused
    prev_breaker_paused = mcp_server_mod._stall_breaker.is_paused

    try:
        app = mcp_server_mod.create_unified_mcp_app()
        authed = mcp_server_mod.BearerAuthASGIMiddleware(app, token="audit-secret-token")
        client = TestClient(authed)
        auth_headers = {"Authorization": "Bearer audit-secret-token", "Host": "127.0.0.1:8000"}

        # /api/speed-mode requires Bearer auth when EXTRA_AUTH_TOKEN is configured
        unauth = client.post("/api/speed-mode", json={"mode": "turbo"}, headers={"Host": "127.0.0.1:8000"})
        assert unauth.status_code == 401

        # /api/config/sync updates active execution mode in memory immediately
        sync_resp = client.post(
            "/api/config/sync",
            json={"speed_mode": "turbo", "is_local_mode": True},
            headers=auth_headers,
        )
        assert sync_resp.status_code == 200
        assert get_execution_mode() == ExecutionMode.TURBO

        # Hardware kill-switch pause on _stall_breaker propagates into /api/telemetry
        mcp_server_mod._is_engine_paused = False
        mcp_server_mod._stall_breaker.is_paused = True
        tel_resp = client.get("/api/telemetry", headers=auth_headers)
        assert tel_resp.status_code == 200
        assert tel_resp.json()["is_paused"] is True

        # Panic stop + resume invoke child session cleanup without AttributeError
        panic_resp = client.post("/api/panic-stop", json={}, headers=auth_headers)
        assert panic_resp.status_code == 200
        assert panic_resp.json()["is_paused"] is True

        resume_resp = client.post("/api/resume", json={}, headers=auth_headers)
        assert resume_resp.status_code == 200
        assert resume_resp.json()["is_paused"] is False
    finally:
        set_execution_mode(prev_mode, persist=False)
        mcp_server_mod._is_engine_paused = prev_engine_paused
        mcp_server_mod._stall_breaker.is_paused = prev_breaker_paused


def test_child_session_cancel_active_operations() -> None:
    if sys.platform != "win32":
        pytest.skip("Windows-only child session test")
    from extra.core.platform.windows.child_session import ChildSessionManager

    mgr = ChildSessionManager(desktop_name="Extra_AuditCancelTest")
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.pid = 424242
    mgr._tracked_processes.append(fake_proc)

    res = mgr.cancel_active_operations()
    assert res["cancelled"] is True
    assert 424242 in res["terminated_pids"]
    fake_proc.terminate.assert_called_once()
    assert mgr.is_active() is False


def test_uia_invoke_element_refuses_zero_corner_fallback() -> None:
    if sys.platform != "win32":
        pytest.skip("Windows-only UIA test")
    from extra.core.platform.windows.uia_plane import UIAutomationPlane

    plane = object.__new__(UIAutomationPlane)
    elem = UIElement(
        element_id=99,
        name="ZeroBox",
        control_type="Button",
        bounding_box=(0, 0, 0, 0),
        center=(0, 0),
        raw_element=None,
    )
    plane._cached_elements = {99: elem}
    with patch("extra.core.platform.windows.uia_plane.mouse_click") as mock_click:
        ok = UIAutomationPlane.invoke_element(plane, 99)
    assert ok is False
    mock_click.assert_not_called()


def test_confirm_modal_uses_get_foreground_window() -> None:
    win = WindowInfo(
        hwnd=555,
        title="Telegram Desktop",
        class_name="QtWindow",
        process_id=1234,
        process_name="Telegram.exe",
        rect=(0, 0, 800, 600),
        is_visible=True,
        is_minimized=False,
    )
    with (
        patch.object(mcp_server_mod._stall_breaker, "check_safety_abort"),
        patch.object(mcp_server_mod, "extra_click_element", return_value={"success": True}),
        patch.object(mcp_server_mod, "get_foreground_window", return_value=win),
    ):
        res = mcp_server_mod.extra_confirm_modal(action="send")
    assert res["success"] is True
    assert res["modal_dismissed"] is True
    assert res["active_window"] == "Telegram Desktop"


def test_ui_catalog_matches_backend_tools_and_zero_arg_child_status() -> None:
    from extra.mcp.tool_profiles import get_catalog_names

    tsx = (
        Path(__file__).resolve().parents[2] / "app" / "src" / "components" / "dashboard" / "McpToolsView.tsx"
    ).read_text(encoding="utf-8")
    tool_ids = re.findall(r'id:\s*"(extra_[^"]+)"', tsx)
    catalog_names = get_catalog_names()
    assert len(tool_ids) == len(catalog_names)
    assert set(tool_ids) == set(catalog_names)
    assert "extra_pip_control" not in tool_ids
    assert not any("ghost" in name for name in tool_ids)
    match = re.search(
        r'id:\s*"extra_child_session_status"[\s\S]*?example:\s*["\']([^"\']*)["\']',
        tsx,
    )
    assert match is not None and match.group(1) == "{}"


def test_run_app_resolves_repo_src_before_legacy_home_app_clone() -> None:
    run_app = _load_run_app_module()
    expected_src = Path(__file__).resolve().parents[2] / "src"
    assert run_app._resolve_extra_src().resolve() == expected_src.resolve()


def test_local_control_routes_enforce_csrf_and_bearer_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """CRITICAL regression: mutating/privileged local control routes must call _authorize_local_control_request."""
    monkeypatch.delenv("EXTRA_AUTH_TOKEN", raising=False)
    app = mcp_server_mod.create_unified_mcp_app()
    client = TestClient(app)

    mutating_routes = [
        ("/api/dispatch", {"task": "open calc"}),
        ("/api/reveal", {"path": "C:/temp/demo.txt"}),
        ("/api/relay/start", {}),
        ("/api/relay/stop", {}),
        ("/api/autostart", {"enabled": True}),
        ("/api/clients/configure", {"client": "cursor"}),
        ("/api/indicators/test", {}),
        ("/api/indicators/pulse", {"status": "idle"}),
    ]
    read_routes = ["/api/relay/ping", "/api/autostart", "/api/clients"]

    for route, payload in mutating_routes:
        r_evil = client.post(
            route,
            json=payload,
            headers={"Host": "127.0.0.1:8000", "Origin": "https://evil.example"},
        )
        assert r_evil.status_code == 403, (
            f"Expected 403 on evil Origin for POST {route}, got {r_evil.status_code}"
        )

        r_null = client.post(
            route,
            json=payload,
            headers={"Host": "127.0.0.1:8000", "Origin": "null"},
        )
        assert r_null.status_code == 403, (
            f"Expected 403 on null Origin for POST {route}, got {r_null.status_code}"
        )

        r_sec = client.post(
            route,
            json=payload,
            headers={"Host": "127.0.0.1:8000", "Sec-Fetch-Site": "cross-site"},
        )
        assert r_sec.status_code == 403, (
            f"Expected 403 on cross-site for POST {route}, got {r_sec.status_code}"
        )

        r_txt = client.post(
            route,
            content=json.dumps(payload),
            headers={"Host": "127.0.0.1:8000", "Content-Type": "text/plain"},
        )
        assert r_txt.status_code == 415, f"Expected 415 on text/plain POST {route}, got {r_txt.status_code}"

    for route in read_routes:
        r_evil_get = client.get(
            route,
            headers={"Host": "127.0.0.1:8000", "Origin": "https://evil.example"},
        )
        assert r_evil_get.status_code == 403, (
            f"Expected 403 on evil Origin for GET {route}, got {r_evil_get.status_code}"
        )

    # When EXTRA_AUTH_TOKEN is configured, missing Bearer fails closed with 401
    monkeypatch.setenv("EXTRA_AUTH_TOKEN", "ctrl-secret-123")
    authed_app = mcp_server_mod.BearerAuthASGIMiddleware(
        mcp_server_mod.create_unified_mcp_app(), token="ctrl-secret-123"
    )
    no_auth_client = TestClient(mcp_server_mod.create_unified_mcp_app())
    for route, payload in mutating_routes:
        r_unauth = no_auth_client.post(route, json=payload, headers={"Host": "127.0.0.1:8000"})
        assert r_unauth.status_code == 401, (
            f"Expected 401 without token on POST {route}, got {r_unauth.status_code}"
        )
    for route in read_routes:
        r_unauth_get = no_auth_client.get(route, headers={"Host": "127.0.0.1:8000"})
        assert r_unauth_get.status_code == 401, (
            f"Expected 401 without token on GET {route}, got {r_unauth_get.status_code}"
        )
    # Health/relay status remain public metadata routes
    assert (
        TestClient(authed_app).get("/api/relay/status", headers={"Host": "127.0.0.1:8000"}).status_code == 200
    )


def test_cross_platform_cancel_check_and_linux_cursor_default() -> None:
    import ast

    from extra.core.platform.linux import geometry as linux_geo
    from extra.core.platform.macos import input_engine as macos_ie

    plat_root = Path(__file__).resolve().parents[2] / "src" / "extra" / "core" / "platform"
    for plat in ("windows", "linux", "macos"):
        tree = ast.parse((plat_root / plat / "input_engine.py").read_text(encoding="utf-8"))
        top_funcs = {
            node.name: [arg.arg for arg in node.args.args + node.args.kwonlyargs]
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        assert "cancel_check" in top_funcs["mouse_stroke"], plat
        assert "cancel_check" in top_funcs["execute_batch_actions"], plat

    macos_tree = ast.parse((plat_root / "macos" / "input_engine.py").read_text(encoding="utf-8"))
    mac_cls = next(n for n in macos_tree.body if isinstance(n, ast.ClassDef) and n.name == "MacInputEngine")
    mac_methods = {
        m.name: [a.arg for a in m.args.args + m.args.kwonlyargs]
        for m in mac_cls.body
        if isinstance(m, ast.FunctionDef)
    }
    assert "cancel_check" in mac_methods["execute_batch_actions"]

    aborted = macos_ie.execute_batch_actions(
        [{"action": "sleep", "ms": 1}],
        auto_settle=False,
        auto_distill=False,
        cancel_check=lambda: True,
    )
    assert aborted["success"] is False
    assert aborted["aborted"] is True

    lx, ly = linux_geo._software_cursor_pos
    assert lx > 3 and ly > 3
