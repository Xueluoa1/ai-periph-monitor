"""Log 4b227547 identity/battery, synthetic settings exchanges and Windows widget layout."""
import ctypes
import json
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import battery
import desktop_widget as widget
import eweadn_settings as s9
import mouse_settings as ms
import receiver_battery as receivers
import shared_readings as shared
import tray_common as tc
import wireless_battery as wireless


class S9Device:
    def __init__(self):
        self.sensor = bytearray.fromhex('01302301020000000201')
        self.table = bytearray(64)
        self.table[1:7] = bytes.fromhex('0f001f002f00')
        self.table[16:25] = bytes.fromhex('ff000000ff000000ff')
        self.writes = []
        self.ignore_settings = False

    def value_caps(self, kind):
        return [SimpleNamespace(ReportID=3)]

    def set_feature_report(self, data):
        assert len(data) == 64 and data[1] == sum(data[2:]) % 256
        self.request = data
        command, offset = data[5:7]
        if command in (0x35, 0x3a):
            self.writes.append(data)
            if self.ignore_settings:
                return
            if command == 0x35:
                assert offset == 1 and data[3] == 1
                self.sensor[1] = (self.sensor[1] & ~7) | data[7]
            else:
                assert offset == 0 and data[3] == 6
                self.sensor[2] = data[7]
                i = (data[7] >> 4) - 1
                self.table[1+2*i:3+2*i] = data[8:10]
                self.table[16+3*i:19+3*i] = data[10:13]

    def get_feature_report(self, report, length):
        seq, cmd, addr = self.request[4:7]
        if cmd == 0x47:
            return bytes.fromhex('0350000b014701').ljust(64, b'\0')
        if cmd == 0x4f and addr in (0x80, 0x81):
            raw = ('0350000b0200030109000000000e0101' if addr == 0x80
                   else '0350000b020151210701906504a55a')
            return bytes.fromhex(raw).ljust(64, b'\0')
        if cmd == 0x4f and addr == 0x40:
            body = self.sensor
        elif cmd == 0x4f and 0x41 <= addr <= 0x47:
            assert seq == addr - 0x41
            body = self.table[seq*10:seq*10+10]
        else:
            body = b''
        return (bytes([3, 0x50, 0, len(body), seq, addr & 63]) + body).ljust(64, b'\0')


class S9Tests(unittest.TestCase):
    def setUp(self):
        self.iface = SimpleNamespace(vid=0x372e, pid=0x1026, path='fixture', usage_page=0xff00,
                                     usage=1, feature_len=64, output_len=0, input_len=0)
        self.mouse = ms.Mouse('fixture', s9.NAME, '372E:1026', 's9pro', (s9.MODEL_ID,), interface=self.iface)
        self.dev = S9Device()
        for p in (patch.object(s9.wire.time, 'sleep'), patch.object(s9, 'interface', return_value=self.iface),
                  patch.object(s9.hid_win, 'HidDevice', return_value=MagicMock(__enter__=lambda _: self.dev))):
            p.start()
            self.addCleanup(p.stop)

    def test_logged_identity_and_battery_then_seven_fragment_table(self):
        self.assertEqual(s9.wire.read(self.dev, self.iface)[0], (81, 'discharging', s9.NAME))
        state = ms.read(self.mouse)
        self.assertEqual(state.stages, [(800,800), (1600,1600), (2400,2400)])
        self.assertEqual((state.active, state.protocol_data.rate), (1, 1000))
        self.assertEqual(self.dev.writes, [])

    def test_set_current_dpi_activate_other_stage_and_switch_wireless_rate(self):
        state = ms.read(self.mouse)
        updated = ms.apply(state, 1, 3200, False)
        self.assertEqual(self.dev.writes[-1][5:13].hex(), '3a00233f0000ff00')
        self.assertEqual(updated.colors, state.colors)
        updated = ms.apply(updated, 0, None, True)
        self.assertEqual(updated.active, 0)
        for rate in (8000, 125, 8000):
            updated = s9.apply(updated, rate=rate)
            self.assertEqual(self.dev.writes[-1][5:8], bytes((0x35, 1, s9.RATE_CODES[rate])))
            self.assertEqual(updated.protocol_data.rate, rate)

    def test_stale_invalid_and_failed_readback(self):
        state = ms.read(self.mouse)
        with self.assertRaises(ValueError):
            s9.apply(state, 0, 4000)
        with self.assertRaises(ValueError):
            s9.apply(state, rate=333)
        self.dev.sensor[9] = 2
        with self.assertRaisesRegex(ValueError, '变化'):
            s9.apply(state, rate=500)
        self.assertEqual(self.dev.writes, [])
        self.dev.sensor[9] = 1
        self.dev.ignore_settings = True
        with self.assertRaisesRegex(ValueError, '读回'):
            s9.apply(state, rate=500)
        self.assertEqual(len(self.dev.writes), 1)


