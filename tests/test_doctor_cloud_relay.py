"""
T-doc: `extra doctor` prints a [Cloud Relay] section from the local engine's relay status.
"""

import contextlib
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import extra.cli as extra_cli
from extra.relay.client import RELAY_REJECT_MESSAGES


def _capture(fn, *args, **kwargs) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        fn(*args, **kwargs)
    return out.getvalue()


class _StubEngine:
    """Minimal local HTTP server that answers /api/relay/status like the engine."""

    def __init__(self, payload):
        self.payload = payload
        self.seen_headers = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.seen_headers.append(dict(self.headers))
                body = json.dumps(outer.payload).encode("utf-8")
                self.send_response(200 if self.path == "/api/relay/status" else 404)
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


class TestDoctorCloudRelay(unittest.TestCase):
    def test_prints_code_and_next_step_from_stubbed_status(self):
        stub = {"status": "reconnecting", "last_error_code": "fleet_full", "last_error": "fleet_full: ..."}
        with patch.object(extra_cli, "_fetch_local_relay_status", return_value=(stub, None)):
            text = _capture(extra_cli._print_cloud_relay_section)
        self.assertIn("[Cloud Relay]", text)
        self.assertIn("reconnecting", text)
        self.assertIn("fleet_full", text)
        self.assertIn(RELAY_REJECT_MESSAGES["fleet_full"], text)

    def test_unreachable_engine_is_reported_not_raised(self):
        with patch.object(extra_cli, "LOCAL_ENGINE_URL", "http://127.0.0.1:9"):
            status, reason = extra_cli._fetch_local_relay_status(timeout=0.5)
            self.assertIsNone(status)
            self.assertEqual(reason, "not_running")
            text = _capture(extra_cli._print_cloud_relay_section)
        self.assertIn("[Cloud Relay]", text)
        self.assertIn("Not running", text)

    def test_fetch_failure_never_crashes_section(self):
        with patch.object(extra_cli, "_fetch_local_relay_status", side_effect=RuntimeError("boom")):
            text = _capture(extra_cli._print_cloud_relay_section)
        self.assertIn("[Cloud Relay]", text)
        self.assertIn("boom", text)

    def test_reads_engine_without_sending_loopback_token(self):
        """`/api/relay/status` is public, so the doctor never sends the loopback token to port 8000."""
        import tempfile

        stub = {"status": "reconnecting", "last_error_code": "invalid_key", "last_error": "invalid_key: ..."}
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir)
            (fake_home / ".extra").mkdir()
            (fake_home / ".extra" / ".loopback_token").write_text("a" * 48, encoding="utf-8")
            with _StubEngine(stub) as engine, patch.object(Path, "home", return_value=fake_home):
                with patch.object(extra_cli, "LOCAL_ENGINE_URL", engine.url):
                    text = _capture(extra_cli._print_cloud_relay_section)
        self.assertIn(RELAY_REJECT_MESSAGES["invalid_key"], text)
        self.assertEqual(len(engine.seen_headers), 1)
        sent = {name.lower(): value for name, value in engine.seen_headers[0].items()}
        self.assertNotIn("authorization", sent)
        self.assertNotIn("a" * 48, " ".join(sent.values()))

    def test_engine_serves_full_relay_status_without_token(self):
        """The engine answers /api/relay/status without credentials even when Bearer auth is on."""
        from starlette.testclient import TestClient

        import extra.mcp.server as mcp_server

        app = mcp_server.BearerAuthASGIMiddleware(mcp_server.create_unified_mcp_app(), token="t" * 40)
        resp = TestClient(app).get("/api/relay/status", headers={"Host": "127.0.0.1:8000"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        for key in ("status", "running", "token_configured", "last_error", "last_error_code"):
            self.assertIn(key, body)


if __name__ == "__main__":
    unittest.main()
