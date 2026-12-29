"""Read-only diagnostics. Never initiate a protocol probe or refresh."""
from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import threading
import webbrowser
import zipfile

from app_version import VERSION

try:
    from tools.peripheral_diagnostic import redaction
except ImportError:
    # Running app/my_devices.py directly puts only app/ on the import path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from tools.peripheral_diagnostic import redaction
    except ImportError:
        try:
            import redaction  # Standalone bundle with the helper at top level.
        except ImportError:
            redaction = None
    finally:
        sys.path.pop(0)

REPORT_SCHEMA_VERSION = 1
GITHUB_ISSUE_URL = "https://github.com/Xueluoa1/ai-periph-monitor/issues/new"
_events = deque(maxlen=200)
_lock = threading.Lock()


def _now():
    return datetime.now(timezone.utc).isoformat()


def record_event(kind: str, message: str, **fields):
    if redaction is None:
        return
    event = redaction.redact_data(dict(timestamp=_now(), kind=kind, message=message, fields=fields))
    with _lock:
        _events.append(event)


def get_recent_events(limit: int = 100) -> list[dict]:
    if limit <= 0 or redaction is None:
        return []
    with _lock:
        tail = list(_events)[-limit:]
    return redaction.redact_data(tail)


def clear_events():
    with _lock:
        _events.clear()


def _live():
    if sys.platform != 'win32':
        return []
    rows = []

    def snapshot():
        import shared_readings
        return shared_readings.load_snapshot()['readings']

    def hid():
        import hid_win
        return [dict(vars(d), connection='HID') for d in hid_win.enumerate_hid()]

    def bluetooth():
        import bt_battery
        return [dict(vars(d), connection='BT', level=d.battery, detail=d.reason,
                     raw_battery_response=d.battery, stale=d.cached)
                for d in bt_battery.connected_devices()]

    def xinput():
        import xinput_battery
        return [dict(name=f'手柄 {d.slot + 1}', connection='XInput', level_label=d.label,
                     detail=d.reason, raw_battery_response=bytes([d.battery_type, d.battery_level]))
                for d in xinput_battery.collect()]

    for source in (snapshot, hid, bluetooth, xinput):
        try:
            rows.extend(dict(row, source=source.__name__) for row in source())
        except Exception:
            record_event('read_failure', '诊断数据源不可用', source=source.__name__)
    return rows


def _library_version():
    try:
        import device_library
        for key in ('get_library_version', 'library_version', 'get_version', 'LIBRARY_VERSION', 'VERSION'):
            value = getattr(device_library, key, None)
            if value:
                return value() if callable(value) else value
    except Exception:
        pass
    return 'builtin'


def _device(row):
    iface = row.get('interface') or {}
    mi, col = redaction.extract_mi_col(iface.get('path') or row.get('path') or '')
    metadata = {k: iface.get(k, row.get(k)) for k in
                ('usage_page', 'usage', 'input_len', 'output_len', 'feature_len')}
    metadata.update(mi=iface.get('mi', row.get('mi', mi)), col=iface.get('col', row.get('col', col)))
    pair = row.get('vid_pid') or row.get('paired_vid_pid') or row.get('subtitle') or ''
    match = re.search(r'([\da-f]{4}):([\da-f]{4})', pair, re.I)

    def identifier(key, index):
        value = row.get(key, iface.get(key))
        if value is None and match:
            value = match[index]
        try:
            return int(value, 16) if isinstance(value, str) else value
        except ValueError:
            return None

    vid, pid = identifier('vid', 1), identifier('pid', 2)
    connection = str(row.get('connection') or str(row.get('key', '')).partition(':')[0]).lower()
    transport = {'bt': 'BT', 'bluetooth': 'BT', '蓝牙': 'BT', 'xinput': 'XInput',
                 'hid': 'HID', 'usb': 'HID', '2.4g': '2.4G'}.get(connection, 'unknown')
    values = {**row, **(row.get('parsed_result') or {})}
    parsed = {k: values.get(k, '') for k in ('level_label', 'status', 'source', 'detail', 'error')}
    parsed.update(level=values.get('level'), voltage_mv=values.get('voltage_mv'),
                  stale=bool(values.get('stale')))
    parsed['ok'] = values.get('ok', bool(parsed['level'] is not None or parsed['level_label']))
    mac = row.get('bluetooth_mac') or row.get('mac')
    if not mac:
        found = re.search(r'(?i)DEV_([a-f0-9]{12})', row.get('instance_id') or row.get('key') or '')
        mac = found[1] if found else ''
    serial = row.get('serial') or row.get('serial_number') or iface.get('serial') or ''
    raw = values.get('raw_battery_response', values.get('raw', ''))
    if isinstance(raw, list) and all(type(v) is int and 0 <= v <= 255 for v in raw):
        raw = bytes(raw)
    return dict(name=row.get('name') or row.get('title') or row.get('product') or '未知设备',
                vid=vid, pid=pid, vid_pid=f'{vid:04X}:{pid:04X}' if None not in (vid, pid) else '',
                connection=transport, interface=metadata,
                serial_hash=redaction.hash_identifier(str(serial)),
                bluetooth_mac_hash=redaction.mac_hash(mac),
                raw_battery_response=raw,
                parsed_result=parsed)


COMPLEX_PROPRIETARY_VIDS = frozenset({
    0x046D, 0x1532, 0x0B05, 0x0E8D, 0x1038, 0x1B1C, 0x045E, 0x054C,
})


