"""CP-10: `extra doctor --bundle` writes a redacted diagnostics zip."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from extra.core import support_bundle

SEEDED_SECRETS = {
    "relay": "extra_rel_9f8e7d6c5b4a39281706f5e4d3c2b1a0",
    "oauth_access": "extra_tok_0a1b2c3d4e5f60718293a4b5c6d7e8f9",
    "oauth_refresh": "extra_ref_ffeeddccbbaa99887766554433221100",
    "user": "extra_usr_1234567890abcdef",
    # Assembled at runtime so no JWT-shaped literal sits in the repo (gitleaks rule `jwt`).
    "jwt": ".".join(
        ["eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "1c2VyX2lkIjoidXNyX3NlZWQifQ", "c2lnbmF0dXJlc2VlZA"]
    ),
    "license": "EXTRA-PRO-LIFETIME-AB12-CD34-EF56-GH78",
    "bearer": "Zm9vYmFyYmF6cXV4c2VjcmV0dmFsdWU",
    "config_password": "hunter2-correct-horse",
    "email_local": "surya.private",
}


def _seed_extra_dir(root: Path) -> Path:
    extra_dir = root / ".extra"
    (extra_dir / "logs").mkdir(parents=True)
    s = SEEDED_SECRETS
    (extra_dir / "logs" / "engine-8000.log").write_text(
        "\n".join(
            [
                "engine starting",
                f"connecting with token={s['relay']}",
                f"Authorization: Bearer {s['bearer']}",
                f"oauth access {s['oauth_access']} refresh {s['oauth_refresh']} user {s['user']}",
                f"session jwt {s['jwt']}",
                f"license {s['license']}",
                f"signed in as {s['email_local']}@example.com",
            ]
            + [f"line {i}" for i in range(50)]
        ),
        encoding="utf-8",
    )
    (extra_dir / "config.json").write_text(
        json.dumps(
            {
                "relay_token": s["relay"],
                "password": s["config_password"],
                "email": f"{s['email_local']}@example.com",
                "device_id": "dev_abc123",
                "is_local_mode": False,
            }
        ),
        encoding="utf-8",
    )
    return extra_dir


def _read_zip(path: Path) -> dict:
    with zipfile.ZipFile(path) as zf:
        return {name: zf.read(name).decode("utf-8") for name in zf.namelist()}


def test_bundle_contains_expected_entries_and_no_secrets(tmp_path: Path) -> None:
    extra_dir = _seed_extra_dir(tmp_path)
    out = tmp_path / "out" / "bundle.zip"
    manifest = support_bundle.build_bundle(
        out,
        doctor_output=f"doctor ok\nrelay key {SEEDED_SECRETS['relay']}\n",
        extra_version="0.4.6",
        relay_status={
            "status": "reconnecting",
            "last_error_code": "fleet_full",
            "token": SEEDED_SECRETS["relay"],
        },
        relay_status_error=None,
        engine_elevated=False,
        extra_dir=extra_dir,
    )
    files = _read_zip(out)
    for name in (
        "doctor.txt",
        "versions.json",
        "elevation.json",
        "relay_status.json",
        "session_state.json",
        "config_summary.json",
        "logs/engine-8000.log",
        "manifest.json",
    ):
        assert name in files, name
    assert sorted(manifest["entries"]) == sorted(files)
    assert "config.json" not in files  # the raw config is never included

    everything = "\n".join(files.values())
    for label, secret in SEEDED_SECRETS.items():
        assert secret not in everything, f"{label} secret leaked into the bundle"

    # Useful non-secret context survives.
    assert "fleet_full" in files["relay_status.json"]
    assert "dev_abc123" in files["config_summary.json"]
    assert "s***@example.com" in files["logs/engine-8000.log"]
    assert json.loads(files["versions.json"])["extra"] == "0.4.6"
    assert json.loads(files["elevation.json"])["engine_elevated"] is False


def test_bundle_log_tail_is_bounded(tmp_path: Path) -> None:
    extra_dir = _seed_extra_dir(tmp_path)
    out = tmp_path / "bundle.zip"
    support_bundle.build_bundle(
        out,
        doctor_output="",
        extra_version="0.4.6",
        relay_status=None,
        relay_status_error="not_running",
        engine_elevated=None,
        extra_dir=extra_dir,
        log_tail_lines=5,
    )
    files = _read_zip(out)
    assert len(files["logs/engine-8000.log"].splitlines()) == 5
    assert json.loads(files["relay_status.json"]) == {"available": False, "reason": "not_running"}


def test_cmd_doctor_bundle_writes_zip_and_never_crashes_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from extra import cli

    extra_dir = _seed_extra_dir(tmp_path)
    monkeypatch.setattr(support_bundle.Path, "home", staticmethod(lambda: tmp_path))

    def _doctor_that_fails(_args=None):
        print(f"doctor running with {SEEDED_SECRETS['relay']}")
        raise RuntimeError("probe failed")

    monkeypatch.setattr(cli, "cmd_doctor", _doctor_that_fails)
    monkeypatch.setattr(cli, "_fetch_local_relay_status", lambda timeout=1.5: (None, "not_running"))
    monkeypatch.setattr(cli, "_fetch_local_engine_elevation", lambda timeout=1.5: None)

    target = tmp_path / "diag.zip"
    args = type("Args", (), {"bundle": str(target)})()
    assert cli.cmd_doctor_bundle(args) == 0
    assert target.is_file()
    files = _read_zip(target)
    assert "[doctor raised an exception]" in files["doctor.txt"]
    assert SEEDED_SECRETS["relay"] not in "\n".join(files.values())
    assert "support@yantraos.com" in capsys.readouterr().out
    assert extra_dir.is_dir()
