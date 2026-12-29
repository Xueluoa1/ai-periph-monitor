"""Offline tests for application update notifications."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

if __package__:
    from . import update_checker as uc
else:
    import update_checker as uc

PAGE = "https://xueluo.online/dl/monitor"
MANIFEST = {"app_version": "1.0.7", "app_notes": "更新说明", "download_url": PAGE}


def encode(**changes):
    return json.dumps({**MANIFEST, **changes}).encode()


class Versions(unittest.TestCase):
    def test_order(self):
        versions = ["1.0.7-alpha", "1.0.7-alpha.1", "1.0.7-alpha.2", "1.0.7-alpha.10",
                    "1.0.7-alpha.beta", "1.0.7-beta.1", "1.0.7", "1.0.9", "1.0.10",
                    "1.2.0", "1.10.0", "1.99.99", "2.0.0"]
        for low, high in zip(versions, versions[1:]):
            with self.subTest(high=high):
                self.assertEqual(uc.compare_versions(high, low), 1)
                self.assertEqual(uc.compare_versions(low, high), -1)
                self.assertTrue(uc.is_newer_version(high, low))
        for same in ("v1.0.7", "V1.0.7+001", "1.0.7+2"):
            self.assertEqual(uc.compare_versions(same, "1.0.7+1"), 0)

    def test_invalid(self):
        for value in (None, 123, "", "v", "1", "1.2", "1.2.3.4", "01.0.0", "1.00.0",
                      "1.1.01", "1.0.0-01", "1.0.0-a..b", "1.0.0+", "1.0.0+bad_",
                      "1.0.0-", "1.0.0\n", "１.0.0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                uc.parse_semver(value)


class Checks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fetch = Mock(return_value=encode())
        self.options = dict(state_dir=self.root, fetcher=self.fetch, current_version="1.0.6")

    def manual(self, now=0):
        return uc.check_for_updates(**self.options, now=now)

    def silent(self, now):
        return uc.silent_check_for_updates(**self.options, now=now)

    def badge(self, current="1.0.6"):
        return uc.has_update_badge(state_dir=self.root, current_version=current)

    def test_available_and_upgrade(self):
        result = self.manual()
        self.fetch.assert_called_once_with(uc.VERSION_MANIFEST_URL, 8.0)
        self.assertTrue(result["ok"] and result["has_update"])
        self.assertEqual(result["status"], "update_available")
        self.assertEqual(result["message"], "发现新版本 v1.0.7")
        self.assertEqual(result["app_notes"], "更新说明")
        self.assertEqual(result["download_url"], PAGE)
        self.assertTrue(self.badge())
        self.assertFalse(self.badge("1.0.7"))
        self.assertTrue(self.silent(1)["skipped"])
        self.assertEqual(self.fetch.call_count, 1)

    def test_default_current_and_optional_keys(self):
        extra = dict(library_version="2026.12.29", library_url=PAGE, library_sha256="a"*64)
        data = dict(app_version="1.0.7", download_url=PAGE, **extra)
        self.fetch.return_value = json.dumps(data).encode()
        self.assertEqual(uc.fetch_version_manifest(fetcher=self.fetch), {**data, "app_notes": ""})
        with patch.object(uc.app_version, "VERSION", "1.0.7"):
            result = uc.check_for_updates(state_dir=self.root, fetcher=self.fetch)
            self.assertEqual(result["current_version"], "1.0.7")
            self.assertFalse(result["has_update"])

    def test_up_to_date_clears_badge(self):
        for version in ("1.0.6", "1.0.5"):
            self.fetch.return_value = encode()
            self.manual()
            self.assertTrue(self.badge())
            self.fetch.return_value = encode(app_version=version)
            result = self.manual()
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "up_to_date")
            self.assertEqual(result["message"], "当前已是最新版本")
            self.assertFalse(result["has_update"])
            self.assertFalse(self.badge())

    def test_network(self):
        for error in (HTTPError(PAGE, 500, "private", {}, None), URLError("private"),
                      ConnectionRefusedError("private"), TimeoutError()):
            self.fetch.side_effect = error
            self.assertEqual(self.manual(), dict(ok=False, status="network_error",
                             has_update=False, current_version="1.0.6",
                             error="检查更新失败，请检查网络连接"))

    def test_format(self):
        for raw in (b"{", b"[]", b"null", b"{}", b'{"app_version":"1.0.7"}',
                    json.dumps({"download_url": PAGE}).encode(), b"\xff",
                    encode(app_version="1.0"), encode(download_url="file:///etc/passwd"),
                    encode(app_notes=None), encode().ljust(uc.MAX_MANIFEST_BYTES + 1)):
            self.fetch.return_value = raw
            self.assertEqual(self.manual(), dict(ok=False, status="format_error",
                             has_update=False, current_version="1.0.6", error="版本信息格式无效"))

    def test_stream_limit(self):
        with patch.object(uc, "build_opener") as build:
            stream = build.return_value.open.return_value.__enter__.return_value
            stream.read.return_value = encode().ljust(uc.MAX_MANIFEST_BYTES)
            self.assertEqual(uc.fetch_version_manifest(), MANIFEST)
            req = build.return_value.open.call_args.args[0]
            self.assertTrue(req.get_header("User-agent", "").startswith("ai-periph-monitor/"))
            stream.read.assert_called_once_with(uc.MAX_MANIFEST_BYTES + 1)
            stream.read.return_value += b" "
            with self.assertRaises(uc.ManifestFormatError):
                uc.fetch_version_manifest()

    def test_manifest_and_redirect_urls(self):
        with self.assertRaises(uc.ManifestFormatError):
            uc.fetch_version_manifest(manifest_url="file:///manifest", fetcher=self.fetch)
        self.fetch.assert_not_called()
        handler = uc._HTTPRedirects()
        for target in ("ftp://example.org/app", "file:///app", "http:///missing"):
            with self.assertRaises(uc.ManifestFormatError):
                handler.redirect_request(Request(PAGE), None, 302, "", {}, target)

    def test_daily(self):
        day = 86400
        first = self.silent(0)
        self.assertTrue(first["checked"] and first["ok"] and first["show_badge"])
        self.assertFalse(first["popup"])
        self.fetch.assert_called_once_with(uc.VERSION_MANIFEST_URL, 5.0)
        self.assertEqual(self.silent(day - 1), dict(checked=False, skipped=True,
                                                  show_badge=True, popup=False))
        self.assertEqual(self.fetch.call_count, 1)
        self.fetch.return_value = encode(app_version="1.0.6")
        self.assertFalse(self.silent(day + 1)["show_badge"])
        self.assertEqual(self.fetch.call_count, 2)

    def test_failures_preserve_badge_and_interval(self):
        self.manual()
        self.fetch.side_effect = [TimeoutError(), b"invalid"]
        for now in (86400, 172800):
            self.assertEqual(self.silent(now), dict(checked=True, skipped=False, ok=False,
                                                   show_badge=True, popup=False))
            count = self.fetch.call_count
            self.assertTrue(self.silent(now + 1)["skipped"])
            self.assertEqual(self.fetch.call_count, count)

    def test_first_failure(self):
        self.fetch.side_effect = ConnectionError()
        self.assertFalse(self.silent(0)["show_badge"])
        self.assertTrue(self.silent(60)["skipped"])
        self.assertEqual(self.fetch.call_count, 1)

    def test_corrupt_state(self):
        path = self.root / "update_state.json"
        for content in (b"\xff", b"{", b"[]", b'{"last_checked_at":"invalid"}'):
            path.write_bytes(content)
            self.assertFalse(self.badge())
            self.assertIsNone(uc.get_cached_update_info(state_dir=self.root))
            self.assertTrue(self.silent(0)["show_badge"])
            self.assertEqual(uc.get_cached_update_info(state_dir=self.root)["latest_version"], "1.0.7")

    def test_replace_failure_leaves_previous_file(self):
        self.manual()
        self.fetch.return_value = encode(app_version="1.0.6")
        with patch.object(uc.os, "replace", side_effect=PermissionError()):
            self.assertTrue(self.manual()["ok"])
        self.assertTrue(self.badge())
        self.assertEqual(list(self.root.iterdir()), [uc.state_file_path(self.root)])

    @patch.object(uc.webbrowser, "open", return_value=True)
    def test_browser(self, browser):
        self.manual()
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "", "http://",
                    "https://bad host/", "https://[", "http://host:99999", "https://user@host"):
            self.assertFalse(uc.open_download_page(bad))
        browser.assert_not_called()
        self.assertTrue(uc.open_download_page(PAGE))
        browser.assert_called_once_with(PAGE)


if __name__ == "__main__":
    unittest.main()
