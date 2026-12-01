"""Windows IPC regressions with temporary persistence and synthetic peripherals."""
import ctypes
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import app_version
import battery
import shared_readings as shared
import tray_app
import tray_common as tc
import xingxu_bridge as bridge


def snapshot(*rows):
    return dict(revision='test', scanned_at=120.5, readings=[asdict(row) for row in rows])


def reading(key='HID:1', title='Test mouse', subtitle='2.4G Receiver', **fields):
    return battery.DiscoveredReading(key, title, subtitle, **fields)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(directory)
        self.enterContext(patch.object(tc, 'DATA_DIR', directory))
        self.enterContext(patch.object(tc, 'CONFIG_PATH', str(self.folder / 'tray_config.json')))
        self.enterContext(patch.object(tc, 'is_tray_running', return_value=True))
        self.post = self.enterContext(patch.object(tc.USER32, 'PostMessageW', return_value=1))
        self.path = self.folder / bridge.FILENAME

    def exported(self):
        return json.loads(self.path.read_text(encoding='utf8'))

    def test_both_save_hooks_and_schema(self):
        cfg = tc.load_config()
        cfg.update(hidden_devices=['hidden'], device_names={'HID:1': '旧名称', 'BT:k': '办公键盘'},
                   custom_models={'HID:1': '主鼠标'}, taskbar_devices=[], widget_devices=[])
        tc.save_config(cfg)
        self.assertEqual(self.exported()['devices'], [])
        data = snapshot(reading(level=20, voltage_mv=3770, status='放电中', updated_at=119),
                        reading('BT:k', 'K', '蓝牙键盘', level=0, stale=True),
                        reading('hidden', '隐藏设备'))
        shared.save_snapshot(data)
        doc = self.exported()
        self.assertEqual(set(doc), {'schema','app_version','updated_at','scanned_at','threshold',
                                    'tray_running','exe_path','devices'})
        self.assertEqual(doc['schema'], 'xingxu_periph_bridge_v1')
        self.assertEqual(doc['app_version'], app_version.VERSION)
        self.assertTrue(doc['tray_running'])
        self.assertEqual(doc['exe_path'], str(Path(tc.__file__).resolve().with_name('launcher_main.py')))
        self.assertEqual((doc['scanned_at'], doc['threshold']), (120.5, 20))
        mouse, board = doc['devices']
        self.assertEqual(mouse, dict(key='HID:1', name='主鼠标', subtitle='2.4G Receiver',
                                     kind='mouse', connection='2.4G', level=20, level_label='',
                                     charging=False, full=False, low=True, stale=False,
                                     voltage_mv=3770, status='放电中', updated_at=119))
        self.assertEqual((board['name'], board['kind'], board['connection'], board['stale']),
                         ('办公键盘', 'keyboard', 'BT', True))
        cfg.update(notify_threshold=10, hidden_devices=['BT:k'])
        tc.save_config(cfg)
        self.assertEqual([d['key'] for d in self.exported()['devices']], ['HID:1', 'hidden'])
        self.assertFalse(self.exported()['devices'][0]['low'])
        self.assertEqual(self.exported()['scanned_at'], 120.5)
        self.assertEqual(self.post.call_count, 3)
        self.post.assert_called_with(0xffff, tc.USER32.RegisterWindowMessageW('DeviceBatteryBridge_Updated'), 0, 0)

    def test_categories_and_transport_fallbacks(self):
        cases = [
            (reading('BT:audio', 'A', '', is_headset=True), 'headset', 'BT'),
            (reading('head', 'ROG Pelta', '无线接收器'), 'headset', '2.4G'),
            (reading('BT:game', 'DualSense', '蓝牙设备'), 'gamepad', 'BT'),
            (reading('XINPUT:1', '玩家一', '系统槽位'), 'gamepad', 'XInput'),
            (reading('rk', 'GT98', 'HID'), 'keyboard', 'HID'),
            (reading('key', 'A', '2.4 GHz', detail='mchose_keyboard'), 'keyboard', '2.4G'),
            (reading('mouse', 'ROG Harpe Ace', 'USB 有线', detail='无线协议'), 'mouse', 'HID'),
            (reading('usb', 'AM Infinity', 'USB', connection='HID'), 'mouse', 'HID'),
            (reading('unknown', 'USB Sensor', 'HID'), 'other', 'HID'),
            (reading('BT:speaker', '音箱', '蓝牙音箱'), 'other', 'BT'),
        ]
        for row, kind, transport in cases:
            with self.subTest(row=row.key):
                item, = bridge.build_payload(snapshot(row), {}, True)['devices']
                self.assertEqual((item['kind'], item['connection']), (kind, transport))

    def test_percent_threshold_charge_and_category_only(self):
        cases = [
            ('hid', 0, '', True), ('hid', 20, '放电中', True), ('hid', 21, '', False),
            ('hid', 10, '充电中', False), ('hid', 100, '已充满', False),
            ('XINPUT:0', 2, '', False), ('XINPUT:1', None, '电量档位', False),
            ('hid', -1, '', False), ('hid', 101, '', False), ('hid', True, '', False),
            ('hid', '9', '', False), ('hid', 10.0, '', False),
        ]
        for key, level, status, low in cases:
            with self.subTest(key=key, level=level, status=status):
                row = reading(key, level=level, status=status, level_label='低' if level is None else '')
                item, = bridge.build_payload(snapshot(row), {}, False)['devices']
                self.assertEqual((item['low'], item['charging'], item['full']),
                                 (low, status == '充电中', status == '已充满'))
                self.assertEqual(item['level_label'], row.level_label)
                if type(level) is not int or not 0 <= level <= 100:
                    self.assertIsNone(item['level'])

    def test_atomic_retries_preserve_previous_file_until_commit(self):
        shared.save_snapshot(snapshot(reading(level=51)))
        before = self.path.read_bytes()
        self.post.reset_mock()
        attempts = []
        replace = os.replace
        def hold(source, destination):
            if Path(destination) == self.path:
                self.assertEqual(Path(source).parent, self.folder)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertEqual(json.loads(Path(source).read_text(encoding='utf8'))['devices'][0]['level'], 49)
                self.post.assert_not_called()
                attempts.append(source)
                if len(attempts) < 3:
                    raise PermissionError('busy')
            replace(source, destination)
        with patch.object(os, 'replace', side_effect=hold):
            shared.save_snapshot(snapshot(reading(level=49)))
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.exported()['devices'][0]['level'], 49)
        self.post.assert_called_once()
        self.assertFalse(list(self.folder.glob('*.tmp')))

    def test_failed_export_isolated_from_both_source_saves(self):
        shared.save_snapshot(snapshot(reading(level=90)))
        before = self.path.read_bytes()
        self.post.reset_mock()
        replace = os.replace
        def fail(source, destination):
            if Path(destination) == self.path:
                raise PermissionError('file held by external reader')
            replace(source, destination)
        with patch.object(os, 'replace', side_effect=fail), patch.object(time, 'sleep'):
            shared.save_snapshot(snapshot(reading(level=11)))
            cfg = tc.load_config()
            cfg['notify_threshold'] = 10
            tc.save_config(cfg)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(shared.load_snapshot()['readings'][0]['level'], 11)
        self.assertEqual(tc.load_config()['notify_threshold'], 10)
        self.assertFalse(list(self.folder.glob('*.tmp')))
        self.post.assert_not_called()

    def test_stop_preserves_last_devices_and_next_start_republishes(self):
        with patch.object(tc, 'is_frozen', return_value=True):
            shared.save_snapshot(snapshot(reading(level=17)))
        original = self.exported()
        self.assertEqual(original['exe_path'], str(Path(sys.executable).resolve()))
        with patch.object(shared, 'load_snapshot', side_effect=AssertionError('unexpected rescan')):
            bridge.sync(stopped=True)
        stopped = self.exported()
        self.assertFalse(stopped['tray_running'])
        self.assertEqual(stopped['devices'], original['devices'])
        self.assertEqual(stopped['scanned_at'], original['scanned_at'])
        bridge.sync()
        self.assertTrue(self.exported()['tray_running'])

    def test_external_messages_registered_and_dispatched(self):
        app = tray_app.TrayApp()
        refresh = tc.USER32.RegisterWindowMessageW('DeviceBatteryTray_RefreshNow')
        open_ui = tc.USER32.RegisterWindowMessageW('DeviceBatteryTray_OpenUI')
        self.assertTrue(0xc000 <= refresh <= 0xffff and 0xc000 <= open_ui <= 0xffff)
        self.assertNotEqual(refresh, open_ui)
        self.assertEqual((app.msg_refresh_now, app.msg_open_ui), (refresh, open_ui))
        app.hwnd = 77
        with (patch.object(tray_app.threading, 'Thread') as thread,
              patch.object(time, 'monotonic', side_effect=[0., 4., 4.9, 5., 5.01]),
              patch.object(app, 'open_ui') as show):
            app.wnd_proc(77, refresh, 0, 0)
            self.assertTrue(app.busy)
            thread.assert_called_once_with(target=app._worker, args=(77, True), daemon=True)
            app.wnd_proc(77, refresh, 0, 0)  # busy, does not consume the cooldown
            app.busy = False
            app.wnd_proc(77, refresh, 0, 0)
            app.wnd_proc(77, refresh, 0, 0)
            self.assertEqual(thread.call_count, 1)
            app.wnd_proc(77, refresh, 0, 0)
            self.assertEqual(thread.return_value.start.call_count, 2)
            app.wnd_proc(77, open_ui, 0, 0)
            show.assert_called_once_with(home=True)

    def test_publish_after_another_process_saved_config(self):
        # The child pauses after committing its config, before publishing. Both
        # producers must export the committed name and the newest measurement.
        child = """
import os, sys
from pathlib import Path
from unittest.mock import patch
import tray_common as tc
import xingxu_bridge as bridge
tc.DATA_DIR = sys.argv[1]
tc.CONFIG_PATH = str(Path(tc.DATA_DIR) / 'tray_config.json')
publish = bridge.sync
def pause():
    print('saved', flush=True)
    if sys.stdin.readline():
        publish()
cfg = tc.load_config()
cfg['custom_models'] = {'HID:1': 'Alias'}
with patch.object(bridge, 'sync', pause), patch.object(tc.USER32, 'PostMessageW'):
    tc.save_config(cfg)
"""
        with subprocess.Popen([sys.executable, '-c', child, str(self.folder)],
                              cwd=Path(tc.__file__).parent, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env=dict(os.environ, LOCALAPPDATA=str(self.folder)),
                              creationflags=subprocess.CREATE_NO_WINDOW) as writer:
            try:
                self.assertEqual(writer.stdout.readline().strip(), 'saved')
                shared.save_snapshot(snapshot(reading(level=14)))
            finally:
                writer.communicate('continue\n', timeout=10)
        self.assertEqual(writer.returncode, 0)
        item, = self.exported()['devices']
        self.assertEqual((item['name'], item['level']), ('Alias', 14))


