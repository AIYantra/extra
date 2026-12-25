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


def _run_loop_with_rejection(status_code, body, with_code=False):
    """Runs the relay loop once against a handshake rejected with `status_code`/`body`.

    Returns (states, printed_text). The loop stops at the first 'reconnecting' state.
    With `with_code`, the state callback takes three arguments and `states` holds
    `(state, error, code)` tuples; otherwise it is a 2-argument callback.
    """
    import asyncio
    import contextlib
    import io
    import tempfile
    import threading
    from pathlib import Path

    from websockets.datastructures import Headers
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response

    from extra.relay import client as relay_client

    stop_event = threading.Event()
    states = []

    def _on_state_two_args(state, err):
        states.append((state, err))
        if state == "reconnecting":
            stop_event.set()

    def _on_state_with_code(state, err, code):
        states.append((state, err, code))
        if state == "reconnecting":
            stop_event.set()

    _on_state = _on_state_with_code if with_code else _on_state_two_args

    def _reject(*_args, **_kwargs):
        raise InvalidStatus(Response(status_code, "Forbidden", Headers(), body))

    out = io.StringIO()
    with tempfile.TemporaryDirectory() as tmpdir:
        fake_home = Path(tmpdir)
        with (
            patch.object(Path, "home", return_value=fake_home),
            patch("websockets.connect", side_effect=_reject),
            contextlib.redirect_stdout(out),
        ):
            asyncio.run(
                relay_client._run_relay_loop_inner(
                    token="extra_rel_test_reject_token",
                    device_id="dev_test_reject",
                    device_name="Test PC",
                    reconnect_delay=0.01,
                    on_state_change=_on_state,
                    stop_event=stop_event,
                    dedup_cache_path=fake_home / "dedup.json",
                )
            )
    return states, out.getvalue()


