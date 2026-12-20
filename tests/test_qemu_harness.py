"""QMP polling tests without an emulator or a wall-clock delay."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from firmware.z52_c120.symbols import FW_DATA
from tools.qemu_harness import Frame, MenuState, Z52Qmp


def frame(value, other=0):
    return Frame(2, 1, bytes([value] * 3 + [other] * 3))


class TestQemuHarness(unittest.TestCase):
    def setUp(self):
        self.q = object.__new__(Z52Qmp)
        self.sleep = patch("tools.qemu_harness.time.sleep").start()
        self.addCleanup(patch.stopall)

    def test_stack_and_scrolled_cursor(self):
        # Top of a two-window stack. The old parent must not supply the row.
        base = FW_DATA.SYS_PA_BASE
        mem = {
            FW_DATA.DISP_VA_STATE_VA: [2],
            FW_DATA.UI_STACK_PTR_VA: [0x100, base >> 32],
            base + 0x100: [8, 40, 2, 0, 0x200, base >> 32],
            base + 0x208: [0x300, base >> 32],
            base + 0x300: [0] * 23,
            base + 0x400: [0, 0, 0, 0, 123, 0, 0, 0, 48],
        }
        win = mem[base + 0x300]
        win[0], win[12], win[22] = 0x1a0002, 0x11002b, 2
        win[20:22] = [0x400, base >> 32]
        self.q.read_words = lambda va, n: mem[va][:n]
        state = MenuState(0x1a, 19, 48, 123)
        self.assertEqual(self.q.wait_cursor(0x1a, 19), state)
        self.assertEqual(self.q.wait_menu_page(0x1a), state)
        win[22] = 48
        self.assertIsNone(self.q.menu_state())
        mem[base + 0x100][2] = 41
        self.assertIsNone(self.q.menu_state())
        mem[FW_DATA.DISP_VA_STATE_VA] = [0]
        self.assertIsNone(self.q.menu_state())

    def test_delayed_redraw_and_region(self):
        self.q.key = Mock()
        self.q._capture = Mock(side_effect=[frame(0), frame(0), frame(0), frame(0),
                                            frame(1), frame(2, 1), frame(2, 2), frame(2, 3)])
        ready = Mock(side_effect=[False] + [True] * 7)
        result = self.q.press_and_verify("ok", ready, region=(0, 0, 1, 1))
        self.assertEqual(result, frame(2, 3))
        self.q.key.assert_called_once()
        self.assertRaises(ValueError, result.pixels, (1, 0, 2, 1))

    def test_timeout_keeps_evidence_and_never_repeats_ok(self):
        self.q.key = Mock()
        self.q._capture = Mock(return_value=frame(0))
        self.q.menu_state = Mock(return_value=None)
        with TemporaryDirectory() as tmp, patch("tools.qemu_harness.time.monotonic", side_effect=[0, 2]):
            out = Path(tmp) / "test.png"
            with self.assertRaisesRegex(TimeoutError, "ok sent once"):
                self.q.press_and_verify("ok", lambda: False, timeout=1, out_png=out)
            self.assertFalse(out.exists())
            self.assertTrue(out.with_suffix(".timeout.png").read_bytes().startswith(b"\x89PNG"))
        self.assertRaises(ValueError, self.q.press_and_verify, "ok", lambda: True)
        self.q.key.assert_called_once()

    def test_navigation_from_remembered_row_never_confirms_target(self):
        current = MenuState(26, 11, 48, 123, 1000)
        self.q.menu_state = lambda: current
        self.q._capture = lambda: frame(current.row, current.page)
        def key(name, **kwargs):
            nonlocal current
            current = {"up": MenuState(26, 9, 48, 123, 1000), "right": MenuState(45, 9, 13, 222),
                       "down": MenuState(45, 10, 13, 222)}[name]
        self.q.key = Mock(side_effect=key)
        self.q.read_words = Mock(side_effect=[[2000, 0], [0x2b2, 0, 0, 0, 0, 0, 45, 0]])
        result = self.q.navigate_menu([(26, 9), (45, 10)])
        self.assertEqual(result, MenuState(45, 10, 13, 222))
        self.assertEqual([c.args[0] for c in self.q.key.call_args_list], ["up", "right", "down"])

    def test_wrong_subpage_stops_before_right(self):
        state = MenuState(26, 6, 48, 123, 1000)
        self.q.menu_state = lambda: state
        self.q.read_words = Mock(side_effect=[[2000, 0], [0x2b2, 0, 0, 0, 0, 0, 40, 0]])
        self.q.key = Mock()
        with self.assertRaisesRegex(ValueError, "0x28"):
            self.q.navigate_menu([(26, 6), (45, None)])
        self.q.key.assert_not_called()

    def test_liveview_ignores_old_mode_and_paused_frames(self):
        def read(va, count):
            if va == FW_DATA.SHOOT_MODE_VA:
                return [next(modes)]
            if va == FW_DATA.DISP_VA_STATE_VA:
                return [next(displays)]
            if va == FW_DATA.DISP1_BASE + FW_DATA.DISP_DIRECT_CTRL:
                return [3]
            self.assertEqual(va, FW_DATA.DISP1_BASE + FW_DATA.DISP_DIRECT_Y)
            return [next(buffers), 10]
        self.q.read_words = read
        modes = iter([1] + [0] * 7)
        displays = iter([0, 0, 0, 2, 0, 0, 0, 0])
        buffers = iter([10, 11, 11, 11, 12, 13])
        self.assertEqual(self.q.wait_liveview(0), 0)
        self.assertEqual(self.sleep.call_count, 7)
