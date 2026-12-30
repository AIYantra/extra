"""macOS input engine: modifier flags and UTF-16 typing (CoreGraphics mocked, runs on any OS)."""

import unittest
from unittest.mock import MagicMock, patch

from extra.core.platform.macos import input_engine as ie


def _fake_cg():
    cg = MagicMock()
    cg.kCGEventFlagMaskCommand = 0x100000
    cg.kCGEventFlagMaskShift = 0x20000
    cg.kCGEventFlagMaskAlternate = 0x80000
    cg.kCGEventFlagMaskControl = 0x40000
    cg.kCGHIDEventTap = 0

    # Each created event records (vk, down); flags/unicode are recorded on the object.
    def create(src, vk, down):
        ev = MagicMock()
        ev.vk, ev.down = vk, down
        return ev

    cg.CGEventCreateKeyboardEvent.side_effect = create
    return cg


class HotkeyFlags(unittest.TestCase):
    def test_cmd_v_stamps_command_flag_on_v(self):
        cg = _fake_cg()
        flags_for = {}
        cg.CGEventSetFlags.side_effect = lambda ev, f: flags_for.__setitem__((ev.vk, ev.down), f)
        with patch.object(ie, "CG", cg), patch.object(ie, "_notify_indicator"):
            ie.send_hotkey(["cmd", "v"])
        cmd = cg.kCGEventFlagMaskCommand
        self.assertEqual(flags_for[(9, True)], cmd)
        self.assertEqual(flags_for[(9, False)], cmd)
        self.assertEqual(flags_for[(55, True)], cmd)
        self.assertEqual(flags_for[(55, False)], 0)

    def test_windows_alias_maps_to_command(self):
        cg = _fake_cg()
        flags_for = {}
        cg.CGEventSetFlags.side_effect = lambda ev, f: flags_for.__setitem__((ev.vk, ev.down), f)
        with patch.object(ie, "CG", cg), patch.object(ie, "_notify_indicator"):
            ie.send_hotkey(["win", "a"])
        self.assertEqual(flags_for[(0, True)], cg.kCGEventFlagMaskCommand)

    def test_multiple_modifiers_combine(self):
        cg = _fake_cg()
        flags_for = {}
        cg.CGEventSetFlags.side_effect = lambda ev, f: flags_for.__setitem__((ev.vk, ev.down), f)
        with patch.object(ie, "CG", cg), patch.object(ie, "_notify_indicator"):
            ie.send_hotkey(["cmd", "shift", "z"])
        want = cg.kCGEventFlagMaskCommand | cg.kCGEventFlagMaskShift
        self.assertEqual(flags_for[(6, True)], want)


class UnicodeTyping(unittest.TestCase):
    def test_utf16_length_counts_surrogate_pairs(self):
        self.assertEqual(ie.utf16_length("a"), 1)
        self.assertEqual(ie.utf16_length("\U0001f680"), 2)

    def test_emoji_uses_utf16_units_and_sends_key_up(self):
        cg = _fake_cg()
        calls = []
        cg.CGEventKeyboardSetUnicodeString.side_effect = lambda ev, n, s: calls.append((ev.down, n, s))
        with patch.object(ie, "CG", cg), patch.object(ie, "_notify_indicator"):
            ie.instant_type("\U0001f680")
        self.assertEqual(calls, [(True, 2, "\U0001f680"), (False, 2, "\U0001f680")])

    def test_one_code_point_per_event(self):
        cg = _fake_cg()
        calls = []
        cg.CGEventKeyboardSetUnicodeString.side_effect = lambda ev, n, s: calls.append((ev.down, s))
        with patch.object(ie, "CG", cg), patch.object(ie, "_notify_indicator"):
            ie.instant_type("2+3")
        downs = [s for d, s in calls if d]
        self.assertEqual(downs, ["2", "+", "3"])


if __name__ == "__main__":
    unittest.main()