class TestRelayRejectReasons(unittest.TestCase):
    """T-7: hub `$connect` reject bodies carry a `[code]`; the client shows a specific next step."""

    CASES = [
        (
            401,
            b"[auth_required] Unauthorized: Workstation link key or account token is required.",
            "auth_required",
        ),
        (403, b"[invalid_key] Forbidden: Invalid or unrecognized workstation token.", "invalid_key"),
        (
            403,
            b"[account_inactive] Forbidden: This Extra account is not active. Sign in at https://extra.yantraos.com/dashboard.",
            "account_inactive",
        ),
        (
            403,
            b"[fleet_full] Forbidden: Fleet limit reached (1/1 machines paired). Unpair an unused workstation at https://extra.yantraos.com/dashboard.",
            "fleet_full",
        ),
    ]

    def test_each_code_prints_specific_message_and_reports_code(self):
        from extra.relay.client import RELAY_REJECT_MESSAGES

        for status_code, body, code in self.CASES:
            with self.subTest(code=code):
                states, printed = _run_loop_with_rejection(status_code, body)
                reconnecting = [err for st, err in states if st == "reconnecting"]
                self.assertEqual(len(reconnecting), 1)
                self.assertEqual(reconnecting[0], f"{code}: {RELAY_REJECT_MESSAGES[code]}")
                self.assertIn(RELAY_REJECT_MESSAGES[code], printed)
                self.assertIn(f"HTTP {status_code}", printed)
                self.assertNotIn("invalid key or fleet limit reached", printed)

    def test_specific_next_steps(self):
        from extra.relay.client import RELAY_REJECT_MESSAGES

        self.assertIn("extra key", RELAY_REJECT_MESSAGES["invalid_key"])
        self.assertIn("https://extra.yantraos.com/dashboard", RELAY_REJECT_MESSAGES["fleet_full"])
        self.assertIn("https://extra.yantraos.com/dashboard", RELAY_REJECT_MESSAGES["account_inactive"])
        self.assertIn("extra connect --key", RELAY_REJECT_MESSAGES["auth_required"])

    def test_body_without_code_shows_raw_body(self):
        states, printed = _run_loop_with_rejection(
            403, b"Forbidden: Invalid or unrecognized workstation token."
        )
        reconnecting = [err for st, err in states if st == "reconnecting"]
        self.assertEqual(reconnecting, ["Forbidden: Invalid or unrecognized workstation token."])
        self.assertIn("Forbidden: Invalid or unrecognized workstation token.", printed)

    def test_unknown_code_and_empty_body_fall_back(self):
        from extra.relay.client import describe_relay_rejection

        self.assertEqual(
            describe_relay_rejection(403, b"[brand_new_code] Forbidden: something else"),
            (None, "[brand_new_code] Forbidden: something else"),
        )
        self.assertEqual(describe_relay_rejection(502, b""), (None, "HTTP 502"))

    def test_manager_exposes_last_error_code(self):
        from extra.relay.client import RELAY_REJECT_MESSAGES

        mgr = RelayManager()
        self.assertIn("last_error_code", mgr.get_status())
        self.assertIsNone(mgr.get_status()["last_error_code"])

        # The relay loop passes the reason code as its own argument.
        mgr._state_callback(
            "reconnecting", f"fleet_full: {RELAY_REJECT_MESSAGES['fleet_full']}", "fleet_full"
        )
        st = mgr.get_status()
        self.assertEqual(st["last_error_code"], "fleet_full")
        self.assertEqual(st["last_error"], f"fleet_full: {RELAY_REJECT_MESSAGES['fleet_full']}")

        # A plain connection error carries no code.
        mgr._state_callback("reconnecting", "Forbidden: raw hub text")
        self.assertIsNone(mgr.get_status()["last_error_code"])

        # Error text that only looks like "<code>: ..." is never parsed into a code,
        # and codes the client doesn't know are dropped.
        mgr._state_callback("reconnecting", "invalid_key: raw hub text, not a reason code")
        self.assertIsNone(mgr.get_status()["last_error_code"])
        mgr._state_callback("reconnecting", "[brand_new_code] something else", "brand_new_code")
        self.assertIsNone(mgr.get_status()["last_error_code"])

        mgr._state_callback(
            "reconnecting", f"invalid_key: {RELAY_REJECT_MESSAGES['invalid_key']}", "invalid_key"
        )
        self.assertEqual(mgr.get_status()["last_error_code"], "invalid_key")
        mgr._state_callback("connected", None)
        st = mgr.get_status()
        self.assertIsNone(st["last_error_code"])
        self.assertIsNone(st["last_error"])

    def test_reject_code_kept_while_connecting_and_cleared_on_stop_disable_start(self):
        """D10: the reject code survives 'connecting' retries; stopped, disabled, stop() and start() clear it."""
        from extra.relay.client import RELAY_REJECT_MESSAGES

        fleet_err = f"fleet_full: {RELAY_REJECT_MESSAGES['fleet_full']}"
        mgr = RelayManager()

        mgr._state_callback("reconnecting", fleet_err, "fleet_full")
        mgr._state_callback("connecting", None)
        self.assertEqual(mgr._status, "connecting")
        st = mgr.get_status()
        self.assertEqual(st["last_error_code"], "fleet_full")
        self.assertEqual(st["last_error"], fleet_err)

        mgr._state_callback("stopped", None)
        st = mgr.get_status()
        self.assertEqual(st["status"], "stopped")
        self.assertIsNone(st["last_error_code"])
        self.assertIsNone(st["last_error"])

        mgr._state_callback("reconnecting", fleet_err, "fleet_full")
        mgr._state_callback("disabled", None)
        st = mgr.get_status()
        self.assertEqual(st["status"], "disabled")
        self.assertIsNone(st["last_error_code"])
        self.assertIsNone(st["last_error"])

        mgr._state_callback("reconnecting", fleet_err, "fleet_full")
        self.assertTrue(mgr.stop())
        st = mgr.get_status()
        self.assertIsNone(st["last_error_code"])
        self.assertIsNone(st["last_error"])

        mgr._state_callback("reconnecting", fleet_err, "fleet_full")
        with patch("threading.Thread") as mock_thread_cls:
            mock_thread_cls.return_value = MagicMock()
            self.assertTrue(mgr.start(token="extra_rel_d10_restart_token"))
        self.assertEqual(mgr._status, "connecting")
        st = mgr.get_status()
        self.assertIsNone(st["last_error_code"])
        self.assertIsNone(st["last_error"])
        mgr.stop()

    def test_long_ansi_body_is_bounded_and_clean(self):
        """D9: a 10 KB reject body with terminal escapes is shown sanitized and capped."""
        from extra.relay.client import RELAY_REJECT_TEXT_MAX_CHARS, describe_relay_rejection

        unit = "\x1b[31mDenied\x1b[0m \x1b]0;spoofed title\x07line\r\nbreak\x00\x07\u202e "
        noisy = (unit * 200).encode("utf-8")
        self.assertGreater(len(noisy), 10_000)

        code, text = describe_relay_rejection(403, noisy)
        self.assertIsNone(code)
        self.assertEqual(RELAY_REJECT_TEXT_MAX_CHARS, 300)
        self.assertLessEqual(len(text), RELAY_REJECT_TEXT_MAX_CHARS)
        self.assertTrue(text.startswith("Denied line break Denied line break"), text[:60])
        self.assertTrue(text.endswith("..."))
        self.assertTrue(all(ch.isprintable() for ch in text), repr(text))
        self.assertNotIn("spoofed title", text)
        self.assertNotIn("[31m", text)

        states, printed = _run_loop_with_rejection(403, noisy)
        reconnecting = [err for st, err in states if st == "reconnecting"]
        self.assertEqual(reconnecting, [text])
        for marker in ("\x1b", "\x07", "\x00", "\u202e", "spoofed title"):
            self.assertNotIn(marker, printed)

    def test_three_argument_callback_receives_reason_code(self):
        """D9: the reason code reaches a (state, error, code) callback as its own value."""
        from extra.relay.client import RELAY_REJECT_MESSAGES

        states, _printed = _run_loop_with_rejection(
            403, b"[fleet_full] Forbidden: Fleet limit reached (1/1 machines paired).", with_code=True
        )
        reconnecting = [(err, code) for st, err, code in states if st == "reconnecting"]
        self.assertEqual(reconnecting, [(f"fleet_full: {RELAY_REJECT_MESSAGES['fleet_full']}", "fleet_full")])
        self.assertIn("connecting", [st for st, _err, _code in states])
        self.assertTrue(all(code is None for st, _err, code in states if st != "reconnecting"))

        # A raw body that only looks like "<code>: ..." carries no code.
        states, _printed = _run_loop_with_rejection(403, b"invalid_key: not a bracketed code", with_code=True)
        reconnecting = [(err, code) for st, err, code in states if st == "reconnecting"]
        self.assertEqual(reconnecting, [("invalid_key: not a bracketed code", None)])

    def test_manager_worker_callback_receives_reason_code(self):
        """D9: RelayManager's worker callback takes the code the relay loop passes."""
        import asyncio
        import threading

        from extra.relay.client import RELAY_REJECT_MESSAGES, _adapt_state_callback

        rejected = threading.Event()

        async def _rejecting_loop(**kwargs):
            # The real loop adapts on_state_change the same way before calling it.
            emit = _adapt_state_callback(kwargs.get("on_state_change"))
            emit("connecting", None)
            emit("reconnecting", f"fleet_full: {RELAY_REJECT_MESSAGES['fleet_full']}", "fleet_full")
            rejected.set()
            stop_evt = kwargs.get("stop_event")
            while not stop_evt.is_set():
                await asyncio.sleep(0.02)

        mgr = RelayManager()
        with patch("extra.relay.manager.run_relay_loop", side_effect=_rejecting_loop):
            self.assertTrue(mgr.start(token="extra_rel_d9_manager_token"))
            self.assertTrue(rejected.wait(timeout=2.0))
            st = mgr.get_status()
            self.assertEqual(st["status"], "reconnecting")
            self.assertEqual(st["last_error_code"], "fleet_full")
            self.assertTrue(mgr.stop(timeout=2.0))
        self.assertIsNone(mgr.get_status()["last_error_code"])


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
