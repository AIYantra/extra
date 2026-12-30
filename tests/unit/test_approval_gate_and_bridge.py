"""Unit tests for P3.2 PendingApprovalGate, shared Firewall HITL chokepoint, and Relay bridge handlers."""

from __future__ import annotations

import io
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image, ImageDraw

from extra.core.platform.base import UIElement
from extra.core.security.approval_gate import (
    MCP_INLINE_WAIT_CEILING_SEC,
    PendingApprovalGate,
    get_approval_gate,
    reset_approval_gate,
)
from extra.core.security.firewall import evaluate_or_request_approval
from extra.core.stall_breaker import EmergencyAbortError, StallBreaker
from extra.mcp import server as mcp_server_mod
from extra.mcp.tool_profiles import apply_tool_profile
from extra.relay.client import execute_bridge_workflow_trigger_sync, handle_bridge_approval_frame


@pytest.fixture(autouse=True)
def _isolated_gate(monkeypatch, tmp_path: Path):
    reset_approval_gate()
    fake_home = tmp_path / "home"
    (fake_home / ".extra").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.delenv("EXTRA_RELAY_TOKEN", raising=False)
    monkeypatch.delenv("EXTRA_FIREWALL_MODE", raising=False)
    yield
    reset_approval_gate()


def test_blocking_wait_resolves_via_ws_frame_and_fails_closed_on_timeout():
    gate = get_approval_gate()
    rec = gate.create_request("Approve wire transfer", risk_level="high", cloud_dispatch=False)

    def _push_decision():
        time.sleep(0.05)
        res = handle_bridge_approval_frame(
            {"approval_id": rec.approval_id, "decision": "approved", "resolved_via": "telegram"}
        )
        assert res["resolved"] is True

    t = threading.Thread(target=_push_decision, daemon=True)
    t.start()
    outcome = gate.wait_for_decision(rec.approval_id, timeout_sec=5.0, mode="blocking", poll_cloud=False)
    t.join(timeout=2.0)

    assert outcome.approved is True
    assert outcome.status == "approved"
    assert outcome.resolved_via == "telegram"

    # Timeout fails closed (denied) and releases WakeGuard active_task lease
    rec2 = gate.create_request("Confirm delete", risk_level="high", cloud_dispatch=False)
    with patch("extra.core.platform.power.get_wake_guard") as mock_wg:
        out2 = gate.wait_for_decision(rec2.approval_id, timeout_sec=0.05, mode="blocking", poll_cloud=False)
        assert out2.approved is False
        assert out2.status == "timeout"
        mock_wg.return_value.release.assert_called_with("active_task")
    assert gate.get_record(rec2.approval_id).status == "denied"


def test_dual_race_single_winner_between_cockpit_and_telegram():
    gate = get_approval_gate()
    rec = gate.create_request("Run batch delete", cloud_dispatch=False)

    results: list[tuple[str, bool]] = []
    barrier = threading.Barrier(2)

    def _cockpit():
        barrier.wait()
        ok = gate.resolve(rec.approval_id, "approved", resolved_via="cockpit")
        results.append(("cockpit", ok))

    def _telegram():
        barrier.wait()
        res = handle_bridge_approval_frame(
            {"approval_id": rec.approval_id, "decision": "denied", "resolved_via": "telegram"}
        )
        results.append(("telegram", bool(res["resolved"])))

    t1 = threading.Thread(target=_cockpit)
    t2 = threading.Thread(target=_telegram)
    t1.start()
    t2.start()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)

    winners = [src for src, won in results if won]
    assert len(winners) == 1
    final_rec = gate.get_record(rec.approval_id)
    assert final_rec is not None
    assert final_rec.resolved_via == winners[0]
    assert final_rec.status in ("approved", "denied")


def test_mcp_inline_wait_caps_at_10s_and_returns_pending_approval():
    gate = get_approval_gate()
    calls: list[float] = []

    rec = gate.create_request("Need human check", cloud_dispatch=False)
    # Clamp timeout verification via real tiny inline wait + explicit wait_sec clamping in MCP tool
    out = gate.wait_for_decision(rec.approval_id, timeout_sec=0.05, mode="mcp_inline", poll_cloud=False)
    assert out.status == "pending_approval"
    assert out.approved is False
    assert out.to_dict()["success"] is True
    assert rec.approval_id in out.resume_poll_hint
    # Record stays pending for subsequent Cockpit/Telegram tap
    assert gate.get_record(rec.approval_id).status == "pending"

    # Verify extra_request_approval tool enforces <= 10.0s inline ceiling (R3)
    orig_wait = gate.wait_for_decision

    def _spy_wait(approval_id: str, timeout_sec: float = 300.0, mode: str = "blocking", **kw):
        calls.append(timeout_sec)
        assert mode == "mcp_inline"
        assert timeout_sec <= MCP_INLINE_WAIT_CEILING_SEC
        return orig_wait(approval_id, timeout_sec=0.02, mode=mode, poll_cloud=False)

    with patch.object(gate, "wait_for_decision", side_effect=_spy_wait):
        tool_res = mcp_server_mod.extra_request_approval(
            reason="Confirm checkout",
            risk_level="high",
            wait_sec=120,
        )
    assert calls == [MCP_INLINE_WAIT_CEILING_SEC]
    assert tool_res["status"] == "pending_approval"
    assert tool_res["success"] is True

    # Resolve out-of-band, then poll via approval_id
    assert gate.resolve(tool_res["approval_id"], "solved", resolved_via="telegram") is True
    polled = mcp_server_mod.extra_request_approval(approval_id=tool_res["approval_id"], wait_sec=1)
    assert polled["status"] == "solved"
    assert polled["approved"] is True
    assert polled["resolved_via"] == "telegram"


