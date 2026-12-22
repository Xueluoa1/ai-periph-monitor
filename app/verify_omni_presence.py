"""ROG Omni pairing, battery, discovery and shared snapshot regressions."""
import unittest
from contextlib import ExitStack
from dataclasses import asdict
import tempfile
from unittest.mock import MagicMock, patch

import battery as b
import shared_readings as shared
import tray_common as tc
import xinput_battery


def iface(page):
    return b.hw.HidInterface(str(page), 0x0B05, 0x1ACE, 0, page, 1, 64, 64, 0,
                             'ROG OMNI RECEIVER', 'ASUS', '')


KEYBOARD, MOUSE, MANAGEMENT = map(iface, (0xFF00, 0xFF01, 0xFF02))
K, M = '0B05:1ACE:FF00', '0B05:1ACE:FF01'
MOUSE_ONLY = bytes.fromhex('01a0000100941a0305')
BOTH = bytes.fromhex('01a0000200941a0305881a0201')
USB = b.hw.HidInterface('harpe-mi_00', 0x0B05, 0x1A92, 0, 0xFF01, 1, 65, 65, 0,
                        'ROG HARPE ACE AIM LAB EDITION', 'ASUS', '')
U = '0B05:1A92:FF01'
CHARGING = bytes.fromhex('0012070000370214381001')
RADIO = bytes.fromhex('0312070000320214d90e00')


class OmniTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.devices = [KEYBOARD, MOUSE, MANAGEMENT]
        stack.enter_context(patch.object(b.hw, 'enumerate_hid', return_value=self.devices))
        stack.enter_context(patch.object(xinput_battery, 'readings', return_value=[]))
        stack.enter_context(patch.object(b, '_load_custom_models', return_value={}))
        self.sleep = stack.enter_context(patch.object(b.time, 'sleep'))
        self.handles = {d.path: MagicMock() for d in [*self.devices, USB]}
        for handle in self.handles.values():
            handle.__enter__.return_value = handle
            handle.caps.OutputReportByteLength = 64
            handle.read_input.return_value = None
        stack.enter_context(patch.object(b, 'HidDevice', side_effect=lambda path, **kw: self.handles[path]))
        self.snap = shared.empty_snapshot()

    def scan(self, pairing, mouse=None, keyboard=None, usb=None):
        self.handles[MANAGEMENT.path].read_input.return_value = pairing
        cable = self.handles[USB.path]
        cable.caps.OutputReportByteLength = 65
        cable.read_input.side_effect = lambda **kw: (
            usb if cable.write_output.call_args.args[0][:3] == bytes.fromhex('001207') else None)
        for d, first in ((MOUSE, mouse), (KEYBOARD, keyboard)):
            packets = iter(first if isinstance(first, list) else [first])
            self.handles[d.path].read_input.side_effect = lambda packets=packets, **kw: next(packets, None)
        presence = {}
        rows = b.discover_and_read_all(presence=presence)
        self.snap = shared.merge_snapshot(self.snap, rows, self.snap['scanned_at'] + 1, presence=presence)
        return {r.key: r for r in shared.readings_from(self.snap)}

    def test_cable_replaces_sleeping_radio_and_unplug_restores_same_card(self):
        from device_visibility import visible_readings
        from tray_merge import taskbar_rows
        from xingxu_bridge import build_payload
        self.scan(MOUSE_ONLY, RADIO)
        self.devices.append(USB)
        with patch.object(tc, 'save_config') as write_config:
            plugged = self.scan(MOUSE_ONLY, usb=CHARGING)
        write_config.assert_not_called()
        self.assertEqual(set(plugged), {M})
        row = plugged[M]
        self.assertEqual((row.level, row.status, row.connection, row.stale), (55, '充电中', 'HID', False))
        self.assertIn('USB', row.subtitle)
        self.assertNotIn('无线', row.detail)
        cfg = dict(taskbar_devices=[M], taskbar_primary=M, widget_devices=[M], custom_models={M:'主鼠标'})
        self.assertEqual([(r.title, r.level) for r in taskbar_rows([row], cfg)], [('主鼠标', 55)])
        self.assertEqual([r.key for r in visible_readings([row], cfg, 'widget')], [M])
        item, = build_payload(self.snap, cfg, True)['devices']
        self.assertEqual((item['key'],item['connection'],item['charging']), (M,'HID',True))
        self.assertFalse(build_payload(self.snap, dict(hidden_devices=[M]), True)['devices'])
        transient = self.scan(None)[M]
        self.assertEqual((transient.level, transient.updated_at, transient.status), (55, row.updated_at, ''))
        self.devices.remove(USB)
        pending = self.scan(MOUSE_ONLY)[M]
        self.assertEqual((pending.connection, pending.stale, pending.level), ('2.4G', True, 55))
        self.assertNotIn('USB', pending.subtitle)
        wake = self.scan(MOUSE_ONLY, RADIO)
        self.assertEqual(set(wake), {M})
        self.assertEqual((wake[M].level, wake[M].status, wake[M].stale), (50, '放电中', False))

    def test_cable_on_first_scan_preserves_keyboard_and_ignores_old_slot_after_repair(self):
        self.devices.insert(0, USB)
        pair = self.scan(BOTH, keyboard=bytes.fromhex('0212070000000214630f00'), usb=CHARGING)
        self.assertEqual({k:r.level for k,r in pair.items()}, {M:55, K:0})
        other = self.scan(bytes.fromhex('01a0000100b51a0305'), usb=CHARGING)
        self.assertEqual({k:r.level for k,r in other.items()}, {M:None, U:55})
        self.assertEqual(set(self.scan(bytes.fromhex('01a0000000'), usb=CHARGING)), {U})

    def test_two_live_mice_and_unconfirmed_models_are_not_merged_by_name(self):
        self.devices.append(USB)
        rows = self.scan(MOUSE_ONLY, RADIO, usb=CHARGING)
        self.assertEqual({k:r.level for k,r in rows.items()}, {M:50, U:55})
        unknown = b.DiscoveredReading(M, rows[U].title, '未知配对', error='timeout')
        self.assertEqual(len(shared.merge_snapshot(shared.empty_snapshot(), [unknown, rows[U]], 9)['readings']), 2)

    def test_old_double_snapshot_is_resolved_before_first_refresh(self):
        radio = b.DiscoveredReading(M, '龙鳞', '配对型号 0B05:1A94 · 接收器 0B05:1ACE',
                                    level=50, updated_at=10, stale=True)
        usb = b.DiscoveredReading(U, '龙鳞', '硬件 ID 0B05:1A92', level=55, updated_at=20,
                                  status='充电中', detail='ASUS ROG 无线协议（RID=0x00）')
        with tempfile.TemporaryDirectory() as folder, patch.object(tc, 'DATA_DIR', folder):
            old = dict(revision='before', scanned_at=20, readings=[asdict(usb), asdict(radio)])
            shared.write_atomic_json(shared.snapshot_path(), old)
            row, = shared.readings_from(shared.load_snapshot())
        self.assertEqual((row.key,row.level,row.updated_at,row.status), (M,55,20,'充电中'))
        self.assertNotIn('无线', row.detail)

    def test_active_mouse_recovers_in_same_scan_without_borrowing_keyboard_slot(self):
        report = bytes.fromhex('0312070000320214d90e00')
        result = self.scan(MOUSE_ONLY, report)
        self.assertEqual(result[M].level, 50)
        self.sleep.assert_not_called()
        first = result[M].updated_at
        self.handles[MOUSE.path].write_output.reset_mock()
        result = self.scan(MOUSE_ONLY, [bytes.fromhex('03ffaa'), report])
        self.assertEqual((result[M].level, result[M].stale, result[M].error), (50, False, ''))
        self.assertGreater(result[M].updated_at, first)
        self.sleep.assert_called_once()
        writes = [c for c in self.handles[MOUSE.path].write_output.call_args_list
                  if c.args[0][1:3] == bytes.fromhex('1207')]
        self.assertEqual([c.args[0][:3].hex() for c in writes], ['031207', '031207'])
        self.assertFalse(writes[-1].kwargs['use_hidd'])
        self.handles[KEYBOARD.path].write_output.assert_not_called()

    def test_timeout_retry_is_bounded_and_preserves_true_reading_time(self):
        report = bytes.fromhex('0312070000320214d90e00')
        result = self.scan(MOUSE_ONLY, [None, None, report])
        self.assertEqual((result[M].level, result[M].stale), (50, False))
        stamp = result[M].updated_at
        self.handles[MOUSE.path].write_output.reset_mock()
        result = self.scan(MOUSE_ONLY, [bytes.fromhex('03ffaa')] * 4)
        self.assertEqual(self.handles[MOUSE.path].write_output.call_count, 3)
        self.assertEqual((result[M].level, result[M].stale, result[M].updated_at), (50, True, stamp))
        self.assertNotIn('唤醒', result[M].error)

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
