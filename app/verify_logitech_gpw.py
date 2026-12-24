"""GPW first generation, C539. Captured reads and separate synthetic settings fixtures."""
from contextlib import ExitStack
from dataclasses import replace
import unittest
from unittest.mock import patch

import battery as b
import dpi_extended as dx
import extended_controls as controls
import logitech_gpw as gpw
import shared_readings as shared
import tray_merge
import xingxu_bridge
import xinput_battery


LONG = b.hw.HidInterface('hid#vid_046d&pid_c539&mi_02&col02', 0x046D, 0xC539,
                         0, 0xFF00, 2, 20, 20, 0, 'USB Receiver', 'Logitech', '')
SHORT = replace(LONG, path='short', usage=1, input_len=7, output_len=7)
OTHER = replace(LONG, path='aux', usage=4, input_len=32, output_len=32)


class Receiver:
    """Match actual requests by feature, function and parameters, independent of order."""
    path = LONG.path

    def __init__(self):
        # Non-zero payload prefixes captured in run 7da16500. Only the
        # capability gaps needed by the settings tests are simulated below.
        self.replies = {
            '000a1000': '', '000a1004': '', '000a1001': '060002', '060a0000': '101d00',
            '000a0005': '03', '030a0000': '1b',
            '031a0000': '472050726f20576972656c6573732047',
            '031a1000': '616d696e67204d6f757365',
            '000a2201': '0c0001', '0c2a0000': '0006400320',
            '000a8060': '0b', '0b1a0000': '01', '000a8070': '070004', '000a8071': '',
            '070a0000': '0200030004', '000a8100': '09',
        }
        self.sent = []
        self.pending = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def drain(self):
        pass

    def write_output(self, data, use_hidd=True):
        if use_hidd or len(data) != 20 or data[:2] != bytes.fromhex('1101'):
            raise AssertionError('Expected slot 1, 20-byte WriteFile')
        self.sent.append(data.hex())
        payload = self.replies[data[2:6].hex()]
        self.pending.append((data[:4] + bytes.fromhex(payload)).ljust(20, b'\0'))

    def read_input(self, **kw):
        return self.pending.pop(0)


