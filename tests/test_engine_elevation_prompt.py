"""
CP-05: offer an elevated engine restart only when the app is elevated and the engine isn't.
"""

import importlib.util
import json
import sys
import unittest
from pathlib import Path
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
            patch.object(run_app.sys, "platform", "win32"),
            patch.object(run_app, "_app_process_elevated", return_value=True),
            patch.object(run_app, "get_engine_elevation", return_value=False),
        ):
            st = run_app.get_engine_elevation_status()
        self.assertTrue(st["offer_restart"])
        self.assertTrue(st["app_elevated"])
        self.assertIs(st["engine_elevated"], False)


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
            patch.object(run_app.sys, "platform", "win32"),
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
            patch.object(run_app.sys, "platform", "win32"),
            patch.object(run_app, "_app_process_elevated", return_value=True),
            patch.object(run_app, "get_engine_elevation", return_value=False),
            patch.object(
                run_app, "restart_extra_server", return_value={"state": "online", "restarted": True}
            ),
        ):
            res = run_app.restart_engine_elevated()
        self.assertIs(res["engine_elevated"], False)
        self.assertIn("port 8000", res["message"])


class TestEngineHealthReportsElevation(unittest.TestCase):
    def test_health_includes_is_elevated(self):
        import asyncio

        from extra.mcp import server as mcp_server

        resp = asyncio.run(mcp_server._health_endpoint(None))
        body = json.loads(resp.body)
        self.assertEqual(body["status"], "healthy")
        self.assertIsInstance(body["is_elevated"], bool)
        if sys.platform != "win32":
            self.assertFalse(body["is_elevated"])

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