class HeadlessOnceTests(unittest.TestCase):
    def test_entry_points_in_clean_interpreters(self):
        # Install the guard before importing the collector, so even a GUI import
        # in a transitive dependency is visible.
        child = """
import runpy, sys
from pathlib import Path
from unittest.mock import patch
entry, flag, no_stdout = sys.argv[1:]
forbidden = []
def audit(event, args):
    if event == 'import':
        name = args[0].split('.')[0]
        if name.startswith('ui_') or name in ('tkinter', '_tkinter', 'tray_app', 'desktop_widget', 'my_devices', 'app', 'installer'):
            forbidden.append(name)
            raise RuntimeError(name)
    if event == 'subprocess.Popen':
        forbidden.append(event)
        raise RuntimeError(event)
sys.addaudithook(audit)
import battery
import tray_common as tc
from contextlib import ExitStack
with ExitStack() as stack:
    stack.enter_context(patch.object(tc, 'is_tray_running', return_value=False))
    starters = [stack.enter_context(patch.object(tc, name)) for name in
                ('start_tray_app', 'start_widget_app', 'set_autostart')]
    post = stack.enter_context(patch.object(tc.USER32, 'PostMessageW', return_value=1))
    scan = stack.enter_context(patch.object(battery, 'discover_and_read_all', return_value=[
        battery.DiscoveredReading('probe', 'Test mouse', 'receiver', 47, status='放电中')]))
    if no_stdout == 'yes':
        sys.stdout = None
    sys.argv = [entry, flag]
    try:
        runpy.run_path(entry, run_name='__main__')
    except SystemExit as exc:
        assert exc.code == 0, exc.code
    assert not forbidden, forbidden
    for starter in starters:
        starter.assert_not_called()
    scan.assert_called_once()
    post.assert_called_once_with(0xffff, tc.USER32.RegisterWindowMessageW(tc.MSG_BRIDGE_UPDATED), 0, 0)
"""
        app_dir = Path(tc.__file__).resolve().parent
        for entry, flag, no_stdout in (
                ('launcher_main.py', '--once', False), ('launcher_main.py', '--bridge-once', False),
                ('launcher_main.py', '--once', True), ('my_devices.py', '--once', False)):
            with self.subTest(entry=entry, flag=flag, no_stdout=no_stdout), tempfile.TemporaryDirectory() as tmp:
                env = dict(os.environ, LOCALAPPDATA=tmp, APPDATA=tmp, PYTHONUTF8='1')
                folder = Path(tmp) / 'Programs/DeviceBatteryViewer'
                folder.mkdir(parents=True)
                old = snapshot(reading('old', level=99))
                old['scanned_at'] = time.time()
                (folder / 'battery_snapshot_v1.json').write_text(json.dumps(old), encoding='utf8')
                result = subprocess.run([sys.executable, '-c', child, entry, flag, 'yes' if no_stdout else 'no'],
                                        env=env, cwd=app_dir, capture_output=True, text=True, encoding='utf8',
                                        timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(result.returncode, 0, result.stderr)
                if flag == '--once' and not no_stdout:
                    self.assertIn('Test mouse (receiver): 47% [放电中]', result.stdout)
                else:
                    self.assertEqual(result.stdout, '')
                saved = json.loads((folder / 'battery_snapshot_v1.json').read_text(encoding='utf8'))
                doc = json.loads((folder / bridge.FILENAME).read_text(encoding='utf8'))
                self.assertNotEqual(saved['revision'], old['revision'])
                self.assertEqual(doc['scanned_at'], saved['scanned_at'])
                self.assertFalse(doc['tray_running'])
                self.assertEqual(Path(doc['exe_path']), app_dir / 'launcher_main.py')
                self.assertEqual([(d['key'], d['level']) for d in doc['devices']], [('probe', 47)])

    def test_waits_for_publication_and_reuses_inflight_scan(self):
        import one_shot
        owner_ready = threading.Event()
        contender_ready = threading.Event()
        original = shared.acquisition_lock
        data = snapshot(reading(level=55))
        def publish():
            with original() as acquired:
                if acquired:
                    owner_ready.set()
                    if contender_ready.wait(10):
                        data['scanned_at'] = time.time()
                        shared.save_snapshot(data)
        def take_lock(timeout_ms=0):
            contender_ready.set()
            return original(timeout_ms)
        with (tempfile.TemporaryDirectory() as tmp, patch.object(tc, 'DATA_DIR', tmp),
              patch.object(tc.USER32, 'PostMessageW', return_value=1),
              patch.object(battery, 'discover_and_read_all') as scan):
            owner = threading.Thread(target=publish)
            owner.start()
            try:
                self.assertTrue(owner_ready.wait(10))
                with patch.object(shared, 'acquisition_lock', side_effect=take_lock):
                    self.assertEqual(one_shot.run(quiet=True), 0)
                doc = json.loads((Path(tmp) / bridge.FILENAME).read_text(encoding='utf8'))
                self.assertEqual(doc['devices'][0]['level'], 55)
                scan.assert_not_called()
            finally:
                contender_ready.set()
                owner.join(10)

    def test_publication_failure_returns_failure_to_caller(self):
        import one_shot
        with (tempfile.TemporaryDirectory() as tmp, patch.object(tc, 'DATA_DIR', tmp),
              patch.object(battery, 'discover_and_read_all', return_value=[]),
              patch.object(bridge, 'sync', return_value=False)):
            self.assertEqual(one_shot.run(quiet=True), 1)

    def test_explicit_modes_take_precedence(self):
        import launcher_main
        for flag, module, extra in (('--ui', 'my_devices', []), ('--debugger', 'app', []),
                                    ('--install', 'installer', ['--install']),
                                    ('--uninstall', 'installer', ['--uninstall'])):
            with self.subTest(flag=flag):
                target = Mock()
                target.main.return_value = 0
                with (patch.dict(sys.modules, {module: target}),
                      patch.object(sys, 'argv', ['monitor', '--bridge-once', flag]),
                      patch.object(launcher_main.one_shot, 'run') as once):
                    self.assertEqual(launcher_main.main(), 0)
                    self.assertEqual(sys.argv[1:], extra)
                    target.main.assert_called_once_with()
                    once.assert_not_called()


class NativeBroadcastTest(unittest.TestCase):
    def test_top_level_window_receives_registered_notification(self):
        # A unique registration keeps this smoke test separate from live clients.
        user = tc.USER32
        name = 'DeviceBatteryBridge_Test_' + uuid4().hex
        message = user.RegisterWindowMessageW(name)
        self.assertGreaterEqual(message, 0xc000)
        hwnd = user.CreateWindowExW(0, 'STATIC', None, 0x80000000, 0, 0, 1, 1,
                                    None, None, None, None)
        self.assertTrue(hwnd)
        try:
            with (tempfile.TemporaryDirectory() as tmp, patch.object(tc, 'DATA_DIR', tmp),
                  patch.object(tc, 'MSG_BRIDGE_UPDATED', name)):
                bridge.sync()
                msg = tray_app.MSG()
                user.PeekMessageW.argtypes = (ctypes.POINTER(tray_app.MSG), ctypes.c_void_p,
                                               ctypes.c_uint, ctypes.c_uint, ctypes.c_uint)
                self.assertTrue(user.PeekMessageW(ctypes.byref(msg), hwnd, message, message, 1))
                self.assertEqual((msg.message, msg.wParam, msg.lParam), (message, 0, 0))
                self.assertTrue((Path(tmp) / bridge.FILENAME).is_file())
        finally:
            user.DestroyWindow(hwnd)