def test_privacy_shield_redacts_handoff_preview_and_blocks_sensitive_windows():
    uploaded_payloads: list[tuple[str, bytes]] = []

    def _fake_http(method: str, url: str, body: bytes, headers: dict, timeout: float) -> dict:
        if "/api/action/upload" in url:
            uploaded_payloads.append((url, body))
            return {"success": True, "s3_key": "ephemeral-screenshots/usr_1/hitl_demo.jpg"}
        if "/api/bridge/request-approval" in url:
            parsed = json.loads(body.decode("utf-8"))
            assert "alice@example.com" not in parsed["reason"]
            return {"success": True, "approval_id": "a1b2c3d4e5f6", "dispatched_channel": "telegram"}
        return {}

    # 1. Normal browser window with an OS password field -> redacts password box BEFORE upload
    raw_img = Image.new("RGB", (400, 300), color=(255, 255, 255))
    draw = ImageDraw.Draw(raw_img)
    draw.rectangle([50, 50, 200, 90], fill=(240, 10, 10))
    pw_elem = UIElement(
        element_id=1,
        name="OTP Input",
        control_type="Edit",
        bounding_box=(50, 50, 200, 90),
        center=(125, 70),
        is_password=True,
    )

    gate = PendingApprovalGate(
        token_provider=lambda: "extra_rel_demo_tok",
        http_requester=_fake_http,
        capture_fn=lambda: SimpleNamespace(image=raw_img),
    )

    with (
        patch(
            "extra.core.focus.get_foreground_window",
            return_value=SimpleNamespace(title="Login Portal", process_name="msedge.exe"),
        ),
        patch("extra.core.platform.get_accessibility_plane") as mock_uia,
    ):
        mock_uia.return_value.inspect_window.return_value = [pw_elem]
        rec = gate.create_request(
            reason="Enter OTP for alice@example.com",
            kind="captcha_handoff",
            include_preview=True,
        )

    assert rec.approval_id == "a1b2c3d4e5f6"
    assert rec.dispatched_channel == "telegram"
    assert rec.screenshot_key == "ephemeral-screenshots/usr_1/hitl_demo.jpg"
    assert len(uploaded_payloads) == 1

    # Verify uploaded JPEG has Privacy Shield slate box (15, 23, 42) over password region, NOT red pixels
    uploaded_img = Image.open(io.BytesIO(uploaded_payloads[0][1]))
    r, g, b = uploaded_img.getpixel((125, 70))
    assert r < 40 and g < 45 and b < 70

    # 2. Sensitive window (1Password) -> skips upload completely (0 uploads)
    uploaded_payloads.clear()
    with (
        patch(
            "extra.core.focus.get_foreground_window",
            return_value=SimpleNamespace(title="1Password Vault", process_name="1Password.exe"),
        ),
        patch("extra.core.platform.get_accessibility_plane") as mock_uia,
    ):
        mock_uia.return_value.inspect_window.return_value = []
        rec_blocked = gate.create_request(
            reason="Unlock vault",
            kind="approval",
            include_preview=True,
        )
    assert rec_blocked.screenshot_key == ""
    assert len(uploaded_payloads) == 0


def test_shared_firewall_chokepoint_unattended_secret_and_stall_breaker_handoff(tmp_path: Path):
    audit_log = tmp_path / "firewall_audit.jsonl"

    # 1. Hard blocked process never triggers approval
    hard_block = evaluate_or_request_approval(
        tool_name="extra_launch",
        target_app="keepassxc.exe",
        requires_approval=True,
        cloud_dispatch=False,
        audit_path=audit_log,
    )
    assert hard_block.allowed is False
    assert "blocked_process" in hard_block.matched_rule

    # 2. Unattended secret placeholder fails closed immediately (R6)
    secret_block = evaluate_or_request_approval(
        tool_name="workflow.run",
        unattended=True,
        has_secret_placeholder=True,
        requires_approval=False,
        cloud_dispatch=False,
        audit_path=audit_log,
    )
    assert secret_block.allowed is False
    assert secret_block.action_taken == "secret_input_required"

    # 3. Bulk delete escalation approves cleanly when operator allows
    gate = get_approval_gate()

    def _approve_soon():
        for _ in range(40):
            pending = gate.list_pending()
            if pending:
                gate.resolve(pending[0]["approval_id"], "approved", resolved_via="cockpit")
                return
            time.sleep(0.02)

    threading.Thread(target=_approve_soon, daemon=True).start()
    del_ok = evaluate_or_request_approval(
        tool_name="extra_fs_batch",
        delete_count=12,
        confirm=False,
        caller_context="local",
        wait_sec=3.0,
        cloud_dispatch=False,
        audit_path=audit_log,
    )
    assert del_ok.allowed is True
    assert del_ok.action_taken == "hitl_approved"

    # 4. StallBreaker detects CAPTCHA/2FA and emergency abort wakes pending gate waiters
    breaker = StallBreaker()
    assert breaker.detect_human_handoff_blocker("Cloudflare — Verify you are human") is not None
    rec_wait = gate.create_request("Waiting on CAPTCHA", cloud_dispatch=False)
    with pytest.raises(EmergencyAbortError):
        breaker._abort_with_wake_release("Panic stop test")
    assert gate.get_record(rec_wait.approval_id).status == "aborted"