class OtherDevices(unittest.TestCase):
    def test_scope_rx_receiver_query_and_echo(self):
        d = SimpleNamespace(vid=0x0b05,pid=0x1a07,path='usb#mi_01',usage_page=0xff00,usage=1,
                            input_len=65,output_len=65,feature_len=0)
        dev = MagicMock()
        query = b'\x00\x12\x01'.ljust(65, b'\0')
        raw = bytearray(query)
        raw[6], raw[9] = 63, 1
        dev.read_input.side_effect = [query, bytes(raw)]
        self.assertTrue(battery._is_candidate_interface(d, []))
        result = receivers.query(dev, d)
        self.assertEqual((result.level,result.status), (63, 'charging'))
        dev.write_output.assert_called_once_with(query, use_hidd=False)
        self.assertIsNone(receivers.decode('rog_scope_rx_tkl', query))
        d.path = 'usb#mi_00'
        self.assertFalse(receivers.matches(d))

    def test_shared_mchose_model_and_unrelated_receiver(self):
        d = SimpleNamespace(vid=0x3837, pid=0x1020, usage_page=0xff01, usage=1,
                            feature_len=65, product='Wireless Receiver', path='hid')
        payload = bytearray(19)
        payload[:4] = bytes.fromhex('37381041')
        payload[9] = 82
        raw = b'\x11\xf9' + bytes(x ^ 255 for x in payload)
        with patch.object(wireless.hw, 'HidDevice') as hw, patch.object(wireless.time, 'sleep'):
            hw.return_value.__enter__.return_value.get_feature_report.return_value = raw
            result = wireless.read(d, battery.BatteryResult)
        self.assertEqual((result.level,result.extra['model_name']), (82,'迈从 MCHOSE A7 Ultra (RE) 鼠标'))
        d.vid = 0x5253
        self.assertEqual(wireless.route(d), 'mchose_checked')
        dev = MagicMock()
        dev.value_caps.return_value = [SimpleNamespace(ReportID=2)]
        self.assertIsNone(wireless.query(dev, d, wireless.route(d)))
        dev.set_feature_report.assert_not_called()
        dev.value_caps.return_value = [SimpleNamespace(ReportID=0x12)]
        dev.get_feature_report.return_value = b'\x12' + raw[1:]
        with patch.object(wireless.time,'sleep'):
            self.assertEqual(wireless.query(dev, d, wireless.route(d))[0][0], 82)
        self.assertEqual(dev.set_feature_report.call_args.args[0][0],0x12)
        d.product = 'MCHOSE A7 Ultra(RE) 2.4G Receiver'
        self.assertEqual(wireless.route(d), 'mchose')
        self.assertEqual(wireless.mchose_battery_reply(raw, d)[0], 82)

    def test_sleep_retains_keyboard_until_disconnect_or_different_pair(self):
        awake = battery.DiscoveredReading('3554:FA09:FF02','已识别的键盘','2.4G',level=0)
        original = shared.merge_snapshot(shared.empty_snapshot(), [awake], 100)
        sleep = replace(awake,title=battery.peripheral.mk.GENERIC,level=None,error='未在线')
        saved = shared.merge_snapshot(original, [sleep], 180)
        restored, = shared.readings_from(saved)
        self.assertEqual((restored.title,restored.level,restored.updated_at,restored.stale),
                         (awake.title,0,100,True))
        self.assertNotIn('配对', restored.status + restored.detail)
        wake, = shared.readings_from(shared.merge_snapshot(saved,[replace(awake,level=9)],200))
        self.assertEqual((wake.level,wake.stale,wake.updated_at),(9,False,200))
        new_pair = replace(sleep, error='未收录的键盘型号签名：01')
        self.assertIsNone(shared.readings_from(shared.merge_snapshot(saved,[new_pair],200))[0].level)
        self.assertEqual(shared.merge_snapshot(saved, [], 200)['readings'], [])


