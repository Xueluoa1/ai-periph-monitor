"""离线验证设备库、兼容表及实际 HTTP 更新流程。"""
from dataclasses import asdict
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread
import unittest
from unittest import mock

import device_library as dl


def encode(data):
    return json.dumps(data, ensure_ascii=False).encode()


class LibraryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = dl.user_library_path(self.root)
        self.data = json.loads(dl.builtin_library_path().read_bytes())

    def test_full_parity_with_embedded_fallback(self):
        data = dl.validate_library_data(self.data)
        specs = dl.get_builtin_protocol_dicts(data)
        receivers = dl.get_receiver_catalog(data)
        peripherals = dl.get_peripheral_catalog(data)
        models = dl.get_wireless_models(data)
        self.assertEqual((len(specs), len(receivers), len(peripherals)), (12, 103, 54))
        self.assertEqual([len(models[k]) for k in ("page_models", "vaxee_ids", "endgame_ids", "pulsar_ids")],
                         [17, 18, 5, 2])
        self.assertEqual(specs[0]["expect"], ((1, 114), (5, 7)))
        self.assertEqual(receivers[0x1038, 0x2202][1], "nova7_steps")
        self.assertEqual(peripherals[0x320F, 0x221D][1], "delux_m618xsd")
        self.assertEqual(models["page_models"][0x373E, 0x1C], "LAMZU Maya X")
        self.assertEqual(models["pulsar_ids"], {0x5406, 0x3414})
        # 强制走缺文件分支，独立核对原始 Python 表，包括动态生成的条目。
        with mock.patch.dict(sys.modules, hid_win=mock.MagicMock(), device_io=mock.MagicMock()), \
                mock.patch.object(dl, "load_library", side_effect=FileNotFoundError):
            for module in ("battery", "receiver_battery", "peripheral_protocols", "wireless_battery"):
                sys.modules.pop(module, None)
            import battery as b
            self.assertEqual(len(b.BUILTIN_PROTOCOLS), len(specs))
            for spec, original in zip(specs, b.BUILTIN_PROTOCOLS):
                self.assertEqual(b.ProtocolSpec(**spec), original)
                for key, value in asdict(original).items():
                    self.assertIs(type(spec[key]), type(value))
                self.assertTrue(all(type(pair) is tuple for pair in spec["expect"]))
                self.assertTrue(all(type(v) is int for v in spec["payload"]))
            self.assertEqual(receivers, {k: (v.name, v.protocol) for k, v in b.receivers.CATALOG.items()})
            self.assertEqual(peripherals, {k: (v.model, v.protocol) for k, v in b.peripheral.CATALOG.items()})
            for key, value in models.items():
                self.assertEqual(value, getattr(b.wireless, key.upper()))
                self.assertIs(type(value), type(getattr(b.wireless, key.upper())))

    def test_protocol_modules_use_user_data(self):
        self.data["builtin_protocols"][0]["notes"] = "测试协议"
        self.data["receiver_catalog"][0]["name"] = "接收器"
        self.data["peripheral_catalog"][0]["name"] = "鼠标"
        self.data["wireless_models"]["pulsar_ids"] = ["0x0001"]
        self.path.write_bytes(encode(self.data))
        with mock.patch.dict(sys.modules, hid_win=mock.MagicMock(), device_io=mock.MagicMock()), \
                mock.patch.object(dl, "user_library_path", return_value=self.path):
            for module in ("battery", "receiver_battery", "peripheral_protocols", "wireless_battery"):
                sys.modules.pop(module, None)
            import battery as b
            self.assertEqual(b.BUILTIN_PROTOCOLS[0].notes, "测试协议")
            self.assertEqual(b.receivers.CATALOG[0x0B05, 0x1AD0].name, "接收器")
            self.assertEqual(b.peripheral.CATALOG[0x093A, 0xEB02].model, "鼠标")
            self.assertEqual(b.wireless.PULSAR_IDS, {1})

    def test_priority_and_status(self):
        self.assertEqual(dl.get_library_status(self.root)["source"], "builtin")
        self.data["library_version"] = "next"
        self.data["receiver_catalog"][0]["name"] = "新型号"
        self.path.write_bytes(encode(self.data))
        data = dl.load_library(user_dir=self.root, builtin_path=self.root / "absent")
        self.assertEqual(dl.get_receiver_catalog(data)[0x0B05, 0x1AD0], ("新型号", "rog_harpe2"))
        self.assertEqual(dl.get_library_version(self.root), "next")
        self.assertEqual(dl.get_library_status(self.root), dict(
            library_version="next", updated_at=self.data["updated_at"], source="user",
            fallback_reason="", user_path=str(self.path), device_count=211,
            requires_app_update=False, unsupported_devices=[], warning=""))

    def write_future_library(self):
        self.data["receiver_catalog"].append(
            dict(name="未来接收器", vid=123, pid=456, protocol="rog_harpe2"))
        self.data.update(min_app_version="9.9.9", library_version="future")
        self.path.write_bytes(encode(self.data))

    def test_blocked_cold_load_and_status(self):
        self.write_future_library()
        with self.assertLogs(dl.__name__, level="WARNING") as logs:
            data = dl.load_library(user_dir=self.root)
        self.assertEqual(data["source"], "builtin_fallback")
        self.assertIs(data["requires_app_update"], True)
        self.assertEqual(data["min_app_version"], "9.9.9")
        self.assertIn("已回退到内置设备库，" + data["fallback_reason"], logs.output[0])
        self.assertNotIn((123, 456), dl.get_receiver_catalog(data))
        with self.assertLogs(dl.__name__, level="WARNING"):
            status = dl.get_library_status(self.root)
        self.assertIs(status["requires_app_update"], True)
        self.assertEqual(status["warning"], data["fallback_reason"])
        self.assertEqual(dl.get_library_status(self.root, "9.9.9")["source"], "user")

    def test_blocked_reload_preserves_active_user_catalog(self):
        self.data["receiver_catalog"][0]["name"] = "当前接收器"
        self.path.write_bytes(encode(self.data))
        with mock.patch.dict(sys.modules, hid_win=mock.MagicMock(), device_io=mock.MagicMock()), \
                mock.patch.object(dl, "user_library_path", return_value=self.path):
            sys.modules.pop("receiver_battery", None)
            import receiver_battery as receiver
            before = receiver.CATALOG.copy()
            self.assertEqual(before[0x0B05, 0x1AD0].name, "当前接收器")
            self.write_future_library()
            with self.assertLogs(dl.__name__, level="WARNING"):
                result = dl.reload_runtime_tables(self.root)
            self.assertIs(result["blocked"], True)
            self.assertIs(result["requires_app_update"], True)
            self.assertEqual(result["reloaded"], [])
            self.assertEqual(result["library_version"], "future")
            self.assertEqual(result["min_app_version"], "9.9.9")
            self.assertIn("升级主程序", result["warning"])
            self.assertEqual(receiver.CATALOG, before)
            self.assertNotIn((123, 456), receiver.CATALOG)
            self.assertFalse(dl.reload_runtime_tables(self.root, "9.9.9")["blocked"])
            self.assertIn((123, 456), receiver.CATALOG)

    def test_signature(self):
        self.assertEqual(dl.library_signature(self.root), (False, 0, 0))
        self.path.write_bytes(encode(self.data))
        before = dl.library_signature(self.root)
        self.assertEqual(before, (True, self.path.stat().st_mtime_ns, self.path.stat().st_size))
        self.path.write_bytes(encode(self.data) + b" ")
        self.assertNotEqual(dl.library_signature(self.root), before)

    def test_metadata(self):
        for value in (None, 123, "", "invalid"):
            with self.assertRaises(ValueError):
                dl.validate_library_data(dict(self.data, min_app_version=value))
        self.data["receiver_catalog"][0]["requires_app_update"] = 1
        with self.assertRaises(ValueError):
            dl.validate_library_data(self.data)

    def test_bad_user_file(self):
        for raw in (b"{", encode(dict(self.data, schema_version=99)),
                    encode(dict(self.data, receiver_catalog=[dict(name="x", vid="oops", pid=1, protocol="x")]))):
            self.path.write_bytes(raw)
            with self.assertLogs(dl.__name__, level="WARNING"):
                result = dl.load_library(user_dir=self.root)
            self.assertEqual(result["source"], "builtin_fallback")
            self.assertEqual(result["receiver_catalog"], self.data["receiver_catalog"])
            self.assertTrue(result["fallback_reason"])
            self.assertEqual(self.path.read_bytes(), raw)

    def test_validation(self):
        for key, value in (("vid", True), ("usage_page", 65536), ("report_id", 256),
                           ("payload", [-1]), ("length", 0), ("level_offset", 64),
                           ("voltage_offset", 63), ("expect", [[1]]), ("mode", "bad"),
                           ("charging_nonzero", 1), ("wait_ms", -1), ("retries", 0)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                dl.validate_library_data(dict(self.data, builtin_protocols=[
                    dict(self.data["builtin_protocols"][0], **{key: value})]))
        for key, value in (("schema_version", True), ("library_version", " "), ("receiver_catalog", {}),
                           ("peripheral_catalog", [None]), ("wireless_models", [])):
            with self.assertRaises(ValueError):
                dl.validate_library_data(dict(self.data, **{key: value}))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path not in self.server.files:
            self.send_error(404)
            return
        self.server.last_user_agent = self.headers.get("User-Agent", "")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.server.files[self.path])


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(server.server_close)
        cls.url = f"http://127.0.0.1:{server.server_port}"
        cls.server = server
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = dl.user_library_path(self.root)
        self.old = dl.builtin_library_path().read_bytes()
        self.path.write_bytes(self.old)
        data = json.loads(self.old)
        data.update(library_version="2026.12.30", updated_at="2026-12-30T00:00:00Z")
        data["receiver_catalog"].append(dict(vid=123, pid=456, name="新设备", protocol="gw_new"))
        self.raw = encode(data)
        self.manifest = dict(library_version=data["library_version"], library_url=self.url + "/devices",
                             library_sha256=hashlib.sha256(self.raw).hexdigest().upper())
        self.server.files = {"/devices": self.raw, "/manifest": encode(self.manifest)}

    def update(self):
        return dl.update_device_library(user_dir=self.root, manifest_url=self.url + "/manifest", timeout=3)

    def failure(self):
        result = self.update()
        self.assertFalse(result["ok"])
        self.assertRegex(result["error"], "[一-龥]")
        self.assertEqual(self.path.read_bytes(), self.old)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        return result["error"]

    def test_success(self):
        with mock.patch.object(dl.os, "replace", wraps=dl.os.replace) as replace:
            result = self.update()
            self.assertTrue(result["ok"], result)
            replace.assert_called_once()
        self.assertTrue(self.server.last_user_agent.startswith("ai-periph-monitor/"))
        self.assertTrue(result["updated"])
        self.assertEqual(result["previous_version"], "2026.12.29")
        self.assertEqual(result["updated_at"], "2026-12-30T00:00:00Z")
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertEqual(dl.get_library_version(self.root), "2026.12.30")
        self.assertEqual(dl.get_receiver_catalog(dl.load_library(user_dir=self.root))[123, 456][0], "新设备")
        self.assertFalse(self.update()["updated"])

    def test_blocked(self):
        for source in ("manifest", "data"):
            data = json.loads(self.raw)
            manifest = self.manifest.copy()
            (data if source == "data" else manifest)["min_app_version"] = "1.10.0"
            raw = encode(data)
            manifest["library_sha256"] = hashlib.sha256(raw).hexdigest()
            self.server.files.update({"/manifest": encode(manifest), "/devices": raw})
            with mock.patch.object(dl, "reload_runtime_tables") as reload_tables:
                result = dl.update_device_library(user_dir=self.root, manifest_url=self.url + "/manifest",
                                                  current_app_version="1.9.0")
                reload_tables.assert_not_called()
            self.assertFalse(result["ok"])
            self.assertTrue(result["requires_app_update"])
            self.assertIn("v1.10.0", result["error"])
            self.assertIn("复杂私有协议", result["error"])
            self.assertEqual(self.path.read_bytes(), self.old)

    def test_partial_live_reload(self):
        data = json.loads(self.raw)
        data["builtin_protocols"].append(dict(data["builtin_protocols"][0], name="新增协议"))
        data["receiver_catalog"].append(dict(name="未知", vid=123, pid=457, protocol="future"))
        data["peripheral_catalog"].extend([
            dict(name="新鼠标", vid=123, pid=456, protocol="rapoo"),
            dict(name="需升级", vid=123, pid=457, protocol="rapoo", requires_app_update=True)])
        models = data["wireless_models"]
        models["page_models"].append(dict(name="新型号", vid=123, pid=456))
        for key in ("vaxee_ids", "endgame_ids", "pulsar_ids"):
            models[key] = [123]
        raw = encode(data)
        self.server.files["/devices"] = raw
        self.server.files["/manifest"] = encode(dict(self.manifest, library_sha256=hashlib.sha256(raw).hexdigest()))
        modules = ["battery", "receiver_battery", "peripheral_protocols", "wireless_battery"]
        with mock.patch.dict(sys.modules, hid_win=mock.MagicMock(), device_io=mock.MagicMock()), \
                mock.patch.object(dl, "user_library_path", return_value=self.path):
            for module in modules:
                sys.modules.pop(module, None)
            import battery as b

            def tables():
                return (b.BUILTIN_PROTOCOLS, b.receivers.CATALOG, b.peripheral.CATALOG,
                        b.wireless.PAGE_MODELS, b.wireless.VAXEE_IDS, b.wireless.ENDGAME_IDS,
                        b.wireless.PULSAR_IDS)

            original = tables()
            self.assertNotIn((123, 456), original[1])
            result = self.update()
            self.assertEqual(result["reloaded"], modules)
            for before, after in zip(original, tables()):
                self.assertIs(before, after)
            specs, receivers, peripherals, pages, *ids = original
            self.assertEqual(specs[-1].name, "新增协议")
            self.assertEqual(receivers[123, 456].name, "新设备")
            self.assertEqual(peripherals[123, 456].model, "新鼠标")
            self.assertEqual(pages[123, 456], "新型号")
            self.assertEqual(ids, [{123}] * 3)
            for catalog in (receivers, peripherals):
                self.assertNotIn((123, 457), catalog)
            self.assertTrue(result["requires_app_update"])
            self.assertEqual([d["name"] for d in result["unsupported_devices"]], ["未知", "需升级"])
            self.assertIn("复杂私有协议", result["warning"])
            self.assertIn(result["warning"], result["message"])
            self.assertEqual(dl.get_library_status(self.root)["warning"], result["warning"])
            self.assertEqual(self.update()["reloaded"], [])
            self.path.write_bytes(self.old)
            dl.reload_runtime_tables(self.root)
            self.assertNotIn((123, 456), receivers)

    def test_hash(self):
        self.server.files["/devices"] = b"{"
        self.assertEqual(self.failure(), "设备库校验失败（SHA-256 不匹配），已保留原有设备库")

    def test_bad_data(self):
        for raw in (b"{", b'{"schema_version":99}', self.old):
            self.server.files["/devices"] = raw
            self.server.files["/manifest"] = encode(dict(self.manifest, library_sha256=hashlib.sha256(raw).hexdigest()))
            self.failure()

    def test_http_error(self):
        del self.server.files["/devices"]
        self.failure()

    def test_manifest_and_scheme(self):
        for raw in (b"!", b"{}", encode(dict(self.manifest, library_url="file:///devices.json")),
                    encode(dict(self.manifest, library_sha256="z" * 64))):
            self.server.files["/manifest"] = raw
            self.failure()

    def test_size_and_write_failure(self):
        with mock.patch.object(dl, "MAX_LIBRARY_BYTES", 1024):
            self.assertIn("大小", self.failure())
        with mock.patch.object(dl.os, "replace", side_effect=PermissionError):
            self.assertIn("写入", self.failure())


if __name__ == "__main__":
    unittest.main()