def test_zero_cost_bridge_workflow_trigger_and_receipt():
    # Invalid / prompt injection rejected at $0 LLM cost
    bad = execute_bridge_workflow_trigger_sync({"slug": "open chrome and buy shoes"})
    assert bad["success"] is False
    assert bad["status"] == "invalid_workflow_slug"
    assert bad["llm_tokens_used"] == 0

    # Missing workflow (pre-Batch 3 or non-existent slug) fails closed with P1.1 receipt
    missing = execute_bridge_workflow_trigger_sync({"slug": "daily-report", "trigger_id": "trg_1"})
    assert missing["success"] is False
    assert missing["status"] == "workflow_not_found"
    assert missing["llm_tokens_used"] == 0
    assert missing["execution_receipt"]["receipt_hash"]

    # Valid injected deterministic runner executes at $0 LLM cost + emits P1.1 receipt
    mock_runner = MagicMock(return_value={"success": True, "status": "completed", "steps_executed": 4})
    ok = execute_bridge_workflow_trigger_sync(
        {"slug": "daily-report", "trigger_id": "trg_2", "source": "telegram"},
        workflow_runner=mock_runner,
    )
    assert ok["success"] is True
    assert ok["llm_tokens_used"] == 0
    assert ok["execution_receipt"]["actions_count"] == 4
    assert ok["execution_receipt"]["receipt_hash"]
    mock_runner.assert_called_once_with(slug="daily-report", trigger_id="trg_2", source="telegram")


def test_r7_mcp_core_profile_stays_13_and_discovers_approval_tool():
    summary = apply_tool_profile(mcp_server_mod.server, "core")
    try:
        assert summary["active_count"] == 13
        assert "extra_request_approval" not in summary["active_tools"]
        search_res = mcp_server_mod.search_tool_catalog(
            "approval", mcp_server=mcp_server_mod.server, activate=False
        )
        assert any(m["name"] == "extra_request_approval" for m in search_res["matches"])
    finally:
        apply_tool_profile(mcp_server_mod.server, "full")


@pytest.mark.parametrize("kind", ["approval", "captcha_handoff", "2fa_handoff", "handoff"])
@pytest.mark.parametrize(
    "outcome_action",
    ["approved", "denied", "solved", "timeout", "abort", "replay", "expire"],
)
def test_state_machine_matrix_all_kinds_and_outcomes(kind: str, outcome_action: str):
    gate = get_approval_gate()
    ttl = 60
    rec = gate.create_request(f"Matrix {kind}", kind=kind, cloud_dispatch=False, ttl_sec=ttl)

    if outcome_action in ("approved", "denied", "solved"):
        assert gate.resolve(rec.approval_id, outcome_action, resolved_via="cockpit") is True
        res = gate.wait_for_decision(rec.approval_id, timeout_sec=0.1, mode="blocking", poll_cloud=False)
        assert res.status == outcome_action
        assert res.approved is (outcome_action in ("approved", "solved"))
        return

    if outcome_action == "replay":
        assert gate.resolve(rec.approval_id, "approved", resolved_via="telegram") is True
        assert gate.resolve(rec.approval_id, "denied", resolved_via="cockpit") is False
        assert gate.get_record(rec.approval_id).status == "approved"
        return

    if outcome_action == "timeout":
        res = gate.wait_for_decision(rec.approval_id, timeout_sec=0.03, mode="blocking", poll_cloud=False)
        assert res.status == "timeout"
        assert res.approved is False
        assert gate.get_record(rec.approval_id).status == "denied"
        return

    if outcome_action == "abort":
        assert gate.abort_all("Emergency matrix abort") == 1
        res = gate.wait_for_decision(rec.approval_id, timeout_sec=0.05, mode="blocking", poll_cloud=False)
        assert res.status == "aborted"
        assert res.approved is False
        return

    if outcome_action == "expire":
        with gate._lock:
            rec.expires_at = time.time() - 5.0
        assert gate.resolve(rec.approval_id, "approved", resolved_via="cockpit") is False
        res = gate.wait_for_decision(rec.approval_id, timeout_sec=0.05, mode="blocking", poll_cloud=False)
        assert res.status == "expired"
        assert res.approved is False


def test_cross_process_disk_ipc_and_remote_rec_is_none_polling(tmp_path: Path):
    import urllib.error

    shared_ipc = tmp_path / "shared_approvals.json"
    gate_a = PendingApprovalGate(state_path=shared_ipc, token_provider=lambda: None)
    gate_b = PendingApprovalGate(state_path=shared_ipc, token_provider=lambda: None)

    rec = gate_a.create_request("Cross-process approval", cloud_dispatch=False)
    assert any(p["approval_id"] == rec.approval_id for p in gate_b.list_pending())

    def _resolve_from_cockpit_proc():
        time.sleep(0.05)
        assert gate_b.resolve(rec.approval_id, "approved", resolved_via="cockpit") is True

    t = threading.Thread(target=_resolve_from_cockpit_proc, daemon=True)
    t.start()
    out = gate_a.wait_for_decision(rec.approval_id, timeout_sec=2.0, mode="blocking", poll_cloud=False)
    t.join(timeout=2.0)
    assert out.approved is True
    assert out.resolved_via == "cockpit"

    # rec is None polling via Cloud HTTP propagates real resolved_via & fails fast on 404/no_auth
    polls = {"n": 0}

    def _remote_http(method: str, url: str, body: bytes, headers: dict, timeout: float) -> dict:
        if "missing404" in url:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        polls["n"] += 1
        if polls["n"] == 1:
            return {"success": True, "status": "pending", "dispatched_channel": "telegram"}
        return {
            "success": True,
            "status": "approved",
            "resolved_via": "telegram",
            "dispatched_channel": "telegram",
        }

    gate_remote = PendingApprovalGate(token_provider=lambda: "extra_rel_demo", http_requester=_remote_http)
    rem_ok = gate_remote.wait_for_decision(
        "abcdef123456", timeout_sec=2.0, mode="mcp_inline", poll_interval_sec=0.15
    )
    assert rem_ok.approved is True
    assert rem_ok.resolved_via == "telegram"
    assert polls["n"] == 2

    rem_404 = gate_remote.wait_for_decision("missing404", timeout_sec=1.0, mode="mcp_inline")
    assert rem_404.approved is False
    assert "not_found" in rem_404.status

    gate_no_auth = PendingApprovalGate(token_provider=lambda: None, state_path=tmp_path / "empty.json")
    t_s = time.monotonic()
    no_auth_out = gate_no_auth.wait_for_decision("unknown_id", timeout_sec=5.0, mode="blocking")
    assert no_auth_out.approved is False
    assert (time.monotonic() - t_s) < 1.0


