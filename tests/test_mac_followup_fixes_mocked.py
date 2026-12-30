"""Follow-up macOS fixes: Return/Tab keycodes, stale foreground detection, start-chime gating."""

import unittest
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

from extra.core.platform.base import WindowInfo
from extra.core.platform.macos import focus as mf
from extra.core.platform.macos import input_engine as ie


def _win(pid, title="w"):
    return WindowInfo(
        hwnd=pid,
        title=title,
        class_name="",
        process_id=pid,
        process_name=f"p{pid}",
        rect=(0, 0, 10, 10),
        is_visible=True,
        is_minimized=False,
    )


class SpecialKeys(unittest.TestCase):
    def test_newline_and_tab_use_real_keycodes_with_cleared_flags(self):
        cg = MagicMock()
        created, flags = [], []
        cg.CGEventCreateKeyboardEvent.side_effect = lambda s, vk, d: created.append((vk, d)) or MagicMock()
        cg.CGEventSetFlags.side_effect = lambda ev, f: flags.append(f)
        with patch.object(ie, "CG", cg), patch.object(ie, "_notify_indicator"):
            ie.instant_type("a\n\tb")
        self.assertIn((36, True), created)
        self.assertIn((36, False), created)
        self.assertIn((48, True), created)
        self.assertTrue(all(f == 0 for f in flags))
        # newline/tab never go through the Unicode path
        sent = [c.args[2] for c in cg.CGEventKeyboardSetUnicodeString.call_args_list]
        self.assertEqual(sent, ["a", "a", "b", "b"])


class ForegroundFreshness(unittest.TestCase):
    def _run(self, nsworkspace_pid, windows):
        ws = MagicMock()
        ws.sharedWorkspace.return_value.frontmostApplication.return_value = NS(
            processIdentifier=lambda: nsworkspace_pid, localizedName=lambda: "App"
        )
        with (
            patch.object(mf, "NSWorkspace", ws),
            patch.object(mf, "list_windows", return_value=windows),
            patch.object(mf, "_pump_runloop"),
        ):
            return mf.get_foreground_window()

    def test_stale_nsworkspace_defers_to_window_server_top_window(self):
        got = self._run(nsworkspace_pid=1, windows=[_win(2, "top"), _win(1, "old")])
        self.assertEqual(got.process_id, 2)

    def test_agreement_returns_matching_window(self):
        got = self._run(nsworkspace_pid=1, windows=[_win(1, "a"), _win(2, "b")])
        self.assertEqual(got.title, "a")

    def test_no_windows_returns_basic_info(self):
        got = self._run(nsworkspace_pid=5, windows=[])
        self.assertEqual(got.process_id, 5)


class StartChime(unittest.TestCase):
    def test_play_sound_false_keeps_start_silent(self):
        from extra.core.platform.macos import indicators as ind

        ctrl = ind.IndicatorController.__new__(ind.IndicatorController)
        ctrl.enabled = True
        ctrl.overlay = MagicMock()
        ctrl.audio = MagicMock()
        ctrl._ensure_overlay = lambda: None
        ctrl.task_indicate_status("active", "x", play_sound=False)
        ctrl.audio.play.assert_not_called()
        ctrl.task_indicate_status("active", "x", play_sound=True)
        ctrl.audio.play.assert_called_once_with("start")


if __name__ == "__main__":
    unittest.main()