class WidgetTests(unittest.TestCase):
    def test_menu_repaints_without_focus_or_another_click(self):
        import tkinter as tk
        root = tk.Tk()
        self.addCleanup(root.destroy)
        config = dict(tc.DEFAULT_CONFIG, desktop_widget=True, widget_compact=False,
                      widget_mode='desktop', widget_background_alpha=0)
        reading = battery.DiscoveredReading('test', '测试键盘', '2.4G', level=48, status='放电中')
        snapshot = shared.merge_snapshot(shared.empty_snapshot(), [reading], 100)
        timers = {}
        after = root.after
        with ExitStack() as stack:
            def mock(obj, name, **kw):
                return stack.enter_context(patch.object(obj, name, **kw))
            mock(tk, 'Tk', return_value=root)
            mock(widget, 'MUTEX_WIDGET', new='Local\\WidgetMenu'+uuid4().hex)
            mock(tc, 'load_config', side_effect=lambda: dict(config))
            mock(tc, 'save_config', side_effect=config.update)
            mock(tc, 'is_tray_running', return_value=True)
            mock(shared, 'load_snapshot', return_value=snapshot)
            collect = mock(shared, 'collect', return_value=snapshot)
            # Finish each worker deterministically; pump still consumes the queue.
            mock(widget.threading, 'Thread', side_effect=lambda target, args, daemon:
                 SimpleNamespace(start=lambda: target(*args)))
            mock(root, 'mainloop')
            mock(root, 'after', side_effect=lambda ms, fn: after(ms, fn) if ms == 'idle'
                 else timers.update({fn.__name__:fn}))
            errors = mock(root, 'report_callback_exception')
            paint = mock(widget.widget_text, 'paint', wraps=widget.widget_text.paint)
            mock(widget.widget_menu.user, 'SetForegroundWindow')
            select = mock(widget.widget_menu.user, 'TrackPopupMenu')
            widget.run_widget()
            timers['init_win32']()
            root.update()
            back = root.nametowidget('.backdrop')

            def choose(command):
                select.return_value = command
                paint.reset_mock()
                back.lift()
                back.event_generate('<ButtonRelease-3>', x=10, y=10)
                root.update()
                self.assertTrue(paint.called)
                return [entry[0].text for entry in paint.call_args.args[2]]

            self.assertIn('48%', choose(1))  # same snapshot, startup scan still busy
            timers['pump']()
            self.assertEqual([c.kwargs['force'] for c in collect.call_args_list], [False, True])
            for compact in (True, False):
                runs = choose(4)
                self.assertEqual(config['widget_compact'], compact)
                self.assertIn('48%', runs)
                self.assertIn('测试键盘', runs)
                self.assertEqual('放电中' in runs, not compact)
            self.assertIn('48%', choose(0))  # dismiss without a selection
            failed = replace(reading, level=None, error='timeout')
            snapshot.update(shared.merge_snapshot(snapshot, [failed], 160))
            timers['pump']()
            root.update()
            texts = [entry[0].text for entry in paint.call_args.args[2]]
            self.assertIn('48%', texts)
            self.assertNotIn('放电中', texts)
            self.assertNotIn('在线', texts)
            self.assertNotIn('上次电量', ''.join(texts))
            errors.assert_not_called()

    def test_legacy_alpha_migration_preserves_explicit_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            path.write_text(json.dumps(dict(widget_alpha=79,widget_background_alpha=0)))
            with patch.object(tc,'CONFIG_PATH',str(path)):
                cfg = tc.load_config()
            self.assertEqual((cfg['widget_background_alpha'], cfg['widget_data_alpha']), (0,79))

    def test_real_widget_layers_and_relayout_after_device_added(self):
        import tkinter as tk
        root = tk.Tk()
        self.addCleanup(root.destroy)
        config = dict(tc.DEFAULT_CONFIG, desktop_widget=True, widget_x=20, widget_y=50,
                      widget_background_alpha=0, widget_data_alpha=20)
        data = shared.empty_snapshot()
        timers = {}
        real_after = root.after
        with ExitStack() as stack:
            def mock(obj, name, **kw):
                return stack.enter_context(patch.object(obj,name,**kw))
            mock(tk,'Tk',return_value=root)
            mock(widget,'MUTEX_WIDGET',new='Local\\WidgetTest'+uuid4().hex)
            mock(tc,'load_config',side_effect=lambda: dict(config))
            mock(shared,'load_snapshot',side_effect=lambda:data)
            mock(shared,'collect',side_effect=lambda **kwargs:data)
            mock(root,'mainloop')
            mock(root,'after',side_effect=lambda ms,fn: real_after(ms,fn) if ms == 'idle'
                 else timers.update({fn.__name__:fn}))
            errors = mock(root,'report_callback_exception')
            painter = mock(widget.widget_text,'paint',wraps=widget.widget_text.paint)
            widget.run_widget()
            root.update_idletasks()
            timers['init_win32']()
            root.update()
            back = root.nametowidget('.backdrop')
            ink = root.nametowidget('.textsurface')
            self.assertEqual(widget.window_rect(root), widget.window_rect(ink))
            self.assertTrue(painter.called)
            self.assertEqual(painter.call_args.args[-1],20)
            self.assertIn('设备电量',[entry[0].text for entry in painter.call_args.args[2]])
            self.assertAlmostEqual(float(back.attributes('-alpha')), 0, places=2)
            self.assertAlmostEqual(float(root.attributes('-alpha')), .2, places=2)
            self.assertTrue(root.attributes('-transparentcolor'))
            self.assertEqual(widget.window_rect(root), widget.window_rect(back))
            config.update(widget_data_alpha=100,widget_background_alpha=63)
            timers['pump']()
            self.assertAlmostEqual(float(back.attributes('-alpha')), .63, places=2)
            self.assertAlmostEqual(float(root.attributes('-alpha')), 1, places=2)
            root.update()
            self.assertEqual(painter.call_args.args[-1],100)
            # Exercise an actual secondary monitor when Windows reports one.
            from ctypes import wintypes
            displays = []
            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
            def monitor(handle, dc, rect, unused):
                r = rect.contents
                displays.append((r.left,r.top,r.right,r.bottom))
                return True
            self.assertTrue(widget.USER32.EnumDisplayMonitors(None,None,monitor,0))
            for screen in displays:
                if screen[0] <= 0 < screen[2] and screen[1] <= 0 < screen[3]:
                    continue
                x, y = screen[0] + 50, screen[1] + 50
                root.geometry(f'+{x}+{y}')
                root.update()
                self.assertEqual(widget.window_rect(root)[:2], (x,y))
                devices = [battery.DiscoveredReading(str(i),'测试键盘','2.4G',level=70) for i in range(3)]
                data = shared.merge_snapshot(data,devices,60)
                timers['pump']()
                root.update()
                self.assertEqual(widget.window_rect(root)[:2], (x,y))
                self.assertEqual(widget.window_rect(root), widget.window_rect(back))
                self.assertEqual(widget.window_rect(root), widget.window_rect(ink))
            for index, (left, right, x) in enumerate([(-1920,0,-900),(1920,3840,1950)]):
                # Replay a foreground window on a secondary display on single-monitor CI.
                rect = (x, 100, x + root.winfo_width(), 101 + root.winfo_height())
                area = (left, 0, right, 1080)
                reading = battery.DiscoveredReading(str(index),'无线键盘','2.4G',level=70)
                data = shared.merge_snapshot(data,[reading],index+100)
                with patch.object(widget,'window_rect',return_value=rect), \
                        patch.object(widget,'work_area',return_value=area) as lookup, \
                        patch.object(root,'geometry',wraps=root.geometry) as geometry:
                    timers['pump']()
                    lookup.assert_any_call(rect)
                    self.assertTrue(geometry.called)
                    for call in geometry.call_args_list:
                        self.assertTrue(call.args[0].endswith(f'+{x}+100'), call)
                root.update_idletasks()
            from tkinter import ttk
            config.update(widget_size_mode='fixed',widget_width=280,widget_height=180)
            devices = [battery.DiscoveredReading(str(i),'键盘','2.4G',level=80) for i in range(6)]
            data = shared.merge_snapshot(data,devices,300)
            timers['pump']()
            root.update()
            bar, = [child for child in back.winfo_children() if isinstance(child,ttk.Scrollbar)]
            self.assertTrue(bar.winfo_ismapped())
            self.assertEqual(str(bar.cget('orient')), 'vertical')
            self.assertEqual(ttk.Style(root).lookup('Vertical.TScrollbar','background'),'#00b88a')
            before = bar.get()
            bar.tk.call(*bar.tk.splitlist(bar['command']),'moveto',0.8)
            root.update()
            self.assertGreater(bar.get()[0],before[0])
            config.update(widget_background_alpha=0,widget_data_alpha=80)
            timers['pump']()
            root.update()
            self.assertEqual(float(back.attributes('-alpha')),0)
            self.assertEqual(painter.call_args.args[-1],80)
            before = bar.get()
            ink.event_generate('<MouseWheel>',delta=120)
            root.update()
            self.assertLess(bar.get()[0],before[0])
            config.update(widget_size_mode='auto')
            timers['pump']()
            root.update()
            self.assertFalse(bar.winfo_ismapped())
            errors.assert_not_called()


if __name__ == '__main__':
    unittest.main()