class GPWTests(unittest.TestCase):
    def setUp(self):
        self.dev = Receiver()
        self.devices = [SHORT, OTHER, LONG]
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.object(b.hw, 'enumerate_hid', return_value=self.devices))
        stack.enter_context(patch.object(xinput_battery, 'readings', return_value=[]))
        stack.enter_context(patch.object(b, '_load_custom_models', return_value={}))
        def opened(path, write):
            self.assertEqual((path,write), (LONG.path, True))
            return self.dev
        stack.enter_context(patch.object(b, 'HidDevice', side_effect=opened))
        stack.enter_context(patch.object(b.hw, 'HidDevice', side_effect=opened))

    def test_log_to_dashboard_tray_and_bridge(self):
        from my_devices import display_readings
        row, = b.discover_and_read_all()
        self.assertEqual((row.key, row.title, row.connection), (gpw.KEY, gpw.NAME, '2.4G'))
        self.assertEqual((row.level, row.voltage_mv, row.status), (95, 4125, '放电中'))
        self.assertIn('1101060a' + '00' * 16, self.dev.sent)
        self.assertIn('估算', row.detail)
        snap = shared.merge_snapshot(shared.empty_snapshot(), [row], 100)
        rows = shared.readings_from(snap)
        for item in (display_readings(rows)[0], tray_merge.taskbar_rows(rows, {})[0]):
            self.assertEqual(shared.level_text(item), '约 95%')
        entry, = xingxu_bridge.build_payload(snap, {}, True)['devices']
        self.assertEqual((entry['level_label'], entry['kind'], entry['connection'], entry['charging']),
                         ('约 95%', 'mouse', '2.4G', False))
        self.assertFalse(entry['low'])
        self.assertEqual(xingxu_bridge.build_payload(snap, {'custom_models':{row.key:'备用'}}, True)['devices'][0]['kind'], 'mouse')

    def test_shared_receiver_or_partial_name_is_not_gpw(self):
        for name in ('G703', 'G903', 'G Pro Wireless', ''):
            with patch.object(b, '_hidpp_get_device_name', return_value=name):
                result = b.strategy_logitech_hidpp(LONG)
                self.assertIsNone(result.level)
                self.assertEqual(result.voltage_mv, 4125)
                self.assertNotEqual(result.extra['model_name'], gpw.NAME)
        self.assertFalse(gpw.matches(OTHER, 1, gpw.FIRMWARE_NAME))
        self.assertFalse(gpw.matches(LONG, 2, gpw.FIRMWARE_NAME))
        self.assertFalse(dx.family(OTHER))

    def test_charge_status_and_voltage_bounds(self):
        for flags, expected in ((0, 'discharging'), (0x80, 'charging'), (0x81, 'full'), (0x82, 'unknown')):
            self.dev.replies['060a0000'] = f'101d{flags:02x}'
            self.assertEqual(b.strategy_logitech_hidpp(LONG).status, expected)
        for mv in (0, 2499, 2900, 4400, 65535):
            self.dev.replies['060a0000'] = f'{mv:04x}00'
            result = b.strategy_logitech_hidpp(LONG)
            self.assertFalse(result and result.ok)
        levels = [gpw.estimate(mv) for mv in range(3000, 4351)]
        self.assertEqual(levels, sorted(levels))
        self.assertEqual(set(levels), set(range(0, 101, 5)))

    def test_shared_receiver_native_percentage_wins(self):
        self.dev.replies.update({'000a1004':'05', '051a0000':'490000'})
        result = b.strategy_logitech_hidpp(LONG)
        self.assertEqual(result.level, 73)
        self.assertNotIn('level_label', result.extra)
        self.assertNotIn('1101060a' + '00'*16, self.dev.sent)

    def test_ignore_truncation_and_other_app_responses(self):
        self.dev.pending.extend(bytes.fromhex(h).ljust(20,b'\0') for h in
                                ('1102060a0001','110106010001','1101070a0001','1101160a0001'))
        self.dev.pending.append(bytes.fromhex('1101060a00'))
        reply = b._hidpp_call(self.dev, 0x11, 1, 6, 0, [])
        self.assertEqual(reply[4:7], bytes.fromhex('101d00'))

    def test_explicit_error_is_not_battery_data(self):
        self.dev.pending.append(bytes.fromhex('1101ff060a09').ljust(20,b'\0'))
        self.assertEqual(b._hidpp_error(b._hidpp_call(self.dev, 0x11, 1, 6, 0, [])), 9)

    def test_sleep_retains_estimate_and_recovery_replaces_it(self):
        first = shared.merge_snapshot(shared.empty_snapshot(), b.discover_and_read_all(), 10)
        with patch.object(b, '_hidpp_call', return_value=None):
            sleep = shared.merge_snapshot(first, b.discover_and_read_all(), 20)
        row, = shared.readings_from(sleep)
        self.assertEqual((row.title, row.level_label, row.updated_at, row.status, row.stale),
                         (gpw.NAME, '约 95%', 10, '', True))
        self.dev.replies['060a0000'] = '0fe300'
        new, = shared.readings_from(shared.merge_snapshot(sleep, b.discover_and_read_all(), 30))
        self.assertEqual((new.level, new.updated_at, new.stale), (90, 30, False))
        self.assertEqual(shared.merge_snapshot(sleep, [], 40)['readings'], [])

    def test_dpi_rate_and_two_zones_use_reported_features(self):
        # Synthetic feature lookups, unit, host mode, options and per-zone
        # descriptors. The captured log provides only current values and count.
        self.dev.replies.update({
            '000a2202':'', '000a0003':'02', '020a0000':'0101020304',
            '092a0000':'02', '0c1a0000':'000064e0326400', '000a8061':'', '0b0a0000':'8b',
            '071a00ff':'00000101', '071a01ff':'01000201',
            '072a0000':'00000001', '072a0100':'01000001',
        })
        mouse, = dx.discover(self.devices)
        self.assertEqual((mouse.name, mouse.identity[2:]), (gpw.NAME, (1, 0x2201, 12)))
        state = controls.read(mouse)
        self.assertEqual(state.config.stages, ((1600, 1600),))
        self.assertIn('800',state.config.note)
        self.assertEqual(state.rate, 1000)
        self.assertEqual([z.key for z in state.zones], [0, 1])
        self.assertTrue(all(z.write_only and z.mode == -1 for z in state.zones))
        self.dev.replies['092a0000'] = '01'
        locked = controls.read(mouse)
        self.assertFalse(locked.codes or locked.zones)
        self.assertIn('板载', locked.light_error)
        self.assertIn('板载', locked.rate_error)