def detect_complex_proprietary_devices(devices) -> list[dict]:
    devices = list(devices)
    ok_vid_pids = {d.get('vid_pid') for d in devices
                   if d.get('vid_pid') and d.get('parsed_result', {}).get('ok')}
    flagged = {}
    for device in devices:
        pair = device.get('vid_pid') or ''
        if pair in ok_vid_pids or device.get('parsed_result', {}).get('ok'):
            continue
        page = (device.get('interface') or {}).get('usage_page') or 0
        if isinstance(page, str):
            try:
                page = int(page, 0)
            except ValueError:
                page = 0
        if page >= 0xFF00 or device.get('vid') in COMPLEX_PROPRIETARY_VIDS:
            name = device.get('name') or '未知设备'
            key = ('vid_pid', pair) if pair else ('name', name)
            if key in flagged and flagged[key]['name'] != '未知设备':
                continue
            flagged[key] = dict(name=name, vid_pid=pair, reason='可能使用复杂私有协议，需专用握手或解码逻辑')
    return list(flagged.values())


def collect_diagnostic_data(*, collector=None, device_library_version=None, os_info=None,
                            recent_logs=None, extra_usernames=()) -> dict:
    if redaction is None:
        raise RuntimeError('缺少隐私保护模块，已停止导出')
    data = collector() if callable(collector) else collector
    if data is None:
        data = _live() if collector is None else []
    rows = data['devices'] if isinstance(data, dict) else data
    rows = [r if isinstance(r, dict) else vars(r) for r in rows]
    serials = [str(v) for r in rows for v in
               (r.get('serial'), r.get('serial_number'), (r.get('interface') or {}).get('serial')) if v]
    report = dict(schema_version=REPORT_SCHEMA_VERSION, generated_at=_now(), app_version=VERSION,
                  device_library_version=device_library_version or _library_version(),
                  os_info=os_info or dict(system=platform.system(), release=platform.release(),
                                          version=platform.version(), machine=platform.machine()),
                  devices=[_device(r) for r in rows],
                  recent_logs=get_recent_events() if recent_logs is None else list(recent_logs)[-100:],
                  privacy_notice='序列号和蓝牙 MAC 地址已哈希，用户名、路径、账号和凭据已移除或遮盖。')
    flagged = detect_complex_proprietary_devices(report['devices'])
    report['complex_proprietary_devices'] = flagged
    report['hot_update_warning'] = (
        '检测到未识别设备可能使用复杂私有协议（需专用握手或解码逻辑），无法通过设备库热更新直接添加；'
        '请将此诊断包发给作者，后续通过升级主程序支持。' if flagged else '')
    return redaction.redact_data(report, extra_usernames=extra_usernames, extra_serials=serials)


def render_summary_text(report: dict) -> str:
    info = report['os_info']
    system = ' '.join(map(str, info.values())) if isinstance(info, dict) else info
    lines = ['无线外设电量监视器 · 诊断报告', report['generated_at'],
             f"应用版本 {report['app_version']}  设备库版本 {report['device_library_version']}",
             f"系统 {system}", f"设备记录数 {len(report['devices'])}（同一设备可有多个接口）",
             '', '名称 | VID:PID | 连接 | 原始响应 | 电量 | 状态 | 错误']
    for d in report['devices']:
        p = d['parsed_result']
        level = f"{p['level']}%" if p['level'] is not None else p['level_label']
        status = p['status'] or ('正常' if p['ok'] else '未读取')
        if p['stale']:
            status += '（缓存）'
        cells = (d['name'], d['vid_pid'], d['connection'], d['raw_battery_response'],
                 level, status, p['error'])
        lines.append(' | '.join(str(c) if c not in ('', None) else '—' for c in cells))
    if report.get('hot_update_warning'):
        lines.extend(['', '【复杂私有协议提醒】', report['hot_update_warning'],
                      '仅更新 devices.json 无法添加以下设备的协议支持。'])
        for item in report['complex_proprietary_devices']:
            lines.append(f"- {item['name']} {item['vid_pid']} · {item['reason']}")
    lines.extend(['', '最近日志'])
    for event in report['recent_logs']:
        lines.append(event if isinstance(event, str) else json.dumps(event, ensure_ascii=False))
    return '\n'.join(lines + ['', report['privacy_notice'], ''])


def _default_dir():
    if sys.platform == 'win32':
        import ctypes
        try:
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except (AttributeError, OSError):
            pass
        return Path(tempfile.gettempdir()) / '外设诊断日志'
    return Path(tempfile.gettempdir())


def export_diagnostic_report(output_dir=None, *, collector=None, filename=None, **kwargs) -> dict:
    report = collect_diagnostic_data(collector=collector, **kwargs)
    summary = render_summary_text(report)
    folder = _default_dir() if output_dir is None else Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    name = filename or f"外设诊断_{datetime.now():%Y%m%d_%H%M%S_%f}.zip"
    path = folder / Path(name).with_suffix('.zip').name
    with tempfile.NamedTemporaryFile(dir=folder, suffix='.partial', delete=False) as tmp:
        partial = Path(tmp.name)
    try:
        with zipfile.ZipFile(partial, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('diagnostic_report.json', json.dumps(report, ensure_ascii=False, indent=2))
            archive.writestr('diagnostic_summary.txt', summary.encode('utf-8-sig'))
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    return dict(path=path, report=report, summary=summary)


def open_report_folder(report_path) -> bool:
    if sys.platform != 'win32':
        return False
    try:
        subprocess.Popen(['explorer.exe', '/select,', str(report_path)])
        return True
    except OSError:
        return False


def open_github_feedback(url: str = GITHUB_ISSUE_URL) -> bool:
    try:
        return webbrowser.open(url)
    except (OSError, webbrowser.Error):
        return False
