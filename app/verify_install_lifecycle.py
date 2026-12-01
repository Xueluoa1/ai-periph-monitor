"""Exercise install/uninstall against temporary files and a simulated Windows registration."""
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import installer as ins
import tray_common as tc


class InstallLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        base = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.source = base / 'distribution'
        self.source.mkdir()
        self.target = base / 'local/Programs/DeviceBatteryViewer'
        self.target.mkdir(parents=True)
        self.exe = self.source / 'renamed monitor.exe'
        self.exe.write_bytes(b'monitor')
        self.config = self.target / 'tray_config.json'
        self.stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=str(base/'local')))
        for obj, key, value in [(tc, 'BASE_DIR', str(self.source)), (tc, 'CONFIG_PATH', str(self.config)),
                                (sys, 'executable', str(self.exe))]:
            self.stack.enter_context(patch.object(obj, key, value))
        self.mock(tc,'is_frozen',True)
        self.stop = self.mock(ins,'stop_background_apps')
        self.mock(ins,'desktop_shortcut_path','desktop.lnk')
        self.mock(ins,'start_menu_shortcut_path','menu.lnk')
        self.mock(tc,'startup_lnk','startup.lnk')
        self.shortcuts = self.mock(ins.win_shell,'create_shortcut',True)
        self.mock(ins.win_shell,'remove_shortcut',True)
        self.enabled = self.mock(tc,'_set_startup_approved')
        self.disabled = self.mock(tc,'set_autostart',True)
        self.mock(tc,'_clear_legacy_autostart')
        self.registry = {}
        reg = self.stack.enter_context(patch.object(ins,'winreg', autospec=True))
        key = MagicMock()
        reg.OpenKey.return_value = reg.CreateKeyEx.return_value = key
        def read(_, name):
            if name not in self.registry:
                raise FileNotFoundError(name)
            return self.registry[name]
        reg.QueryValueEx.side_effect = read
        reg.SetValueEx.side_effect = lambda _, name, reserved, kind, value: self.registry.update({name:(value,kind)})

    def mock(self, obj, name, value=None):
        return self.stack.enter_context(patch.object(obj, name, return_value=value))

    def test_first_install_enables_startup_and_registers_project_version(self):
        result = ins.install_to_windows(start_now=False)
        self.assertEqual(result['autostart_shortcut'],'startup.lnk')
        self.enabled.assert_called_once_with(True)
        self.assertTrue(self.config.exists())
        self.assertTrue(tc.load_config()['autostart'])
        self.assertEqual(self.registry['Publisher'][0],'雪落a')
        self.assertEqual(self.registry['DisplayName'][0],'无线外设电量监视器')
        from app_version import VERSION
        self.assertEqual(self.registry['DisplayVersion'][0], VERSION)

    def test_upgrade_honors_disabled_preference_and_uninstall_preserves_user_files(self):
        (self.source/'tray_config.json').write_text('{"autostart":true}')
        self.config.write_text('{"autostart":false,"device_names":{"abc":"My mouse"}}')
        saved = self.config.read_bytes()
        other = self.target / 'other.exe'
        other.touch()
        result = ins.install_to_windows(start_now=False)
        self.assertFalse(result['autostart_shortcut'])
        self.assertEqual(self.config.read_bytes(), saved)
        self.enabled.assert_not_called()
        self.disabled.assert_called_once_with(False)
        self.assertEqual(self.shortcuts.call_count, 2)
        ins.uninstall_from_windows()
        self.assertFalse((self.target/self.exe.name).exists())
        self.assertFalse((self.target/'app_icon.ico').exists())
        self.assertTrue(other.exists())
        self.assertEqual(self.config.read_bytes(), saved)

    def test_in_place_registration_leaves_distribution_alone(self):
        ins.install_to_windows(in_place=True,start_now=False)
        ins.uninstall_from_windows()
        self.assertTrue(self.exe.exists())
        self.assertTrue((self.source/'app_icon.ico').exists())

    def test_legacy_registered_executable_is_found_by_exact_path(self):
        self.registry['InstallLocation'] = (str(self.target),1)
        self.registry['UninstallString'] = (f'"{self.target/self.exe.name}" --uninstall',1)
        self.assertEqual(ins.installed_files(self.target), {'app_icon.ico',self.exe.name})

    def test_only_owned_sources_assets_and_caches_are_removed(self):
        cfg = self.target / 'tray_config.json'
        keep = self.target / 'other.py'
        keep.touch()
        cfg.touch()
        nested = ['tray_app.py','fonts/font.ttf','brand_assets/x/icon.png','__pycache__/tray_app.cpython-314.pyc']
        for name in nested:
            path = self.target / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.touch()
        ins.remove_installed_files(self.target, nested[:3]+[cfg.name,'../escape.exe',str(self.exe)])
        self.assertTrue(all(not (self.target/x).exists() for x in ('tray_app.py','fonts','brand_assets','__pycache__')))
        self.assertTrue(all(x.exists() for x in (cfg,keep,self.exe)))

    def test_running_installed_exe_is_deferred(self):
        ins.install_to_windows(start_now=False)
        installed = self.target / self.exe.name
        with patch.object(sys,'executable',str(installed)), patch.object(ins,'defer_exe_removal') as defer:
            self.assertTrue(ins.uninstall_from_windows()['pending_exe_removal'])
            defer.assert_called_once_with(installed)
        self.assertTrue(installed.exists())

    def test_source_install_removes_copied_modules_and_assets(self):
        with patch.object(tc,'BASE_DIR',str(Path(ins.__file__).parent)), patch.object(tc,'is_frozen',return_value=False):
            ins.install_to_windows(start_now=False)
            self.assertTrue((self.target/'my_devices.py').exists())
            self.assertTrue((self.target/'xingxu_bridge.py').is_file())
            (self.target/ins.BRIDGE_FILENAME).write_text('{}')
            self.assertTrue((self.target/'fonts/OFL.txt').exists())
            personal = self.target/'brand_assets/my-picture.png'
            personal.touch()
            ins.uninstall_from_windows()
        self.assertFalse((self.target/'my_devices.py').exists())
        self.assertFalse((self.target/'xingxu_bridge.py').exists())
        self.assertFalse((self.target/ins.BRIDGE_FILENAME).exists())
        self.assertFalse((self.target/'fonts').exists())
        self.assertTrue(personal.exists())
        self.assertTrue(self.config.exists())

    def test_worker_timeout_leaves_registration_and_files_for_retry(self):
        ins.install_to_windows(start_now=False)
        self.stop.side_effect = TimeoutError('busy')
        with self.assertRaises(TimeoutError):
            ins.uninstall_from_windows()
        self.assertTrue((self.target / self.exe.name).exists())
        ins.winreg.DeleteKey.assert_not_called()


