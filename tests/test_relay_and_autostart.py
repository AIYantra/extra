"""
Tests for Extra Background Relay Manager and Windows Autostart Registry Configuration.
"""

import sys
import unittest
from unittest.mock import MagicMock, patch

from extra.relay.manager import RelayManager

if sys.platform == "win32":
    try:
        from extra.core.platform.windows import autostart
    except ImportError:
        autostart = None
else:
    autostart = None


class TestRelayManager(unittest.TestCase):
    def setUp(self):
        # Reset the singleton for isolation
        RelayManager._instance = None

    def test_singleton_instance(self):
        """RelayManager.get_instance() must return identical singleton."""
        mgr1 = RelayManager.get_instance()
        mgr2 = RelayManager.get_instance()
        self.assertIs(mgr1, mgr2)

    def test_initial_status(self):
        """Initial state should be stopped/offline without error."""
        mgr = RelayManager.get_instance()
        status = mgr.get_status()
        self.assertFalse(status["running"])
        self.assertFalse(status["connected"])
        self.assertIn(status["status"], ("stopped", "disabled"))

    def test_local_mode_guard(self):
        """Starting relay without a token or with empty token should gracefully reject."""
        mgr = RelayManager.get_instance()
        success = mgr.start(token="")
        self.assertFalse(success)
        status = mgr.get_status()
        self.assertFalse(status["running"])

    @patch("threading.Thread")
    def test_start_and_stop_lifecycle(self, mock_thread_cls):
        """Starting relay with valid token launches background thread and updates state."""
        mock_thread = MagicMock()
        mock_thread_cls.return_value = mock_thread

        mgr = RelayManager.get_instance()
        success = mgr.start(token="ext_test_valid_relay_token_123")
        self.assertTrue(success)
        self.assertTrue(mgr.is_running())
        self.assertEqual(mgr._status, "connecting")

        # Stop relay gracefully
        stopped = mgr.stop()
        self.assertTrue(stopped)
        self.assertFalse(mgr.is_running())
        self.assertEqual(mgr._status, "stopped")

    def test_ping_disconnected(self):
        """Ping reports connected=False when relay loop is stopped."""
        mgr = RelayManager.get_instance()
        mgr.stop()
        res = mgr.ping()
        self.assertIn("ok", res)
        self.assertFalse(res["connected"])

    def test_stopping_state_blocks_overlapping_worker_until_inert_executor_exits(self):
        """A02: Holding an inert executor past join timeout keeps status='stopping' and blocks overlapping start."""
        import asyncio
        import threading
        import time

        started_evt = threading.Event()
        release_evt = threading.Event()

        async def _inert_loop(**kwargs):
            cb = kwargs.get("on_state_change")
            if cb:
                cb("connected", None)
            started_evt.set()
            # Simulate an inert blocking operation ignoring stop_event & loop cancellation
            while not release_evt.is_set():
                time.sleep(0.02)
            await asyncio.sleep(0)

        mgr = RelayManager()
        mgr._join_timeout = 0.08
        with patch("extra.relay.manager.run_relay_loop", side_effect=_inert_loop):
            self.assertTrue(mgr.start(token="extra_rel_inert_a02_token"))
            self.assertTrue(started_evt.wait(timeout=2.0))

            # stop() times out on inert executor -> stopping state visible, still running
            stopped = mgr.stop(timeout=0.05)
            self.assertFalse(stopped)
            st = mgr.get_status()
            self.assertEqual(st["status"], "stopping")
            self.assertTrue(st["stopping"])
            self.assertTrue(st["running"])

            # Overlapping worker must NOT start while previous worker is stopping
            self.assertFalse(mgr.start(token="extra_rel_overlapping_token"))
            self.assertEqual(mgr.get_status()["status"], "stopping")

            # Release inert executor -> transitions cleanly to stopped
            release_evt.set()
            deadline = time.time() + 2.0
            while time.time() < deadline and mgr.get_status()["running"]:
                time.sleep(0.02)
            final_st = mgr.get_status()
            self.assertFalse(final_st["running"])
            self.assertEqual(final_st["status"], "stopped")

            # Starting again with a new token after stop completes applies the new token cleanly
            release_evt.clear()
            started_evt.clear()
            seen_tokens = []

            async def _capture_loop(**kwargs):
                seen_tokens.append(kwargs.get("token"))
                release_evt.set()
                await asyncio.sleep(0)

            with patch("extra.relay.manager.run_relay_loop", side_effect=_capture_loop):
                self.assertTrue(mgr.start(token="extra_rel_fresh_token_after_stop"))
                self.assertTrue(release_evt.wait(timeout=2.0))
                mgr.stop(timeout=1.0)
            self.assertEqual(seen_tokens, ["extra_rel_fresh_token_after_stop"])

    def test_offline_persistence_failure_propagated_and_survives_restart_once_retried(self):
        """A03: Failed config save stops current session, returns HTTP 500 persisted=False, and stays offline after retry."""
        import json
        import tempfile
        from pathlib import Path

        from starlette.testclient import TestClient

        import extra.mcp.server as mcp_server
        import extra.relay.manager as relay_manager_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir)
            cfg_path = fake_home / ".extra" / "config.json"
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(
                json.dumps({"relay_token": "extra_rel_persist_a03", "is_local_mode": False}),
                encoding="utf-8",
            )

            mgr = RelayManager()
            with (
                patch.object(Path, "home", return_value=fake_home),
                patch.object(relay_manager_mod, "_MANAGER_INSTANCE", mgr),
            ):
                client = TestClient(mcp_server.server.streamable_http_app())
                with patch(
                    "extra.relay.manager.save_extra_config", side_effect=PermissionError("disk read-only")
                ):
                    resp = client.post("/api/relay/stop")
                self.assertEqual(resp.status_code, 500)
                body = resp.json()
                self.assertFalse(body["success"])
                self.assertTrue(body["session_stopped"])
                self.assertFalse(body["persisted"])
                self.assertEqual(body["status"]["status"], "disabled")
                self.assertFalse(body["status"]["running"])

                # Disk preference remained false because save failed
                self.assertFalse(json.loads(cfg_path.read_text(encoding="utf-8"))["is_local_mode"])

                # Retry succeeds and persists is_local_mode=True
                retry_resp = client.post("/api/relay/stop")
                self.assertEqual(retry_resp.status_code, 200)
                retry_body = retry_resp.json()
                self.assertTrue(retry_body["success"])
                self.assertTrue(retry_body["persisted"])
                self.assertTrue(json.loads(cfg_path.read_text(encoding="utf-8"))["is_local_mode"])

                # Simulate client restart with fresh RelayManager -> remains offline
                restarted = RelayManager()
                started = restarted.auto_start_if_configured()
                self.assertFalse(started)
                self.assertEqual(restarted.get_status()["status"], "disabled")
                self.assertFalse(restarted.get_status()["running"])

    def test_cmd_connect_explicit_key_clears_local_mode_and_persists_token(self):
        """`extra connect --key ...` must persist relay_token and clear prior is_local_mode=True."""
        import argparse
        import json
        import tempfile
        from pathlib import Path

        import extra.cli as extra_cli

        with tempfile.TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir)
            cfg_path = fake_home / ".extra" / "config.json"
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(
                json.dumps({"relay_token": "old_key", "is_local_mode": True}),
                encoding="utf-8",
            )

            args = argparse.Namespace(
                elevate=False,
                qr=False,
                token="extra_rel_new_cli_key_999",
                hub=None,
                name="TestPC",
            )
            with (
                patch.object(Path, "home", return_value=fake_home),
                patch("extra.relay.start_relay") as mock_start,
            ):
                rc = extra_cli.cmd_connect(args)

            self.assertEqual(rc, 0)
            mock_start.assert_called_once()
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["relay_token"], "extra_rel_new_cli_key_999")
            self.assertFalse(saved["is_local_mode"])

            # Verify whitespace-padded token is trimmed and EXTRA-PRO- license key does not overwrite relay_token
            args_padded = argparse.Namespace(
                elevate=False,
                qr=False,
                token="  EXTRA-PRO-LIC-123  ",
                hub=None,
                name="TestPC",
            )
            with (
                patch.object(Path, "home", return_value=fake_home),
                patch("extra.relay.start_relay") as mock_start_lic,
            ):
                rc_lic = extra_cli.cmd_connect(args_padded)
            self.assertEqual(rc_lic, 0)
            self.assertEqual(mock_start_lic.call_args.kwargs["token"], "EXTRA-PRO-LIC-123")
            saved_after = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_after["relay_token"], "extra_rel_new_cli_key_999")
            self.assertFalse(saved_after["is_local_mode"])


