"""Offline report, privacy and Windows action regressions."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import app_version
import diagnostics as diag
from tools.peripheral_diagnostic import redaction as privacy


def devices():
    return [
        dict(name='无线鼠标', vid=0x1234, pid=0xABCD, connection='2.4G',
             interface=dict(path=r'\\?\hid#private&mi_02&col03', usage_page=1, usage=2),
             raw_battery_response=b'\x01\x50', parsed_result=dict(level=80, status='放电中')),
        dict(name='耳机', connection='BT', instance_id=r'BTHENUM\DEV_AABBCCDDEEFF',
             level=55, detail='AA:BB:CC:DD:EE:FF'),
        dict(name='手柄', connection='XInput', level_label='高'),
        dict(name='接收器', error='超时', raw='ff 00'),
        dict(name='键盘', connection='USB', serial='SN-private-889'),
    ]


def sample():
    return dict(collector=devices, os_info='Windows 11', device_library_version='builtin',
                extra_usernames=['DemoPerson'], recent_logs=[
                    '扫描完成', 'DemoPerson SN-private-889', 'AA-BB-CC-DD-EE-FF',
                    r'BTHLE\DEV_AABBCCDDEEFF', r'C:\Users\DemoPerson\private.txt',
                    r'\\?\hid#private', '/Users/DemoPerson/private.txt',
                    'mail@example.test Bearer secret-value'])


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        diag.clear_events()
        self.addCleanup(diag.clear_events)

    def test_failed_interfaces_prefer_concrete_name(self):
        unknown = dict(name="未知设备", vid_pid="0B05:1ACE", parsed_result=dict(ok=False),
                       interface=dict(usage_page=0xFF00))
        named = dict(unknown, name="ROG OMNI RECEIVER")
        for rows in ([unknown, named], [named, unknown]):
            flagged = diag.detect_complex_proprietary_devices(rows)
            self.assertEqual([item["name"] for item in flagged], ["ROG OMNI RECEIVER"])

    def test_success_on_sibling_interface_suppresses_warning(self):
        failed = dict(vid_pid="0B05:1ACE", parsed_result=dict(ok=False),
                      interface=dict(usage_page=0xFF00))
        success = dict(failed, parsed_result=dict(ok=True))
        self.assertEqual(diag.detect_complex_proprietary_devices([failed, success]), [])

    def test_complex_protocol(self):
        vendor = dict(name="未知鼠标", vid=123, pid=456, interface=dict(usage_page=0xFF00))
        brand = dict(name="耳机", vid=0x046D, pid=1, ok=False)
        known = dict(brand, name="已识别", pid=2, ok=True)
        report = diag.collect_diagnostic_data(collector=[vendor, vendor, brand, known])
        flagged = report["complex_proprietary_devices"]
        self.assertEqual(flagged, diag.detect_complex_proprietary_devices(report["devices"]))
        self.assertEqual([d["name"] for d in flagged], ["未知鼠标", "耳机"])
        self.assertIn("发给作者", report["hot_update_warning"])
        summary = diag.render_summary_text(report)
        self.assertIn("【复杂私有协议提醒】", summary)
        self.assertIn("devices.json", summary)
        clean = diag.collect_diagnostic_data(collector=[known, dict(vendor, ok=True), dict(vid=123)])
        self.assertEqual(clean["hot_update_warning"], "")
        self.assertNotIn("【复杂私有协议提醒】", diag.render_summary_text(clean))

    def test_normalization(self):
        report = diag.collect_diagnostic_data(**sample())
        mouse, headset, pad, failed, keyboard = report['devices']
        self.assertEqual(mouse['vid_pid'], '1234:ABCD')
        self.assertEqual(mouse['interface']['mi'], '02')
        self.assertEqual(mouse['interface']['col'], '03')
        self.assertNotIn('path', mouse['interface'])
        self.assertEqual(mouse['raw_battery_response'], '01 50')
        self.assertEqual(mouse['parsed_result']['level'], 80)
        self.assertEqual(headset['bluetooth_mac_hash'], privacy.mac_hash('AA-BB-CC-DD-EE-FF'))
        self.assertTrue(pad['parsed_result']['ok'])
        self.assertEqual(failed['parsed_result']['error'], '超时')
        self.assertFalse(failed['parsed_result']['ok'])
        self.assertEqual(failed['raw_battery_response'], 'ff 00')
        self.assertEqual(keyboard['connection'], 'HID')

    def test_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            result = diag.export_diagnostic_report(folder, filename='demo.zip', **sample())
            self.assertEqual(list(Path(folder).iterdir()), [result['path']])
            with zipfile.ZipFile(result['path']) as archive:
                self.assertEqual(set(archive.namelist()), {'diagnostic_report.json', 'diagnostic_summary.txt'})
                data = archive.read('diagnostic_report.json').decode()
                summary = archive.read('diagnostic_summary.txt').decode('utf-8-sig')
        report = json.loads(data)
        self.assertEqual(report, result['report'])
        self.assertEqual(report['schema_version'], 1)
        self.assertEqual(report['app_version'], app_version.VERSION)
        self.assertEqual(summary, result['summary'])
        self.assertIn('80%', summary)
        self.assertIn(privacy.hash_identifier('SN-private-889'), data)
        self.assertIn(privacy.mac_hash('AABBCCDDEEFF'), data)
        for secret in ('SN-private-889', 'AA:BB:CC:DD:EE:FF', 'AA-BB-CC-DD-EE-FF',
                       'AABBCCDDEEFF', 'DemoPerson', 'C:', 'private.txt', 'hid#private',
                       '/Users/', 'mail@example.test', 'Bearer', 'secret-value'):
            self.assertNotIn(secret.lower(), (data + summary).lower())

    def test_atomic_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, 'existing.zip')
            target.write_bytes(b'old')
            with patch.object(diag.os, 'replace', side_effect=PermissionError), self.assertRaises(PermissionError):
                diag.export_diagnostic_report(folder, filename=target.name, **sample())
            self.assertEqual(target.read_bytes(), b'old')
            self.assertEqual(list(Path(folder).iterdir()), [target])

    def test_events(self):
        for i in range(250):
            diag.record_event('scan', 'Bearer sensitive', index=i, serial='serial-value')
        events = diag.get_recent_events(500)
        self.assertEqual(len(events), 200)
        self.assertEqual([e['fields']['index'] for e in events], list(range(50, 250)))
        self.assertNotIn('sensitive', repr(events))
        self.assertNotIn('serial-value', repr(events))
        events[-1]['fields'].clear()
        self.assertEqual(diag.get_recent_events(1)[0]['fields']['index'], 249)
        self.assertEqual(diag.get_recent_events(0), [])

    def test_actions(self):
        with patch.object(sys, 'platform', 'win32'), patch.object(diag.subprocess, 'Popen') as launch:
            self.assertTrue(diag.open_report_folder('demo.zip'))
            launch.assert_called_once_with(['explorer.exe', '/select,', 'demo.zip'])
            launch.side_effect = OSError
            self.assertFalse(diag.open_report_folder('demo.zip'))
        with patch.object(diag.webbrowser, 'open', return_value=True) as launch:
            self.assertTrue(diag.open_github_feedback())
            launch.assert_called_once_with('https://github.com/Xueluoa1/ai-periph-monitor/issues/new')

    def test_sources_are_independent(self):
        modules = dict(shared_readings=SimpleNamespace(load_snapshot=lambda: {'readings': devices()}),
                       hid_win=None, bt_battery=None, xinput_battery=None,
                       device_library=SimpleNamespace(get_library_version=lambda: '2026.12'))
        with patch.dict(sys.modules, modules), patch.object(sys, 'platform', 'win32'):
            report = diag.collect_diagnostic_data(os_info='Windows')
        self.assertEqual(report['device_library_version'], '2026.12')
        self.assertEqual(len(report['devices']), 5)
        self.assertEqual(len(report['recent_logs']), 3)

    def test_filters(self):
        self.assertEqual(privacy.hash_identifier(''), '')
        self.assertEqual(privacy.hash_identifier('abc', 'id'), 'id:' + hashlib.sha256(b'abc').hexdigest()[:16])
        with patch.object(privacy.getpass, 'getuser', return_value='DemoPerson'):
            self.assertEqual(privacy.redact_username('demoperson TESTER', ['tester']), '<USER> <USER>')
            self.assertEqual(privacy.redact_username('/Users/another/file'), '/Users/<USER>/file')
        for raw in ('AA:BB:CC:DD:EE:FF', 'aa-bb-cc-dd-ee-ff', 'DEV_AABBCCDDEEFF'):
            self.assertIn(privacy.mac_hash('AABBCCDDEEFF'), privacy.redact_bluetooth_macs(raw))
        for path in (r'D:\Program Files\abc', r'\\?\hid#private', '/home/foo/file', '/Users/foo/file'):
            self.assertEqual(privacy.redact_paths(path), '<PATH>')
        for secret in ('ghp_private', 'token=private', 'password=private', 'Bearer private', 'private@test.org'):
            self.assertNotIn('private', privacy.redact_secrets(secret))
        cleaned = privacy.redact_data([dict(serial='sensitive', detail='sensitive', path='local',
                                           account='private', email='private', token='private', mac='AABBCCDDEEFF')])
        self.assertNotIn('sensitive', repr(cleaned))
        self.assertNotIn('private', repr(cleaned))
        self.assertEqual(cleaned[0]['path'], '<PATH>')

    def test_short_or_version_like_serial_does_not_corrupt_versions(self):
        report = diag.collect_diagnostic_data(
            collector=lambda: [dict(name='某键盘', vid=0x0C45, pid=0x8055, connection='HID', serial='1.0'),
                               dict(name='某接收器', vid=0x0B05, pid=0x1ACE, connection='HID', serial='10.0.22621')],
            os_info='Windows 11 10.0.22621 AMD64',
            device_library_version='2026.12.29',
        )
        self.assertEqual(report['app_version'], app_version.VERSION)
        self.assertEqual(report['device_library_version'], '2026.12.29')
        self.assertEqual(report['os_info'], 'Windows 11 10.0.22621 AMD64')
        self.assertEqual(report['devices'][0]['serial_hash'], privacy.hash_identifier('1.0'))
        self.assertEqual(report['devices'][1]['serial_hash'], privacy.hash_identifier('10.0.22621'))


if __name__ == '__main__':
    unittest.main()
