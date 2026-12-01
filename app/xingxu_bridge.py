"""Publish the local, read-only XingXu device feed after a committed change."""
import json
from pathlib import Path
import re
import sys
import time

from app_version import VERSION
from device_io import named_mutex
import tray_common as tc

FILENAME = 'xingxu_bridge_v1.json'
SCHEMA = 'xingxu_periph_bridge_v1'
HWND_BROADCAST = 0xffff
WRITE_MUTEX = r'Local\DeviceBatteryViewer.XingXuBridgeV1'

_KIND_HINTS = (
    ('headset', ('耳机', '耳麦', 'headset', 'headphone', 'earphone', 'earbud', 'buds',
                 'airpods', 'darkrim', 'barracuda', 'arctis', 'inzone', 'pelta',
                 '黑鹰', '梭鱼', 'hecate_g4', 'hecate_g5')),
    ('gamepad', ('手柄', 'gamepad', 'controller', 'xinput', 'dualsense', 'dualshock',
                 'xbox', '八位堂', 'eightbitdo', '8bitdo', 'flydigi', '黑武士')),
    ('keyboard', ('键盘', 'keyboard', 'cyberboard', 'azoth', 'falchion', 'strix scope',
                  'blackwidow', 'ak820', 'hola87', 'hi75', 'rk-g98', 'r75 pro',
                  'black diamond 75', 'gt98', 'g75 pro', 'g75 v2', 'cmk87')),
    ('mouse', ('鼠标', 'mouse', 'harpe', 'keris', 'chakram', 'gladius', 'deathadder',
               'viper', 'basilisk', 'superlight', 'compx', 'vaxee', 'endgame gear',
               'm618xsd', 'vt7 v2', 'vt3s v2', 'mchose_v3', 'darmoshark_telink',
               'atk a9', 'atk x1', 'vxe r1', 'vgn 蜻蜓', '龙鳞', 'am infinity')),
)


def _kind(reading, name):
    if reading.get('is_headset'):
        return 'headset'
    if reading['key'].startswith('XINPUT:'):
        return 'gamepad'
    # Preserve protocol/model evidence when the display name is an arbitrary alias.
    for evidence in (reading['title'], reading.get('detail', ''), reading['subtitle'], name):
        text = evidence.casefold()
        for kind, hints in _KIND_HINTS:
            if any(hint in text for hint in hints):
                return kind
    return 'other'


def _connection(reading):
    key = reading['key']
    if key.startswith('BT:'):
        return 'BT'
    if key.startswith('XINPUT:'):
        return 'XInput'
    hint = reading.get('connection')
    if hint in ('HID', '2.4G', 'BT'):
        return hint
    # Older snapshots have only the original descriptor and protocol name.
    text = ' '.join((reading['subtitle'], reading.get('detail', ''), reading['title'])).casefold()
    if '有线' in text or re.search(r'\bwired\b', text):
        return 'HID'
    if ('蓝牙' in text or 'bluetooth' in text or 'eightbitdo_bt' in text
            or 'eightbitdo_pro3' in text):
        return 'BT'
    if (key.upper().startswith('2.4G:') or re.search(r'2\.4\s*g', text)
            or any(word in text for word in ('接收器', 'dongle', 'receiver', '无线协议', '无线电量协议'))):
        return '2.4G'
    return 'HID'


def build_payload(snapshot, cfg, tray_running):
    threshold = int(cfg.get('notify_threshold', 20))
    custom = cfg.get('custom_models') or {}
    names = cfg.get('device_names') or {}
    hidden = set(cfg.get('hidden_devices') or ())
    devices = []
    for reading in snapshot['readings']:
        key = reading['key']
        if key in hidden:
            continue
        name = custom.get(key) or names.get(key) or reading['title']
        level = reading.get('level')
        if type(level) is not int or not 0 <= level <= 100:
            level = None
        status = reading.get('status', '')
        connection = _connection(reading)
        charging, full = status == '充电中', status == '已充满'
        devices.append(dict(
            key=key, name=name, subtitle=reading['subtitle'], kind=_kind(reading, name),
            connection=connection, level=level, level_label=reading.get('level_label', ''),
            charging=charging, full=full,
            low=(connection != 'XInput' and level is not None and not charging
                 and not full and level <= threshold),
            stale=bool(reading.get('stale')), voltage_mv=reading.get('voltage_mv'),
            status=status, updated_at=reading.get('updated_at'),
        ))
    entry = sys.executable if tc.is_frozen() else Path(__file__).with_name('launcher_main.py')
    return dict(schema=SCHEMA, app_version=VERSION, updated_at=time.time(),
                scanned_at=snapshot['scanned_at'], threshold=threshold, tray_running=tray_running,
                exe_path=str(Path(entry).resolve()), devices=devices)


def _last_export(path):
    try:
        data = json.loads(path.read_text(encoding='utf8'))
        if isinstance(data, dict) and data.get('schema') == SCHEMA and isinstance(data.get('devices'), list):
            return data
    except (OSError, ValueError):
        pass
    return None


def sync(*, stopped=False):
    """Serialize publishers across processes and sample both committed inputs under the lock."""
    try:
        import shared_readings as shared
        path = Path(tc.DATA_DIR) / FILENAME
        with named_mutex(WRITE_MUTEX, 1500):
            payload = _last_export(path) if stopped else None
            if payload is None:
                payload = build_payload(shared.load_snapshot(), tc.load_config(),
                                        not stopped and tc.is_tray_running())
            else:
                payload.update(tray_running=False, updated_at=time.time())
            path.parent.mkdir(parents=True, exist_ok=True)
            shared.write_atomic_json(path, payload)
        msg = tc.USER32.RegisterWindowMessageW(tc.MSG_BRIDGE_UPDATED)
        if msg:
            tc.USER32.PostMessageW(HWND_BROADCAST, msg, 0, 0)
        return True
    except Exception:
        # Optional IPC must not interrupt a scan, a preferences save, or tray exit.
        return False