class DeferredCleanupTests(unittest.TestCase):
    def test_uninstaller_waits_on_both_original_process_handles(self):
        with ExitStack() as stack:
            kernel = stack.enter_context(patch.object(tc,'KERNEL32'))
            user = stack.enter_context(patch.object(tc,'USER32'))
            for name, value in (('tray_hwnd',41),('widget_hwnd',42),('is_widget_running',False),('is_tray_running',False)):
                stack.enter_context(patch.object(tc,name,return_value=value))
            quit_tray = stack.enter_context(patch.object(tc,'post_to_tray'))
            stop_widget = stack.enter_context(patch.object(tc,'stop_widget_app'))
            def window_pid(hwnd,out):
                out._obj.value = hwnd + 100
                return 1
            user.GetWindowThreadProcessId.side_effect = window_pid
            kernel.OpenProcess.side_effect = [501,502]
            kernel.WaitForSingleObject.return_value = 0
            ins.stop_background_apps()
            quit_tray.assert_called_once_with(tc.MSG_QUIT)
            stop_widget.assert_called_once()
            self.assertEqual([c.args[0] for c in kernel.WaitForSingleObject.call_args_list], [501,502])
            self.assertEqual([c.args[0] for c in kernel.CloseHandle.call_args_list], [502,501])

    def test_helper_waits_for_process_exit_then_removes_exact_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LOCALAPPDATA=tmp):
            directory = Path(ins.install_dir())
            directory.mkdir(parents=True)
            exe = directory / "monitor '[1] & test.exe"
            shutil.copy2(Path(os.environ['SystemRoot'])/'System32/sort.exe', exe)
            keep = directory / 'tray_config.json'
            keep.write_text('{}')
            # Wait for the second process to own a Windows handle that denies
            # deletion. Starting an interactive sort.exe alone has no ready signal.
            locker = ("import sys\nwith open(sys.argv[1], 'rb'):\n"
                      " print('locked', flush=True)\n sys.stdin.buffer.read(1)")
            args = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
            with subprocess.Popen([str(exe)], **args) as parent, \
                 subprocess.Popen([sys.executable, '-c', locker, str(exe)], **args) as loader:
                self.assertEqual(loader.stdout.readline().strip(), b'locked')
                with patch.object(ins.os, 'getpid', return_value=parent.pid):
                    helper = ins.defer_exe_removal(exe)
                with helper:
                    try:
                        with self.assertRaises(subprocess.TimeoutExpired):
                            helper.wait(timeout=0.5)
                        parent.stdin.close()
                        parent.wait(timeout=5)
                        with self.assertRaises(subprocess.TimeoutExpired):
                            helper.wait(timeout=0.6)
                        self.assertTrue(exe.exists())
                    finally:
                        loader.stdin.close()
                        parent.stdin.close()
                    self.assertEqual(helper.wait(timeout=25), 0)
            self.assertFalse(exe.exists())
            self.assertEqual(keep.read_text(),'{}')
