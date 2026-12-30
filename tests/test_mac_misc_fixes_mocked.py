"""Misc macOS QA fixes verified without a Mac: snap geometry, capture guard, pruning, fail-safe, fs delete."""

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
    def test_locked_session_raises_structured_error(self):
        from extra.core.platform.base import NoInteractiveDesktopError

        fake_cg = MagicMock()
        fake_cg.CGSessionCopyCurrentDictionary.return_value = {"CGSSessionScreenIsLocked": True}
        with patch.object(cap, "CG", fake_cg):
            engine = cap.ScreenCaptureEngine(prefer_sck=False)
            with self.assertRaises(NoInteractiveDesktopError) as ctx:
                engine.capture()
        self.assertEqual(ctx.exception.reason, "macos_locked_or_asleep")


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

    def test_cursor_in_corner_cancels(self):
        from extra.mcp import server

        with patch("extra.core.geometry.get_cursor_position", return_value=(0, 0)):
            self.assertTrue(server._engine_cancel_requested())
        with patch("extra.core.geometry.get_cursor_position", return_value=(10, 10)):
            self.assertFalse(server._engine_cancel_requested())


class FsDeleteHonesty(unittest.TestCase):
    def test_nothing_deleted_is_reported_explicitly(self):
        from extra.fastpath import fs

        with tempfile.TemporaryDirectory() as d:
            res = fs.execute_fs_batch(operation="delete", base_dir=d, deletes=["missing.txt"])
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
