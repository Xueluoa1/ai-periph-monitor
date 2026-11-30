"""Validate the shared HID implementation without touching hardware."""
import ctypes
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import hid_win as hw


class HidLifecycleTests(unittest.TestCase):
    def device(self):
        dev = object.__new__(hw.HidDevice)
        dev._caps = SimpleNamespace(InputReportByteLength=17)
        dev._read_handle, dev._read_event = 101, 102
        return dev

    def test_diagnostics_import_same_hid_module_as_application(self):
        root = Path(__file__).resolve().parents[1]
        check = ("import importlib,sys; from pathlib import Path; "
                 "sys.path.insert(0,sys.argv[1]); importlib.import_module(sys.argv[2]); "
                 "import hid_win; assert Path(hid_win.__file__).resolve() == Path(sys.argv[3])")
        for name in ('peripheral_diagnostic','am_diagnostic'):
            with self.subTest(name=name):
                subprocess.run([sys.executable,'-I','-c',check,str(root/'tools'/name),
                                name,str(Path(hw.__file__).resolve())], check=True, timeout=15)

    def test_cancel_waits_for_completion(self):
        with patch.object(hw, 'kernel32') as api:
            self.device()._cancel_read(hw.OVERLAPPED())
        self.assertEqual([c[0] for c in api.mock_calls], ['CancelIoEx', 'GetOverlappedResult'])
        self.assertIs(api.GetOverlappedResult.call_args.args[-1], True)

    def test_pending_read_cleanup_on_stop_exception_and_normal_stop(self):
        for raising in (False, True):
            with self.subTest(raising=raising):
                dev = self.device()
                api = Mock(ReadFile=Mock(return_value=False))
                stop = Mock(side_effect=ValueError('stop failed')) if raising else lambda: True
                with patch.object(hw, 'kernel32', api), patch.object(ctypes, 'get_last_error', return_value=hw.ERROR_IO_PENDING):
                    if raising:
                        with self.assertRaisesRegex(ValueError, 'stop failed'):
                            dev.read_input(stop_flag=stop)
                    else:
                        self.assertIsNone(dev.read_input(stop_flag=stop))
                api.CancelIoEx.assert_called_once()
                self.assertIs(api.GetOverlappedResult.call_args.args[-1], True)

    def test_synchronous_read_does_not_cancel(self):
        api = Mock(ReadFile=Mock(return_value=True))
        with patch.object(hw,'kernel32',api):
            self.assertEqual(self.device().read_input(), b'')
        api.CancelIoEx.assert_not_called()

    def test_pending_timeout_cleans_up(self):
        api = Mock(ReadFile=Mock(return_value=False))
        with patch.object(hw,'kernel32',api), patch.object(ctypes,'get_last_error',return_value=hw.ERROR_IO_PENDING), patch.object(hw.time,'monotonic',side_effect=[0,2]):
            self.assertIsNone(self.device().read_input(timeout_ms=1))
        api.CancelIoEx.assert_called_once()
        self.assertIs(api.GetOverlappedResult.call_args.args[-1], True)


if __name__ == '__main__':
    unittest.main()
