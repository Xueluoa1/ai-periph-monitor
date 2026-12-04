"""December field log / OpenMouse capture replays and simulated device replies."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import battery
import gravastar_k1 as wire
import mchose_keyboard as keyboard
import machenike_m7 as m7
import ninjutso_sora as sora
import peripheral_protocols as protocols
import valkyrie_m3 as vk
import wireless_battery as wireless
from hid_win import HidInterface
from verify_k1 import FakeDevice, iface as keyboard_interface


VK = HidInterface('hid#vid_249a&pid_5c2f&mi_02#test', *vk.RECEIVER, 0,
                  1, 0, 33, 0, 0, 'Wireless-Receiver', 'XCTECH', '')
SORA = HidInterface('hid#sora', *sora.RECEIVER, 0, 0xff01, 1, 0, 0, 16, 'Ninjutso Sora V3', '', '')
LITE_CAPTURE = bytes.fromhex('1000010b4d32323084011101004e0100' + '00' * 15 + 'c7')


class WirelessBatteryTests(TestCase):
    def test_logged_g5_discovery_only_exposes_receiver(self):
        base = replace(SORA, vid=0x35bb, pid=0xa008, path='hid#mi_03&col02', usage_page=0xff02,
                       usage=2, input_len=64, output_len=64, feature_len=0, product='HECATE G5')
        sibling = replace(base, path='hid#mi_03&col03', usage_page=0x0c)
        with patch.object(battery.hw, 'enumerate_hid', return_value=[sibling, base]), \
             patch.object(protocols, 'HidDevice') as handle, patch.object(battery, '_load_custom_models', return_value={}):
            rows = battery.discover_and_read_all()
        row, = [r for r in rows if r.key.startswith('35BB:A008:')]
        self.assertEqual((row.title, row.level, row.connection, row.is_headset),
                         (protocols.log_devices.G5_WIRELESS_NAME, None, '2.4G', True))
        self.assertEqual(row.error, protocols.log_devices.G5_WIRELESS_NOTE)
        handle.assert_not_called()

    @patch.object(sora.time, 'sleep')
    def test_sora_v2_1k_requires_online_valid_short_report(self, _):
        iface = replace(SORA, vid=0x1915, pid=0xae1c, usage_page=0xffa0, feature_len=704)
        self.assertTrue(battery._is_candidate_interface(iface, []))
        dev = Mock()
        with patch.object(sora, 'feature_report_ids', return_value={4, 5}):
            for fields, expected in [((52, 0, 0, 1), (52, 'discharging')), ((25, 1, 0, 1), (25, 'charging')),
                                     ((0, 0, 1, 1), (100, 'full')), ((53, 0, 0, 0), None),
                                     ((0, 0, 0, 1), None), ((110, 1, 0, 1), None), ((60, 2, 0, 1), None)]:
                raw = bytearray(sora.V2_REQUEST)
                raw[9:13] = bytes(fields)
                dev.get_feature_report.side_effect = [sora.V2_REQUEST, bytes(raw)]
                value, _raw = sora.read(dev, iface)
                self.assertEqual(value, (*expected, sora.V2_MODEL) if expected else None)
        for call in dev.set_feature_report.call_args_list:
            self.assertEqual(call.args, (bytes.fromhex('0515000001') + bytes(27),))
        for call in dev.get_feature_report.call_args_list:
            self.assertEqual(call.args, (5, 32))
        dev.reset_mock()
        with patch.object(sora, 'feature_report_ids', return_value={4}), self.assertRaises(ValueError):
            sora.read(dev, iface)
        dev.set_feature_report.assert_not_called()
        self.assertFalse(protocols.matches_interface(replace(iface, pid=0xae11)))

    @patch.object(m7.time, 'sleep')
    def test_original_sora_requires_named_shared_receiver(self, _):
        iface = replace(SORA, vid=0x248a, pid=0x5b2f, usage_page=0xff00, feature_len=33, product='Ninjutso Sora')
        raw = bytearray(33)
        raw[:7] = bytes.fromhex('0c012000010010')
        raw[18:20] = bytes((54, 1))
        dev = Mock()
        dev.value_caps.return_value = [Mock(ReportID=12)]
        dev.get_feature_report.return_value = raw
        self.assertEqual(protocols._active_read(dev, iface, 'machenike_m7')[0], (54, 'charging', m7.SORA_NAME))
        for name in ('Wireless Receiver', 'Sora V2', 'DELUX M800 Pro'):
            other = replace(iface, product=name)
            self.assertNotEqual(protocols.profile_for(other).model, m7.SORA_NAME)
            self.assertIsNone(m7.read(dev, other)[0])
        raw[6] = 0
        self.assertIsNone(m7.read(dev, iface)[0])

    def test_sora_4k_uses_existing_checked_compx_reply(self):
        from verify_wireless_battery import compx
        iface = replace(SORA, vid=0x3554, pid=0xf51b, path='hid#mi_01&col05', usage_page=0xff02,
                        usage=2, input_len=17, output_len=17, feature_len=0)
        with patch.object(wireless.hw, 'HidDevice') as handle:
            dev = handle.return_value.__enter__.return_value
            dev.read_input.return_value = compx(64)
            result = wireless.read(iface, battery.BatteryResult)
        self.assertEqual((result.level, result.extra['model_name']), (64, wireless.SORA_4K_NAME))
        dev.write_output.assert_called_once_with(bytes.fromhex('0804' + '00' * 14 + '49'), use_hidd=False)
        self.assertIsNone(wireless.route(replace(iface, path='hid#mi_01&col04')))
        self.assertIsNone(wireless.route(replace(iface, pid=0xf51a)))

    def test_wireless_routes_and_rejected_collections(self):
        for iface in (VK, SORA):
            self.assertTrue(battery._is_candidate_interface(iface, []))
        for iface in (replace(VK, path='hid#mi_01'), replace(VK, usage=2), replace(VK, vid=0x248a),
                      replace(SORA, usage_page=0xff00), replace(SORA, pid=0xe010),
                      replace(SORA, feature_len=15)):
            self.assertFalse(protocols.matches_interface(iface))

    def test_vk_capture_and_checked_model_override(self):
        dev = FakeDevice([b'\0' + LITE_CAPTURE])
        with patch.object(protocols, 'HidDevice', return_value=dev):
            result = protocols.read(VK, battery.BatteryResult)
        self.assertEqual((result.level, result.extra['model_name'], result.status),
                         (78, vk.MODELS[b'M220'], 'unknown'))
        self.assertEqual(dev.sent, [b'\0\x10' + bytes(31)])
        self.assertEqual(vk.decode(LITE_CAPTURE)[0], 78)
        for model in (b'E023', b'????'):
            packet = bytearray(LITE_CAPTURE)
            packet[4:8] = model
            packet[31] = sum(packet[4:31]) & 255
            expected = (78, 'unknown', vk.MODELS[model]) if model in vk.MODELS else None
            self.assertEqual(vk.decode(bytes(packet)), expected)
        for i, value in ((0, 0x12), (13, 101), (14, 0), (31, 0)):
            packet = bytearray(LITE_CAPTURE)
            packet[i] = value
            if i != 31:
                packet[31] = sum(packet[4:31]) & 255
            self.assertIsNone(vk.decode(packet))

    @patch.object(sora.time, 'sleep')
    def test_sora_query_pair_echo_and_charge_status(self, _):
        def reply(cmd, value):
            return bytes((6, cmd, 0, 1, 0, 0, 1, 0, value)).ljust(16, b'\0')

        dev = Mock()
        level_request = bytes.fromhex('0612000001').ljust(16, b'\0')
        charge_request = bytes.fromhex('0611000001').ljust(16, b'\0')
        with patch.object(sora, 'feature_report_ids', return_value={6}):
            dev.get_feature_report.side_effect = [level_request, reply(0x12, 0), reply(0x11, 1)]
            self.assertEqual(protocols._active_read(dev, SORA, 'ninjutso_sora')[0], (0, 'charging', sora.MODEL))
            self.assertEqual([c.args[0] for c in dev.set_feature_report.call_args_list],
                             [level_request, level_request, charge_request])
            dev.get_feature_report.side_effect = [reply(0x12, 83)] + [charge_request] * 4
            self.assertEqual(sora.read(dev, SORA)[0], (83, 'unknown', sora.MODEL))
            dev.get_feature_report.side_effect = [reply(0x12, 255)]
            self.assertIsNone(sora.read(dev, SORA)[0])
        dev.reset_mock()
        with patch.object(sora, 'feature_report_ids', return_value={5}), self.assertRaises(ValueError):
            sora.read(dev, SORA)
        dev.set_feature_report.assert_not_called()

    def test_logged_receivers_and_unidentified_keyboard(self):
        raw = bytes.fromhex('072000c409c4090164000384006046010202b7')
        self.assertEqual(protocols.decode('rapoo_v2', raw, receiver_pid=0x1460),
                         (100, 'unknown', '雷柏 Rapoo VT7 V2 鼠标'))
        dev = FakeDevice([bytes.fromhex('130701000101000000000000000000000000001d'),
                          bytes.fromhex('130501000a0300000001ba0100000000000000e2')])
        with patch.object(wire, 'report_ids', return_value={0x13}), self.assertRaisesRegex(ValueError, '01ba'):
            keyboard.read(dev, keyboard_interface())
        self.assertEqual([p[1] for p in dev.sent], [7, 5])

    def test_leobog_signatures_and_cross_receiver_rejection(self):
        online = wire.frame(7, b'\1')
        for psd, model in keyboard.LEOBOG_MODELS.items():
            for tail in (b'', b'\1\0\0\0'):
                ident = wire.frame(5, psd + tail)
                dev = FakeDevice([online, ident, wire.frame(0x4a, b'\x3c\x01'), online, ident])
                with patch.object(wire, 'report_ids', return_value={0x13}):
                    self.assertEqual(keyboard.read(dev, keyboard_interface())[0], (60, 'unknown', model))
            with self.assertRaises(ValueError):
                keyboard.identify(FakeDevice([online, wire.frame(5, psd)]),
                                  keyboard_interface(vid=0x41e4, pid=0x2004))
