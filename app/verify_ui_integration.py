"""Offline maintenance UI and source/frozen distribution checks."""
import ast
import hashlib
from pathlib import Path
import queue
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import app_version
import build_ui_exe
import device_library
import update_checker

APP = Path(__file__).resolve().parent
HELPER = APP.parent / "tools" / "peripheral_diagnostic" / "redaction.py"


def source(name):
    return (APP / name).read_text(encoding="utf-8-sig")


class DistributionTests(unittest.TestCase):
    def test_resource_checklist(self):
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory)
            raw = b'{"library_version": "test-42"}\n'
            (stage / "devices.json").write_bytes(raw)
            modules = ("redaction.py", "diagnostics.py", "device_library.py", "update_checker.py")
            for name in modules:
                (stage / name).touch()
            lines = build_ui_exe.format_resource_checklist(stage).splitlines()
            for name in ("devices.json", *modules):
                self.assertIn(f"{name} OK", lines)
            self.assertIn("library_version: test-42", lines)
            self.assertIn("devices.json sha256: " + hashlib.sha256(raw).hexdigest(), lines)
            (stage / "redaction.py").unlink()
            self.assertIn("redaction.py MISSING", build_ui_exe.format_resource_checklist(stage))

    def test_manifest(self):
        self.assertTrue(HELPER.is_file())
        self.assertTrue((APP / "devices.json").is_file())
        installer = ast.parse(source("installer.py"))
        assets = next(n.value for n in installer.body if isinstance(n, ast.Assign)
                      and getattr(n.targets[0], "id", "") == "SOURCE_ASSET_FILES")
        self.assertIn("devices.json", ast.literal_eval(assets))
        build = ast.unparse(ast.parse(source("build_ui_exe.py")))
        for code in (build, ast.unparse(installer)):
            self.assertIn(".parent / 'tools' / 'peripheral_diagnostic' / 'redaction.py'", code)
        self.assertIn("copy2(source / 'devices.json', stage / 'devices.json')", build)
        self.assertIn("copy2(redaction, stage / 'redaction.py')", build)
        self.assertIn("'--add-data', 'devices.json;.'", build)
        self.assertIn("'--hidden-import', 'redaction'", build)

    @unittest.skipUnless(sys.platform == "win32", "Windows installer")
    def test_source_copy(self):
        import installer
        with tempfile.TemporaryDirectory() as folder:
            copied = installer.copy_source_distribution(str(APP), folder)
            for path in (HELPER, APP / "devices.json"):
                self.assertIn(path.name, copied)
                self.assertEqual((Path(folder) / path.name).read_bytes(), path.read_bytes())
            library = Path(folder) / "devices.json"
            library.write_bytes(b"existing")
            installer.copy_source_distribution(str(APP), folder)
            self.assertEqual(library.read_bytes(), b"existing")


def isolated_definition(filename, name, **namespace):
    # On macOS load only the UI logic, avoiding import-time Win32 bindings.
    tree = ast.parse(source(filename))
    tree.body = [n for n in tree.body if getattr(n, "name", None) == name]
    exec(compile(tree, filename, "exec"), namespace)
    return namespace[name]


