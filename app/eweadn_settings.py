"""E HUB MousePix v1 settings for the S9 Pro on receiver 372E:1026."""
from dataclasses import dataclass

import eweadn_s9 as wire
import hid_win
from device_io import device_session

MODEL_ID = 9895604649998
NAME = '前行者 EWEADN S9 Pro 鼠标'
RATE_CODES = {125: 3, 250: 2, 500: 1, 1000: 0, 2000: 6, 4000: 5, 8000: 4}


@dataclass(frozen=True)
class Config:
    sensor: bytes
    rate: int
    rates: tuple
    note = '修改当前档位的 DPI。要编辑其他档位，请先选中并应用该档位。'


def read_page(dev, offset, index):
    raw = wire._query(dev, 0x4f, index, offset)
    length = raw[3]
    if not 1 <= length <= 58:
        raise ValueError('S9 配置回复长度无效')
    return raw[6:6 + length]


def read_device(dev, iface, mouse):
    from mouse_settings import DpiState
    if wire.identify(dev, iface) != MODEL_ID:
        raise ValueError('当前配对鼠标不是 S9 Pro')
    sensor = read_page(dev, 0x40, 0)
    if len(sensor) < 10 or sensor[1] & 0x80:
        raise ValueError('未取得 S9 Pro 的统一 X/Y 配置')
    active, count = sensor[2] >> 4, sensor[2] & 15
    code = sensor[1] & 7
    if not 1 <= active <= count <= 6 or code not in RATE_CODES.values():
        raise ValueError('S9 Pro 的档位或回报率无效')
    table = b''.join(read_page(dev, 0x41 + i, i) for i in range(7))
    if len(table) < 64:
        raise ValueError('S9 Pro 的档位表不完整')
    stages, colors = [], []
    for i in range(count):
        start = 1 + 2 * i
        dpi = 50 * (1 + int.from_bytes(table[start:start+2], 'little'))
        if not 100 <= dpi <= 26000:
            raise ValueError('S9 Pro 返回了超出传感器范围的 DPI')
        stages.append((dpi, dpi))
        colors.append(table[16+3*i:19+3*i])
    if read_page(dev, 0x40, 0) != sensor or wire.identify(dev, iface) != MODEL_ID:
        raise ValueError('读取期间配对设备或配置已变化')
    rate = next(hz for hz, value in RATE_CODES.items() if value == code)
    return DpiState(mouse, stages, active - 1, 100, 26000, 50, sensor[9],
                    colors=colors, protocol_data=Config(sensor, rate, tuple(RATE_CODES)))


def interface(mouse):
    iface = next((d for d in hid_win.enumerate_hid() if d.path == mouse.path and wire.matches(d)), None)
    if iface is None:
        raise OSError('S9 Pro 无线接收器已断开')
    return iface


def read(mouse):
    iface = interface(mouse)
    with hid_win.HidDevice(iface.path, write=True) as dev:
        return read_device(dev, iface, mouse)


def apply(snapshot, stage=None, value=None, activate=False, *, rate=None):
    with device_session():
        iface = interface(snapshot.mouse)
        with hid_win.HidDevice(iface.path, write=True) as dev:
            before = read_device(dev, iface, snapshot.mouse)
            if before != snapshot:
                raise ValueError('鼠标配置已变化，请重新读取')
            expected = before.stages.copy()
            sensor = bytearray(before.protocol_data.sensor)
            active = before.active
            if rate is not None:
                if type(rate) is not int or rate not in before.protocol_data.rates:
                    raise ValueError('此接收器尚未确认支持该回报率')
                if rate == before.protocol_data.rate:
                    return before
                sensor[1] = (sensor[1] & ~7) | RATE_CODES[rate]
                wire._query(dev, 0x35, 0, 1, payload=bytes([RATE_CODES[rate]]))
            else:
                if type(stage) is not int or not 0 <= stage < len(expected):
                    raise ValueError('无效的 DPI 档位')
                if stage != active and not activate:
                    raise ValueError('请先应用该档位，再修改 DPI')
                dpi = expected[stage][0] if value is None else value
                if type(dpi) is not int or not 100 <= dpi <= 26000 or dpi % 50:
                    raise ValueError('DPI 范围为 100–26000，步进 50')
                expected[stage] = (dpi, dpi)
                if stage == active and expected == before.stages:
                    return before
                active = stage
                sensor[2] = ((stage + 1) << 4) | len(expected)
                data = bytes([sensor[2]]) + (dpi // 50 - 1).to_bytes(2, 'little')
                wire._query(dev, 0x3a, 0, 0, payload=data + before.colors[stage])
            after = read_device(dev, iface, snapshot.mouse)
            if (after.stages != expected or after.active != active or after.colors != before.colors
                    or after.protocol_data.sensor != sensor):
                raise ValueError('S9 Pro 设置读回与预期不符，请重新读取')
            return after
