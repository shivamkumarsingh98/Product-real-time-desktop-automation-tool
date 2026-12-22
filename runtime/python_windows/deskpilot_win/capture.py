"""Pure-Win32 screen capture with app_only black-canvas masking and thumbnail hashing."""

from __future__ import annotations

import ctypes
import io
import struct
from dataclasses import dataclass

from .win32_types import (
    BI_RGB,
    BITMAPINFO,
    BITMAPINFOHEADER,
    DIB_RGB_COLORS,
    SRCCOPY,
    is_windows,
)


@dataclass(frozen=True)
class CapturedImage:
    width: int
    height: int
    rgb_bytes: bytes  # top-down RGB24, len == width * height * 3

    def to_grayscale_thumb(self, tw: int = 96, th: int = 60) -> bytes:
        """Nearest-neighbor grayscale thumbnail for zero-dep FrameChangeGate diffing."""
        out = bytearray(tw * th)
        w, h, rgb = self.width, self.height, self.rgb_bytes
        for ty in range(th):
            sy = (ty * h) // th
            row_off = sy * w * 3
            for tx in range(tw):
                sx = (tx * w) // tw
                idx = row_off + sx * 3
                r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
                out[ty * tw + tx] = (r * 77 + g * 150 + b * 29) >> 8
        return bytes(out)

    def encode_jpeg(self, quality: int = 70) -> bytes:
        """Encode strictly as JPEG bytes so wire MediaKind.FRAME_JPEG is never misrepresented."""
        from PIL import Image  # type: ignore[import-not-found]

        img = Image.frombytes("RGB", (self.width, self.height), self.rgb_bytes)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=False)
        data = buf.getvalue()
        if not data.startswith(b"\xff\xd8"):
            raise RuntimeError("JPEG encoder produced invalid header")
        return data

    def encode_payload(self, quality: int = 70) -> bytes:
        """Alias for JPEG wire encoding (use encode_bmp_rgb24 explicitly for local BMP)."""
        return self.encode_jpeg(quality=quality)


def encode_bmp_rgb24(width: int, height: int, rgb: bytes) -> bytes:
    """Pure-Python top-down 24-bit BMP encoder (zero dependencies)."""
    row_bytes = width * 3
    pad = (4 - (row_bytes % 4)) % 4
    stride = row_bytes + pad
    img_size = stride * height
    file_size = 14 + 40 + img_size
    file_hdr = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, 54)
    dib_hdr = struct.pack("<IIIHHIIIIII", 40, width, height, 1, 24, 0, img_size, 2835, 2835, 0, 0)
    out = bytearray(file_hdr + dib_hdr)
    padding = b"\x00" * pad
    # BMP stores bottom-to-top rows.
    for y in range(height - 1, -1, -1):
        row = rgb[y * row_bytes : (y + 1) * row_bytes]
        bgr = bytearray(row_bytes)
        bgr[0::3] = row[2::3]
        bgr[1::3] = row[1::3]
        bgr[2::3] = row[0::3]
        out.extend(bgr)
        if pad:
            out.extend(padding)
    return bytes(out)


def mask_outside_rects(
    image: CapturedImage,
    allowed_rects: list[tuple[int, int, int, int]],
) -> CapturedImage:
    """Mask every pixel outside `allowed_rects` (x, y, w, h) to solid black for app_only privacy."""
    w, h = image.width, image.height
    masked = bytearray(w * h * 3)
    src = image.rgb_bytes
    for rx, ry, rw, rh in allowed_rects:
        x0 = max(0, rx)
        y0 = max(0, ry)
        x1 = min(w, rx + rw)
        y1 = min(h, ry + rh)
        if x1 <= x0 or y1 <= y0:
            continue
        span = (x1 - x0) * 3
        for y in range(y0, y1):
            off = (y * w + x0) * 3
            masked[off : off + span] = src[off : off + span]
    return CapturedImage(width=w, height=h, rgb_bytes=bytes(masked))


def primary_display_size() -> tuple[int, int]:
    if not is_windows():
        return (1920, 1080)
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def capture_rect(x: int, y: int, width: int, height: int) -> CapturedImage:
    """Capture any virtual-desktop rectangle via Win32 GDI BitBlt (supports secondary/negative monitors)."""
    if not is_windows():
        raise RuntimeError("GDI screen capture is only available on Windows")
    if width <= 0 or height <= 0:
        raise ValueError("capture rectangle dimensions must be > 0")
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    gdi32 = ctypes.windll.gdi32  # type: ignore[attr-defined]
    screen_dc = user32.GetDC(0)
    if not screen_dc:
        raise RuntimeError("GetDC(0) failed")
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bmp = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old_bmp = gdi32.SelectObject(mem_dc, bmp)
    try:
        if not gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, int(x), int(y), SRCCOPY):
            raise RuntimeError("BitBlt screen capture failed")
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # negative height => top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(width * height * 4)
        lines = gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines != height:
            raise RuntimeError(f"GetDIBits returned {lines} of {height} rows")
        raw = buf.raw
        rgb = bytearray(width * height * 3)
        rgb[0::3] = raw[2::4]
        rgb[1::3] = raw[1::4]
        rgb[2::3] = raw[0::4]
        return CapturedImage(width=width, height=height, rgb_bytes=bytes(rgb))
    finally:
        gdi32.SelectObject(mem_dc, old_bmp)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(0, screen_dc)


def capture_primary_display() -> CapturedImage:
    """Capture primary display via Win32 GDI BitBlt into top-down RGB24 bytes."""
    width, height = primary_display_size()
    return capture_rect(0, 0, width, height)


def capture_virtual_desktop() -> tuple[CapturedImage, tuple[int, int]]:
    """Capture all connected displays as one virtual desktop image; returns (image, (origin_x, origin_y))."""
    from .displays import virtual_desktop_bounds

    vd = virtual_desktop_bounds()
    return capture_rect(vd.x, vd.y, vd.width, vd.height), (vd.x, vd.y)
