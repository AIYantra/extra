"""CP-10: `extra doctor --bundle` writes a redacted diagnostics zip."""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from extra.core import engine_identity, support_bundle

SEEDED_FIXTURE_VALUES = {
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
    s = SEEDED_FIXTURE_VALUES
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
        doctor_output=f"doctor ok\nrelay key {SEEDED_FIXTURE_VALUES['relay']}\n",
        extra_version="0.4.6",
        relay_status={
            "status": "reconnecting",
            "last_error_code": "fleet_full",
            "token": SEEDED_FIXTURE_VALUES["relay"],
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
    for label, secret in SEEDED_FIXTURE_VALUES.items():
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
        print(f"doctor running with {SEEDED_FIXTURE_VALUES['relay']}")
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
    assert SEEDED_FIXTURE_VALUES["relay"] not in "\n".join(files.values())
    assert "support@yantraos.com" in capsys.readouterr().out
    assert extra_dir.is_dir()


# ── Review fixes: key names, headers, token formats, bounded lines, typed values ──


def _fake(*parts: str) -> str:
    """Builds a fake secret at runtime so no secret-shaped literal sits in the repo (gitleaks)."""
    return "".join(parts)


# D3: one fake value per secret key name added in review; none may survive redaction.
NEW_SECRET_KEYS = {
    "passphrase": _fake("phrase", "-seed-", "91"),
    "auth": _fake("auth", "-seed-", "7f3a"),
    "authorization": _fake("authz", "-seed-", "9c1d"),
    "license": _fake("LIC", "-4821-", "ZQX"),
    "licence": _fake("LIC", "-7710-", "QZX"),
    "jwt": _fake("jwt", "-seed-", "55aa"),
    "otp": _fake("913", "377"),
    "signature": _fake("sig", "-seed-", "3e9b"),
    "bearer": _fake("bearer", "-seed-", "0d2c"),
    "pin": _fake("48", "26"),
}


@pytest.mark.parametrize("name", sorted(NEW_SECRET_KEYS))
def test_new_secret_key_names_are_redacted_in_text(name: str) -> None:
    value = NEW_SECRET_KEYS[name]
    json_line = f'{{"{name}": "{value}", "mode": "fast"}}'
    for line in (f"{name}={value}", f"{name}: {value}", json_line, f"X-{name.title()}: {value}"):
        out = support_bundle.redact_text(line)
        assert value not in out, (line, out)
    assert support_bundle.redact_text(json_line) == f'{{"{name}": "[REDACTED]", "mode": "fast"}}'


def test_secret_words_match_whole_words_and_camel_case() -> None:
    redact = support_bundle.redact_text
    assert "4826" not in redact("userPin: 4826")
    assert "913377" not in redact("otpCode=913377")
    assert "abc-seed" not in redact("HTTPAuth: abc-seed")
    # Keys that merely contain a short secret word stay readable.
    for line in ("ping_ms: 12", "author: Ada", "footprint=small", "authenticated: yes", "spinner: on"):
        assert redact(line) == line


def test_redact_data_covers_new_keys_and_keeps_flags_and_counters() -> None:
    data = dict(NEW_SECRET_KEYS)
    data.update(
        {
            "otp_code": 913377,  # numeric one-time code: secret
            "user_pin": 4826,  # numeric PIN: secret
            "token_configured": True,  # D7: a flag, not a secret
            "key_count": 3,
            "session_id": 2,
            "offline_persisted": None,
            "last_error_code": "fleet_full",
            "ping_ms": 12,
            "author": "Ada",
        }
    )
    out = support_bundle.redact_data(data)
    for name in NEW_SECRET_KEYS:
        assert out[name] == support_bundle.REDACTED, name
    assert out["otp_code"] == support_bundle.REDACTED
    assert out["user_pin"] == support_bundle.REDACTED
    assert out["token_configured"] is True
    assert out["key_count"] == 3
    assert out["session_id"] == 2
    assert out["offline_persisted"] is None
    assert out["last_error_code"] == "fleet_full"
    assert out["ping_ms"] == 12
    assert out["author"] == "Ada"


def test_config_summary_is_an_allow_list(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    payload: dict = dict(NEW_SECRET_KEYS)
    payload.update(
        {
            "device_id": "dev_abc123",
            "is_local_mode": False,
            "plan": "pro",
            "speed_mode": "turbo",
            "features": ["relay", "evolution"],
            "email": "surya.private@example.com",
            "hub_url": _fake("https://", "ada:", "pw-seed", "@hub.example.com/api?token=", "q-seed"),
            "relay_token": "",
            "otp_code": 913377,
            "custom_integration_value": "plain-but-unknown",
            "workflow_healing": {"provider": "byok", "api_key": _fake("hk", "-seed-", "1")},
        }
    )
    cfg.write_text(json.dumps(payload), encoding="utf-8")
    values = support_bundle.summarize_config(cfg)["values"]
    for name in NEW_SECRET_KEYS:
        assert values[name] == "<set>", name
    assert values["otp_code"] == "<set>"
    assert values["custom_integration_value"] == "<set>"  # unknown key: presence only
    assert values["workflow_healing"] == "<set>"
    assert values["relay_token"] == "<unset>"
    assert values["device_id"] == "dev_abc123"
    assert values["is_local_mode"] is False
    assert values["plan"] == "pro"
    assert values["speed_mode"] == "turbo"
    assert values["features"] == ["relay", "evolution"]
    assert values["email"] == "s***@example.com"
    assert values["hub_url"] == "https://hub.example.com/api"
    text = json.dumps(values)
    for leaked in (
        *NEW_SECRET_KEYS.values(),
        "913377",
        "plain-but-unknown",
        "pw-seed",
        "q-seed",
        "surya.private",
    ):
        assert leaked not in text, leaked


def test_bundle_config_summary_keeps_presence_markers(tmp_path: Path) -> None:
    extra_dir = _seed_extra_dir(tmp_path)
    out = tmp_path / "bundle.zip"
    support_bundle.build_bundle(
        out,
        doctor_output="",
        extra_version="0.4.6",
        relay_status={
            "status": "connected",
            "token_configured": True,
            "token": SEEDED_FIXTURE_VALUES["relay"],
        },
        relay_status_error=None,
        engine_elevated=True,
        extra_dir=extra_dir,
    )
    files = _read_zip(out)
    values = json.loads(files["config_summary.json"])["values"]
    assert values["relay_token"] == "<set>"
    assert values["password"] == "<set>"
    assert values["device_id"] == "dev_abc123"
    relay = json.loads(files["relay_status.json"])
    assert relay["token_configured"] is True  # D7
    assert relay["token"] == support_bundle.REDACTED


def test_cookie_headers_and_spaced_secrets_redact_to_end_of_line() -> None:
    redact = support_bundle.redact_text
    sid, csrf = _fake("SESS", "seed", "123"), _fake("CSRF", "seed", "456")
    assert redact(f"Cookie: theme=dark; sessionid={sid}; csrftoken={csrf}") == "Cookie: [REDACTED]"
    assert redact(f"Set-Cookie: sid={sid}; Path=/; HttpOnly") == "Set-Cookie: [REDACTED]"
    assert redact("password: my secret phrase here") == "password: [REDACTED]"
    assert redact("Passphrase = correct horse battery staple") == "Passphrase = [REDACTED]"
    digest = 'Authorization: Digest username="ada", response="' + _fake("d1g", "est") + '"'
    assert redact(digest) == "Authorization: [REDACTED]"
    # Quoted values stop at their closing quote, so later keys stay readable.
    assert redact('{"password": "two words", "user": "ada"}') == '{"password": "[REDACTED]", "user": "ada"}'
    assert (
        redact("{'Cookie': 'a=1; b=2', 'Host': '127.0.0.1'}")
        == "{'Cookie': '[REDACTED]', 'Host': '127.0.0.1'}"
    )
    # A URL query value ends at the next parameter.
    query = "GET /sse?token=" + _fake("abc", "seed") + "&device_id=dev_abc123 HTTP/1.1"
    assert redact(query) == "GET /sse?token=[REDACTED]&device_id=dev_abc123 HTTP/1.1"


def test_other_token_formats_are_redacted() -> None:
    redact = support_bundle.redact_text
    live = _fake("ext_", "live_", "Q1w2E3r4T5y6")
    local = _fake("ext_", "local_", "Z9x8C7v6B5n4")
    out = redact(f"engine key {live} and {local}")
    assert live not in out and local not in out
    assert "ext_live_[REDACTED]" in out and "ext_local_[REDACTED]" in out
    hex_run = _fake("0123456789abcdef", "0123456789abcdef", "01234567")
    b64_run = _fake("Zm9vYmFy", "YmF6cXV4", "c2VjcmV0", "dmFsdWUx", "MjM0NQ==")
    out = redact(f"sum {hex_run} blob {b64_run}")
    assert hex_run not in out
    assert b64_run.rstrip("=") not in out
    assert out == "sum [REDACTED] blob [REDACTED]"
    # Long runs without a digit (identifiers, words) stay readable.
    assert (
        redact("asyncio_default_fixture_loop_scope is unset") == "asyncio_default_fixture_loop_scope is unset"
    )


def test_loopback_token_and_config_secrets_are_scrubbed_exactly(tmp_path: Path) -> None:
    extra_dir = _seed_extra_dir(tmp_path)
    # No digits and no key/value shape: only the exact-value rule can catch these.
    loopback = _fake("loop", "back-", "seed-", "value")
    (extra_dir / ".loopback_token").write_text(loopback + "\n", encoding="utf-8")
    password = SEEDED_FIXTURE_VALUES["config_password"]
    (extra_dir / "logs" / "app.log").write_text(
        f"spawn engine --auth-token {loopback} --port 8000\nretrying with {password} now\n",
        encoding="utf-8",
    )
    out = tmp_path / "bundle.zip"
    support_bundle.build_bundle(
        out,
        doctor_output=f"engine token in use ({loopback})\n",
        extra_version="0.4.6",
        relay_status=None,
        relay_status_error="not_running",
        engine_elevated=None,
        extra_dir=extra_dir,
    )
    files = _read_zip(out)
    everything = "\n".join(files.values())
    assert loopback not in everything
    assert password not in everything
    assert "--auth-token [REDACTED] --port 8000" in files["logs/app.log"]
    assert "retrying with [REDACTED] now" in files["logs/app.log"]


def test_one_megabyte_single_line_redacts_quickly() -> None:
    adversarial = [
        "a." * 524_288,  # an identifier boundary at every other character
        "key" * 349_526,  # a secret word at every position, no separator
        "x=" * 524_288,  # an assignment candidate at every other character
        ("Zm9v" * 8 + " ") * 31_776,  # back-to-back 32-character base64-like runs
    ]
    for line in adversarial:
        assert len(line) >= 1_000_000
        started = time.perf_counter()
        out = support_bundle.redact_text(line + "\n")
        assert time.perf_counter() - started < 1.0
        assert out.endswith(f" [line truncated: {len(line)} chars]\n")
        assert len(out) < support_bundle.MAX_LINE_CHARS + 100


def test_key_value_and_long_token_scans_are_linear_without_truncation() -> None:
    for line in ("a." * 131_072, "key" * 87_382, "x=" * 131_072, "token" * 52_429):
        started = time.perf_counter()
        support_bundle._redact_assignments(line)
        support_bundle._redact_long_tokens(line)
        assert time.perf_counter() - started < 1.0, line[:12]


def test_bundle_truncates_huge_log_lines(tmp_path: Path) -> None:
    extra_dir = _seed_extra_dir(tmp_path)
    huge = "token=" + SEEDED_FIXTURE_VALUES["relay"] + " " + "a." * 600_000
    (extra_dir / "logs" / "huge.log").write_text(huge + "\nnext line ok\n", encoding="utf-8")
    out = tmp_path / "bundle.zip"
    support_bundle.build_bundle(
        out,
        doctor_output="",
        extra_version="0.4.6",
        relay_status=None,
        relay_status_error="not_running",
        engine_elevated=None,
        extra_dir=extra_dir,
    )
    lines = _read_zip(out)["logs/huge.log"].splitlines()
    assert lines[0].startswith("token=[REDACTED]")
    assert lines[0].endswith(f"[line truncated: {len(huge)} chars]")
    assert lines[1] == "next line ok"
    assert SEEDED_FIXTURE_VALUES["relay"] not in "\n".join(lines)


class _ElevationStubEngine:
    """Local HTTP stub for /health and /api/telemetry that records every request's headers."""

    def __init__(self, health, telemetry=None, telemetry_status: int = 200, proof_token: str = ""):
        self.health = health
        self.proof_token = proof_token  # a real engine holds the token and can answer the challenge
        self.telemetry = telemetry or {}
        self.telemetry_status = telemetry_status
        self.requests: list = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                route, _, query = self.path.partition("?")
                if route == "/health":
                    status, payload = 200, dict(outer.health)
                    nonce = urllib.parse.parse_qs(query).get("challenge", [""])[0]
                    if outer.proof_token and nonce:
                        payload["identity_proof"] = engine_identity.compute_proof(outer.proof_token, nonce)
                elif route == "/api/telemetry":
                    status, payload = outer.telemetry_status, outer.telemetry
                else:
                    status, payload = 404, {}
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()


_EXTRA_HEALTH = {"status": "healthy", "version": "0.4.6", "platform": "Windows"}


def _home_with_loopback_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    token = _fake("ab", "cd") * 12
    (tmp_path / ".extra").mkdir(exist_ok=True)
    (tmp_path / ".extra" / ".loopback_token").write_text(token, encoding="utf-8")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    return token


@pytest.mark.parametrize("elevated", [True, False])
def test_engine_elevation_read_from_authenticated_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, elevated: bool
) -> None:
    from extra import cli

    token = _home_with_loopback_token(tmp_path, monkeypatch)
    with _ElevationStubEngine(
        _EXTRA_HEALTH, {"status": "online", "is_elevated": elevated}, proof_token=token
    ) as engine:
        monkeypatch.setattr(cli, "LOCAL_ENGINE_URL", engine.url)
        assert cli._fetch_local_engine_elevation(timeout=2.0) is elevated
    paths = [path.partition("?")[0] for path, _headers in engine.requests]
    assert paths == ["/health", "/api/telemetry"]
    health_headers, telemetry_headers = engine.requests[0][1], engine.requests[1][1]
    assert "authorization" not in health_headers
    assert telemetry_headers["authorization"] == f"Bearer {token}"


def test_engine_elevation_never_sends_token_to_unknown_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from extra import cli

    _home_with_loopback_token(tmp_path, monkeypatch)
    with _ElevationStubEngine({"status": "ok", "service": "something else"}, {"is_elevated": True}) as engine:
        monkeypatch.setattr(cli, "LOCAL_ENGINE_URL", engine.url)
        assert cli._fetch_local_engine_elevation(timeout=2.0) is None
    assert [path.partition("?")[0] for path, _headers in engine.requests] == ["/health"]
    assert all("authorization" not in headers for _path, headers in engine.requests)


def test_engine_elevation_unknown_when_token_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from extra import cli

    token = _home_with_loopback_token(tmp_path, monkeypatch)
    with _ElevationStubEngine(
        _EXTRA_HEALTH, {"error": "unauthorized"}, telemetry_status=401, proof_token=token
    ) as engine:
        monkeypatch.setattr(cli, "LOCAL_ENGINE_URL", engine.url)
        assert cli._fetch_local_engine_elevation(timeout=2.0) is None