def test_privacy_shield_multi_monitor_origin_offset():
    uploaded: list[bytes] = []

    def _http(method: str, url: str, body: bytes, headers: dict, timeout: float) -> dict:
        if "/api/action/upload" in url:
            uploaded.append(body)
            return {"success": True, "s3_key": "ephemeral-screenshots/usr_1/mon2.jpg"}
        return {"success": True, "approval_id": "112233445566", "dispatched_channel": "telegram"}

    img = Image.new("RGB", (400, 300), color=(255, 255, 255))
    ImageDraw.Draw(img).rectangle([50, 50, 200, 90], fill=(240, 10, 10))
    pw_mon2 = UIElement(
        element_id=2,
        name="Secret",
        control_type="Edit",
        bounding_box=(1970, 50, 2120, 90),
        center=(2045, 70),
        is_password=True,
    )
    gate = PendingApprovalGate(
        token_provider=lambda: "extra_rel_mon2",
        http_requester=_http,
        capture_fn=lambda: SimpleNamespace(image=img, monitor=SimpleNamespace(left=1920, top=0)),
    )
    with (
        patch(
            "extra.core.focus.get_foreground_window",
            return_value=SimpleNamespace(title="Browser", process_name="chrome.exe"),
        ),
        patch("extra.core.platform.get_accessibility_plane") as mock_uia,
    ):
        mock_uia.return_value.inspect_window.return_value = [pw_mon2]
        rec = gate.create_request("Monitor 2 preview", kind="captcha_handoff", include_preview=True)
    assert rec.screenshot_key == "ephemeral-screenshots/usr_1/mon2.jpg"
    r, g, b = Image.open(io.BytesIO(uploaded[0])).getpixel((125, 70))
    assert r < 40 and g < 45 and b < 70


def test_stall_breaker_handoff_mcp_fs_batch_hitl_and_cockpit_routes(tmp_path: Path):
    import asyncio

    from starlette.testclient import TestClient

    # 1. StallBreaker.request_human_handoff
    gate = get_approval_gate()

    def _solve_soon():
        for _ in range(40):
            pend = gate.list_pending()
            if pend:
                gate.resolve(pend[0]["approval_id"], "solved", resolved_via="telegram")
                return
            time.sleep(0.02)

    breaker = StallBreaker()
    threading.Thread(target=_solve_soon, daemon=True).start()
    h_dec = breaker.request_human_handoff(window_title="2FA Challenge", cloud_dispatch=False, wait_sec=2.0)
    assert h_dec.allowed is True
    assert h_dec.action_taken == "hitl_approved"

    # 2. mcp_server.extra_fs_batch routes bulk delete without confirm through HITL gate
    ws_dir = tmp_path / "fs_ws"
    ws_dir.mkdir()
    files = []
    for i in range(6):
        fp = ws_dir / f"f_{i}.txt"
        fp.write_text("hi", encoding="utf-8")
        files.append(fp.name)
    pending_del = mcp_server_mod.extra_fs_batch(
        "batch_delete", base_dir=str(ws_dir), deletes=files, confirm=False, wait_sec=0
    )
    assert pending_del["success"] is False
    assert pending_del["status"] == "pending_approval"
    assert pending_del["approval_id"]
    assert all((ws_dir / n).exists() for n in files)

    assert gate.resolve(pending_del["approval_id"], "approved", resolved_via="cockpit") is True
    done_del = mcp_server_mod.extra_fs_batch(
        "batch_delete",
        base_dir=str(ws_dir),
        deletes=files,
        approval_id=pending_del["approval_id"],
        wait_sec=0,
    )
    assert done_del["success"] is True
    assert done_del["deleted_count"] == 6

    # 3. Cockpit /api/approvals + /api/approvals/{id}/resolve + /api/panic-stop
    client = TestClient(mcp_server_mod.server.streamable_http_app(), base_url="http://127.0.0.1")
    r_cockpit = gate.create_request("Cockpit HTTP resolve test", cloud_dispatch=False)
    list_r = client.get("/api/approvals")
    assert list_r.status_code == 200
    assert any(p["approval_id"] == r_cockpit.approval_id for p in list_r.json()["pending"])

    res_http = client.post(f"/api/approvals/{r_cockpit.approval_id}/resolve", json={"decision": "approve"})
    assert res_http.status_code == 200
    assert gate.get_record(r_cockpit.approval_id).status == "approved"

    r_panic = gate.create_request("Abort via panic stop", cloud_dispatch=False)
    panic_r = client.post("/api/panic-stop")
    assert panic_r.status_code == 200
    assert gate.get_record(r_panic.approval_id).status == "aborted"
    asyncio.run(mcp_server_mod._resume_endpoint(None))


