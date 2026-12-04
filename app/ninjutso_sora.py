"""Battery status on the NinjaForce Sora V2 1K and V3 receivers."""
import time

from am_battery import feature_report_ids

RECEIVER = (0x093A, 0xEB02)
MODEL = 'Ninjutso Sora V3 鼠标'
REPORT_ID = 6
V2_RECEIVER = (0x1915, 0xAE1C)
V2_MODEL = 'Ninjutso Sora V2 鼠标（1K 接收器）'
V2_REQUEST = bytes.fromhex('05 15 00 00 01').ljust(32, b'\0')


def matches(iface):
    if (iface.vid, iface.pid) == V2_RECEIVER:
        # The descriptor's maximum may include the much larger settings report.
        return (iface.usage_page, iface.usage) == (0xFFA0, 1) and 32 <= iface.feature_len <= 704
    return ((iface.vid, iface.pid) == RECEIVER and (iface.usage_page, iface.usage) == (0xFF01, 1)
            and 16 <= iface.feature_len <= 65)


def _query(dev, size, command):
    packet = bytes((REPORT_ID, command, 0, 0, 1)).ljust(size, b'\0')
    for delay in (0.03, 0.06, 0.06, 0.06):
        dev.set_feature_report(packet)
        time.sleep(delay)
        try:
            reply = dev.get_feature_report(REPORT_ID, size)
        except OSError:
            continue
        if (reply and len(reply) >= 16 and reply[:2] == packet[:2]
                and 1 <= reply[6] <= 8):
            return reply
    return b''


def _v2_status(dev):
    for _ in range(3):
        dev.set_feature_report(V2_REQUEST)
        time.sleep(0.09)
        raw = dev.get_feature_report(5, len(V2_REQUEST))
        if len(raw) != len(V2_REQUEST) or raw[:2] != V2_REQUEST[:2] or raw == V2_REQUEST:
            continue
        level, charging, full, online = raw[9:13]
        if online != 1 or level > 100 or charging > 1 or full > 1:
            return None, raw
        # Some firmware encodes a full battery as zero. An explicit full flag
        # distinguishes it from an unavailable sample.
        if full and level in (0, 100):
            return (100, 'full', V2_MODEL), raw
        if full or level == 0:
            return None, raw
        return (level, 'charging' if charging else 'discharging', V2_MODEL), raw
    return None, b''


def read(dev, iface):
    if (iface.vid, iface.pid) == V2_RECEIVER:
        if not matches(iface) or 5 not in feature_report_ids(dev):
            raise ValueError('Sora V2 1K 无线管理接口未声明电量报告 05')
        return _v2_status(dev)
    if not matches(iface) or REPORT_ID not in feature_report_ids(dev):
        raise ValueError('Sora V3 无线管理接口未声明电量报告 06')
    level = _query(dev, iface.feature_len, 0x12)
    if not level or level[8] > 100:
        return None, level
    try:
        charge = _query(dev, iface.feature_len, 0x11)
    except OSError:
        charge = b''
    status = {0: 'discharging', 1: 'charging'}.get(charge[8], 'unknown') if charge else 'unknown'
    return (level[8], status, MODEL), level
