"""One cross-process acquisition, atomic snapshots, and last-good battery values.

Consumers poll the small snapshot, never clear known values during a scan, and
never represent a retained value as a fresh hardware measurement.
"""
from contextlib import contextmanager
from dataclasses import asdict, fields, replace
import json
import os
from pathlib import Path
import tempfile
import time
import uuid

import battery
import device_io
import tray_common as tc

_memory = {}
BATTERY_LABELS = frozenset(('', '空', '低', '中', '满')) | frozenset(
    f'{n}/{total} 档' for total in (4, 5) for n in range(total+1)
) | frozenset(f'约 {n}%' for n in range(0, 101, 5))


def snapshot_path():
    return Path(tc.DATA_DIR) / 'battery_snapshot_v1.json'


def empty_snapshot():
    return dict(revision='', scanned_at=0, readings=[])


def level_text(row):
    """Keep explicit estimates and non-percentage readings intact."""
    return getattr(row, 'level_label', '') or (f'{row.level}%' if row.level is not None else '--')


def due(snapshot=None):
    snapshot = load_snapshot() if snapshot is None else snapshot
    age = time.time() - snapshot['scanned_at']
    interval = max(1, int(tc.load_config().get('interval', 60)))
    return not snapshot['revision'] or age < 0 or age >= interval


def load_snapshot():
    path = snapshot_path()
    try:
        data = json.loads(path.read_text(encoding='utf8'))
        if not isinstance(data, dict) or not isinstance(data.get('readings'), list):
            raise ValueError('Invalid snapshot')
        if not isinstance(data.get('revision'), str) or not isinstance(data.get('scanned_at'), (int, float)):
            raise ValueError('Invalid snapshot metadata')
        # Validate records before replacing the in-process fallback.
        readings_from(data)
        # Older builds stored the two endpoints as separate cards. Resolve them
        # before the first paint, even if the next collection isn't due yet.
        data['readings'] = _merge_harpe_links(data['readings'])
        memory = _memory.get(str(path))
        if memory and memory['scanned_at'] > data['scanned_at']:
            return memory
        _memory[str(path)] = data
        return data
    except (OSError, ValueError, TypeError, KeyError):
        return _memory.get(str(path), empty_snapshot())


def readings_from(snapshot):
    known = {f.name for f in fields(battery.DiscoveredReading)}
    result = []
    for item in snapshot['readings']:
        if not isinstance(item, dict):
            raise ValueError('Invalid device record')
        r = battery.DiscoveredReading(**{k:v for k,v in item.items() if k in known})
        if not isinstance(r.key, str) or not r.key:
            raise ValueError('Invalid device key')
        if r.level is not None and (type(r.level) is not int or not 0 <= r.level <= 100):
            raise ValueError('Invalid percentage')
        voltage_label = (r.level is None and type(r.voltage_mv) is int
                         and 2500 <= r.voltage_mv <= 4500
                         and r.level_label == f'{r.voltage_mv/1000:.2f}V')
        if r.level_label not in BATTERY_LABELS and not voltage_label:
            raise ValueError('Invalid battery category')
        if r.updated_at is not None and not isinstance(r.updated_at, (int, float)):
            raise ValueError('Invalid timestamp')
        if r.stale and (r.level is not None or r.level_label):
            # Only carry the value into the display. The raw snapshot keeps
            # the original measurement, timestamp and latest failure reason.
            r = replace(r, status='', voltage_mv=None, detail='', extra='')
        result.append(r)
    return result


def _paired_id(record):
    if record.get('paired_vid_pid'):
        return record['paired_vid_pid']
    # Snapshots from earlier versions stored this only in the subtitle.
    subtitle = record.get('subtitle', '')
    if subtitle.startswith('配对型号 '):
        return subtitle.split(' ', 2)[1]
    return ''


def _merge_harpe_links(rows):
    """Use the Omni selection key across USB charging and wireless operation."""
    radio = next((r for r in rows if r['key'] == battery.OMNI_MOUSE_KEY), None)
    if radio is None or _paired_id(radio) != battery.HARPE_PAIRED_ID:
        return rows
    usb = next((r for r in rows if r['key'] == battery.HARPE_USB_KEY), None)
    if usb is None:
        return rows

    def live(row):
        return row.get('level') is not None and not row.get('stale')

    # Two independent replies can be two physical mice of the same model.
    if live(radio) and live(usb):
        return rows
    if live(radio):
        return [r for r in rows if r is not usb]

    # Prefer the live cable reading. If neither endpoint replied, keep only
    # the newest actual measurement, including a genuine zero percent.
    best = usb
    if not live(usb) and radio.get('level') is not None and (
            usb.get('level') is None or (radio.get('updated_at') or 0) > (usb.get('updated_at') or 0)):
        best = radio
    merged = dict(best, key=radio['key'], title=radio['title'],
                  paired_vid_pid=battery.HARPE_PAIRED_ID, connection='HID',
                  subtitle='硬件 ID 0B05:1A92 · USB 有线')
    if live(usb):
        merged['detail'] = usb.get('detail', '').replace('ASUS ROG 无线协议', 'ASUS ROG USB协议')
    return [merged if r is radio else r for r in rows if r is not usb]


