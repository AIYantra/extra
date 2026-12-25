"""
CP-05: offer an elevated engine restart only when the app is elevated and the engine isn't.
"""

import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_RUN_APP_PATH = Path(__file__).resolve().parent.parent / "app" / "run_app.py"


def _load_run_app():
    spec = importlib.util.spec_from_file_location("extra_run_app_cp05", _RUN_APP_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run_app = _load_run_app()


class TestEngineElevationDecision(unittest.TestCase):
    def test_elevated_app_with_standard_engine_offers_restart(self):
        d = run_app.decide_engine_elevation_prompt("win32", True, False)
        self.assertTrue(d["offer_restart"])
        self.assertEqual(
            d["message"],
            "Extra is running as Administrator but its engine isn't. Restart the engine as Administrator?",
        )

    def test_both_elevated_no_prompt(self):
        d = run_app.decide_engine_elevation_prompt("win32", True, True)
        self.assertFalse(d["offer_restart"])
        self.assertEqual(d["message"], "")

    def test_standard_app_no_prompt(self):
        self.assertFalse(run_app.decide_engine_elevation_prompt("win32", False, False)["offer_restart"])

    def test_unknown_engine_state_no_prompt(self):
        self.assertFalse(run_app.decide_engine_elevation_prompt("win32", True, None)["offer_restart"])

    def test_non_windows_no_prompt(self):
        for plat in ("darwin", "linux"):
            d = run_app.decide_engine_elevation_prompt(plat, True, False)
            self.assertFalse(d["offer_restart"])
            self.assertFalse(d["supported"])

    def test_status_combines_app_and_engine_elevation(self):
        with (
            patch.object(run_app, "_PLATFORM", "win32"),
            patch.object(run_app, "_app_process_elevated", return_value=True),
            patch.object(run_app, "get_engine_elevation", return_value=False),
        ):
            st = run_app.get_engine_elevation_status()
        self.assertTrue(st["offer_restart"])
        self.assertTrue(st["app_elevated"])
        self.assertIs(st["engine_elevated"], False)

    def test_status_follows_module_platform_not_sys_platform(self):
        self.assertEqual(run_app._PLATFORM, sys.platform)
        with (
            patch.object(run_app, "_PLATFORM", "linux"),
            patch.object(run_app, "_app_process_elevated", return_value=True),
            patch.object(run_app, "get_engine_elevation", return_value=False),
        ):
            st = run_app.get_engine_elevation_status()
        self.assertFalse(st["supported"])
        self.assertFalse(st["offer_restart"])
        with patch.object(run_app, "_PLATFORM", "darwin"):
            self.assertFalse(run_app._app_process_elevated())


class TestRestartEngineElevated(unittest.TestCase):
    def test_refuses_when_app_not_elevated(self):
        with (
            patch.object(run_app, "_app_process_elevated", return_value=False),
            patch.object(run_app, "get_engine_elevation", return_value=False),
            patch.object(run_app, "restart_extra_server") as mock_restart,
        ):
            res = run_app.restart_engine_elevated()
        mock_restart.assert_not_called()
        self.assertFalse(res["restarted"])

    def test_restarts_and_reports_elevation(self):
        with (
            patch.object(run_app, "_PLATFORM", "win32"),
            patch.object(run_app, "_app_process_elevated", return_value=True),
            patch.object(run_app, "get_engine_elevation", return_value=True),
            patch.object(
                run_app, "restart_extra_server", return_value={"state": "online", "restarted": True}
            ) as mock_restart,
        ):
            res = run_app.restart_engine_elevated()
        mock_restart.assert_called_once()
        self.assertTrue(res["engine_elevated"])
        self.assertEqual(res["message"], "Engine restarted as Administrator.")

    def test_reports_when_engine_still_not_elevated(self):
        with (
            patch.object(run_app, "_PLATFORM", "win32"),
            patch.object(run_app, "_app_process_elevated", return_value=True),
            patch.object(run_app, "get_engine_elevation", return_value=False),
            patch.object(
                run_app, "restart_extra_server", return_value={"state": "online", "restarted": True}
            ),
        ):
            res = run_app.restart_engine_elevated()
        self.assertIs(res["engine_elevated"], False)
        self.assertIn("port 8000", res["message"])


class _FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class TestAppReadsEngineElevationWithToken(unittest.TestCase):
    """D13: the app reads the engine's elevation from the authenticated telemetry route.

    The identity proof (QA-111/112) is stubbed as passing here; tests/test_loopback_identity.py covers it.
    """

    def setUp(self):
        from extra.core import engine_identity

        patcher = patch.object(engine_identity, "verify_engine_identity", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_reads_is_elevated_from_authenticated_telemetry(self):
        seen = []

        def _fake_urlopen(req, timeout=None):
            seen.append(req)
            return _FakeResponse({"status": "online", "is_elevated": False})

        with patch.object(run_app.urllib.request, "urlopen", _fake_urlopen):
            self.assertIs(run_app.get_engine_elevation(), False)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].full_url, "http://127.0.0.1:8000/api/telemetry")
        self.assertEqual(seen[0].get_header("Authorization"), f"Bearer {run_app.EXTRA_LOOPBACK_TOKEN}")

    def test_rejected_token_or_missing_field_is_unknown(self):
        import urllib.error

        def _reject(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", hdrs=None, fp=None)

        with patch.object(run_app.urllib.request, "urlopen", _reject):
            self.assertIsNone(run_app.get_engine_elevation())
        with patch.object(
            run_app.urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse({"status": "online"})
        ):
            self.assertIsNone(run_app.get_engine_elevation())

    def test_unknown_engine_elevation_never_prompts(self):
        with (
            patch.object(run_app, "_PLATFORM", "win32"),
            patch.object(run_app, "_app_process_elevated", return_value=True),
            patch.object(run_app.urllib.request, "urlopen", side_effect=OSError("connection refused")),
        ):
            st = run_app.get_engine_elevation_status()
        self.assertIsNone(st["engine_elevated"])
        self.assertFalse(st["offer_restart"])


class TestEngineHealthReportsElevation(unittest.TestCase):
    def test_health_omits_is_elevated(self):
        """D13: the public /health route no longer discloses the engine's elevation."""
        import asyncio

        from extra.mcp import server as mcp_server

        resp = asyncio.run(mcp_server._health_endpoint(SimpleNamespace(query_params={})))
        body = json.loads(resp.body)
        self.assertEqual(body["status"], "healthy")
        self.assertNotIn("is_elevated", body)

    def test_authenticated_telemetry_reports_is_elevated(self):
        import tempfile

        from starlette.testclient import TestClient

        from extra.mcp import server as mcp_server

        self.assertIn("/health", mcp_server._PUBLIC_SSE_PATHS)
        self.assertNotIn("/api/telemetry", mcp_server._PUBLIC_SSE_PATHS)
        token = "t" * 40
        host = {"Host": "127.0.0.1:8000"}
        with tempfile.TemporaryDirectory() as tmpdir, patch.object(Path, "home", return_value=Path(tmpdir)):
            client = TestClient(
                mcp_server.BearerAuthASGIMiddleware(mcp_server.create_unified_mcp_app(), token=token)
            )
            health = client.get("/health", headers=host)
            self.assertEqual(health.status_code, 200)
            self.assertNotIn("is_elevated", health.json())
            self.assertEqual(client.get("/api/telemetry", headers=host).status_code, 401)
            for elevated in (True, False):
                with patch.object(mcp_server, "_engine_process_elevated", return_value=elevated):
                    resp = client.get("/api/telemetry", headers={**host, "Authorization": f"Bearer {token}"})
                self.assertEqual(resp.status_code, 200)
                self.assertIs(resp.json()["is_elevated"], elevated)

    def test_engine_elevation_helper_follows_token_check(self):
        from extra.mcp import server as mcp_server

        if sys.platform != "win32":
            self.assertFalse(mcp_server._engine_process_elevated())
            return
        with patch("extra.core.platform.windows.uipi.is_current_process_elevated", return_value=True):
            self.assertTrue(mcp_server._engine_process_elevated())
        with patch("extra.core.platform.windows.uipi.is_current_process_elevated", return_value=False):
            self.assertFalse(mcp_server._engine_process_elevated())


if __name__ == "__main__":
    unittest.main()
