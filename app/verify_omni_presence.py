"""ROG Omni pairing, battery, discovery and shared snapshot regressions."""
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import battery as b
import shared_readings as shared
import xinput_battery


def iface(page):
    return b.hw.HidInterface(str(page), 0x0B05, 0x1ACE, 0, page, 1, 64, 64, 0,
                             'ROG OMNI RECEIVER', 'ASUS', '')


KEYBOARD, MOUSE, MANAGEMENT = map(iface, (0xFF00, 0xFF01, 0xFF02))
K, M = '0B05:1ACE:FF00', '0B05:1ACE:FF01'
MOUSE_ONLY = bytes.fromhex('01a0000100941a0305')
BOTH = bytes.fromhex('01a0000200941a0305881a0201')


class OmniTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.devices = [KEYBOARD, MOUSE, MANAGEMENT]
        stack.enter_context(patch.object(b.hw, 'enumerate_hid', return_value=self.devices))
        stack.enter_context(patch.object(xinput_battery, 'readings', return_value=[]))
        stack.enter_context(patch.object(b, '_load_custom_models', return_value={}))
        self.handles = {d.path: MagicMock() for d in self.devices}
        for handle in self.handles.values():
            handle.__enter__.return_value = handle
            handle.caps.OutputReportByteLength = 64
            handle.read_input.return_value = None
        stack.enter_context(patch.object(b, 'HidDevice', side_effect=lambda path, **kw: self.handles[path]))
        self.snap = shared.empty_snapshot()

    def scan(self, pairing, mouse=None, keyboard=None):
        self.handles[MANAGEMENT.path].read_input.return_value = pairing
        for d, first in ((MOUSE, mouse), (KEYBOARD, keyboard)):
            packets = iter([first])
            self.handles[d.path].read_input.side_effect = lambda packets=packets, **kw: next(packets, None)
        presence = {}
        rows = b.discover_and_read_all(presence=presence)
        self.snap = shared.merge_snapshot(self.snap, rows, self.snap['scanned_at'] + 1, presence=presence)
        return {r.key: r for r in shared.readings_from(self.snap)}

    def test_mouse_only_no_battery_reply_removes_old_keyboard_placeholder(self):
        old = b.DiscoveredReading(K, 'ASUS ROG 无线键盘 (Omni 通道)', '硬件 ID 0B05:1ACE',
                                  error='没有找到可用的协议读取方式')
        self.snap = shared.merge_snapshot(self.snap, [old], 1)
        result = self.scan(MOUSE_ONLY)
        self.assertEqual(set(result), {M})
        self.assertEqual(result[M].paired_vid_pid, '0B05:1A94')
        self.assertIsNone(result[M].level)
        self.assertIn('已配对', result[M].error)
        self.handles[KEYBOARD.path].write_output.assert_not_called()
        self.handles[MANAGEMENT.path].write_output.assert_called_once()

    def test_all_zero_sleeping_and_repair_do_not_borrow_other_levels(self):
        mouse = bytes.fromhex('03120700004b0214630f00')
        keyboard_zero = bytes.fromhex('0212070000000214630f00')
        result = self.scan(BOTH, mouse, keyboard_zero)
        self.assertEqual((result[K].level, result[M].level), (0, 75))
        stamp = result[K].updated_at
        result = self.scan(BOTH, mouse, bytes.fromhex('0212070000') + bytes(59))
        self.assertEqual((result[K].level, result[K].updated_at, result[K].stale), (0, stamp, True))
        result = self.scan(BOTH[:9] + bytes.fromhex('991a0201'))
        self.assertIsNone(result[K].level)
        self.assertEqual(result[K].paired_vid_pid, '0B05:1A99')
        self.assertEqual(self.scan(bytes.fromhex('01a0000000')), {})

    def test_unavailable_pair_table_uses_only_confirmed_evidence(self):
        phantom = b.DiscoveredReading(K, 'ASUS ROG 无线键盘 (Omni 通道)', '硬件 ID 0B05:1ACE')
        cached = b.DiscoveredReading(M, '龙鳞', '配对型号 0B05:1A94 · 接收器 0B05:1ACE', level=49)
        self.snap = shared.merge_snapshot(self.snap, [phantom, cached], 10)
        result = self.scan(None)
        self.assertEqual(set(result), {M})
        self.assertTrue(result[M].stale)
        self.assertEqual((result[M].level, result[M].updated_at), (49, 10))
        self.assertEqual(self.scan(MOUSE_ONLY)[M].updated_at, 10)
        result = self.scan(None, bytes.fromhex('0312070000370214630f00'))
        self.assertEqual((result[M].level, result[M].stale), (55, False))

    def test_wrong_slot_and_offline_frames_do_not_create_devices(self):
        mouse = bytes.fromhex('03120700004b0214630f00')
        offline = bytes.fromhex('03120700004b0014630f00')
        self.assertEqual(self.scan(None, offline, mouse), {})
        self.assertEqual({c.args[0][0] for c in self.handles[KEYBOARD.path].write_output.call_args_list}, {2})

    def test_pair_table_count_bounds_and_multiple_receivers(self):
        self.assertEqual(b._parse_omni_slots(MOUSE_ONLY + BOTH[-4:]), {0xFF01: 0x1A94})
        for raw in (BOTH[:-1], b'\x02' + MOUSE_ONLY[1:], BOTH[:-2] + bytes((7, 1)),
                    BOTH[:-4] + BOTH[5:9]):
            self.assertIsNone(b._parse_omni_slots(raw))
        self.devices.append(MANAGEMENT)
        self.assertIsNone(b._probe_asus_omni_paired_pids(self.devices))
        self.handles[MANAGEMENT.path].write_output.assert_not_called()
