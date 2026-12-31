"""Misc macOS QA fixes verified without a Mac: snap geometry, capture guard, pruning, fail-safe, fs delete."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from extra.core.platform.macos import capture as cap
from extra.core.platform.macos import focus as mf


class SnapGeometry(unittest.TestCase):
    AREA = (0, 25, 1440, 875)

    def test_halves_and_thirds_tile_the_work_area(self):
        left = mf.compute_snap_rect("left", self.AREA)
        right = mf.compute_snap_rect("right", self.AREA)
        self.assertEqual(left[0] + left[2], right[0])
        self.assertEqual(right[0] + right[2], self.AREA[2])
        t = [mf.compute_snap_rect(p, self.AREA) for p in ("third_left", "third_center", "third_right")]
        self.assertEqual(t[0][0] + t[0][2], t[1][0])
        self.assertEqual(t[1][0] + t[1][2], t[2][0])
        self.assertEqual(t[2][0] + t[2][2], self.AREA[2])

    def test_unknown_position_is_none(self):
        self.assertIsNone(mf.compute_snap_rect("bogus", self.AREA))

    def test_snap_layout_reports_missing_window(self):
        with (
            patch.object(mf, "find_window_by_title", return_value=None),
            patch.object(mf, "list_windows", return_value=[]),
        ):
            res = mf.snap_layout("side_by_side", left_window="Nope", right_window="Nada")
        self.assertFalse(res["success"])
        self.assertIn("Nope", res["error"])


class CaptureGuard(unittest.TestCase):
    def _engine(self, locked):
        fake_cg = MagicMock()
        fake_cg.CGSessionCopyCurrentDictionary.return_value = {"CGSSessionScreenIsLocked": locked}
        fake_cg.CGDisplayIsAsleep.return_value = False
        return fake_cg, cap.ScreenCaptureEngine(prefer_sck=True)

    def test_locked_and_quartz_failing_raises_structured_error(self):
        from extra.core.platform.base import NoInteractiveDesktopError

        fake_cg, engine = self._engine(locked=True)
        with (
            patch.object(cap, "CG", fake_cg),
            patch.object(engine, "_capture_screencapturekit") as sck,
            patch.object(engine, "_capture_quartz", side_effect=RuntimeError("no image")),
        ):
            with self.assertRaises(NoInteractiveDesktopError) as ctx:
                engine.capture()
        sck.assert_not_called()  # the slow SCK path is skipped while locked/asleep
        self.assertEqual(ctx.exception.reason, "macos_locked_or_asleep")

    def test_reported_asleep_but_quartz_works_still_captures(self):
        from PIL import Image

        fake_cg, engine = self._engine(locked=True)
        img = Image.new("RGB", (4, 3))
        with (
            patch.object(cap, "CG", fake_cg),
            patch.object(engine, "_capture_screencapturekit") as sck,
            patch.object(engine, "_capture_quartz", return_value=img),
        ):
            res = engine.capture()
        sck.assert_not_called()
        self.assertEqual((res.width, res.height), (4, 3))

    def test_unlocked_quartz_error_is_not_masked(self):
        fake_cg, engine = self._engine(locked=False)
        with (
            patch.object(cap, "CG", fake_cg),
            patch.object(engine, "_capture_screencapturekit", return_value=None),
            patch.object(engine, "_capture_quartz", side_effect=RuntimeError("boom")),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                engine.capture()
        self.assertEqual(str(ctx.exception), "boom")

    def test_mocked_or_unknown_quartz_values_are_not_treated_as_locked(self):
        fake_cg = MagicMock()  # every attribute returns a MagicMock, like a fully mocked CG module
        with patch.object(cap, "CG", fake_cg):
            self.assertFalse(cap._session_locked_or_display_asleep())
        fake_cg.CGSessionCopyCurrentDictionary.return_value = {"CGSSessionScreenIsLocked": 1}
        with patch.object(cap, "CG", fake_cg):
            self.assertTrue(cap._session_locked_or_display_asleep())


class ServerHelpers(unittest.TestCase):
    def test_prune_keeps_newest(self):
        from extra.mcp.server import _prune_screenshot_dir

        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            for i in range(6):
                f = p / f"screenshot_{i}.png"
                f.write_bytes(b"x")
                import os

                os.utime(f, (1000 + i, 1000 + i))
            _prune_screenshot_dir(p, keep=3)
            left = sorted(x.name for x in p.glob("*.png"))
            self.assertLessEqual(len(left), 2)
            self.assertIn("screenshot_5.png", left)

    def _failsafe(self, server, samples):
        """Runs the fail-safe over (time, cursor_pos) samples; returns the trip result per sample."""
        server._failsafe_state.update(last_poll=0.0, corner_since=None, tripped=False)
        out = []
        for ts, pos in samples:
            with (
                patch.object(server.time, "monotonic", return_value=ts),
                patch("extra.core.geometry.get_cursor_position", return_value=pos),
                patch.dict(os.environ, {"EXTRA_DISABLE_CORNER_FAILSAFE": ""}),
            ):
                out.append(server._corner_failsafe_tripped())
        return out

    def test_corner_must_be_held_before_cancelling(self):
        from extra.mcp import server

        # A pass through (0,0) (e.g. an engine drag) does not trip; holding it for 300 ms does.
        self.assertEqual(self._failsafe(server, [(10.0, (0, 0)), (10.15, (50, 50))]), [False, False])
        self.assertEqual(
            self._failsafe(server, [(20.0, (0, 0)), (20.15, (0, 0)), (20.4, (0, 0))]), [False, False, True]
        )

    def test_poll_is_rate_limited(self):
        from extra.mcp import server

        calls = []
        server._failsafe_state.update(last_poll=0.0, corner_since=None, tripped=False)
        with (
            patch.object(server.time, "monotonic", side_effect=[5.0, 5.01, 5.02]),
            patch("extra.core.geometry.get_cursor_position", side_effect=lambda: calls.append(1) or (3, 3)),
        ):
            for _ in range(3):
                server._corner_failsafe_tripped()
        self.assertEqual(len(calls), 1)

    def test_failsafe_can_be_disabled(self):
        from extra.mcp import server

        server._failsafe_state.update(last_poll=0.0, corner_since=None, tripped=True)
        with patch.dict(os.environ, {"EXTRA_DISABLE_CORNER_FAILSAFE": "1"}):
            self.assertFalse(server._corner_failsafe_tripped())


class FsDeleteHonesty(unittest.TestCase):
    def test_nothing_deleted_is_reported_explicitly(self):
        from extra.fastpath import fs

        with tempfile.TemporaryDirectory() as d:
            res = fs.execute_fs_batch(operation="delete", base_dir=d, deletes=["missing.txt"])
        self.assertFalse(res["success"])
        self.assertEqual(res["deleted_count"], 0)
        self.assertEqual(res["failed_count"], 1)

    def test_real_delete_succeeds(self):
        from extra.fastpath import fs

        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.txt").write_text("x", encoding="utf-8")
            res = fs.execute_fs_batch(operation="delete", base_dir=d, deletes=["a.txt"])
        self.assertTrue(res["success"])
        self.assertEqual(res["deleted_count"], 1)


if __name__ == "__main__":
    unittest.main()
