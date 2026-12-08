"""Grayscale glyph coverage for the widget's Win32 per-pixel alpha surface."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache

from tray_font import BitmapHeader, gdi, user


class Blend(c.Structure):
    _fields_ = [('op', w.BYTE), ('flags', w.BYTE), ('opacity', w.BYTE), ('per_pixel', w.BYTE)]


user.UpdateLayeredWindow.argtypes = [w.HWND, w.HDC, c.POINTER(w.POINT), c.POINTER(w.SIZE),
                                     w.HDC, c.POINTER(w.POINT), w.COLORREF, c.POINTER(Blend), w.DWORD]
user.UpdateLayeredWindow.restype = w.BOOL
gdi.GdiFlush.argtypes = []


@contextmanager
def dib(width, height):
    dc = gdi.CreateCompatibleDC(None)
    if not dc:
        raise c.WinError(c.get_last_error())
    try:
        bits = c.c_void_p()
        header = BitmapHeader(c.sizeof(BitmapHeader), width, -height, 1, 32)
        bitmap = gdi.CreateDIBSection(dc, c.byref(header), 0, c.byref(bits), None, 0)
        if not bitmap:
            raise c.WinError(c.get_last_error())
        previous = gdi.SelectObject(dc, bitmap)
        try:
            c.memset(bits, 0, width * height * 4)
            yield dc, bits.value
        finally:
            gdi.SelectObject(dc, previous)
            gdi.DeleteObject(bitmap)
    finally:
        gdi.DeleteDC(dc)


@dataclass(frozen=True)
class TextRun:
    text: str
    family: str
    pixels: float
    bold: bool
    color: str
    width: int
    height: int
    right: bool
    wrap: bool


@lru_cache(maxsize=96)
def glyph_pixels(run):
    """Draw white on black for coverage, then tint and premultiply each pixel."""
    # GDI's final-size grayscale rasterizer has very few coverage levels at
    # small sizes. Average a 4x glyph mask before tinting the transparent edge.
    scale = 4
    width, height = run.width * scale, run.height * scale
    with dib(width, height) as (dc, address):
        font = gdi.CreateFontW(-max(1, round(run.pixels * scale)), 0, 0, 0, 700 if run.bold else 400,
                               0, 0, 0, 1, 0, 0, 4, 0, run.family)  # ANTIALIASED_QUALITY
        if not font:
            raise c.WinError(c.get_last_error())
        previous = gdi.SelectObject(dc, font)
        try:
            gdi.SetTextColor(dc, 0xffffff)
            gdi.SetBkColor(dc, 0)
            flags = 0x800 | (2 if run.right else 0)  # DT_NOPREFIX
            flags |= 0x10 | 0x2000 if run.wrap else 0x20 | 4
            rect = w.RECT(0, 0, width, height)
            user.DrawTextW(dc, run.text, -1, c.byref(rect), flags)
            gdi.GdiFlush()
            coverage = c.string_at(address, width * height * 4)[::4]
        finally:
            gdi.SelectObject(dc, previous)
            gdi.DeleteObject(font)
    mask = bytearray()
    for y in range(run.height):
        top = y * scale * width
        samples = [coverage[start+dx:start+width:scale]
                   for start in range(top, top + scale * width, width) for dx in range(scale)]
        mask.extend((sum(block) + 8) // 16 for block in zip(*samples))
    pixels = bytearray(len(mask) * 4)
    for channel, intensity in enumerate(reversed(bytes.fromhex(run.color.lstrip('#')))):
        pixels[channel::4] = mask.translate(bytes((coverage * intensity + 127) // 255 for coverage in range(256)))
    pixels[3::4] = mask
    return bytes(pixels)


def paint(hwnd, rect, runs, opacity):
    x, y, right, bottom = rect
    width, height = right - x, bottom - y
    if width < 1 or height < 1:
        return
    with dib(width, height) as (dc, address):
        for run, left, top, clip in runs:
            x0, y0 = max(left, clip[0], 0), max(top, clip[1], 0)
            x1, y1 = min(left + run.width, clip[2], width), min(top + run.height, clip[3], height)
            if x0 >= x1 or y0 >= y1:
                continue
            source = glyph_pixels(run)
            for row in range(y0, y1):
                src = ((row - top) * run.width + x0 - left) * 4
                count = (x1 - x0) * 4
                c.memmove(address + (row * width + x0) * 4, source[src:src + count], count)
        blend = Blend(0, 0, round(255 * opacity / 100), 1)
        if not user.UpdateLayeredWindow(hwnd, None, c.byref(w.POINT(x, y)), c.byref(w.SIZE(width, height)),
                                        dc, c.byref(w.POINT()), 0, c.byref(blend), 2):
            raise c.WinError(c.get_last_error())