def merge_snapshot(previous, incoming, now, error='', presence=None):
    # Keep raw status in storage so repeated failures do not accumulate labels.
    old = {r['key']:dict(r) for r in previous['readings']}
    seen = set()
    for reading in incoming:
        if not reading.key:
            continue
        seen.add(reading.key)
        cached = old.get(reading.key)
        if cached and reading.paired_vid_pid and reading.paired_vid_pid != _paired_id(cached):
            cached = None
        if reading.title == battery.peripheral.mk.GENERIC and any(
                reason in reading.error for reason in ('未收录的键盘型号签名', '配对型号已变化')):
            cached = None
        valid = type(reading.level) is int and 0 <= reading.level <= 100
        sleeping = '休眠' in reading.status or reading.stale
        if (valid or reading.level_label) and not sleeping:
            old[reading.key] = asdict(replace(reading, updated_at=now, stale=False))
        elif cached is not None and (cached.get('level') is not None or
                                     cached.get('level_label') and not reading.key.startswith('XINPUT:')):
            cached.update(stale=True, error=reading.error or reading.status or '本次读取未成功')
            # Custom model names can change while a mouse is asleep.
            if reading.title == battery.peripheral.mk.GENERIC:
                cached['error'] = '键盘暂未回复，等待下次更新'
            elif not (reading.key == battery.gpw.KEY and
                      reading.title == battery.KNOWN_DEVICE_MODELS[battery.gpw.RECEIVER]):
                # A sleeping C539 mouse cannot return its firmware name.
                cached['title'] = reading.title
        elif valid:
            old[reading.key] = asdict(replace(reading, stale=True))
        else:
            old[reading.key] = asdict(replace(reading, level=None, stale=False))
    presence = presence or {}
    for key in old.keys() - seen:
        # A receiver collection still exists even when its paired slot is empty.
        if key in presence.get('excluded_keys', ()):
            del old[key]
            continue
        if (key in presence.get('unverified_omni_keys', ()) and old[key].get('level') is None
                and not _paired_id(old[key])):
            del old[key]
            continue
        # Absence after a successful enumeration is a disconnect, not a failed
        # battery read. Keep only devices whose connection is still present or
        # could not be checked reliably in this scan.
        bt = key.startswith('BT:')
        retained = (error or
                    (key.startswith('XINPUT:') and presence.get('xinput_error')) or
                    (bt and (presence.get('bt_error') or key in presence.get('bt_unknown', ()))) or
                    (not bt and (key in presence.get('hid_keys', ()) or
                                 key[:9] in presence.get('hid_unknown', ()))))
        if retained:
            if key.startswith('XINPUT:'):
                # A slot can be reassigned: never retain its old category as live.
                old[key].update(level_label='', error=error or presence.get('xinput_error') or '等待手柄更新')
                continue
            old[key].update(stale=old[key].get('level') is not None or bool(old[key].get('level_label')),
                            error=error or (presence.get('bt_error') if bt else '') or
                                  '设备仍存在或连接状态暂时未知，等待电量更新')
        else:
            del old[key]
    # The cable can be unplugged one scan before the radio wakes. Keep the
    # percentage and measurement time, but don't keep the wired transport.
    radio = old.get(battery.OMNI_MOUSE_KEY)
    if (radio and radio.get('connection') == 'HID' and _paired_id(radio) == battery.HARPE_PAIRED_ID
            and battery.HARPE_USB_KEY not in old and not error):
        radio.update(connection='2.4G', subtitle='配对型号 0B05:1A94 · 接收器 0B05:1ACE')
    return dict(revision=uuid.uuid4().hex, scanned_at=now, readings=_merge_harpe_links(list(old.values())))


def save_snapshot(data):
    path = snapshot_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # A failed disk write must not erase the current process's last-good values.
    _memory[str(path)] = data
    write_atomic_json(path, data)
    import xingxu_bridge
    return xingxu_bridge.sync()


def write_atomic_json(path, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf8', dir=path.parent,
                                         prefix=path.stem + '_', suffix='.tmp', delete=False) as f:
            temporary = f.name
            json.dump(data, f, ensure_ascii=False, allow_nan=False)
        # Windows readers can briefly hold a non-delete-sharing handle while
        # reading JSON. Retry the atomic rename; never truncate the live file.
        for attempt in range(10):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(.02)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def acquisition_lock(timeout_ms=0):
    kernel = device_io.kernel
    handle = kernel.CreateMutexW(None, False, 'Local\\DeviceBatteryViewer.SharedAcquisitionV1')
    if not handle:
        raise OSError('无法建立共享采集锁')
    acquired = False
    try:
        acquired = kernel.WaitForSingleObject(handle, timeout_ms) in (0, 0x80)
        yield acquired
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def collect(force=False, *, wait_for_publication=False):
    requested_at = time.time()
    with acquisition_lock(60_000 if wait_for_publication else 0) as acquired:
        previous = load_snapshot()
        if not acquired:
            if wait_for_publication:
                raise TimeoutError('等待正在进行的电量采集超时')
            return previous  # The active collector will publish to every consumer.
        now = time.time()
        interval = max(1, int(tc.load_config().get('interval', 60)))
        age = now - previous['scanned_at']
        if previous['revision'] and ((not force and 0 <= age < interval)
                                     or requested_at < previous['scanned_at'] <= now):
            if wait_for_publication:
                # Another collector completed while we waited. Reuse its reading
                # and publish with this launcher's path and the current tray state.
                import xingxu_bridge
                if not xingxu_bridge.sync():
                    raise OSError('无法发布星叙桥接文件')
            return previous
        error = ''
        presence = {}
        try:
            incoming = battery.discover_and_read_all(include_bt=True, presence=presence)
        except Exception as exc:
            incoming, error = [], f'采集暂时失败：{exc}'
        data = merge_snapshot(previous, incoming, time.time(), error, presence)
        try:
            published = save_snapshot(data)
        except OSError:
            if wait_for_publication:
                raise
        else:
            if wait_for_publication and not published:
                raise OSError('无法发布星叙桥接文件')
        return data
