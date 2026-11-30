"""Regression cases for signed monitor coordinates and concurrent tray preferences."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import desktop_widget as widget
import my_devices
import tray_common as tc


class WidgetPositionTests(unittest.TestCase):
    def test_saved_secondary_positions_are_absolute(self):
        cases = [
            ((-1920, 0, 0, 1080), -1200, 100),
            ((1920, 40, 3840, 1080), 3100, 600),
            ((-50, -1080, 1550, 0), -20, -800),
            ((0, 1080, 1920, 2120), 90, 1900),
            ((-1920, 0, 0, 1080), -1, 60),
        ]
        for area, x, y in cases:
            with self.subTest(x=x, y=y), patch.object(widget, 'work_area', return_value=area) as lookup:
                cfg = dict(widget_x=x, widget_y=y, widget_position_saved=True)
                self.assertEqual(widget.initial_geometry(cfg, 1), f'310x110+{x}+{y}')
                lookup.assert_called_once_with((x, y, x+1, y+1))

    def test_removed_monitor_and_unset_position(self):
        with patch.object(widget, 'work_area', return_value=(40, 20, 1960, 1060)) as lookup:
            self.assertEqual(widget.initial_geometry({'widget_x':-1,'widget_y':60}, 1),
                             '310x110+1614+80')
            lookup.assert_called_once_with((0, 0, 1, 1))
            self.assertEqual(widget.initial_geometry({'widget_x':3300,'widget_y':2300}, 1),
                             '310x110+1650+950')

    def test_resize_stays_on_selected_work_area(self):
        self.assertEqual(widget.fit_position(-300, 950, 440, 280, (-1920, 0, 0, 1040)),
                         (-440, 760))
        self.assertEqual(widget.fit_position(3730, -90, 330, 230, (1920, -180, 3840, 900)),
                         (3510, -90))
        self.assertEqual(widget.fit_position(3730, -90, 330, 230, (1920, 20, 3520, 820)),
                         (3190, 20))


class UIConfigTests(unittest.TestCase):
    def test_repeated_in_place_edits_persist_alongside_tray_updates(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(tc, 'CONFIG_PATH', str(Path(tmp)/'tray_config.json')):
            cfg = tc.load_config()
            cfg.update(taskbar_devices=[], widget_devices=[])
            edits = my_devices.UIConfigEdits(cfg)
            for i in ('first', 'second'):
                external = tc.load_config()
                external['last_readings'][i] = {'level': 95}
                tc.save_config(external)
                for key in ('hidden_devices','widget_devices','taskbar_devices'):
                    cfg[key].append(i)
                for key in ('custom_models','device_names'):
                    cfg[key][i] = i
                edits.save()
                disk = tc.load_config()
                self.assertEqual(disk['last_readings'][i], {'level':95})
                for key in ('hidden_devices','widget_devices','taskbar_devices','custom_models','device_names'):
                    self.assertIn(i,disk[key])
                    self.assertIsNot(edits.snapshot[key],cfg[key])
