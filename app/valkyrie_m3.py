"""VK M3 Series wireless identity report. The ASCII code selects the paired mouse."""
import time

RECEIVER = (0x249A, 0x5C2F)
MODELS = {b'M220': '瓦尔基里 VK M3 Lite 鼠标', b'E023': '瓦尔基里 VK M3 鼠标'}


def matches(iface):
    return ((iface.vid, iface.pid) == RECEIVER
            and 'mi_02' in iface.path.lower()
            and (iface.usage_page, iface.usage, iface.input_len,
                 iface.output_len, iface.feature_len) == (1, 0, 33, 0, 0))


def decode(raw):
    # Windows ReadFile includes the zero report ID. The published hidapi
    # capture strips it, leaving exactly 32 bytes.
    payload = raw[1:] if len(raw) == 33 and raw[0] == 0 else raw
    if (len(payload) != 32 or payload[:4] != b'\x10\x00\x01\x0b'
            or sum(payload[4:31]) & 255 != payload[31]
            or payload[13] > 100 or payload[14] != 1):
        return None
    model = MODELS.get(payload[4:8])
    if model:
        return payload[13], 'unknown', model
    return None


def read(dev, iface):
    if not matches(iface):
        raise ValueError('VK M3 无线接收器接口不匹配')
    dev.drain()
    # The vendor uses a native 33-byte output write on this input-only descriptor.
    if dev.write_output(b'\x00\x10' + bytes(31), use_hidd=False) is False:
        raise OSError('无法查询 VK M3 配对鼠标')
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        raw = dev.read_input(timeout_ms=100, length=iface.input_len)
        if raw:
            parsed = decode(raw)
            if parsed:
                return parsed, raw
    return None, b''