def test_relay_ws_loop_bridge_frames_dedup_and_30kb_cap(monkeypatch, tmp_path: Path):
    import asyncio

    from extra.relay import client as relay_client

    gate = get_approval_gate()
    rec = gate.create_request("Relay live frame test", cloud_dispatch=False)

    # Frame cap <= 30KB even for huge bloated workflow result
    huge_outcome = {
        "success": True,
        "trigger_id": "trg_big",
        "slug": "big-flow",
        "status": "completed",
        "llm_tokens_used": 0,
        "debug_blob": "X" * 50000,
        "execution_receipt": {"receipt_hash": "abc123", "status": "completed", "actions_count": 2},
    }
    encoded_frame = relay_client._build_bridge_workflow_result_frame(huge_outcome, "dev_1")
    assert len(encoded_frame.encode("utf-8")) <= relay_client._MAX_BRIDGE_WS_FRAME_BYTES
    assert json.loads(encoded_frame)["result"]["truncated"] is True

    # BYOK prompt trigger without local BYOK runner fails closed at $0 tokens
    byok_res = relay_client.execute_bridge_workflow_trigger_sync(
        {"prompt": "summarize", "byok_mode": True, "trigger_id": "trg_byok"}
    )
    assert (
        byok_res["success"] is False
        and byok_res["status"] == "byok_runner_unavailable"
        and byok_res["llm_tokens_used"] == 0
    )

    # End-to-end async _run_relay_loop_inner dispatch + malformed JSON tolerance + trigger_id dedup
    wf_calls: list[str] = []

    def _fake_exec_sync(frame_data: dict):
        wf_calls.append(str(frame_data.get("trigger_id")))
        return {
            "success": True,
            "trigger_id": frame_data.get("trigger_id"),
            "slug": frame_data.get("slug"),
            "status": "completed",
            "llm_tokens_used": 0,
        }

    monkeypatch.setattr(relay_client, "execute_bridge_workflow_trigger_sync", _fake_exec_sync)
    stop_ev = threading.Event()
    sent_frames: list[dict] = []
    inbound_frames = [
        "{not-valid-json",
        json.dumps(
            {
                "action": "bridge.approval_decision",
                "approval_id": rec.approval_id,
                "decision": "approved",
                "resolved_via": "telegram",
            }
        ),
        json.dumps({"action": "bridge.trigger_workflow", "trigger_id": "trg_dup_1", "slug": "daily-report"}),
        json.dumps({"action": "bridge.trigger_workflow", "trigger_id": "trg_dup_1", "slug": "daily-report"}),
    ]

    class _FakeWs:
        def __init__(self):
            self._idx = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def recv(self):
            if self._idx < len(inbound_frames):
                val = inbound_frames[self._idx]
                self._idx += 1
                if self._idx >= len(inbound_frames):
                    await asyncio.sleep(0.05)
                return val
            await asyncio.sleep(0.08)
            stop_ev.set()
            raise asyncio.TimeoutError()

        async def send(self, txt: str):
            sent_frames.append(json.loads(txt))

        async def ping(self):
            fut = asyncio.get_running_loop().create_future()
            fut.set_result(None)
            return fut

    fake_ws_mod = SimpleNamespace(ConnectionClosed=RuntimeError, connect=lambda url, **kwargs: _FakeWs())
    monkeypatch.setitem(__import__("sys").modules, "websockets", fake_ws_mod)

    asyncio.run(
        relay_client._run_relay_loop_inner(
            hub_url="wss://example.invalid",
            token="extra_rel_ws_unit",
            device_id="dev_ws_1",
            device_name="TestPC",
            stop_event=stop_ev,
            dedup_cache_path=tmp_path / "dedup.json",
        )
    )
    assert gate.get_record(rec.approval_id).status == "approved"
    assert gate.get_record(rec.approval_id).resolved_via == "telegram"
    # Second duplicate trigger_id re-emits cached result without running workflow twice
    assert len(wf_calls) == 1
    assert any(
        f.get("action") == "bridge.workflow_result" and f.get("trigger_id") == "trg_dup_1"
        for f in sent_frames
    )