class TrayReloadTests(unittest.TestCase):
    def test_changed_signature_only(self):
        tree = ast.parse(source("tray_app.py"))
        tray = next(node for node in tree.body if getattr(node, "name", None) == "TrayApp")
        tree.body = [node for node in tray.body if getattr(node, "name", None) == "apply_config"]
        tc = Mock()
        tc.load_config.return_value = dict(interval=60, autostart=False)
        tc.is_autostart_enabled.return_value = False
        library = Mock()
        library.library_signature.side_effect = [(False, 0, 0), (True, 1, 100), (True, 1, 100)]
        namespace = dict(tc=tc, device_library=library)
        exec(compile(tree, "tray_app.py", "exec"), namespace)
        app = Mock(spec=["cfg", "refresh_now", "log"])
        app.cfg = tc.load_config()
        apply = namespace["apply_config"]
        apply(app)
        library.reload_runtime_tables.assert_not_called()
        apply(app)
        apply(app)
        library.reload_runtime_tables.assert_called_once_with()
        app.refresh_now.assert_called_once_with(force=True)
        self.assertEqual(app.library_signature, (True, 1, 100))


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        if sys.platform == "win32":
            from my_devices import _maintenance_controls
            from ui_mouse_pages import NavigationButton
        else:
            _maintenance_controls = isolated_definition(
                "my_devices.py", "_maintenance_controls", threading=threading,
                app_version=app_version, device_library=device_library, update_checker=update_checker)
            NavigationButton = isolated_definition("ui_mouse_pages.py", "NavigationButton",
                                                   ttk=Mock(Button=object))
        self.controls = _maintenance_controls
        self.nav = Mock(_badge=False)
        self.nav.set_badge.side_effect = lambda value: NavigationButton.set_badge(self.nav, value)
        self.root, self.ttk, self.notify = Mock(), Mock(), Mock()
        self.results = queue.Queue()
        self.buttons, self.rows = {}, {}

        def button(row, text, command):
            widget = self.buttons[text] = Mock(invoke=command)
            return widget

        self.ttk.Button.side_effect = button
        self.info = dict(latest_version="v99.0.0", app_notes="新版说明",
                         download_url="https://example.org/download")
        for module, names in [
            (update_checker, ("has_update_badge", "get_cached_update_info", "silent_check_for_updates",
                              "check_for_updates", "open_download_page")),
            (device_library, ("get_library_status", "update_device_library")),
        ]:
            for name in names:
                mock = self.enterContext(patch.object(module, name))
                mock.return_value = None
        device_library.get_library_status.return_value = dict(
            source="builtin", library_version="1", updated_at="today")

    def start(self, **kwargs):
        def setting(title, hint):
            row = self.rows[title] = Mock()
            row.initial = hint
            return row
        self.handle = self.controls(self.root, self.ttk, setting, self.nav, self.results, self.notify, **kwargs)
        self.download = self.buttons["前往下载"]
        self.assertEqual(self.root.after.call_args.args[0], 1500)
        self.silent = self.root.after.call_args.args[1]

    def receive(self, expected):
        kind, payload = self.results.get(timeout=3)
        self.assertEqual(kind, expected)
        self.handle(kind, payload)

    def test_silent_and_cached(self):
        self.start()
        self.download.pack.assert_not_called()
        update_checker.get_cached_update_info.return_value = self.info
        update_checker.silent_check_for_updates.return_value = dict(show_badge=True, ok=True)
        self.silent()
        self.receive("silent_update")
        self.assertTrue(self.nav._badge)
        self.download.pack.assert_called_once()
        self.handle("silent_update", dict(ok=False, show_badge=True))
        self.nav.refresh_theme.assert_called_once()
        self.notify.assert_not_called()
        update_checker.open_download_page.assert_not_called()

    def test_cached_start_and_destroy(self):
        update_checker.has_update_badge.return_value = True
        update_checker.get_cached_update_info.return_value = self.info
        self.start()
        self.assertTrue(self.nav._badge)
        self.download.pack.assert_called_once()
        self.root.winfo_exists.return_value = False
        self.silent()
        update_checker.silent_check_for_updates.assert_not_called()

    def test_manual(self):
        self.start()
        def check(result):
            update_checker.check_for_updates.return_value = result
            button = self.buttons["检查更新"]
            button.invoke()
            button.configure.assert_called_with(state="disabled", text="检查中…")
            self.receive("update_check")
            button.configure.assert_called_with(state="normal", text="检查更新")

        check(dict(self.info, ok=True, has_update=True, message="发现新版"))
        self.download.pack.assert_called_once()
        self.notify.assert_called_with("发现新版", 10)
        hint = self.rows["检查更新"].hint_label.configure
        self.assertIn("最新 v99.0.0\n新版说明", hint.call_args.kwargs["text"])
        update_checker.open_download_page.return_value = False
        self.download.invoke()
        update_checker.open_download_page.assert_called_once_with(self.info["download_url"])
        self.assertIn("无法打开", self.notify.call_args.args[0])
        check(dict(ok=False, error="离线"))
        self.assertTrue(self.nav._badge)
        self.notify.assert_called_with("离线", 8)
        self.download.pack_forget.reset_mock()
        check(dict(ok=True, has_update=False, message="最新"))
        self.assertFalse(self.nav._badge)
        self.download.pack_forget.assert_called_once()
        self.assertIn("已是最新", hint.call_args.kwargs["text"])
        self.notify.assert_called_with("最新", 8)

    def test_invalid_download(self):
        self.start()
        self.handle("update_check", dict(self.info, ok=True, has_update=True,
                                         message="更新", download_url="file:///invalid"))
        self.download.pack.assert_not_called()

    def test_hot_update(self):
        callback = Mock()
        self.start(on_library_updated=callback)
        warning = "部分设备使用复杂私有协议，请升级主程序"
        self.handle("library_update", dict(ok=True, updated=True, message="已更新", warning=warning))
        callback.assert_called_once_with()
        hint = self.rows["设备库"].hint_label
        self.assertIn(warning, hint.configure.call_args.kwargs["text"])
        self.notify.assert_called_with("已更新；" + warning, 12)
        callback.reset_mock()
        self.handle("library_update", dict(ok=True, updated=False, message="已是最新版"))
        blocked = "复杂私有协议需要主程序 v9.0.0，已保留原有设备库"
        self.handle("library_update", dict(ok=False, requires_app_update=True, error=blocked))
        self.assertIn(blocked, hint.configure.call_args.kwargs["text"])
        self.notify.assert_called_with("设备库更新失败：" + blocked, 12)
        callback.assert_not_called()

    def test_library(self):
        self.start()
        self.assertIn("内置", self.rows["设备库"].initial)
        device_library.get_library_status.return_value = dict(
            source="user", library_version="2", updated_at="today")
        device_library.update_device_library.return_value = dict(ok=True, message="完成")
        button = self.buttons["更新设备库"]
        button.invoke()
        button.configure.assert_called_with(state="disabled", text="正在更新…")
        self.receive("library_update")
        button.configure.assert_called_with(state="normal", text="更新设备库")
        self.rows["设备库"].hint_label.configure.assert_called_with(text="当前版本 2（已更新） · 更新时间 today")
        self.notify.assert_called_with("完成", 10)
        self.handle("library_update", dict(ok=False, error="校验失败"))
        self.notify.assert_called_with("设备库更新失败：校验失败", 10)


if __name__ == "__main__":
    unittest.main()
