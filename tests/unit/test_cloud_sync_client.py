"""
Unit & Integration Tests for P2.3 Cloud Sync Client, CLI (`sync`/`vault`), and Cockpit helpers.
Uses an in-process HTTP server to verify real end-to-end presigned upload, E2EE roundtrip,
bidirectional delta sync, and delete flows without mocking HTTP serialization away.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from extra.cli import cmd_sync, cmd_vault
from extra.core.memory.sqlite_store import close_sqlite_connections, get_sqlite_connection
from extra.core.sync.cloud_sync import (
    delete_vault_object,
    download_vault_bytes,
    fetch_vault_manifest,
    get_sync_status,
    get_vault_file,
    normalize_vault_object_key,
    put_vault_file,
    resolve_sync_auth,
    sync_now,
    upload_vault_bytes,
)
from extra.core.sync.crypto import is_e2ee_envelope, lock_e2ee_passphrase, unlock_e2ee_passphrase
from extra.core.sync.delta_log import append_delta_event


class _VaultTestState:
    def __init__(self, plan: str = "pro") -> None:
        self.plan = plan
        self.sync_deltas_enabled = plan == "pro"
        self.objects: dict[str, bytes] = {}
        self.auth_headers_seen: list[str] = []
        self.fail_presign_keys: dict[str, tuple[int, dict]] = {}
        self.omit_plan_fields: bool = False


def _start_stub_hub(plan: str = "pro"):
    state = _VaultTestState(plan=plan)
    quota_bytes = 5 * 1024 * 1024 * 1024 if plan == "pro" else 100 * 1024 * 1024

    class _Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/api/vault/manifest":
                state.auth_headers_seen.append(self.headers.get("Authorization", ""))
                items = [
                    {
                        "key": k,
                        "category": k.split("/", 1)[0],
                        "size_bytes": len(v),
                        "etag": hashlib.md5(v).hexdigest(),
                        "last_modified": "2026-12-05T10:00:00Z",
                    }
                    for k, v in sorted(state.objects.items())
                ]
                manifest_payload: dict = {
                    "success": True,
                    "used_bytes": sum(len(v) for v in state.objects.values()),
                    "quota_bytes": quota_bytes,
                    "count": len(items),
                    "items": items,
                }
                if not state.omit_plan_fields:
                    manifest_payload["plan"] = state.plan
                    manifest_payload["sync_deltas_enabled"] = state.sync_deltas_enabled
                return self._send_json(200, manifest_payload)
            if parsed.path.startswith("/s3/"):
                key = parsed.path[len("/s3/") :]
                if key not in state.objects:
                    return self._send_json(404, {"error": "Not found"})
                blob = state.objects[key]
                self.send_response(200)
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)
                return
            return self._send_json(404, {"error": "Unknown GET"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            port = self.server.server_port
            if self.path == "/api/vault/presign-upload":
                state.auth_headers_seen.append(self.headers.get("Authorization", ""))
                key = body["key"]
                if key in state.fail_presign_keys:
                    fail_code, fail_payload = state.fail_presign_keys[key]
                    return self._send_json(fail_code, fail_payload)
                if key.startswith("sync/") and state.plan != "pro":
                    return self._send_json(
                        403,
                        {
                            "success": False,
                            "error": "pro_required",
                            "plan": state.plan,
                            "quota_bytes": quota_bytes,
                            "message": "Cross-device Cloud Brain Delta Sync requires Pro Operator.",
                        },
                    )
                return self._send_json(
                    200,
                    {
                        "success": True,
                        "key": key,
                        "upload_url": f"http://127.0.0.1:{port}/s3/{key}",
                        "headers": {"Content-Type": body.get("content_type", "application/octet-stream")},
                        "used_bytes": body.get("size_bytes", 0),
                        "quota_bytes": quota_bytes,
                        "plan": state.plan,
                    },
                )
            if self.path == "/api/vault/presign-download":
                key = body["key"]
                if key not in state.objects:
                    return self._send_json(404, {"success": False, "error": "Not found"})
                return self._send_json(
                    200,
                    {
                        "success": True,
                        "key": key,
                        "download_url": f"http://127.0.0.1:{port}/s3/{key}",
                        "etag": hashlib.md5(state.objects[key]).hexdigest(),
                    },
                )
            return self._send_json(404, {"error": "Unknown POST"})

        def do_PUT(self):
            if self.path.startswith("/s3/"):
                key = self.path[len("/s3/") :]
                length = int(self.headers.get("Content-Length", "0"))
                state.objects[key] = self.rfile.read(length)
                self.send_response(200)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self):
            parsed = urlparse(self.path)
            if parsed.path == "/api/vault/object":
                key = parse_qs(parsed.query).get("key", [""])[0]
                state.objects.pop(key, None)
                return self._send_json(
                    200,
                    {
                        "success": True,
                        "deleted_key": key,
                        "used_bytes": sum(len(v) for v in state.objects.values()),
                        "quota_bytes": quota_bytes,
                    },
                )
            return self._send_json(404, {"error": "Unknown DELETE"})

        def log_message(self, format, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, state


def test_explicit_auth_token_beats_disk_config():
    """Fixes relay_token precedence quirk: explicit token wins over config.json."""
    with tempfile.TemporaryDirectory() as td:
        cfg_path = Path(td) / "config.json"
        cfg_path.write_text(
            json.dumps({"relay_token": "extra_rel_disk", "hub_url": "http://localhost:9999"}),
            encoding="utf-8",
        )

        url, tok, _ = resolve_sync_auth(auth_token="extra_rel_explicit", config_path=cfg_path)
        assert url == "http://localhost:9999"
        assert tok == "extra_rel_explicit"

        _, disk_tok, _ = resolve_sync_auth(auth_token=None, config_path=cfg_path)
        assert disk_tok == "extra_rel_disk"


def test_vault_key_normalization_blocks_traversal():
    assert normalize_vault_object_key("vault/notes/todo.txt") == "vault/notes/todo.txt"
    assert normalize_vault_object_key("vault/report..v2.txt") == "vault/report..v2.txt"
    for bad in ("../../secret", "unknown/file.txt", "vault/", "vault\\a\\b", "vault/.", "vault/../x"):
        with pytest.raises(ValueError):
            normalize_vault_object_key(bad)


def test_e2ee_upload_download_delete_and_bidirectional_sync(monkeypatch):
    srv, state = _start_stub_hub()
    base_url = f"http://127.0.0.1:{srv.server_port}"
    lock_e2ee_passphrase()

    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_home = root / "home"
            fake_home.mkdir(parents=True, exist_ok=True)
            monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
            sync_dir = root / "sync"
            skills_dir = root / "skills"
            vault_dir = root / "vault"
            db_path = root / "memory.sqlite3"
            cfg_path = root / "config.json"
            cfg_path.write_text(
                json.dumps({"relay_token": "extra_rel_tok123", "user_id": "u_sync"}), encoding="utf-8"
            )

            # 1. Remote device left a delta event + remote skill in Vault
            remote_event = {
                "event_id": "dev_remote:1:r1",
                "device_id": "dev_remote",
                "seq": 1,
                "hlc_ms": 99999,
                "event_type": "quirk.upsert",
                "entity_key": "quirk_remote_synced",
                "os_family": "cross_platform",
                "payload": {"app_name": "gimp", "issue": "Tool lag", "workaround": "Use CLI harness"},
            }
            state.objects["sync/dev_remote/20261205.jsonl"] = (json.dumps(remote_event) + "\n").encode(
                "utf-8"
            )
            state.objects["skills/extra-gimp/SKILL.md"] = (
                b"---\nname: extra-gimp\ndescription: GIMP playbook\nos_family: cross_platform\n---\n# GIMP\n"
            )

            # 2. Local machine created a delta + vault file + E2EE upload
            append_delta_event(
                event_type="task.summary",
                entity_key="task_local_1",
                sync_dir=sync_dir,
                device_id="dev_local",
                hlc_ms=50000,
                payload={"goal": "Draw logo", "summary": "Saved PNG", "apps": [{"name": "Paint"}]},
            )
            sample_file = vault_dir / "brief.txt"
            sample_file.parent.mkdir(parents=True, exist_ok=True)
            sample_file.write_text("confidential launch brief", encoding="utf-8")

            up_e2ee = upload_vault_bytes(
                key="vault/secret_brief.txt",
                raw_bytes=b"zero-knowledge secret",
                passphrase="my-vault-passphrase",
                user_id="u_sync",
                hub_url=base_url,
                config_path=cfg_path,
            )
            assert up_e2ee["encrypted"] is True
            assert is_e2ee_envelope(state.objects["vault/secret_brief.txt"])
            assert b"zero-knowledge secret" not in state.objects["vault/secret_brief.txt"]

            # Wrong or missing passphrase fails decryption cleanly
            with pytest.raises(ValueError, match="Unlock passphrase"):
                download_vault_bytes(
                    "vault/secret_brief.txt",
                    user_id="u_sync",
                    hub_url=base_url,
                    config_path=cfg_path,
                )

            plain, meta = download_vault_bytes(
                "vault/secret_brief.txt",
                passphrase="my-vault-passphrase",
                user_id="u_sync",
                hub_url=base_url,
                config_path=cfg_path,
            )
            assert plain == b"zero-knowledge secret" and meta["encrypted"] is True

            # 3. Bidirectional sync_now pushes local deltas/files and pulls remote deltas/skills
            res = sync_now(
                push=True,
                pull=True,
                hub_url=base_url,
                config_path=cfg_path,
                sync_dir=sync_dir,
                skills_dir=skills_dir,
                vault_dir=vault_dir,
                sqlite_path=db_path,
            )
            assert res["success"] is True
            assert "vault/brief.txt" in res["uploaded"]
            assert any(k.startswith("sync/dev_local/") for k in res["uploaded"])
            assert res["merge"]["applied"] == 1
            assert (skills_dir / "extra-gimp" / "SKILL.md").exists()

            # Verify pulled quirk landed in local Hybrid SQLite
            row = (
                get_sqlite_connection(db_path)
                .execute("SELECT workaround FROM app_quirks WHERE id = 'quirk_remote_synced'")
                .fetchone()
            )
            assert row is not None and row[0] == "Use CLI harness"

            # 4. File convenience put/get & delete
            upload_src = root / "note.txt"
            upload_src.write_text("vault put body", encoding="utf-8")
            put_res = put_vault_file(upload_src, hub_url=base_url, config_path=cfg_path)
            assert put_res["key"] == "vault/note.txt"
            get_res = get_vault_file(
                "vault/note.txt", vault_dir=vault_dir, hub_url=base_url, config_path=cfg_path
            )
            assert Path(get_res["saved_path"]).read_text(encoding="utf-8") == "vault put body"

            manifest = fetch_vault_manifest(hub_url=base_url, config_path=cfg_path)
            assert manifest["count"] >= 4

            del_res = delete_vault_object("vault/note.txt", hub_url=base_url, config_path=cfg_path)
            assert del_res["success"] is True
            assert "vault/note.txt" not in state.objects

            # 5. E2EE session sync_now skips unchanged uploads on second pass + CLI + run_app checks
            unlock_e2ee_passphrase("session-pass-123")
            res_e2ee_1 = sync_now(
                push=True,
                pull=False,
                hub_url=base_url,
                config_path=cfg_path,
                sync_dir=sync_dir,
                skills_dir=skills_dir,
                vault_dir=vault_dir,
                sqlite_path=db_path,
            )
            assert res_e2ee_1["e2ee_active"] is True and res_e2ee_1["uploaded_count"] >= 1
            res_e2ee_2 = sync_now(
                push=True,
                pull=False,
                hub_url=base_url,
                config_path=cfg_path,
                sync_dir=sync_dir,
                skills_dir=skills_dir,
                vault_dir=vault_dir,
                sqlite_path=db_path,
            )
            assert res_e2ee_2["uploaded_count"] == 0

            st = get_sync_status(sync_dir=sync_dir, vault_dir=vault_dir, config_path=cfg_path)
            assert st["pending_deltas"] == 0
            assert cmd_sync(SimpleNamespace(action="status", remote=False, json=True)) == 0
            assert (
                cmd_vault(SimpleNamespace(action="unlock", passphrase="valid-passphrase-1", json=True)) == 0
            )
            assert cmd_vault(SimpleNamespace(action="lock", json=True)) == 0
            close_sqlite_connections(db_path)
    finally:
        lock_e2ee_passphrase()
        close_sqlite_connections()
        srv.shutdown()
        srv.server_close()


def test_e2ee_locked_push_refuses_plaintext_overwrite_and_rotates_passphrase(tmp_path: Path):
    srv, state = _start_stub_hub()
    base_url = f"http://127.0.0.1:{srv.server_port}"
    lock_e2ee_passphrase()
    try:
        sync_dir = tmp_path / "sync"
        skills_dir = tmp_path / "skills"
        vault_dir = tmp_path / "vault"
        db_path = tmp_path / "memory.sqlite3"
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(
            json.dumps({"relay_token": "extra_rel_tok123", "user_id": "u_e2ee"}), encoding="utf-8"
        )

        vault_dir.mkdir(parents=True, exist_ok=True)
        (vault_dir / "keys.txt").write_text("sensitive payload", encoding="utf-8")

        # 1. Push while unlocked with pass_A
        unlock_e2ee_passphrase("passphrase-A-123")
        r1 = sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_path,
            sync_dir=sync_dir,
            skills_dir=skills_dir,
            vault_dir=vault_dir,
            sqlite_path=db_path,
        )
        assert r1["success"] is True and "vault/keys.txt" in r1["uploaded"]
        cipher_a = state.objects["vault/keys.txt"]
        assert is_e2ee_envelope(cipher_a)

        # 2. Lock E2EE and run sync_now -> MUST refuse to overwrite encrypted object with plaintext!
        lock_e2ee_passphrase()
        r_locked = sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_path,
            sync_dir=sync_dir,
            skills_dir=skills_dir,
            vault_dir=vault_dir,
            sqlite_path=db_path,
        )
        assert r_locked["success"] is False
        assert any("E2EE passphrase locked" in err for err in r_locked["errors"])
        assert state.objects["vault/keys.txt"] == cipher_a
        assert is_e2ee_envelope(state.objects["vault/keys.txt"])

        # 3. Rotate to pass_B -> passphrase fingerprint change must trigger re-encryption!
        unlock_e2ee_passphrase("passphrase-B-456")
        r_rot = sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_path,
            sync_dir=sync_dir,
            skills_dir=skills_dir,
            vault_dir=vault_dir,
            sqlite_path=db_path,
        )
        assert r_rot["success"] is True
        assert "vault/keys.txt" in r_rot["uploaded"]
        cipher_b = state.objects["vault/keys.txt"]
        assert cipher_b != cipher_a
        plain_b, _ = download_vault_bytes(
            "vault/keys.txt",
            passphrase="passphrase-B-456",
            user_id="u_e2ee",
            hub_url=base_url,
            config_path=cfg_path,
        )
        assert plain_b == b"sensitive payload"
        close_sqlite_connections(db_path)
    finally:
        lock_e2ee_passphrase()
        close_sqlite_connections()
        srv.shutdown()
        srv.server_close()


def test_skill_delete_tombstone_prevents_resurrection_across_pulls(tmp_path: Path):
    srv, state = _start_stub_hub()
    base_url = f"http://127.0.0.1:{srv.server_port}"
    lock_e2ee_passphrase()
    try:
        # Device A had extra-demo skill uploaded, then deleted it with a skill.delete delta
        del_ev = {
            "event_id": "dev_a:2:del1",
            "device_id": "dev_a",
            "seq": 2,
            "hlc_ms": 200000,
            "event_type": "skill.delete",
            "entity_key": "extra-demo",
            "os_family": "cross_platform",
            "payload": {},
        }
        state.objects["sync/dev_a/20261205.jsonl"] = (json.dumps(del_ev) + "\n").encode("utf-8")
        # Stale SKILL.md object still sitting in S3 from earlier upsert
        state.objects["skills/extra-demo/SKILL.md"] = (
            b"---\nname: extra-demo\ndescription: Demo\nos_family: cross_platform\n---\n# Demo\n"
        )

        sync_b = tmp_path / "sync_b"
        skills_b = tmp_path / "skills_b"
        vault_b = tmp_path / "vault_b"
        db_b = tmp_path / "mem_b.sqlite3"
        cfg_b = tmp_path / "cfg_b.json"
        cfg_b.write_text(
            json.dumps({"relay_token": "extra_rel_tok123", "user_id": "u_del"}), encoding="utf-8"
        )

        # Pull 1 AND Pull 2 on Device B must NEVER resurrect extra-demo/SKILL.md
        for _ in range(2):
            res_b = sync_now(
                push=False,
                pull=True,
                hub_url=base_url,
                config_path=cfg_b,
                sync_dir=sync_b,
                skills_dir=skills_b,
                vault_dir=vault_b,
                sqlite_path=db_b,
            )
            assert res_b["success"] is True
            assert not (skills_b / "extra-demo" / "SKILL.md").exists()

        # Pushing from Device B after accepting skill.delete removes stale remote SKILL.md
        res_push = sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_b,
            sync_dir=sync_b,
            skills_dir=skills_b,
            vault_dir=vault_b,
            sqlite_path=db_b,
        )
        assert res_push["success"] is True
        assert "skills/extra-demo/SKILL.md" not in state.objects
        close_sqlite_connections(db_b)
    finally:
        close_sqlite_connections()
        srv.shutdown()
        srv.server_close()


def test_cli_vault_put_get_honors_passphrase_and_env(tmp_path: Path, monkeypatch):
    srv, state = _start_stub_hub()
    base_url = f"http://127.0.0.1:{srv.server_port}"
    lock_e2ee_passphrase()
    try:
        fake_home = tmp_path / "home"
        extra_dir = fake_home / ".extra"
        extra_dir.mkdir(parents=True, exist_ok=True)
        (extra_dir / "config.json").write_text(
            json.dumps({"relay_token": "extra_rel_tok123", "hub_url": base_url}),
            encoding="utf-8",
        )
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

        secret_src = tmp_path / "launch-key.txt"
        secret_src.write_text("ultra-secret-cli-payload", encoding="utf-8")
        assert (
            cmd_vault(
                SimpleNamespace(
                    action="put",
                    target=str(secret_src),
                    key="vault/launch-key.txt",
                    passphrase="cli-e2ee-passphrase",
                    json=True,
                )
            )
            == 0
        )
        raw_stored = state.objects["vault/launch-key.txt"]
        assert is_e2ee_envelope(raw_stored)
        assert b"ultra-secret-cli-payload" not in raw_stored

        dest_file = tmp_path / "restored.txt"
        monkeypatch.setenv("EXTRA_VAULT_PASSPHRASE", "cli-e2ee-passphrase")
        assert (
            cmd_vault(
                SimpleNamespace(
                    action="get",
                    target="vault/launch-key.txt",
                    out=str(dest_file),
                    json=True,
                )
            )
            == 0
        )
        assert dest_file.read_text(encoding="utf-8") == "ultra-secret-cli-payload"
    finally:
        lock_e2ee_passphrase()
        srv.shutdown()
        srv.server_close()


def test_delta_log_handles_malformed_events_confidence_zero_and_fifo_seen_ids(tmp_path: Path):
    from extra.core.sync.delta_log import apply_remote_deltas, get_sync_cursor

    sync_dir = tmp_path / "sync"
    skills_dir = tmp_path / "skills"
    db_path = tmp_path / "mem.sqlite3"

    # Seed > 5000 chronologically ordered seen_event_ids
    events_seed = [
        {
            "event_id": f"seed:{i}",
            "device_id": "dev_seed",
            "seq": i,
            "hlc_ms": 1000 + i,
            "event_type": "soul_decision.upsert",
            "entity_key": f"dec_{i % 5}",
            "payload": {
                "decision_type": "bool",
                "condition": "x",
                "result": "y",
                "confidence": 0.0 if i == 5001 else 0.9,
            },
        }
        for i in range(1, 5003)
    ]
    # Mix invalid non-dict entries and valid batch
    res = apply_remote_deltas(
        [None, "bad_line", 42, *events_seed],  # type: ignore[list-item]
        sqlite_path=db_path,
        skills_dir=skills_dir,
        sync_dir=sync_dir,
    )
    assert res["rejected"] >= 3
    cur = get_sync_cursor(sync_dir)
    # Chronological [-4000:] eviction keeps most recent event IDs (e.g. seed:5002), not random order!
    assert len(cur["seen_event_ids"]) == 4000
    assert cur["seen_event_ids"][-1] == "seed:5002"
    assert cur["seen_event_ids"][0] == "seed:1003"
    # Confidence 0.0 must be preserved (not coerced to 1.0 via falsy 'or 1.0')
    row = (
        get_sqlite_connection(db_path)
        .execute("SELECT confidence FROM soul_decisions WHERE id = 'dec_1'")
        .fetchone()
    )
    assert row is not None and row[0] == 0.0
    close_sqlite_connections(db_path)


def test_cockpit_run_app_rejects_static_webstation_bypass_and_enforces_size_cap(tmp_path: Path, monkeypatch):
    import sys

    extra_root = Path(__file__).resolve().parents[2]
    if str(extra_root) not in sys.path:
        sys.path.insert(0, str(extra_root))
    import app.run_app as run_app

    # Mock minimal handler object to exercise _check_security / _is_authorized_client directly
    class _DummyHandler:
        _get_sanitized_loopback_origin = run_app.SPAHandler._get_sanitized_loopback_origin
        _is_loopback_origin = run_app.SPAHandler._is_loopback_origin
        _check_security = run_app.SPAHandler._check_security
        _is_authorized_client = run_app.SPAHandler._is_authorized_client

        def __init__(self, headers: dict[str, str], command: str = "POST") -> None:
            self.headers = headers
            self.command = command
            self.errors: list[tuple[int, str]] = []

        def send_error(self, code: int, message: str = "") -> None:
            self.errors.append((code, message))

    static_only = _DummyHandler({"Host": "127.0.0.1:5173", "X-Extra-Client": "WebStation"}, command="POST")
    assert static_only._is_authorized_client() is False

    valid_bearer = _DummyHandler(
        {"Host": "127.0.0.1:5173", "Authorization": f"Bearer {run_app.EXTRA_LOOPBACK_TOKEN}"},
        command="POST",
    )
    assert valid_bearer._is_authorized_client() is True

    # Size cap enforced before reading oversized file inside workspace
    ws_dir = tmp_path / ".extra" / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    big_file = ws_dir / "huge.bin"
    with open(big_file, "wb") as fh:
        fh.seek((50 * 1024 * 1024) + 16)
        fh.write(b"\x00")
    monkeypatch.setattr(run_app, "EXTRA_DIR", tmp_path / ".extra")
    out = run_app.handle_vault_upload_data({"key": "vault/huge.bin", "local_path": str(big_file)})
    assert out["success"] is False and "file_too_large" in out["error"]


def test_w2_6_cross_device_flow_json_sync_validation_and_tombstone(tmp_path: Path):
    from extra.core.sync.delta_log import append_delta_event
    from extra.core.workflows import WorkflowStep, compile_trace_to_workflow, load_workflow_definition

    srv, state = _start_stub_hub()
    base_url = f"http://127.0.0.1:{srv.server_port}"
    try:
        # Device A compiles a workflow (`SKILL.md` + `flow.json`) and pushes both
        sync_a = tmp_path / "sync_a"
        skills_a = tmp_path / "skills_a"
        vault_a = tmp_path / "vault_a"
        db_a = tmp_path / "mem_a.sqlite3"
        cfg_a = tmp_path / "cfg_a.json"
        cfg_a.write_text(
            json.dumps({"relay_token": "extra_rel_tok123", "user_id": "u_flow"}), encoding="utf-8"
        )

        compile_trace_to_workflow(
            slug="cross-device-flow",
            steps=[WorkflowStep(step_id="step_001", order=1, action="wait", delay_ms=5)],
            skills_dir=skills_a,
            sync_dir=sync_a,
            emit_sync_delta=True,
        )
        res_a = sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_a,
            sync_dir=sync_a,
            skills_dir=skills_a,
            vault_dir=vault_a,
            sqlite_path=db_a,
        )
        assert res_a["success"] is True
        assert "skills/cross-device-flow/SKILL.md" in state.objects
        assert "skills/cross-device-flow/flow.json" in state.objects

        # Seed a malformed flow.json remotely -> Device B must pull valid flow.json and reject malformed one
        state.objects["skills/corrupt-flow/flow.json"] = b"{invalid-json"
        sync_b = tmp_path / "sync_b"
        skills_b = tmp_path / "skills_b"
        vault_b = tmp_path / "vault_b"
        db_b = tmp_path / "mem_b.sqlite3"
        cfg_b = tmp_path / "cfg_b.json"
        cfg_b.write_text(
            json.dumps({"relay_token": "extra_rel_tok123", "user_id": "u_flow"}), encoding="utf-8"
        )

        res_b = sync_now(
            push=False,
            pull=True,
            hub_url=base_url,
            config_path=cfg_b,
            sync_dir=sync_b,
            skills_dir=skills_b,
            vault_dir=vault_b,
            sqlite_path=db_b,
        )
        assert "skills/cross-device-flow/flow.json" in res_b["downloaded"]
        loaded_b = load_workflow_definition("cross-device-flow", skills_dir=skills_b)
        assert loaded_b.slug == "cross-device-flow" and len(loaded_b.steps) == 1
        assert not (skills_b / "corrupt-flow" / "flow.json").exists()

        # Deleting locally and emitting skill.delete tombstone cleans up both SKILL.md & flow.json in S3
        for fname in ("SKILL.md", "flow.json"):
            (skills_b / "cross-device-flow" / fname).unlink()
        append_delta_event(
            "skill.delete", "cross-device-flow", {"slug": "cross-device-flow"}, sync_dir=sync_b
        )
        sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_b,
            sync_dir=sync_b,
            skills_dir=skills_b,
            vault_dir=vault_b,
            sqlite_path=db_b,
        )
        assert "skills/cross-device-flow/SKILL.md" not in state.objects
        assert "skills/cross-device-flow/flow.json" not in state.objects
        close_sqlite_connections(db_a)
        close_sqlite_connections(db_b)
    finally:
        close_sqlite_connections()
        srv.shutdown()
        srv.server_close()


def test_w1_free_tier_gates_delta_sync_gracefully_and_updates_standby_quota(tmp_path: Path, monkeypatch):
    import sys

    from extra.core.sync.cloud_sync import VaultHubError, get_sync_cursor
    from extra.core.sync.delta_log import append_delta_event
    from extra.core.workflows import WorkflowStep, compile_trace_to_workflow

    srv, state = _start_stub_hub(plan="free")
    base_url = f"http://127.0.0.1:{srv.server_port}"
    try:
        sync_dir = tmp_path / "sync_free"
        skills_dir = tmp_path / "skills_free"
        vault_dir = tmp_path / "vault_free"
        db_path = tmp_path / "mem_free.sqlite3"
        cfg_path = tmp_path / "cfg_free.json"
        cfg_path.write_text(
            json.dumps({"relay_token": "extra_rel_free_tok", "user_id": "u_free"}), encoding="utf-8"
        )

        compile_trace_to_workflow(
            slug="free-backup-flow",
            steps=[WorkflowStep(step_id="step_001", order=1, action="wait", delay_ms=5)],
            skills_dir=skills_dir,
            sync_dir=sync_dir,
            emit_sync_delta=True,
        )
        append_delta_event("task.summary", "task_1", {"title": "Free delta"}, sync_dir=sync_dir)

        res = sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_path,
            sync_dir=sync_dir,
            skills_dir=skills_dir,
            vault_dir=vault_dir,
            sqlite_path=db_path,
        )
        assert res["sync_pro_required"] is True
        assert res["quota"]["plan"] == "free"
        assert res["quota"]["quota_bytes"] == 100 * 1024 * 1024
        assert res["quota"]["sync_deltas_enabled"] is False
        assert "skills/free-backup-flow/SKILL.md" in state.objects
        assert "skills/free-backup-flow/flow.json" in state.objects
        assert not any(k.startswith("sync/") for k in state.objects)
        assert get_sync_cursor(sync_dir).get("last_pushed_seq", 0) == 0
        assert len(res["errors"]) == 1 and "Pro Operator" in res["errors"][0]

        # Even if manifest omits sync_deltas_enabled=False, HTTP 403 pro_required on upload fails gracefully once
        state.sync_deltas_enabled = True
        res_403 = sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_path,
            sync_dir=sync_dir,
            skills_dir=skills_dir,
            vault_dir=vault_dir,
            sqlite_path=db_path,
        )
        assert res_403["sync_pro_required"] is True
        assert len(res_403["errors"]) == 1 and "Pro Operator" in res_403["errors"][0]
        assert get_sync_cursor(sync_dir).get("last_pushed_seq", 0) == 0

        with pytest.raises(VaultHubError) as exc_info:
            upload_vault_bytes(
                key="sync/dev_1/deltas_001.jsonl",
                raw_bytes=b'{"seq":1}\n',
                hub_url=base_url,
                config_path=cfg_path,
            )
        assert exc_info.value.status_code == 403
        assert exc_info.value.error_code == "pro_required"

        # Cockpit local-standby fallback uses 100 MB quota & sync_deltas_enabled=False
        extra_root = Path(__file__).resolve().parents[2]
        if str(extra_root) not in sys.path:
            sys.path.insert(0, str(extra_root))
        import app.run_app as run_app

        monkeypatch.setattr(
            "extra.core.sync.cloud_sync.get_sync_status",
            lambda fetch_remote=False: {"cloud_configured": False, "device_id": "dev_local"},
        )
        standby = run_app.get_vault_manifest_data()
        assert standby["success"] is True
        assert standby["quota_bytes"] == 100 * 1024 * 1024
        assert standby["sync_deltas_enabled"] is False
    finally:
        close_sqlite_connections()
        srv.shutdown()
        srv.server_close()


def test_qa_sync_now_error_envelope_cursor_non_advance_and_missing_plan_defaults(tmp_path: Path):
    from extra.core.sync.cloud_sync import get_sync_cursor

    srv, state = _start_stub_hub(plan="pro")
    base_url = f"http://127.0.0.1:{srv.server_port}"
    lock_e2ee_passphrase()
    try:
        sync_dir = tmp_path / "sync_qa"
        skills_dir = tmp_path / "skills_qa"
        vault_dir = tmp_path / "vault_qa"
        db_path = tmp_path / "mem_qa.sqlite3"
        cfg_path = tmp_path / "cfg_qa.json"
        cfg_path.write_text(
            json.dumps({"relay_token": "extra_rel_qa_tok", "user_id": "u_qa"}), encoding="utf-8"
        )

        cursor = get_sync_cursor(sync_dir)
        dev_id = cursor["device_id"]
        ev_dir = sync_dir / "events" / dev_id
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "20261201.jsonl").write_text(
            json.dumps(
                {
                    "seq": 1,
                    "event_id": f"{dev_id}:1:a",
                    "device_id": dev_id,
                    "hlc_ms": 1,
                    "event_type": "task.summary",
                    "entity_key": "t1",
                    "payload": {},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        (ev_dir / "20261202.jsonl").write_text(
            json.dumps(
                {
                    "seq": 2,
                    "event_id": f"{dev_id}:2:b",
                    "device_id": dev_id,
                    "hlc_ms": 2,
                    "event_type": "task.summary",
                    "entity_key": "t2",
                    "payload": {},
                }
            )
            + "\n",
            encoding="utf-8",
        )

        # 1. If an earlier delta file fails to upload, last_pushed_seq MUST NOT advance to seq=2, and `error` must expose errors[0]
        state.fail_presign_keys[f"sync/{dev_id}/20261201.jsonl"] = (
            403,
            {"success": False, "error": "vault_quota_exceeded", "message": "Quota reached mid-sync"},
        )
        res_partial = sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_path,
            sync_dir=sync_dir,
            skills_dir=skills_dir,
            vault_dir=vault_dir,
            sqlite_path=db_path,
        )
        assert res_partial["success"] is False
        assert res_partial["error"] == res_partial["errors"][0]
        assert "Quota reached mid-sync" in res_partial["error"]
        assert f"sync/{dev_id}/20261202.jsonl" in res_partial["uploaded"]
        assert get_sync_cursor(sync_dir).get("last_pushed_seq", 0) == 0

        # 2. If manifest omits both `plan` and `sync_deltas_enabled`, client fails closed to `"free"` (blocks sync/)
        state.fail_presign_keys.clear()
        state.objects.clear()
        state.omit_plan_fields = True
        res_no_plan = sync_now(
            push=True,
            pull=False,
            hub_url=base_url,
            config_path=cfg_path,
            sync_dir=sync_dir,
            skills_dir=skills_dir,
            vault_dir=vault_dir,
            sqlite_path=db_path,
        )
        assert res_no_plan["success"] is False
        assert res_no_plan["quota"]["plan"] == "free"
        assert res_no_plan["quota"]["sync_deltas_enabled"] is False
        assert res_no_plan["sync_pro_required"] is True
        assert res_no_plan["error"] == res_no_plan["errors"][0]
        assert not any(k.startswith("sync/") for k in state.objects)
    finally:
        lock_e2ee_passphrase()
        close_sqlite_connections()
        srv.shutdown()
        srv.server_close()
