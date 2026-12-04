"""Unit and integration tests for P1.1 Verified Execution Receipts."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

from extra.core.metrics import config as metrics_config
from extra.core.metrics.ledger import ImpactLedger
from extra.core.metrics.receipts import (
    clear_task_receipt_baseline,
    finalize_execution_receipt,
    list_execution_receipts,
    start_task_receipt_baseline,
    verify_receipt_chain,
)
from extra.relay.client import get_allowed_relay_tools


def test_workspace_diff_captures_create_modify_delete(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    metrics_dir = tmp_path / "metrics"
    workspace.mkdir()
    metrics_dir.mkdir()
    monkeypatch.setattr(metrics_config, "METRICS_DIR", metrics_dir)

    existing_mod = workspace / "notes.txt"
    existing_del = workspace / "temp.txt"
    existing_mod.write_text("v1", encoding="utf-8")
    existing_del.write_text("remove me", encoding="utf-8")

    clear_task_receipt_baseline()
    baseline = start_task_receipt_baseline(
        task_name="Update workspace docs",
        window_title="Notepad",
        process_name="notepad.exe",
        ui_element_count=12,
        workspace_dir=workspace,
    )
    assert baseline["baseline_files_tracked"] == 2
    assert baseline["before_window"] == "Notepad"

    existing_mod.write_text("v2-updated", encoding="utf-8")
    existing_del.unlink()
    created_file = workspace / "report.txt"
    created_file.write_text("final report", encoding="utf-8")

    receipt = finalize_execution_receipt(
        summary="Updated report and cleaned temp file",
        success=True,
        duration_sec=1.25,
        after_window="Notepad - report.txt",
        after_process="notepad.exe",
        after_ui_element_count=15,
        actions_count=3,
        tools_used=["extra_type", "extra_hotkey"],
        claims_audit={"passed": True, "score": 1.0, "audit_hash": "abc123", "defects": []},
        workspace_dir=workspace,
    )

    assert receipt["files_changed_count"] == 3
    assert receipt["before_window"] == "Notepad"
    assert receipt["after_window"] == "Notepad - report.txt"
    assert receipt["ui_element_delta"] == 3
    assert receipt["prev_receipt_hash"] == "GENESIS"
    assert len(receipt["receipt_hash"]) == 64

    assert [f["path"] for f in receipt["files_created"]] == ["report.txt"]
    assert [f["path"] for f in receipt["files_deleted"]] == ["temp.txt"]
    assert len(receipt["files_modified"]) == 1
    mod_entry = receipt["files_modified"][0]
    assert mod_entry["path"] == "notes.txt"
    assert mod_entry["before_sha256"] == hashlib.sha256(b"v1").hexdigest()
    assert mod_entry["after_sha256"] == hashlib.sha256(b"v2-updated").hexdigest()


def test_receipt_chain_and_tamper_detection(tmp_path):
    receipts_file = tmp_path / "metrics" / "execution_receipts.jsonl"
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    clear_task_receipt_baseline()
    start_task_receipt_baseline(task_name="First", window_title="Calc", workspace_dir=workspace)
    r1 = finalize_execution_receipt(
        summary="First done",
        after_window="Calc",
        workspace_dir=workspace,
        receipts_path=receipts_file,
    )

    start_task_receipt_baseline(task_name="Second", window_title="Notepad", workspace_dir=workspace)
    (workspace / "out.txt").write_text("hello", encoding="utf-8")
    r2 = finalize_execution_receipt(
        summary="Second done",
        after_window="Notepad",
        workspace_dir=workspace,
        receipts_path=receipts_file,
    )

    assert r1["prev_receipt_hash"] == "GENESIS"
    assert r2["prev_receipt_hash"] == r1["receipt_hash"]

    ok = verify_receipt_chain(receipts_file)
    assert ok == {
        "valid": True,
        "count": 2,
        "head_hash": r2["receipt_hash"],
        "broken_index": None,
        "reason": None,
    }
    assert len(list_execution_receipts(limit=10, receipts_path=receipts_file)) == 2

    # Tamper line 0 without updating its receipt_hash
    lines = receipts_file.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["files_changed_count"] = 99
    lines[0] = json.dumps(tampered)
    receipts_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    broken = verify_receipt_chain(receipts_file)
    assert broken["valid"] is False
    assert broken["broken_index"] == 0
    assert broken["reason"] == "content_hash_mismatch"


def test_ledger_and_cockpit_session_projection(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    metrics_dir = tmp_path / "metrics"
    workspace = tmp_path / "workspace"
    metrics_dir.mkdir()
    workspace.mkdir()
    monkeypatch.setattr(metrics_config, "METRICS_DIR", metrics_dir)
    monkeypatch.setattr(metrics_config, "LEDGER_PATH", metrics_dir / "impact_ledger.json")

    start_task_receipt_baseline(task_name="Ledger test", window_title="Edge", workspace_dir=workspace)
    (workspace / "summary.md").write_text("ok", encoding="utf-8")
    receipt = finalize_execution_receipt(
        summary="Created summary",
        after_window="Notepad",
        claims_audit={"passed": True, "score": 1.0, "audit_hash": "h1", "defects": []},
        workspace_dir=workspace,
    )

    ImpactLedger.record_event(
        archetype="document_creation",
        app="Notepad",
        duration_sec=0.8,
        actions_count=2,
        success=True,
        receipt=receipt,
    )

    app_dir = str(Path(__file__).resolve().parents[2] / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    import run_app

    monkeypatch.setattr(run_app, "EXTRA_DIR", tmp_path)
    sessions = run_app.get_real_sessions()
    assert len(sessions) == 1
    row = sessions[0]
    assert row["receipt_hash"] == receipt["receipt_hash"]
    assert row["before_window"] == "Edge"
    assert row["after_window"] == "Notepad"
    assert row["files_changed_count"] == 1
    assert row["files_created"] == ["summary.md"]
    assert row["claims_passed"] is True


def test_server_task_lifecycle_and_relay_allowlist(tmp_path, monkeypatch):
    from extra.mcp import server

    metrics_dir = tmp_path / "metrics"
    workspace = tmp_path / "workspace"
    metrics_dir.mkdir()
    workspace.mkdir()
    monkeypatch.setattr(metrics_config, "METRICS_DIR", metrics_dir)
    monkeypatch.setattr(metrics_config, "LEDGER_PATH", metrics_dir / "impact_ledger.json")
    monkeypatch.setenv("EXTRA_WORKSPACE_DIR", str(workspace))

    class _DummyCtrl:
        def task_start(self, **kwargs):
            return None

        def task_complete(self, **kwargs):
            return None

    class _DummyWG:
        def acquire(self, reason):
            return None

        def release(self, reason):
            return None

        def get_status(self):
            return {"active": False, "reasons": []}

    monkeypatch.setattr(server, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(server, "attach_input_desktop", lambda: None)
    monkeypatch.setattr(server, "get_indicator_controller", lambda: _DummyCtrl())
    monkeypatch.setattr(server, "start_memory_recording", lambda **kwargs: None)
    monkeypatch.setattr(server, "finish_memory_recording", lambda **kwargs: "task_test_1")
    monkeypatch.setattr(server, "get_active_recorder", lambda: None)
    monkeypatch.setattr(
        server,
        "get_foreground_window",
        lambda: SimpleNamespace(title="Test App", process_name="test.exe"),
    )
    monkeypatch.setattr("extra.core.platform.power.get_wake_guard", lambda: _DummyWG())

    clear_task_receipt_baseline()
    start_res = server.extra_task_start(task_name="Receipt E2E", task_objective="Write deliverable")
    assert start_res["success"] is True
    assert start_res["receipt_baseline"]["before_window"] == "Test App"

    (workspace / "artifact.txt").write_text("deliverable", encoding="utf-8")

    end_res = server.extra_task_complete(
        summary="Completed E2E task",
        success=True,
        play_chime=False,
        auto_screenshot=False,
    )
    assert end_res["success"] is True
    receipt = end_res["execution_receipt"]
    assert receipt["files_changed_count"] == 1
    assert receipt["files_created"][0]["path"] == "artifact.txt"
    assert verify_receipt_chain(metrics_dir / "execution_receipts.jsonl")["valid"] is True

    assert "extra_verify_state" in get_allowed_relay_tools()


def test_zero_ink_rejection_releases_wake_guard_and_emits_receipt(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from extra.mcp import server

    metrics_dir = tmp_path / "metrics"
    workspace = tmp_path / "workspace"
    metrics_dir.mkdir()
    workspace.mkdir()
    monkeypatch.setattr(metrics_config, "METRICS_DIR", metrics_dir)
    monkeypatch.setenv("EXTRA_WORKSPACE_DIR", str(workspace))

    class _DummyCtrl:
        def task_start(self, **kwargs):
            return None

        def task_complete(self, **kwargs):
            return None

    fake_wg = MagicMock()
    fake_rec = SimpleNamespace(
        task_id="task_zero_ink",
        start_time=1000.0,
        steps=[{"tool_name": "extra_stroke", "parameters": json.dumps({"pixels_changed": 0})}],
    )

    monkeypatch.setattr(server, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(server, "attach_input_desktop", lambda: None)
    monkeypatch.setattr(server, "get_indicator_controller", lambda: _DummyCtrl())
    monkeypatch.setattr(server, "get_active_recorder", lambda: fake_rec)
    monkeypatch.setattr(
        server,
        "get_foreground_window",
        lambda: SimpleNamespace(title="Paint", process_name="mspaint.exe"),
    )
    monkeypatch.setattr("extra.core.platform.power.get_wake_guard", lambda: fake_wg)

    clear_task_receipt_baseline()
    server.extra_task_start(task_name="Paint blank", task_objective="Draw logo")
    res = server.extra_task_complete(
        summary="Drew logo", success=True, play_chime=False, auto_screenshot=False
    )

    assert res["success"] is False
    assert res["total_pixels_rendered"] == 0
    fake_wg.release.assert_called_with("active_task")
    assert res["execution_receipt"]["status"] == "rejected_zero_ink"
    assert res["execution_receipt"]["success"] is False
    assert verify_receipt_chain(metrics_dir / "execution_receipts.jsonl")["valid"] is True


def test_stale_baseline_secret_scrubbing_and_chain_endpoint_helper(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    metrics_dir = tmp_path / "metrics"
    workspace = tmp_path / "workspace"
    metrics_dir.mkdir()
    workspace.mkdir()
    monkeypatch.setattr(metrics_config, "METRICS_DIR", metrics_dir)

    clear_task_receipt_baseline()
    start_task_receipt_baseline(
        task_name="Secret Bearer abcdef1234567890",
        window_title="Token extra_rel_secret1234567890 - Edge",
        workspace_dir=workspace,
    )
    # Age check >= max_baseline_age_sec discards stale baseline cleanly
    receipt = finalize_execution_receipt(
        summary="OTP 492817 ok",
        after_window="Notepad",
        workspace_dir=workspace,
        max_baseline_age_sec=0.0,
    )
    assert receipt["before_window"] == "Notepad"
    assert "492817" not in receipt["summary"]

    # Non-stale secret scrubbing preserves title readability without leaking tokens
    start_task_receipt_baseline(
        task_name="Docs",
        window_title="Auth Bearer supersecrettokenvalue999 - Edge",
        workspace_dir=workspace,
    )
    receipt2 = finalize_execution_receipt(
        summary="Finished Docs",
        after_window="extra_rel_mysecretkey12345 - Browser",
        workspace_dir=workspace,
    )
    assert "supersecrettokenvalue999" not in receipt2["before_window"]
    assert "mysecretkey12345" not in receipt2["after_window"]

    app_dir = str(Path(__file__).resolve().parents[2] / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    import run_app

    monkeypatch.setattr(run_app, "EXTRA_DIR", tmp_path)
    chain_info = run_app.get_receipt_chain_status()
    assert chain_info["valid"] is True
    assert chain_info["count"] == 2
