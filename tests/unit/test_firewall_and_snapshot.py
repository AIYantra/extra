"""Unit & integration tests for P1.4 Local Action Firewall & Workspace Snapshot Rollback."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from extra import cli
from extra.core.security import firewall
from extra.fastpath import fs, snapshot


def test_firewall_blocks_processes_foreground_and_idn_domains(tmp_path, monkeypatch):
    fw_path = tmp_path / "firewall.json"
    audit_path = tmp_path / "logs" / "firewall_audit.jsonl"
    monkeypatch.setenv("EXTRA_FIREWALL_PATH", str(fw_path))
    monkeypatch.delenv("EXTRA_FIREWALL_MODE", raising=False)

    # Reject unknown schema keys
    with pytest.raises(ValueError, match="Unsupported firewall config keys"):
        firewall.save_firewall_config({"unknown_key": True}, config_path=fw_path)

    # IDN punycode normalization: store Cyrillic lookalike host and match subdomains cleanly
    saved = firewall.save_firewall_config(
        {
            "mode": "enforce",
            "blocked_domains": ["аррӏе.com"],
        },
        config_path=fw_path,
    )
    assert saved["blocked_domains"] == ["xn--80ak6aa92e.com"]

    # Launch blocked process denied
    dec_proc = firewall.check_action_allowed(
        "extra_launch", target_app="C:\\Windows\\regedit.exe", config_path=fw_path, audit_path=audit_path
    )
    assert dec_proc.allowed is False
    assert "regedit" in dec_proc.matched_rule

    # Domain block matches both Unicode & Punycode subdomains
    dec_dom = firewall.check_action_allowed(
        "extra_browser",
        target_url="https://login.xn--80ak6aa92e.com/auth",
        config_path=fw_path,
        audit_path=audit_path,
    )
    assert dec_dom.allowed is False
    assert "blocked_domain" in dec_dom.matched_rule

    # Foreground protected password manager window denied
    dec_fg = firewall.check_action_allowed(
        "extra_type",
        fg_window=SimpleNamespace(title="Vault - 1Password", process_name="1Password.exe"),
        config_path=fw_path,
        audit_path=audit_path,
    )
    assert dec_fg.allowed is False
    assert "1password" in dec_fg.matched_rule
    assert audit_path.is_file()

    # Audit mode logs but allows
    monkeypatch.setenv("EXTRA_FIREWALL_MODE", "audit")
    dec_audit = firewall.check_action_allowed(
        "extra_type",
        fg_window=SimpleNamespace(title="Vault - 1Password", process_name="1Password.exe"),
        config_path=fw_path,
        audit_path=audit_path,
    )
    assert dec_audit.allowed is True
    assert dec_audit.action_taken == "audit_allow"


def test_mcp_tools_enforce_firewall_and_bulk_delete_gate(tmp_path, monkeypatch):
    from extra.mcp import server

    fw_path = tmp_path / "firewall.json"
    monkeypatch.setenv("EXTRA_FIREWALL_PATH", str(fw_path))
    monkeypatch.delenv("EXTRA_FIREWALL_MODE", raising=False)
    firewall.save_firewall_config(
        {"mode": "enforce", "blocked_domains": ["restricted.local"]},
        config_path=fw_path,
    )

    monkeypatch.setattr(server, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(server, "attach_input_desktop", lambda: None)
    monkeypatch.setattr(server._stall_breaker, "check_safety_abort", lambda: None)
    monkeypatch.setattr(
        server,
        "get_foreground_window",
        lambda: SimpleNamespace(title="Bitwarden Vault", process_name="Bitwarden.exe"),
    )

    r_launch = server.extra_launch(app_name="regedit.exe")
    assert r_launch["success"] is False
    assert r_launch["firewall_blocked"] is True

    r_browser = server.extra_browser(action="navigate", url="https://sub.restricted.local/admin")
    assert r_browser["success"] is False
    assert r_browser["firewall_blocked"] is True

    r_click = server.extra_click(x=100, y=100)
    assert r_click["success"] is False and r_click["firewall_blocked"] is True

    r_type = server.extra_type(text="secret123")
    assert r_type["success"] is False and r_type["firewall_blocked"] is True

    r_hotkey = server.extra_hotkey(keys=["ctrl", "v"])
    assert r_hotkey["success"] is False and r_hotkey["firewall_blocked"] is True

    # Bulk delete threshold (>= 5) blocks unless confirm=True
    ws = tmp_path / "ws"
    snaps = tmp_path / "snaps"
    ws.mkdir()
    monkeypatch.setenv("EXTRA_SNAPSHOTS_DIR", str(snaps))
    targets = []
    for i in range(5):
        p = ws / f"file_{i}.txt"
        p.write_text(f"data {i}", encoding="utf-8")
        targets.append(p.name)

    res_blocked = fs.execute_fs_batch("delete", base_dir=str(ws), deletes=targets, confirm=False)
    assert res_blocked["success"] is False
    assert res_blocked["status"] == "confirmation_required"
    assert all((ws / name).exists() for name in targets)

    res_ok = fs.execute_fs_batch("delete", base_dir=str(ws), deletes=targets, confirm=True)
    assert res_ok["success"] is True
    assert res_ok["deleted_count"] == 5
    assert res_ok["snapshot_id"]
    assert not any((ws / name).exists() for name in targets)


def test_snapshot_hardlink_cross_drive_fallback_and_cli_rollback(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    snaps = tmp_path / "snapshots"
    ws.mkdir()
    monkeypatch.setenv("EXTRA_SNAPSHOTS_DIR", str(snaps))

    f1 = ws / "notes.txt"
    f2_dir = ws / "docs"
    f2_dir.mkdir()
    f2 = f2_dir / "report.txt"
    hidden_dot = ws / ".keep_dotfile"
    f1.write_text("original notes", encoding="utf-8")
    f2.write_text("original report", encoding="utf-8")
    hidden_dot.write_text("dot intact", encoding="utf-8")

    orig_f1_sha = hashlib.sha256(f1.read_bytes()).hexdigest()
    orig_f2_sha = hashlib.sha256(f2.read_bytes()).hexdigest()

    # Run fs_batch organize -> creates isolated pre-mutation snapshot and moves files
    org_res = fs.execute_fs_batch("organize", base_dir=str(ws))
    assert org_res["success"] is True
    snap_id = org_res["snapshot_id"]
    assert snap_id
    assert not f1.exists()

    # Mutate moved file in-place (O_TRUNC) + add post-run junk file -> must NOT corrupt backup
    (ws / "junk_created_after.txt").write_text("remove me", encoding="utf-8")
    (ws / "Documents" / "notes.txt").write_text("tampered copy", encoding="utf-8")

    # Rollback via CLI handler -> restores original paths, SHA-256s, removes junk, keeps dotfiles
    rc = cli.cmd_rollback(SimpleNamespace(snapshot_id=snap_id, list=False, json=False))
    assert rc == 0
    assert hashlib.sha256(f1.read_bytes()).hexdigest() == orig_f1_sha
    assert hashlib.sha256(f2.read_bytes()).hexdigest() == orig_f2_sha
    assert not (ws / "junk_created_after.txt").exists()
    assert not (ws / "Documents").exists()
    assert hidden_dot.read_text(encoding="utf-8") == "dot intact"

    # Empty workspace snapshot reports link_mode="empty" cleanly
    empty_ws = tmp_path / "empty_ws"
    empty_snap = snapshot.create_workspace_snapshot(empty_ws, label="empty", snapshots_dir=snaps)
    assert empty_snap["success"] is True
    assert empty_snap["link_mode"] == "empty"

    # Snapshot retention pruning keeps newest keep_count directories
    snap_prune_dir = tmp_path / "prune_snaps"
    for i in range(4):
        s_dir = snap_prune_dir / f"snap_20261204_19000{i}_aaaa000{i}"
        s_dir.mkdir(parents=True)
        (s_dir / "manifest.json").write_text(
            json.dumps({"snapshot_id": s_dir.name, "created_epoch": float(1000 + i), "files": []}),
            encoding="utf-8",
        )
    pruned = snapshot.prune_old_snapshots(keep_count=2, snapshots_dir=snap_prune_dir)
    assert pruned == 2
    remaining = [s["snapshot_id"] for s in snapshot.list_snapshots(snapshots_dir=snap_prune_dir)]
    assert remaining == [
        "snap_20261204_190003_aaaa0003",
        "snap_20261204_190002_aaaa0002",
    ]


def test_firewall_covers_chrome_flags_subtask_form_fill_and_confirm_modal(tmp_path, monkeypatch):
    from extra.mcp import server

    fw_path = tmp_path / "firewall.json"
    monkeypatch.setenv("EXTRA_FIREWALL_PATH", str(fw_path))
    monkeypatch.delenv("EXTRA_FIREWALL_MODE", raising=False)
    firewall.save_firewall_config(
        {"mode": "enforce", "blocked_domains": ["restricted.local"]},
        config_path=fw_path,
    )

    monkeypatch.setattr(server, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(server, "attach_input_desktop", lambda: None)
    monkeypatch.setattr(server._stall_breaker, "check_safety_abort", lambda: None)
    monkeypatch.setattr(
        server,
        "get_foreground_window",
        lambda: SimpleNamespace(title="Notepad", process_name="notepad.exe"),
    )

    # Unwrap --app=https://... flag on extra_launch
    r_flag = server.extra_launch(
        app_name="chrome", args=["--new-window", "--app=https://sub.restricted.local/vault"]
    )
    assert r_flag["success"] is False
    assert r_flag["firewall_blocked"] is True

    # Gate extra_subtask_run on actions/intent URLs & apps
    r_sub = server.extra_subtask_run(
        intent="open restricted site", actions=[{"action": "launch", "app": "regedit.exe"}]
    )
    assert r_sub["success"] is False
    assert r_sub["firewall_blocked"] is True

    # Gate extra_form_fill against blocked_domains
    r_form = server.extra_form_fill(
        fields={"#email": "user@example.com"},
        url_match="https://restricted.local/login",
        target="sandbox",
    )
    assert r_form["success"] is False
    assert r_form["firewall_blocked"] is True

    # Gate extra_confirm_modal when protected password manager is foreground
    monkeypatch.setattr(
        server,
        "get_foreground_window",
        lambda: SimpleNamespace(title="Bitwarden", process_name="Bitwarden.exe"),
    )
    r_modal = server.extra_confirm_modal(action="ok")
    assert r_modal["success"] is False
    assert r_modal["firewall_blocked"] is True