def test_w2_5_and_w2_6_ipc_lock_single_receipt_and_bridge_cron_sender(tmp_path: Path, monkeypatch):
    from extra.core.memory.sqlite_store import close_sqlite_connections
    from extra.core.security.approval_gate import PendingApprovalGate
    from extra.core.workflows import WorkflowStep, compile_trace_to_workflow
    from extra.core.workflows.scheduler import _notify_bridge_schedule_result
    from extra.relay import client as relay_client
    from extra.relay.manager import RelayManager

    fake_home = tmp_path / "home"
    (fake_home / ".extra").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("EXTRA_SKILLS_DIR", str(fake_home / ".extra" / "skills"))

    state_file = fake_home / ".extra" / "pending_approvals.json"
    gate_a = PendingApprovalGate(state_path=state_file)
    gate_b = PendingApprovalGate(state_path=state_file)

    # 1. Terminal disk status preserved against stale writer + disk-only pending items persisted on abort_all()
    rec_a = gate_a.create_request("Approve transfer", cloud_dispatch=False)
    assert gate_b.resolve(rec_a.approval_id, "approved", resolved_via="cockpit") is True
    with gate_a._lock:
        gate_a._write_disk_locked()
    disk_data = json.loads(state_file.read_text(encoding="utf-8"))
    assert disk_data[rec_a.approval_id]["status"] == "approved"
    assert rec_a.status == "approved"

    rec_disk_only = gate_b.create_request("Cross-process pending", cloud_dispatch=False)
    gate_c = PendingApprovalGate(state_path=state_file)
    aborted_count = gate_c.abort_all("Panic abort")
    assert aborted_count == 1
    disk_after_abort = json.loads(state_file.read_text(encoding="utf-8"))
    assert disk_after_abort[rec_disk_only.approval_id]["status"] == "aborted"

    # 2. Single receipt emitted by execute_bridge_workflow_trigger_sync when using WorkflowRunner
    compile_trace_to_workflow(
        slug="single-receipt-flow",
        steps=[WorkflowStep(step_id="step_001", order=1, action="wait", delay_ms=1)],
        emit_sync_delta=False,
    )
    receipts_dir = fake_home / ".extra" / "metrics"
    receipts_log = receipts_dir / "execution_receipts.jsonl"
    monkeypatch.setattr("extra.core.metrics.receipts.get_metrics_dir", lambda: receipts_dir)
    out = relay_client.execute_bridge_workflow_trigger_sync(
        {
            "action": "bridge.trigger_workflow",
            "trigger_id": "trg_single_rcpt",
            "slug": "single-receipt-flow",
            "source": "telegram",
        }
    )
    assert out["success"] is True
    assert out["execution_receipt"]["receipt_hash"]
    lines = [ln for ln in receipts_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1

    # 3. RelayManager.send_json_nonblocking + scheduler bridge cron payload contract
    sent_payloads: list[dict] = []
    mgr = RelayManager()
    mgr._set_sender(lambda p: sent_payloads.append(p) or True)
    monkeypatch.setattr(RelayManager, "get_instance", classmethod(lambda cls: mgr))
    _notify_bridge_schedule_result(
        {"id": "sched_cron_1", "slug": "single-receipt-flow"},
        {"success": True, "status": "completed", "steps_executed": 1, "trigger_id": "cron:sched_cron_1"},
    )
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["action"] == "bridge.workflow_result"
    assert sent_payloads[0]["trigger_id"] == "cron:sched_cron_1"
    assert sent_payloads[0]["result"]["source"] == "cron"
    close_sqlite_connections()


def test_w4_batch_delete_denial_and_execute_dedup_vs_in_flight(monkeypatch, tmp_path: Path):
    import asyncio
    from types import SimpleNamespace

    from extra.relay import client as relay_client

    gate = get_approval_gate()

    # 1. Denied batch_delete keeps all files intact on disk
    ws_dir = tmp_path / "deny_ws"
    ws_dir.mkdir()
    files = []
    for i in range(6):
        fp = ws_dir / f"keep_{i}.txt"
        fp.write_text("keep", encoding="utf-8")
        files.append(fp.name)

    pending_del = mcp_server_mod.extra_fs_batch(
        "batch_delete", base_dir=str(ws_dir), deletes=files, confirm=False, wait_sec=0
    )
    aid = pending_del["approval_id"]
    assert aid and gate.resolve(aid, "denied", resolved_via="telegram") is True
    denied_del = mcp_server_mod.extra_fs_batch(
        "batch_delete", base_dir=str(ws_dir), deletes=files, approval_id=aid, wait_sec=0
    )
    assert denied_del["success"] is False
    assert denied_del["status"] == "denied"
    assert all((ws_dir / n).exists() for n in files)

    # 2. Sequential dedup cache re-emission (sent == 2, 2nd deduplicated=True) vs in-flight suppression (sent == 1)
    async def _run_cases():
        # Case A: Sequential replay after completion -> 1 execution, 2 sent frames (2nd deduplicated)
        seq_execs: list[str] = []

        async def _fast_exec(tool_name, args, *, action_id="", relay_token=None):
            seq_execs.append(action_id)
            return {"success": True, "action_id": action_id, "echo": tool_name}

        monkeypatch.setattr(relay_client, "execute_local_tool", _fast_exec)
        stop_a = threading.Event()
        sent_a: list[dict] = []

        class _SeqWs:
            def __init__(self):
                self._idx = 0
                self._frames = [
                    json.dumps(
                        {
                            "action": "execute",
                            "action_id": "act_seq_1",
                            "tool": "extra_stats",
                            "arguments": {},
                        }
                    ),
                    json.dumps(
                        {
                            "action": "execute",
                            "action_id": "act_seq_1",
                            "tool": "extra_stats",
                            "arguments": {},
                        }
                    ),
                ]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def recv(self):
                if self._idx == 0:
                    self._idx += 1
                    return self._frames[0]
                if self._idx == 1:
                    await asyncio.sleep(0.08)
                    self._idx += 1
                    return self._frames[1]
                await asyncio.sleep(0.05)
                stop_a.set()
                raise asyncio.TimeoutError()

            async def send(self, txt: str):
                sent_a.append(json.loads(txt))

            async def ping(self):
                fut = asyncio.get_running_loop().create_future()
                fut.set_result(None)
                return fut

        monkeypatch.setitem(
            __import__("sys").modules,
            "websockets",
            SimpleNamespace(ConnectionClosed=RuntimeError, connect=lambda url, **kwargs: _SeqWs()),
        )
        await relay_client._run_relay_loop_inner(
            hub_url="wss://example.invalid",
            token="tok_seq",
            device_id="dev_seq",
            device_name="PC",
            stop_event=stop_a,
            dedup_cache_path=tmp_path / "seq_dedup.json",
        )
        assert len(seq_execs) == 1
        assert len(sent_a) == 2
        assert sent_a[0].get("deduplicated") is False
        assert sent_a[1].get("deduplicated") is True

        # Case B: In-flight duplicate frame suppressed -> 1 execution, 1 sent frame
        inf_execs: list[str] = []
        gate_ev = asyncio.Event()

        async def _slow_exec(tool_name, args, *, action_id="", relay_token=None):
            inf_execs.append(action_id)
            await gate_ev.wait()
            return {"success": True, "action_id": action_id}

        monkeypatch.setattr(relay_client, "execute_local_tool", _slow_exec)
        stop_b = threading.Event()
        sent_b: list[dict] = []

        class _InFlightWs:
            def __init__(self):
                self._idx = 0
                self._frames = [
                    json.dumps(
                        {
                            "action": "execute",
                            "action_id": "act_inf_1",
                            "tool": "extra_stats",
                            "arguments": {},
                        }
                    ),
                    json.dumps(
                        {
                            "action": "execute",
                            "action_id": "act_inf_1",
                            "tool": "extra_stats",
                            "arguments": {},
                        }
                    ),
                ]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def recv(self):
                if self._idx < len(self._frames):
                    val = self._frames[self._idx]
                    self._idx += 1
                    if self._idx == len(self._frames):
                        await asyncio.sleep(0.02)
                    return val
                gate_ev.set()
                await asyncio.sleep(0.08)
                stop_b.set()
                raise asyncio.TimeoutError()

            async def send(self, txt: str):
                sent_b.append(json.loads(txt))

            async def ping(self):
                fut = asyncio.get_running_loop().create_future()
                fut.set_result(None)
                return fut

        monkeypatch.setitem(
            __import__("sys").modules,
            "websockets",
            SimpleNamespace(ConnectionClosed=RuntimeError, connect=lambda url, **kwargs: _InFlightWs()),
        )
        await relay_client._run_relay_loop_inner(
            hub_url="wss://example.invalid",
            token="tok_inf",
            device_id="dev_inf",
            device_name="PC",
            stop_event=stop_b,
            dedup_cache_path=tmp_path / "inf_dedup.json",
        )
        assert len(inf_execs) == 1
        assert len(sent_b) == 1

    asyncio.run(_run_cases())


def test_hitl_approval_token_scope_expiry_single_use_and_cloud_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CRITICAL regression: prevent cross-tool, cross-scope, expired, and replay bypasses."""
    from extra.core.memory.sqlite_store import close_sqlite_connections
    from extra.core.workflows import WorkflowRunner, WorkflowStep, compile_trace_to_workflow

    fake_home = Path.home()
    monkeypatch.setenv("EXTRA_SKILLS_DIR", str(fake_home / ".extra" / "skills"))
    monkeypatch.setenv("EXTRA_MEMORY_SQLITE_PATH", str(fake_home / ".extra" / "memory" / "memory.sqlite3"))

    gate = get_approval_gate()

    class _FakeDriver:
        def get_foreground_window(self):
            return SimpleNamespace(title="Notepad", process_name="notepad.exe")

        def find_and_focus_window(self, title: str, timeout: float = 0.5):
            return None

    try:
        compile_trace_to_workflow(
            slug="secret-flow-a",
            steps=[
                WorkflowStep(
                    step_id="step_1",
                    order=1,
                    action="secret_input",
                    is_secret_placeholder=True,
                ),
                WorkflowStep(step_id="step_2", order=2, action="wait", delay_ms=1),
            ],
            emit_sync_delta=False,
        )
        compile_trace_to_workflow(
            slug="secret-flow-b",
            steps=[
                WorkflowStep(
                    step_id="step_1",
                    order=1,
                    action="secret_input",
                    is_secret_placeholder=True,
                ),
                WorkflowStep(step_id="step_2", order=2, action="wait", delay_ms=1),
            ],
            emit_sync_delta=False,
        )
        compile_trace_to_workflow(
            slug="step-gate-flow",
            steps=[
                WorkflowStep(step_id="step_1", order=1, action="wait", delay_ms=1, requires_approval=True),
            ],
            emit_sync_delta=False,
        )

        # Workspace directories for batch_delete
        dir_a = tmp_path / "dir_a"
        dir_b = tmp_path / "dir_b"
        dir_a.mkdir()
        dir_b.mkdir()
        files_a = [f"a_{i}.txt" for i in range(6)]
        files_b = [f"b_{i}.txt" for i in range(6)]
        for n in files_a:
            (dir_a / n).write_text("a", encoding="utf-8")
        for n in files_b:
            (dir_b / n).write_text("b", encoding="utf-8")

        # 1. Generic extra_request_approval / 'solved' CAPTCHA handoff token CANNOT authorize delete or workflow
        generic = gate.create_request(
            "Low-risk check", tool_name="extra_request_approval", cloud_dispatch=False
        )
        assert gate.resolve(generic.approval_id, "approved", resolved_via="cockpit") is True

        captcha = gate.create_request(
            "Solve CAPTCHA", tool_name="extra_fs_batch", kind="captcha_handoff", cloud_dispatch=False
        )
        assert gate.resolve(captcha.approval_id, "solved", resolved_via="telegram") is True

        for bad_aid in (generic.approval_id, captcha.approval_id):
            bad_del = mcp_server_mod.extra_fs_batch(
                "batch_delete", base_dir=str(dir_a), deletes=files_a, approval_id=bad_aid, wait_sec=0
            )
            assert bad_del["success"] is False
            assert all((dir_a / n).exists() for n in files_a)

            bad_wf = WorkflowRunner(driver=_FakeDriver()).run_slug(
                "secret-flow-a", caller_context="mcp", approved_by_id=bad_aid, create_snapshot=False
            )
            assert bad_wf["success"] is False
            assert bad_wf["steps_executed"] == 0

        # 2. Scope isolation + single-use consumption on extra_fs_batch
        pend_del = mcp_server_mod.extra_fs_batch(
            "batch_delete", base_dir=str(dir_a), deletes=files_a, confirm=False, wait_sec=0
        )
        aid_del = pend_del["approval_id"]
        assert gate.resolve(aid_del, "approved", resolved_via="cockpit") is True

        # Wrong directory must be rejected without deleting dir_b files
        wrong_dir_res = mcp_server_mod.extra_fs_batch(
            "batch_delete", base_dir=str(dir_b), deletes=files_b, approval_id=aid_del, wait_sec=0
        )
        assert wrong_dir_res["success"] is False
        assert all((dir_b / n).exists() for n in files_b)

        # Matching directory succeeds ONCE
        ok_del = mcp_server_mod.extra_fs_batch(
            "batch_delete", base_dir=str(dir_a), deletes=files_a, approval_id=aid_del, wait_sec=0
        )
        assert ok_del["success"] is True

        # Replay on recreated dir_a files with same aid_del MUST fail (single-use consumed)
        for n in files_a:
            (dir_a / n).write_text("recreated", encoding="utf-8")
        replay_del = mcp_server_mod.extra_fs_batch(
            "batch_delete", base_dir=str(dir_a), deletes=files_a, approval_id=aid_del, wait_sec=0
        )
        assert replay_del["success"] is False
        assert all((dir_a / n).exists() for n in files_a)

        # 3. Scope isolation + single-use consumption on WorkflowRunner.run_slug (secret & step gate)
        runner = WorkflowRunner(driver=_FakeDriver())
        pend_wf = runner.run_slug(
            "secret-flow-a", caller_context="mcp", approval_wait_sec=0, create_snapshot=False
        )
        assert pend_wf["success"] is False
        aid_wf = next(p["approval_id"] for p in gate.list_pending() if p["tool_name"] == "extra_workflow_run")
        assert gate.resolve(aid_wf, "approved", resolved_via="cockpit") is True

        wrong_slug = runner.run_slug(
            "secret-flow-b",
            caller_context="mcp",
            approved_by_id=aid_wf,
            approval_wait_sec=0,
            create_snapshot=False,
        )
        assert wrong_slug["success"] is False and wrong_slug["steps_executed"] == 0

        ok_wf = runner.run_slug(
            "secret-flow-a",
            caller_context="mcp",
            approved_by_id=aid_wf,
            approval_wait_sec=0,
            create_snapshot=False,
        )
        assert ok_wf["success"] is True and ok_wf["steps_executed"] == 2

        replay_wf = runner.run_slug(
            "secret-flow-a",
            caller_context="mcp",
            approved_by_id=aid_wf,
            approval_wait_sec=0,
            create_snapshot=False,
        )
        assert replay_wf["success"] is False and replay_wf["steps_executed"] == 0

        pend_step = runner.run_slug(
            "step-gate-flow", caller_context="mcp", approval_wait_sec=0, create_snapshot=False
        )
        assert pend_step["success"] is False
        aid_step = next(p["approval_id"] for p in gate.list_pending() if p["tool_name"] == "workflow.wait")
        assert gate.resolve(aid_step, "approved", resolved_via="cockpit") is True
        ok_step = runner.run_slug(
            "step-gate-flow",
            caller_context="mcp",
            approved_by_id=aid_step,
            approval_wait_sec=0,
            create_snapshot=False,
        )
        assert ok_step["success"] is True and ok_step["steps_executed"] == 1
        replay_step = runner.run_slug(
            "step-gate-flow",
            caller_context="mcp",
            approved_by_id=aid_step,
            approval_wait_sec=0,
            create_snapshot=False,
        )
        assert replay_step["success"] is False and replay_step["steps_executed"] == 0

        # 4. Expired resolved token must be rejected even after 'approved'
        pend_exp = runner.run_slug(
            "secret-flow-a", caller_context="mcp", approval_wait_sec=0, create_snapshot=False
        )
        assert pend_exp["success"] is False
        aid_exp = next(
            p["approval_id"] for p in gate.list_pending() if p["tool_name"] == "extra_workflow_run"
        )
        assert gate.resolve(aid_exp, "approved", resolved_via="cockpit") is True
        with gate._lock:
            rec_exp = gate._records[aid_exp]
            rec_exp.expires_at = time.time() - 10.0
            gate._write_disk_locked()
        exp_res = runner.run_slug(
            "secret-flow-a",
            caller_context="mcp",
            approved_by_id=aid_exp,
            approval_wait_sec=0,
            create_snapshot=False,
        )
        assert exp_res["success"] is False and exp_res["steps_executed"] == 0

        # 5. Remote Cloud Bridge poll resumes WorkflowRunner.run_slug without waiting for WS push
        reset_approval_gate()

        def _cloud_http(method: str, url: str, body: bytes, headers: dict, timeout: float) -> dict:
            if "/api/bridge/request-approval" in url:
                return {"success": True, "approval_id": "rem_wf_12345", "dispatched_channel": "telegram"}
            if "/api/bridge/approval/" in url:
                return {"success": True, "status": "approved", "resolved_via": "telegram"}
            return {}

        cloud_gate = PendingApprovalGate(
            token_provider=lambda: "extra_rel_cloud_wf", http_requester=_cloud_http
        )
        monkeypatch.setattr("extra.core.security.approval_gate._APPROVAL_GATE", cloud_gate)
        rec_rem = cloud_gate.create_request(
            reason="Approve secret flow a",
            tool_name="extra_workflow_run",
            kind="secret_input",
            metadata={"workflow_slug": "secret-flow-a"},
        )
        rem_wf = runner.run_slug(
            "secret-flow-a",
            caller_context="mcp",
            approved_by_id=rec_rem.approval_id,
            approval_wait_sec=0,
            create_snapshot=False,
        )
        assert rem_wf["success"] is True and rem_wf["steps_executed"] == 2
    finally:
        close_sqlite_connections()
        reset_approval_gate()
