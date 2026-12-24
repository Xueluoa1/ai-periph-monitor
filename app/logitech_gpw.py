"""LIGHTSPEED C539 transport and G Pro Wireless voltage interpretation."""

RECEIVER = (0x046D, 0xC539)
KEY = '046D:C539:FF00'
FIRMWARE_NAME = 'G Pro Wireless Gaming Mouse'
NAME = 'Logitech G PRO Wireless（GPW 一代）'


def receiver(d):
    return d.vid == RECEIVER[0] and d.pid == RECEIVER[1]


def long_channel(d):
    return receiver(d) and (d.usage_page, d.usage, d.input_len, d.output_len) == (0xFF00, 2, 20, 20)


def matches(d, index, name):
    # G703 and G903 can present the very same receiver ID.
    return index == 1 and long_channel(d) and name.strip().casefold() == FIRMWARE_NAME.casefold()


def voltage_status(flags):
    # HID++ feature 1001, status byte. A high voltage alone never means full.
    if flags & 0x80:
        return {0: 'charging', 1: 'full'}.get(flags & 7, 'unknown')
    return 'discharging'


# Approximate discharge curve for HID++ 1001 (see docs/DEVICE_MATRIX.md).
# Use coarse 5% steps so voltage fluctuations don't suggest 1% accuracy.
_MV_POINTS = ((3500, 0), (3580, 2), (3646, 5), (3671, 10), (3717, 20),
              (3751, 30), (3778, 40), (3811, 50), (3859, 60), (3922, 70),
              (3989, 80), (4067, 90), (4186, 100))


def estimate(mv):
    if not 3000 <= mv <= 4350:
        return None
    if mv <= _MV_POINTS[0][0]:
        return 0
    for (lo, start), (hi, end) in zip(_MV_POINTS, _MV_POINTS[1:]):
        if mv <= hi:
            position = start + (mv - lo) * (end - start) / (hi - lo)
            return 5 * int((position + 2.5) // 5)
    return 100
