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


class ReviewFixes(unittest.TestCase):
    def test_crlf_types_a_single_return(self):
        cg = MagicMock()
        created = []
        cg.CGEventCreateKeyboardEvent.side_effect = lambda s, vk, d: created.append((vk, d)) or MagicMock()
        with patch.object(ie, "CG", cg), patch.object(ie, "_notify_indicator"):
            ie.instant_type("a\r\nb")
        self.assertEqual(sum(1 for vk, down in created if vk == 36 and down), 1)

    def test_unknown_hotkey_name_sends_nothing(self):
        cg = MagicMock()
        cg.kCGEventFlagMaskCommand = 1
        with patch.object(ie, "CG", cg), patch.object(ie, "_notify_indicator"):
            ie.send_hotkey(["cmd", "definitely-not-a-key"])
        cg.CGEventPost.assert_not_called()

    def test_modifiers_are_released_when_a_key_post_fails(self):
        cg = MagicMock()
        cg.kCGEventFlagMaskCommand = 0x100000
        cg.kCGEventFlagMaskShift = 0x20000
        cg.kCGEventFlagMaskAlternate = 0x80000
        cg.kCGEventFlagMaskControl = 0x40000
        events = []
        cg.CGEventCreateKeyboardEvent.side_effect = lambda s, vk, d: events.append((vk, d)) or MagicMock()
        calls = {"n": 0}

        def post(tap, ev):
            calls["n"] += 1
            if calls["n"] == 2:  # the non-modifier key-down
                raise RuntimeError("boom")

        cg.CGEventPost.side_effect = post
        with patch.object(ie, "CG", cg), patch.object(ie, "_notify_indicator"):
            with self.assertRaises(RuntimeError):
                ie.send_hotkey(["cmd", "v"])
        self.assertIn((55, False), events)  # Command released despite the error

    def test_app_without_windows_is_not_overridden(self):
        ws = MagicMock()
        ws.sharedWorkspace.return_value.frontmostApplication.return_value = NS(
            processIdentifier=lambda: 9, localizedName=lambda: "Finder"
        )
        with (
            patch.object(mf, "NSWorkspace", ws),
            patch.object(mf, "list_windows", return_value=[_win(2, "other")]),
            patch.object(mf, "_pump_runloop"),
        ):
            got = mf.get_foreground_window()
        self.assertEqual(got.process_id, 9)
        self.assertEqual(got.process_name, "Finder")

    def test_chromium_detection_uses_whole_words(self):
        from extra.core.platform.macos.shell import is_chromium_target

        for name in ("Google Chrome", "Brave Browser", "Microsoft Edge", "/Applications/Arc.app"):
            self.assertTrue(is_chromium_target(name), name)
        for name in ("Safari", "firefox", "Search", "Arcade", "Knowledge"):
            self.assertFalse(is_chromium_target(name), name)

    def test_ax_window_matching_prefers_title_then_frame_then_unambiguous(self):
        class Fake:
            @staticmethod
            def AXUIElementCopyAttributeValue(el, name, _n):
                return 0, el.get(name)

            @staticmethod
            def AXValueGetValue(v, _t, _o):
                return True, NS(x=v[0], y=v[1], width=v[0], height=v[1])

            kAXValueCGPointType = 1
            kAXValueCGSizeType = 2

        a = {"AXTitle": "", "AXPosition": (0, 0), "AXSize": (100, 100)}
        b = {"AXTitle": "", "AXPosition": (200, 50), "AXSize": (300, 400)}
        with patch.object(mf, "AX", Fake):
            titled = WindowInfo(1, "Doc", "", 1, "p", (0, 0, 1, 1), True, False)
            self.assertIsNone(mf._match_ax_window([a, b], titled))  # ambiguous, no match: refuse to guess
            by_frame = WindowInfo(1, "p", "", 1, "p", (200, 50, 500, 450), True, False)
            self.assertIs(mf._match_ax_window([a, b], by_frame), b)
            self.assertIs(mf._match_ax_window([b], titled), b)  # single window is unambiguous
            named = dict(a, AXTitle="Doc")
            self.assertIs(mf._match_ax_window([b, named], titled), named)

    def test_bundle_id_with_quotes_is_never_interpolated(self):
        ran = []
        app = MagicMock()
        app.bundleIdentifier.return_value = 'com.evil" & do shell script "x'
        nsra = MagicMock()
        nsra.runningApplicationWithProcessIdentifier_.return_value = app
        win = _win(7, "t")
        with (
            patch.object(mf, "get_window_info", return_value=win),
            patch.object(mf, "NSRunningApplication", nsra),
            patch.object(mf, "AX", None),
            patch.object(mf, "get_foreground_window", return_value=_win(1)),
            patch.object(mf.subprocess, "run", side_effect=lambda cmd, **k: ran.append(cmd)),
        ):
            mf.force_activate_window(7)
        scripts = [c[2] for c in ran]
        self.assertTrue(scripts)
        self.assertTrue(all("do shell script" not in s for s in scripts))


if __name__ == "__main__":
    unittest.main()
