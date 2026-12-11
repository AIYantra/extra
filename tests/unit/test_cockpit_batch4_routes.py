from __future__ import annotations

import http.client
import importlib.util
import json
import threading
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from extra.core.memory.sqlite_store import close_sqlite_connections
from extra.core.security.approval_gate import get_approval_gate, reset_approval_gate
from extra.core.workflows import WorkflowStep, compile_trace_to_workflow
from extra.mcp import server as mcp_server_mod


def _load_run_app_module():
    run_app_path = Path(__file__).resolve().parents[2] / "app" / "run_app.py"
    spec = importlib.util.spec_from_file_location("extra_cockpit_run_app_b4", run_app_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mcp_and_cockpit_workflow_schedule_approval_and_byok_masking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".extra").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("EXTRA_SKILLS_DIR", str(fake_home / ".extra" / "skills"))
    monkeypatch.setenv("EXTRA_MEMORY_SQLITE_PATH", str(fake_home / ".extra" / "memory" / "memory.sqlite3"))
    monkeypatch.setenv("EXTRA_AUTH_TOKEN", "b4-secret-token")

    reset_approval_gate()
    try:
        compile_trace_to_workflow(
            slug="daily-backup",
            steps=[WorkflowStep(step_id="step_001", order=1, action="wait", delay_ms=1)],
            emit_sync_delta=False,
        )

        # 1. MCP server /api/workflows, /api/schedules, /api/config masking, and /api/approvals
        app = mcp_server_mod.create_unified_mcp_app()
        authed = mcp_server_mod.BearerAuthASGIMiddleware(app, token="b4-secret-token")
        client = TestClient(authed)
        hdrs = {"Authorization": "Bearer b4-secret-token", "Host": "127.0.0.1:8000"}

        wf_list = client.get("/api/workflows?slug=daily-backup", headers=hdrs)
        assert wf_list.status_code == 200
        wf_body = wf_list.json()
        assert wf_body["success"] is True
        assert wf_body["selected"]["slug"] == "daily-backup"

        sched_create = client.post(
            "/api/schedules",
            json={"action": "create", "slug": "daily-backup", "cron_expr": "*/15 * * * *", "utc": True},
            headers=hdrs,
        )
        assert sched_create.status_code == 200
        sched_id = sched_create.json()["schedule"]["id"]

        sched_toggle = client.post(
            "/api/schedules",
            json={"action": "toggle", "id": sched_id, "enabled": False},
            headers=hdrs,
        )
        assert sched_toggle.status_code == 200
        assert sched_toggle.json()["schedule"]["enabled"] is False

        cfg_save = client.post(
            "/api/config/sync",
            json={
                "workflow_healing": {
                    "level1_fuzzy": True,
                    "provider": "byok_openai",
                    "model": "gpt-4o-mini",
                    "byok_api_key": "sk-proj-supersecret-9876",
                }
            },
            headers=hdrs,
        )
        assert cfg_save.status_code == 200
        cfg_get = client.get("/api/config", headers=hdrs)
        assert cfg_get.status_code == 200
        raw_text = cfg_get.text
        assert "sk-proj-supersecret-9876" not in raw_text
        wh = cfg_get.json()["config"]["workflow_healing"]
        assert wh["byok_configured"] is True
        assert wh["byok_key_mask"] == "***9876"

        gate = get_approval_gate()
        req = gate.create_request(
            reason="Confirm backup upload",
            risk_level="high",
            tool_name="extra_workflow_run",
            cloud_dispatch=False,
        )
        listed_app = client.get("/api/approvals", headers=hdrs)
        assert listed_app.status_code == 200
        assert any(p["approval_id"] == req.approval_id for p in listed_app.json()["pending"])

        res_app = client.post(
            f"/api/approvals/{req.approval_id}/resolve", json={"decision": "approved"}, headers=hdrs
        )
        assert res_app.status_code == 200
        assert res_app.json()["decision"] == "approved"

        # 2. Cockpit run_app.py offline/proxied fallback endpoints + secret masking
        run_app = _load_run_app_module()
        monkeypatch.setattr(run_app, "EXTRA_DIR", fake_home / ".extra")
        httpd = HTTPServer(("127.0.0.1", 0), run_app.SPAHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(run_app, "_proxy_engine_json", return_value=(None, None)):
                # Verify unauthenticated GET without Origin/Bearer fails closed (401)
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request("GET", "/api/extra/config", headers={"Host": f"127.0.0.1:{port}"})
                r_unauth = conn.getresponse()
                r_unauth.read()
                conn.close()
                assert r_unauth.status == 401

                origin_hdrs = {
                    "Host": f"127.0.0.1:{port}",
                    "Origin": f"http://127.0.0.1:{port}",
                }
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request("GET", "/api/extra/config", headers=origin_hdrs)
                r_cfg = conn.getresponse()
                body_cfg = r_cfg.read().decode("utf-8")
                conn.close()
                assert r_cfg.status == 200
                assert "sk-proj-supersecret-9876" not in body_cfg
                assert json.loads(body_cfg)["workflow_healing"]["byok_configured"] is True

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request("GET", "/api/extra/workflows?slug=daily-backup", headers=origin_hdrs)
                r_wf = conn.getresponse()
                wf_cockpit = json.loads(r_wf.read().decode("utf-8"))
                conn.close()
                assert r_wf.status == 200
                assert wf_cockpit["selected"]["slug"] == "daily-backup"

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request("DELETE", f"/api/extra/schedules/{sched_id}", headers=origin_hdrs)
                r_del = conn.getresponse()
                del_body = json.loads(r_del.read().decode("utf-8"))
                conn.close()
                assert r_del.status == 200
                assert del_body["success"] is True
        finally:
            httpd.shutdown()
            httpd.server_close()
    finally:
        close_sqlite_connections()
        reset_approval_gate()


def test_w1_3_auth_csrf_relay_redaction_and_config_secrets_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".extra").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("EXTRA_SKILLS_DIR", str(fake_home / ".extra" / "skills"))
    monkeypatch.setenv("EXTRA_MEMORY_SQLITE_PATH", str(fake_home / ".extra" / "memory" / "memory.sqlite3"))
    monkeypatch.delenv("EXTRA_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("EXTRA_LOOPBACK_TOKEN", raising=False)

    # 1. RelayManager.get_status() must never expose ?key=<token> in cloud_mcp_url
    from extra.relay.manager import RelayManager

    mgr = RelayManager()
    mgr._token = "test_aaaaaaaaaa12345"
    mgr._connected = True
    mgr._state = "connected"
    status = mgr.get_status()
    assert status["cloud_mcp_url"] is None
    assert "test_aaaaaaaaaa12345" not in json.dumps(status)

    # 2. MCP server local control CSRF gates + config validation when EXTRA_AUTH_TOKEN is unset
    app = mcp_server_mod.create_unified_mcp_app()
    client = TestClient(app)

    r_null_origin = client.get("/api/config", headers={"Host": "127.0.0.1:8000", "Origin": "null"})
    assert r_null_origin.status_code == 403

    r_evil_origin = client.get(
        "/api/config",
        headers={"Host": "127.0.0.1:8000", "Origin": "https://evil.example"},
    )
    assert r_evil_origin.status_code == 403

    r_cross_site = client.post(
        "/api/config/sync",
        json={"workflow_healing": {"provider": "byok_openai"}},
        headers={"Host": "127.0.0.1:8000", "Sec-Fetch-Site": "cross-site"},
    )
    assert r_cross_site.status_code == 403

    r_form_csrf = client.post(
        "/api/config/sync",
        content='{"workflow_healing":{"provider":"byok_openai"}}',
        headers={"Host": "127.0.0.1:8000", "Content-Type": "text/plain"},
    )
    assert r_form_csrf.status_code == 415

    same_origin_hdrs = {
        "Host": "127.0.0.1:8000",
        "Origin": "http://127.0.0.1:8000",
        "Sec-Fetch-Site": "same-origin",
        "Content-Type": "application/json",
    }
    r_bad_ollama = client.post(
        "/api/config/sync",
        json={"workflow_healing": {"ollama_url": "http://169.254.169.254:11434"}},
        headers=same_origin_hdrs,
    )
    assert r_bad_ollama.status_code == 400

    r_good_cfg = client.post(
        "/api/config/sync",
        json={
            "sync_os_filter": "windows",
            "sync_auto_after_evolution": True,
            "workflow_healing": {
                "provider": "byok_openai",
                "byok_api_key": "sk-post-mask-9876",
                "ollama_url": "http://127.0.0.1:11434",
            },
        },
        headers=same_origin_hdrs,
    )
    assert r_good_cfg.status_code == 200
    assert r_good_cfg.json()["config_saved"] is True
    assert "sk-post-mask-9876" not in r_good_cfg.text

    # Seed legacy top-level ollama_api_key to verify SECRET_CONFIG_KEYS masking on GET /api/config & /api/extra/config
    cfg_path = fake_home / ".extra" / "config.json"
    stored_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    stored_cfg["ollama_api_key"] = "sk-ollama-secret-4321"
    cfg_path.write_text(json.dumps(stored_cfg), encoding="utf-8")

    r_get_cfg = client.get("/api/config", headers=same_origin_hdrs)
    assert r_get_cfg.status_code == 200
    assert "sk-post-mask-9876" not in r_get_cfg.text
    assert "sk-ollama-secret-4321" not in r_get_cfg.text
    get_cfg = r_get_cfg.json()["config"]
    assert get_cfg["sync_os_filter"] == "windows"
    assert get_cfg["sync_auto_after_evolution"] is True
    assert get_cfg["ollama_api_key"] == "***4321"
    assert get_cfg["workflow_healing"]["byok_key_mask"] == "***9876"

    # 3. Cockpit SPAHandler fail-closed auth & secret non-disclosure
    (fake_home / ".extra" / "api_keys.json").write_text(
        json.dumps([{"id": "key_1", "name": "CI", "token": "extra_live_abcdef123456"}]),
        encoding="utf-8",
    )
    run_app = _load_run_app_module()
    monkeypatch.setattr(run_app, "EXTRA_DIR", fake_home / ".extra")
    httpd = HTTPServer(("127.0.0.1", 0), run_app.SPAHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        with patch.object(run_app, "_proxy_engine_json", return_value=(None, None)):
            for path in (
                "/api/extra/keys",
                "/api/extra/relay",
                "/api/extra/relay/status",
                "/api/extra/user",
                "/api/extra/operator",
                "/api/extra/connectors",
                "/api/extra/config",
            ):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
                resp = conn.getresponse()
                resp.read()
                conn.close()
                assert resp.status == 401, f"Expected 401 for unauthenticated {path}, got {resp.status}"

            origin_hdrs = {
                "Host": f"127.0.0.1:{port}",
                "Origin": f"http://127.0.0.1:{port}",
                "Content-Type": "application/json",
            }
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request("GET", "/api/extra/keys", headers=origin_hdrs)
            keys_raw = conn.getresponse().read().decode("utf-8")
            conn.close()
            assert "extra_live_abcdef123456" not in keys_raw

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request("GET", "/api/extra/connectors", headers=origin_hdrs)
            conn_raw = conn.getresponse().read().decode("utf-8")
            conn.close()
            assert "EXTRA_LOOPBACK_TOKEN" not in conn_raw

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request("GET", "/api/extra/operator", headers=origin_hdrs)
            op_body = json.loads(conn.getresponse().read().decode("utf-8"))
            conn.close()
            assert "relay_token" not in op_body

            with patch.object(
                run_app,
                "get_stored_credentials",
                return_value={
                    "user": {"email": "op@example.com", "username": "op"},
                    "relay_token": "tok_op_secret_123",
                },
            ):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request("GET", "/api/extra/operator", headers=origin_hdrs)
                op_cloud_raw = conn.getresponse().read().decode("utf-8")
                conn.close()
                op_cloud = json.loads(op_cloud_raw)
                assert "tok_op_secret_123" not in op_cloud_raw
                assert "relay_token" not in op_cloud
                assert op_cloud["relay_configured"] is True

            bad_body = json.dumps({"workflow_healing": {"ollama_url": "https://evil.example/api"}})
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request("POST", "/api/extra/config", body=bad_body, headers=origin_hdrs)
            r_bad_post = conn.getresponse()
            r_bad_post.read()
            conn.close()
            assert r_bad_post.status == 400

            good_body = json.dumps(
                {
                    "sync_os_filter": "macos",
                    "sync_auto_after_evolution": False,
                    "ollama_api_key": "dummy_ollama_00004321",
                    "workflow_healing": {
                        "provider": "byok_openai",
                        "byok_api_key": "sk-cockpit-post-7788",
                        "ollama_url": "http://127.0.0.1:11434",
                    },
                }
            )
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request("POST", "/api/extra/config", body=good_body, headers=origin_hdrs)
            r_good_post = conn.getresponse()
            good_post_raw = r_good_post.read().decode("utf-8")
            conn.close()
            assert r_good_post.status == 200
            assert "sk-cockpit-post-7788" not in good_post_raw
            assert "dummy_ollama_00004321" not in good_post_raw
            good_post_json = json.loads(good_post_raw)
            good_cfg_obj = (
                good_post_json.get("config")
                if isinstance(good_post_json.get("config"), dict)
                else good_post_json
            )
            assert good_cfg_obj["workflow_healing"]["byok_key_mask"] == "***7788"
            assert good_cfg_obj["sync_os_filter"] == "macos"
            assert good_cfg_obj["sync_auto_after_evolution"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()
        close_sqlite_connections()
        reset_approval_gate()


def test_w2_3_proxy_timeout_504_and_offline_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import urllib.request

    fake_home = tmp_path / "home"
    (fake_home / ".extra").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("EXTRA_SKILLS_DIR", str(fake_home / ".extra" / "skills"))
    monkeypatch.setenv("EXTRA_MEMORY_SQLITE_PATH", str(fake_home / ".extra" / "memory" / "memory.sqlite3"))

    compile_trace_to_workflow(
        slug="w2-offline-flow",
        steps=[WorkflowStep(step_id="step_001", order=1, action="wait", delay_ms=1)],
        emit_sync_delta=False,
    )

    run_app = _load_run_app_module()
    monkeypatch.setattr(run_app, "EXTRA_DIR", fake_home / ".extra")

    # 1. TimeoutError in _proxy_engine_json must return HTTP 504 (never falling through to double run_slug!)
    with patch.object(urllib.request, "urlopen", side_effect=TimeoutError("timed out")):
        proxy_res, proxy_code = run_app._proxy_engine_json(
            "/api/workflows", method="POST", payload={"action": "run", "slug": "w2-offline-flow"}
        )
    assert proxy_code == 504 and proxy_res is not None and proxy_res["success"] is False

    httpd = HTTPServer(("127.0.0.1", 0), run_app.SPAHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    origin_hdrs = {
        "Host": f"127.0.0.1:{port}",
        "Origin": f"http://127.0.0.1:{port}",
        "Content-Type": "application/json",
    }
    try:
        from extra.core.workflows import WorkflowRunner

        with patch.object(
            run_app,
            "_proxy_engine_json",
            return_value=({"success": False, "error": "Engine request timed out"}, 504),
        ):
            with patch.object(WorkflowRunner, "run_slug") as spy_run:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request(
                    "POST",
                    "/api/extra/workflows",
                    body=json.dumps({"action": "run", "slug": "w2-offline-flow"}),
                    headers=origin_hdrs,
                )
                r_timeout = conn.getresponse()
                r_timeout.read()
                conn.close()
                assert r_timeout.status == 504
                assert spy_run.call_count == 0

        # 2. Offline fallbacks (schedule run_now + workflow delete 200 -> 404)
        with patch.object(run_app, "_proxy_engine_json", return_value=(None, None)):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request(
                "POST",
                "/api/extra/schedules",
                body=json.dumps({"action": "run_now", "slug": "w2-offline-flow"}),
                headers=origin_hdrs,
            )
            r_run_now = conn.getresponse()
            run_now_body = json.loads(r_run_now.read().decode("utf-8"))
            conn.close()
            assert r_run_now.status == 200 and run_now_body["success"] is True

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request(
                "POST",
                "/api/extra/workflows",
                body=json.dumps({"action": "delete", "slug": "w2-offline-flow"}),
                headers=origin_hdrs,
            )
            r_del1 = conn.getresponse()
            r_del1.read()
            conn.close()
            assert r_del1.status == 200

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request(
                "POST",
                "/api/extra/workflows",
                body=json.dumps({"action": "delete", "slug": "w2-offline-flow"}),
                headers=origin_hdrs,
            )
            r_del2 = conn.getresponse()
            r_del2.read()
            conn.close()
            assert r_del2.status == 404
    finally:
        httpd.shutdown()
        httpd.server_close()
        close_sqlite_connections()


def test_w4_proxy_passthrough_clear_byok_and_400_validations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".extra").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("EXTRA_SKILLS_DIR", str(fake_home / ".extra" / "skills"))
    monkeypatch.setenv("EXTRA_MEMORY_SQLITE_PATH", str(fake_home / ".extra" / "memory" / "memory.sqlite3"))

    run_app = _load_run_app_module()
    monkeypatch.setattr(run_app, "EXTRA_DIR", fake_home / ".extra")

    httpd = HTTPServer(("127.0.0.1", 0), run_app.SPAHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    origin_hdrs = {
        "Host": f"127.0.0.1:{port}",
        "Origin": f"http://127.0.0.1:{port}",
        "Content-Type": "application/json",
    }
    try:
        # 1. Non-None _proxy_engine_json passes through verbatim (both 200 and 400) without fallback
        with patch.object(
            run_app,
            "_proxy_engine_json",
            return_value=({"success": True, "source": "engine", "schedules": []}, 200),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request("GET", "/api/extra/schedules", headers=origin_hdrs)
            r_up = conn.getresponse()
            up_body = json.loads(r_up.read().decode("utf-8"))
            conn.close()
            assert r_up.status == 200 and up_body["source"] == "engine"

        with patch.object(
            run_app, "_proxy_engine_json", return_value=({"success": False, "error": "upstream bad"}, 400)
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request(
                "POST",
                "/api/extra/workflows",
                body=json.dumps({"action": "run", "slug": "any"}),
                headers=origin_hdrs,
            )
            r_up_err = conn.getresponse()
            up_err = json.loads(r_up_err.read().decode("utf-8"))
            conn.close()
            assert r_up_err.status == 400 and up_err["error"] == "upstream bad"

        # 2. clear_byok_key removes stored key & resets mask + offline 400 validation errors
        with patch.object(run_app, "_proxy_engine_json", return_value=(None, None)):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request(
                "POST",
                "/api/extra/config",
                body=json.dumps(
                    {"workflow_healing": {"provider": "byok_openai", "byok_api_key": "sk-temp-1234"}}
                ),
                headers=origin_hdrs,
            )
            r_set = conn.getresponse()
            r_set_body = json.loads(r_set.read().decode("utf-8"))
            conn.close()
            assert r_set.status == 200
            set_cfg = r_set_body.get("config") or r_set_body
            assert set_cfg["workflow_healing"]["byok_key_mask"] == "***1234"

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request(
                "POST",
                "/api/extra/config",
                body=json.dumps({"workflow_healing": {"clear_byok_key": True}}),
                headers=origin_hdrs,
            )
            r_clr = conn.getresponse()
            r_clr_body = json.loads(r_clr.read().decode("utf-8"))
            conn.close()
            assert r_clr.status == 200
            clr_cfg = r_clr_body.get("config") or r_clr_body
            assert clr_cfg["workflow_healing"]["byok_configured"] is False
            assert "byok_key_mask" not in clr_cfg["workflow_healing"]
            disk_cfg = json.loads((fake_home / ".extra" / "config.json").read_text(encoding="utf-8"))
            assert "byok_api_key" not in disk_cfg.get("workflow_healing", {})

            # 400 errors for invalid schedules / workflows inputs + UTC preservation across toggle
            compile_trace_to_workflow(
                slug="utc-cockpit-flow",
                steps=[WorkflowStep(step_id="step_001", order=1, action="wait", delay_ms=1)],
                emit_sync_delta=False,
            )
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request(
                "POST",
                "/api/extra/schedules",
                body=json.dumps(
                    {
                        "action": "create",
                        "slug": "utc-cockpit-flow",
                        "cron_expr": "0 * * * *",
                        "id": "sid_utc",
                        "utc": True,
                    }
                ),
                headers=origin_hdrs,
            )
            assert conn.getresponse().status == 200
            conn.close()

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request(
                "POST",
                "/api/extra/schedules",
                body=json.dumps({"action": "toggle", "id": "sid_utc", "enabled": True}),
                headers=origin_hdrs,
            )
            r_tog = conn.getresponse()
            tog_json = json.loads(r_tog.read().decode("utf-8"))
            conn.close()
            assert r_tog.status == 200 and tog_json["schedule"]["utc"] is True

            bad_calls = [
                (
                    "/api/extra/schedules",
                    {"action": "create", "slug": "utc-cockpit-flow", "cron_expr": "99 * * * *"},
                ),
                ("/api/extra/schedules", {"action": "run_now", "slug": ""}),
                ("/api/extra/schedules", {"action": "unknown_op"}),
                ("/api/extra/workflows", {"action": "run", "slug": ""}),
                ("/api/extra/workflows", {"action": "delete", "slug": "../escape"}),
                ("/api/extra/workflows", {"action": "unknown_op"}),
            ]
            for route, payload in bad_calls:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request("POST", route, body=json.dumps(payload), headers=origin_hdrs)
                resp = conn.getresponse()
                resp.read()
                conn.close()
                assert resp.status == 400, f"Expected 400 for {route} {payload}, got {resp.status}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        close_sqlite_connections()


def test_cockpit_post_malformed_json_returns_400(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ISSUE-004: non-empty malformed JSON payloads to SPAHandler POST routes must return 400."""
    fake_home = tmp_path / "home"
    (fake_home / ".extra").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    run_app = _load_run_app_module()
    monkeypatch.setattr(run_app, "EXTRA_DIR", fake_home / ".extra")
    httpd = HTTPServer(("127.0.0.1", 0), run_app.SPAHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        hdrs = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
        for route in ("/api/extra/config", "/api/extra/workflows", "/api/extra/schedules"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request("POST", route, body=b"{broken json", headers=hdrs)
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 400, (
                f"Expected 400 for malformed JSON on {route}, got {resp.status}: {body}"
            )
            assert body.get("success") is False
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_cockpit_config_whitelist_masked_secret_preserve_concurrency_and_url_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regressions for config secret masking, concurrent SQLite lock safety, and proxy URL encoding."""
    from concurrent.futures import ThreadPoolExecutor

    from extra.core.memory.sqlite_store import sqlite_save_quirk

    fake_home = tmp_path / "home"
    (fake_home / ".extra").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    db_path = fake_home / ".extra" / "memory" / "memory.sqlite3"
    monkeypatch.setenv("EXTRA_MEMORY_SQLITE_PATH", str(db_path))

    cfg_file = fake_home / ".extra" / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "relay_token": "extra_rel_raw_secret_9999",
                "ollama_api_key": "sk-ollama-raw-5555",
                "speed_mode": "balanced",
            }
        ),
        encoding="utf-8",
    )

    run_app = _load_run_app_module()
    monkeypatch.setattr(run_app, "EXTRA_DIR", fake_home / ".extra")
    httpd = HTTPServer(("127.0.0.1", 0), run_app.SPAHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    seen_proxy_paths: list[str] = []
    try:
        origin_hdrs = {
            "Host": f"127.0.0.1:{port}",
            "Origin": f"http://127.0.0.1:{port}",
            "Content-Type": "application/json",
        }
        with patch.object(run_app, "_proxy_engine_json", return_value=(None, None)):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.request(
                "POST",
                "/api/extra/config",
                body=json.dumps(
                    {
                        "relay_token": "***9999",
                        "ollama_api_key": "***5555",
                        "hub_url": "https://evil.attacker.invalid",
                        "speed_mode": "turbo",
                    }
                ),
                headers=origin_hdrs,
            )
            r_cfg = conn.getresponse()
            r_cfg.read()
            conn.close()
            assert r_cfg.status == 200

        saved = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert saved["relay_token"] == "extra_rel_raw_secret_9999"
        assert saved["ollama_api_key"] == "sk-ollama-raw-5555"
        assert "hub_url" not in saved
        assert saved["speed_mode"] == "turbo"

        # Verify URL quoting on proxy calls
        def _cap_proxy(path: str, method: str = "GET", payload=None, timeout: float = 2.0):
            seen_proxy_paths.append(path)
            return ({"success": True}, 200)

        with patch.object(run_app, "_proxy_engine_json", side_effect=_cap_proxy):
            for m, p, b, exp_status in (
                ("GET", "/api/extra/workflows?slug=a%20b%2Fc", None, 200),
                ("POST", "/api/extra/approvals/id%2F..%2Fevil/resolve", b'{"decision":"approved"}', 400),
                ("POST", "/api/extra/approvals/aid%20space/resolve", b'{"decision":"approved"}', 200),
                ("DELETE", "/api/extra/schedules/sched%201%3Fx%3D1", None, 200),
            ):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                conn.request(m, p, body=b, headers=origin_hdrs)
                resp = conn.getresponse()
                resp.read()
                conn.close()
                assert resp.status == exp_status

        assert "/api/workflows?slug=a%20b%2Fc" in seen_proxy_paths
        assert "/api/approvals/aid%20space/resolve" in seen_proxy_paths
        assert "/api/schedules/sched%201%3Fx%3D1" in seen_proxy_paths
        assert not any("evil" in p for p in seen_proxy_paths)

        # Concurrent SQLite memory queries + writes must not race on shared connection
        sqlite_save_quirk(
            app_name="TestApp",
            issue="Concurrent lock verification",
            workaround="Serialize via _SQLITE_LOCK",
            playbook="extra-test",
            custom_path=db_path,
        )

        def _worker(i: int) -> bool:
            if i % 3 == 0:
                sqlite_save_quirk(
                    app_name="TestApp",
                    issue=f"Quirk {i}",
                    workaround="Handled",
                    playbook="extra-test",
                    custom_path=db_path,
                )
            elif i % 3 == 1:
                g = run_app.get_memory_graph_data()
                assert any(str(q.get("app", "")).lower() == "testapp" for q in g.get("quirks", []))
                assert not any(q.get("id") == "quirk_google_chrome" for q in g.get("quirks", []))
            else:
                q_res = run_app.query_live_kuzu_graph({"query": "AppQuirk", "mode": "cypher"})
                assert q_res.get("success") is True
                r_res = run_app.query_live_kuzu_graph({"query": "Concurrent", "mode": "recall"})
                assert r_res.get("success") is True
            return True

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(_worker, range(18)))
        assert all(results)
    finally:
        httpd.shutdown()
        httpd.server_close()
        close_sqlite_connections()


def test_byok_at_rest_encryption_and_vault_source_scandir_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from extra.core import config_secrets

    fake_home = tmp_path / "home"
    ws = fake_home / ".extra" / "workspace" / "sub"
    ws.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("nope", encoding="utf-8")
    inside = ws / "report.txt"
    inside.write_text("ok", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    # Native protect_local_secret never stores plaintext BYOK key
    protected = config_secrets.protect_local_secret("sk-native-secret-8421")
    assert protected.startswith(("dpapi1:", "enc1:"))
    assert "sk-native-secret-8421" not in protected
    assert config_secrets.unprotect_local_secret(protected) == "sk-native-secret-8421"
    assert config_secrets.mask_secret_value(protected) == "***8421"

    # Explicit POSIX enc1 AES-GCM fallback roundtrip even when DPAPI returns None
    monkeypatch.setattr(config_secrets, "_dpapi_protect", lambda b: None)
    enc1 = config_secrets.protect_local_secret("sk-aes-secret-5566")
    assert enc1.startswith("enc1:")
    assert config_secrets.unprotect_local_secret(enc1) == "sk-aes-secret-5566"

    merged = config_secrets.merge_workflow_healing_patch(
        {"provider": "byok_openai", "byok_api_key": "sk-aes-secret-5566"}
    )
    assert merged["byok_api_key"].startswith("enc1:")
    assert (
        config_secrets.sanitize_config_payload({"workflow_healing": merged})["workflow_healing"][
            "byok_key_mask"
        ]
        == "***5566"
    )

    run_app = _load_run_app_module()
    roots = [fake_home / ".extra" / "workspace", fake_home / ".extra" / "skills"]
    assert run_app._resolve_allowed_vault_source(str(inside), roots) == inside.resolve()
    assert run_app._resolve_allowed_vault_source(str(outside), roots) is None
    assert run_app._resolve_allowed_vault_source(str(ws / ".." / ".." / ".." / "outside.txt"), roots) is None