@unittest.skipUnless(sys.platform == "win32", "Windows autostart tests require Windows")
class TestWindowsAutostart(unittest.TestCase):
    def test_resolve_command(self):
        """Command resolution should return a non-empty string."""
        cmd = autostart._resolve_executable_command()
        self.assertIsInstance(cmd, str)
        self.assertTrue(len(cmd) > 0)

    def test_autostart_info_structure(self):
        """get_autostart_info returns required diagnostic keys."""
        info = autostart.get_autostart_info()
        self.assertIn("supported", info)
        self.assertIn("enabled", info)
        if sys.platform == "win32":
            self.assertTrue(info["supported"])
            self.assertIn("registry_key", info)


class TestUpdatePipeline(unittest.TestCase):
    def test_update_status_structure(self):
        """Verifies run_app get_update_status contract."""
        import importlib.util
        from pathlib import Path

        run_app_path = Path(__file__).resolve().parent.parent / "app" / "run_app.py"
        spec = importlib.util.spec_from_file_location("extra_run_app", run_app_path)
        app_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(app_mod)

        status = app_mod.get_update_status()
        self.assertIsInstance(status, dict)
        self.assertIn("state", status)
        self.assertIn("progress_percent", status)
        self.assertIn("status_text", status)
        self.assertIn("target_version", status)

    def test_update_status_clamping(self):
        """_set_update_status clamps progress percentage between 0 and 100."""
        import importlib.util
        from pathlib import Path

        run_app_path = Path(__file__).resolve().parent.parent / "app" / "run_app.py"
        spec = importlib.util.spec_from_file_location("extra_run_app", run_app_path)
        app_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(app_mod)

        app_mod._set_update_status("downloading", 150, "Testing over 100%")
        st = app_mod.get_update_status()
        self.assertEqual(st["progress_percent"], 100)
        self.assertEqual(st["state"], "downloading")

        app_mod._set_update_status("idle", -20, "Testing negative")
        st = app_mod.get_update_status()
        self.assertEqual(st["progress_percent"], 0)
        self.assertEqual(st["state"], "idle")

    def test_encode_relay_screenshot_jpeg_downscales_and_preserves_resolution(self):
        import io
        import tempfile
        from pathlib import Path

        from PIL import Image

        from extra.relay.client import _encode_relay_screenshot_jpeg

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1080p stays 1:1 native for accurate remote click coordinates
            src_1080 = Path(tmpdir) / "screen_1080.png"
            Image.new("RGBA", (1920, 1080), (20, 40, 80, 255)).save(src_1080, format="PNG")
            jpg_1080, w_1080, h_1080 = _encode_relay_screenshot_jpeg(str(src_1080))
            self.assertEqual((w_1080, h_1080), (1920, 1080))
            with Image.open(io.BytesIO(jpg_1080)) as enc_1080:
                self.assertEqual(enc_1080.format, "JPEG")
                self.assertEqual(enc_1080.size, (1920, 1080))

            # >1920px (1440p/4K) downscales to <=1920px while preserving physical dims
            src_1440 = Path(tmpdir) / "screen_1440.png"
            Image.new("RGBA", (2560, 1440), (20, 40, 80, 255)).save(src_1440, format="PNG")
            jpg_1440, orig_w, orig_h = _encode_relay_screenshot_jpeg(str(src_1440))
            self.assertEqual((orig_w, orig_h), (2560, 1440))
            with Image.open(io.BytesIO(jpg_1440)) as encoded:
                self.assertEqual(encoded.format, "JPEG")
                self.assertLessEqual(max(encoded.size), 1920)
                self.assertEqual(encoded.size, (1920, 1080))


if __name__ == "__main__":
    unittest.main()
