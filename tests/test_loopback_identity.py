"""QA-111/112/113: the loopback token is never sent to a listener that cannot prove it holds it."""

from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from extra.core import engine_identity

TOKEN = "UNITTESTLOOPBACK" + "0123456789abcdef" * 2
_IMITATION = {"status": "healthy", "version": "0.4.6", "platform": "Windows"}
_RUN_APP = Path(__file__).resolve().parent.parent / "app" / "run_app.py"


class _Listener:
    """Fake listener that records every request's headers. `mode` picks how it answers /health."""

    def __init__(self, mode: str, real_token: str = ""):
        self.requests: list = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                route, _, query = self.path.partition("?")
                payload = {"is_elevated": True}
                if route == "/health":
                    payload = dict(_IMITATION)
                    nonce = (dict(p.split("=", 1) for p in query.split("&") if "=" in p)).get("challenge", "")
                    if mode == "real":
                        payload["identity_proof"] = engine_identity.compute_proof(real_token, nonce)
                    elif mode == "forged":
                        payload["identity_proof"] = "0" * 64
                    elif mode == "echo-nonce":
                        payload["identity_proof"] = nonce
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *_e):
        self.server.shutdown()
        self.server.server_close()

    def token_seen(self) -> bool:
        return any(TOKEN in h.get("authorization", "") for _p, h in self.requests)


def _load_run_app():
    spec = importlib.util.spec_from_file_location("extra_run_app_qa111", _RUN_APP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_proof_roundtrip_and_rejects_wrong_token() -> None:
    proof = engine_identity.compute_proof(TOKEN, "n1")
    assert engine_identity.verify_proof(TOKEN, "n1", proof)
    assert not engine_identity.verify_proof(TOKEN, "n2", proof)
    assert not engine_identity.verify_proof("other", "n1", proof)
    assert not engine_identity.verify_proof(TOKEN, "n1", None)
    assert engine_identity.proof_for_request(None, "n1") is None
    assert engine_identity.proof_for_request(TOKEN, None) is None


@pytest.mark.parametrize("mode", ["imitation", "forged", "echo-nonce"])
def test_verify_engine_identity_rejects_imitators(mode: str) -> None:
    with _Listener(mode) as fake:
        assert engine_identity.verify_engine_identity(fake.url, TOKEN, timeout=2.0) is False
    assert all("authorization" not in h for _p, h in fake.requests)


def test_verify_engine_identity_accepts_real_engine() -> None:
    with _Listener("real", TOKEN) as engine:
        assert engine_identity.verify_engine_identity(engine.url, TOKEN, timeout=2.0) is True
        assert engine_identity.verify_engine_identity(engine.url, "", timeout=2.0) is False


@pytest.mark.parametrize("mode", ["imitation", "forged", "echo-nonce"])
def test_doctor_bundle_never_sends_token_to_imitator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from extra import cli

    (tmp_path / ".extra").mkdir()
    (tmp_path / ".extra" / ".loopback_token").write_text(TOKEN, encoding="utf-8")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    with _Listener(mode) as fake:
        monkeypatch.setattr(cli, "LOCAL_ENGINE_URL", fake.url)
        assert cli._fetch_local_engine_elevation(timeout=2.0) is None
    assert not fake.token_seen()
    assert all("authorization" not in h for _p, h in fake.requests)
    assert all(p.partition("?")[0] != "/api/telemetry" for p, _h in fake.requests)


def test_app_elevation_never_sends_token_to_imitator() -> None:
    run_app = _load_run_app()
    real_verify = engine_identity.verify_engine_identity
    for mode in ("imitation", "forged", "old-engine"):
        with _Listener(mode) as fake:
            with patch.object(run_app, "EXTRA_LOOPBACK_TOKEN", TOKEN):
                with patch.object(
                    engine_identity,
                    "verify_engine_identity",
                    lambda _base, token, timeout=1.0: real_verify(fake.url, token, timeout),
                ):
                    assert run_app.get_engine_elevation() is None
        assert not fake.token_seen(), mode
        assert all("authorization" not in h for _p, h in fake.requests), mode


def test_app_elevation_sends_token_to_verified_engine() -> None:
    run_app = _load_run_app()
    orig = run_app.urllib.request.Request
    with _Listener("real", TOKEN) as engine:
        real_verify = engine_identity.verify_engine_identity
        with (
            patch.object(run_app, "EXTRA_LOOPBACK_TOKEN", TOKEN),
            patch.object(
                engine_identity,
                "verify_engine_identity",
                lambda _b, t, timeout=1.0: real_verify(engine.url, t, timeout),
            ),
            patch.object(run_app.urllib.request, "Request", wraps=run_app.urllib.request.Request) as req,
        ):
            # Route the authenticated call to the stub too.
            req.side_effect = lambda url, *a, **k: orig(
                url.replace("http://127.0.0.1:8000", engine.url), *a, **k
            )
            assert run_app.get_engine_elevation() is True
    assert engine.token_seen()


def test_engine_health_adds_proof_only_for_challenge(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient

    from extra.mcp import server as mcp_server

    monkeypatch.setenv("EXTRA_AUTH_TOKEN", TOKEN)
    app = mcp_server.server.streamable_http_app()
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    plain = client.get("/health").json()
    assert "identity_proof" not in plain and plain["status"] == "healthy"
    body = client.get("/health", params={"challenge": "abc123"}).json()
    assert engine_identity.verify_proof(TOKEN, "abc123", body["identity_proof"])
    monkeypatch.delenv("EXTRA_AUTH_TOKEN")
    assert "identity_proof" not in client.get("/health", params={"challenge": "abc123"}).json()
