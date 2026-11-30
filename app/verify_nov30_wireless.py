"""November diagnostic replays. Only the Hola battery frames are field captures."""
from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import patch

import battery
import bt_battery as bt
import device_io
import gravastar_k1 as wire
import log_devices_20261122 as devices
import mchose_keyboard as keyboards
import my_devices
import peripheral_protocols as protocols
import receiver_battery as receivers
import shared_readings as shared
import xinput_battery
from hid_win import HidInterface
from verify_k1 import FakeDevice, iface as keyboard_interface


class NovemberWirelessTests(TestCase):
    def test_unplugged_hola_capture_through_home_page(self):
        board = HidInterface('hid#hola', 0x3554, 0xFA09, 0, 0xFF02, 2,
                             20, 20, 0, '2.4G Wireless Receiver', '', '')
        online = bytes.fromhex('130701000101000000000000000000000000001d')
        ident = bytes.fromhex('130501000a0300000001a70100000000000000cf')
        notification = bytes.fromhex('130a01000405460100000000000000000000006e')
        level = bytes.fromhex('134a0100024601000000000000000000000000a7')
        dev = FakeDevice([online, ident, notification, level, online, ident])
        with (patch.object(battery.hw, 'enumerate_hid', return_value=[board]),
              patch.object(battery, 'all_protocols', return_value=[]),
              patch.object(battery, '_load_custom_models', return_value={}),
              patch.object(device_io, 'device_session', side_effect=nullcontext),
              patch.object(protocols, 'HidDevice', return_value=dev),
              patch.object(wire, 'report_ids', return_value={0x13}),
              patch.object(xinput_battery, 'readings', return_value=[])):
            snapshot = shared.merge_snapshot(shared.empty_snapshot(), battery.discover_and_read_all(), 10)
        row, = my_devices.display_readings(shared.readings_from(snapshot))
        self.assertEqual((row.title, row.level, row.status), (keyboards.HOLA_NAME, 70, '放电中'))
        self.assertEqual([p[1] for p in dev.sent], [7, 5, 0x4a, 7, 5])

    def test_hi75_requires_its_paired_signature(self):
        online = wire.frame(7, b'\x01')
        for signature in (keyboards.HI75C_PRO_PSD, keyboards.HI75C_PRO_PSD + b'\x01\0\0\0'):
            ident = wire.frame(5, signature)
            dev = FakeDevice([online, ident, wire.frame(0x4a, b'\x35\x01'), online, ident])
            with patch.object(wire, 'report_ids', return_value={0x13}):
                parsed, _ = keyboards.read(dev, keyboard_interface())
            self.assertEqual(parsed, (53, 'unknown', keyboards.HI75C_PRO_NAME))
        for board, sig in ((keyboard_interface(), keyboards.HI75C_PRO_PSD[:-1]+b'\xa4'),
                           (keyboard_interface(vid=0x41e4, pid=0x2004), keyboards.HI75C_PRO_PSD)):
            dev = FakeDevice([online, wire.frame(5, sig)])
            with patch.object(wire, 'report_ids', return_value={0x13}), self.assertRaises(ValueError):
                keyboards.read(dev, board)
            self.assertEqual([p[1] for p in dev.sent], [7, 5])

    def test_vt7_ignores_vt3s_packets(self):
        d = keyboard_interface(vid=0x24ae, pid=0x1460, usage_page=0xff00,
                               input_len=19, output_len=19)
        self.assertTrue(protocols.matches_interface(d))
        other_mouse = bytes.fromhex('07100340064006016400030100644601020280')
        for body_pid in (0x1460, 0x4660):
            raw = other_mouse[:13] + body_pid.to_bytes(2, 'little') + other_mouse[15:]
            dev = FakeDevice([other_mouse, raw])
            parsed, received = protocols._active_read(dev, d, 'rapoo_v2')
            self.assertEqual((parsed, received), ((100, 'unknown', devices.RAPOO_MODELS[d.pid]), raw))
            self.assertEqual(dev.sent, [])
            self.assertIsNone(protocols.decode('rapoo_v2', raw, receiver_pid=0x1464))

    def test_rk_product_interface_and_offline_guards(self):
        d = keyboard_interface(vid=0x342d, pid=0xe487, usage_page=0xff60, usage=0x61,
                               input_len=33, output_len=33, path='hid#receiver&mi_02#test',
                               product='RK2.4G Dongle')
        dev = FakeDevice([bytes.fromhex('0020010047').ljust(33, b'\0')])
        parsed, _ = protocols._active_read(dev, d, 'sonix_keyboard')
        self.assertEqual(parsed, (71, 'unknown', devices.RK_R75_NAME))
        self.assertEqual(dev.sent, [b'\0\x20\x01'+bytes(29)+b'\x21'])
        self.assertIsNone(protocols.decode('sonix_keyboard', dev.sent[0], receiver_pid=d.pid))
        d.path = 'hid#receiver&mi_01#test'
        self.assertFalse(protocols.matches_interface(d))
        d.path = 'hid#receiver&mi_02#test'
        for product in ('R75Pro Keyboard', 'WirelessDevice', None):
            d.product = product
            self.assertIsNone(protocols.profile_for(d))
            self.assertFalse(devices.matches(d, 'sonix_keyboard'))

    def test_switch_uses_only_full_reports_and_discrete_levels(self):
        for level in range(5):
            for charging in (0, 1):
                raw = bytes((0x30, 0x43, level << 5 | charging << 4)).ljust(49, b'\0')
                result = receivers.decode('switch_pro_bt', raw)
                self.assertEqual((result.level, result.label, result.status, result.raw),
                                 (None, f'{level}/4 档', 'charging' if charging else 'discharging', b''))
        for data in (b'\x30'+bytes(48), b'\x30\x01\xa0'+bytes(46),
                     b'\x3f\x01\x60'+bytes(46), b'\x30\x01\x60'):
            self.assertIsNone(receivers.decode('switch_pro_bt', data))

    def test_bluetooth_cards_use_container_and_keep_cached_rk_separate(self):
        path = r'\\?\HID#unit_vid&0002057e_pid&2009#test#{class}'
        pad = HidInterface(path, 0x057e, 0x2009, 0, 1, 5, 64, 64, 0, 'Pro Controller', '', '')
        vader = bt.BluetoothDevice('Xbox Wireless Controller', 'vader', connected=True, container_id='b')
        rk = bt.BluetoothDevice('R75Pro', 'rk', 86, True, False, container_id='c')
        switch = bt.BluetoothDevice('Pro Controller', 'switch', connected=True, container_id='a')
        def nodes(*, hid_containers):
            self.assertEqual(list(hid_containers), [r'HID\UNIT_VID&0002057E_PID&2009\TEST'])
            hid_containers[next(iter(hid_containers))] = 'a'
            return [vader, rk, switch]
        dev = FakeDevice([b'\x30\x16\x60' + bytes(61)])
        with (patch.object(battery.hw, 'enumerate_hid', return_value=[pad]),
              patch.object(battery, 'all_protocols', return_value=[]),
              patch.object(battery, '_load_custom_models', return_value={'BT:vader': '飞智黑武士 3 Pro'}),
              patch.object(bt, 'list_bluetooth_devices', side_effect=nodes),
              patch.object(receivers, 'HidDevice', return_value=dev) as opened,
              patch.object(xinput_battery, 'readings', return_value=[])):
            readings = {r.key: r for r in battery.discover_and_read_all(include_bt=True)}
        opened.assert_called_once_with(path, write=False)
        self.assertEqual(set(readings), {'BT:vader', 'BT:switch'})
        self.assertEqual(readings['BT:switch'].level_label, '3/4 档')
        self.assertEqual(readings['BT:vader'].title, '飞智黑武士 3 Pro')
        self.assertIsNone(readings['BT:vader'].level)
        self.assertIn('Windows 尚未提供电量', readings['BT:vader'].error)
        self.assertEqual(dev.sent, [])
        pad.path = 'hid#vid_057e&pid_2009#usb'
        self.assertFalse(receivers.matches(pad))
