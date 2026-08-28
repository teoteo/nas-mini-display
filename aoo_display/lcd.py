"""
Driver for the AOOSTAR LCD display (WTR MAX / GEM12+ PRO).

Reverse-engineered protocol documented in aoostar-rs/docs/lcd_protocol.md:
  - 960x376 resolution, little-endian RGB565 pixels
  - USB UART 416:90A1, 1,500,000 baud 8N1
  - image sent in 47-byte chunks, each preceded by header + offset

This module keeps a cache of the last frame sent and transmits only the
chunks that actually changed: partial updates are thus almost instantaneous.
"""

from __future__ import annotations

import logging
import struct
import time

log = logging.getLogger(__name__)

WIDTH = 960
HEIGHT = 376
CHUNK = 47                      # payload bytes per chunk (value from the original firmware)
FRAME_BYTES = WIDTH * HEIGHT * 2
NUM_CHUNKS = FRAME_BYTES // CHUNK  # 15360, no remainder

MAGIC = b"\xAA\x55\xAA\x55"
CMD_IMG_START = MAGIC + b"\x05\x00\x00\x00\x04\x00\x0F\x2F\x00\x04\x0B\x00"
CMD_CHUNK = MAGIC + b"\x08\x00\x00\x00"
CMD_IMG_END = MAGIC + b"\x06\x00\x00\x00"
CMD_OFF = MAGIC + b"\x0A\x00\x00\x00"
CMD_ON = MAGIC + b"\x0B\x00\x00\x00"


def rgb565_bytes(img) -> bytes:
    """Convert a 960x376 RGB Pillow image into the display's RGB565 buffer."""
    if img.size != (WIDTH, HEIGHT):
        img = img.resize((WIDTH, HEIGHT))
    if img.mode != "RGB":
        img = img.convert("RGB")
    try:
        import numpy as np

        a = np.asarray(img, dtype=np.uint16)
        v = ((a[:, :, 0] >> 3) << 11) | ((a[:, :, 1] >> 2) << 5) | (a[:, :, 2] >> 3)
        return v.astype("<u2").tobytes()
    except ImportError:
        pass

    # Without numpy: same conversion inside Pillow, ~7 ms instead of half a second.
    #   hi = RRRRRGGG   lo = GGGBBBBB
    # "LA" has 2 bytes per pixel (L then A): putting lo in L and hi in A yields
    # the little-endian RGB565 buffer directly.
    try:
        from PIL import ImageChops

        r, g, b = img.split()
        hi = ImageChops.add(r.point(lambda v: v & 0xF8), g.point(lambda v: v >> 5))
        lo = ImageChops.add(g.point(lambda v: (v & 0x1C) << 3), b.point(lambda v: v >> 3))
        return Image_merge_la(lo, hi)
    except Exception:  # pragma: no cover - last resort
        out = bytearray(FRAME_BYTES)
        px = img.tobytes()
        for i in range(WIDTH * HEIGHT):
            r, g, b = px[i * 3], px[i * 3 + 1], px[i * 3 + 2]
            v = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
            out[i * 2] = v & 0xFF
            out[i * 2 + 1] = v >> 8
        return bytes(out)


def Image_merge_la(lo, hi) -> bytes:
    from PIL import Image

    return Image.merge("LA", (lo, hi)).tobytes()


class AoostarLcd:
    """Serial connection to the display."""

    def __init__(self, device: str = "/dev/ttyACM0", baud: int = 1_500_000,
                 write_only: bool = True, usb: str | None = None,
                 batch: int = 1, flush_each: bool = True):
        import serial  # pyserial: import deferred so the module imports even without it

        if device is None or device == "auto":
            device = find_serial_device(usb or "0416:90a1")
        self.device = device
        self.write_only = write_only
        # The firmware expects each command at the start of its own USB packet:
        # one command must be written at a time (as asterctl does), not a single stream.
        self.batch = max(1, int(batch))
        self.flush_each = bool(flush_each)
        self.ser = serial.Serial(device, baud, timeout=1, write_timeout=10)
        self._cache: bytes | None = None
        log.info("Display connected on %s (batch=%d, flush=%s)",
                 device, self.batch, self.flush_each)

    # ------------------------------------------------------------------ util
    def _write(self, data: bytes) -> None:
        self.ser.write(data)
        if self.flush_each:
            try:
                self.ser.flush()
            except Exception:
                pass

    def _ack(self) -> None:
        if self.write_only:
            return
        r = self.ser.read(1)
        if r not in (b"A", b""):
            log.debug("Unexpected display response: %r", r)

    # -------------------------------------------------------------- commands
    def on(self) -> None:
        self._write(CMD_ON)
        self._ack()

    def off(self) -> None:
        self._write(CMD_OFF)
        self._ack()
        self._cache = None  # on power-up the firmware shows the last image

    def close(self) -> None:
        try:
            self.ser.close()
        except Exception:
            pass

    # ----------------------------------------------------------------- image
    def show(self, img, full: bool = False) -> int:
        """Send a Pillow image. Returns the number of chunks transmitted."""
        return self.show_raw(rgb565_bytes(img), full=full)

    def show_raw(self, buf: bytes, full: bool = False) -> int:
        if len(buf) != FRAME_BYTES:
            raise ValueError(f"buffer of {len(buf)} bytes, expected {FRAME_BYTES}")

        prev = None if (full or self._cache is None) else self._cache
        t0 = time.monotonic()

        self._write(CMD_IMG_START)
        sent = 0
        pending = bytearray()
        n_pending = 0
        for idx in range(NUM_CHUNKS):
            off = idx * CHUNK
            piece = buf[off:off + CHUNK]
            if prev is not None and prev[off:off + CHUNK] == piece:
                continue
            pending += CMD_CHUNK
            pending += struct.pack("<I", off)
            pending += piece
            sent += 1
            n_pending += 1
            if n_pending >= self.batch:
                self._write(bytes(pending))
                pending.clear()
                n_pending = 0
        if n_pending:
            self._write(bytes(pending))
        self._write(CMD_IMG_END)
        self._ack()
        self._cache = buf
        log.debug("frame: %d/%d chunks in %.0f ms", sent, NUM_CHUNKS,
                  (time.monotonic() - t0) * 1000)
        return sent


def find_serial_device(usb_id: str = "0416:90a1") -> str:
    """Locate the serial device from the USB VID:PID, falling back to typical names."""
    import glob
    import os

    vid, _, pid = usb_id.lower().partition(":")
    vid = vid.replace("0x", "").rjust(4, "0")
    pid = pid.replace("0x", "").rjust(4, "0")

    for path in sorted(glob.glob("/sys/class/tty/tty*/device")):
        node = os.path.realpath(path)
        for _ in range(4):  # walk up to the USB device
            node = os.path.dirname(node)
            v = os.path.join(node, "idVendor")
            p = os.path.join(node, "idProduct")
            if os.path.exists(v) and os.path.exists(p):
                with open(v) as f:
                    fv = f.read().strip().lower()
                with open(p) as f:
                    fp = f.read().strip().lower()
                if fv == vid and fp == pid:
                    name = path.split("/")[4]
                    return f"/dev/{name}"
                break

    for cand in ("/dev/ttyACM0", "/dev/ttyUSB0"):
        import os.path
        if os.path.exists(cand):
            log.warning("VID:PID %s not found, using %s", usb_id, cand)
            return cand
    raise RuntimeError(
        f"No serial device found for {usb_id}. "
        "Check the USB passthrough and the permissions on /dev/ttyACM*."
    )


class NullLcd:
    """Dummy backend: saves frames as PNG instead of sending them (--simulate mode)."""

    def __init__(self, out_dir: str = "./out"):
        import os
        self.out_dir = out_dir
        os.makedirs(out_dir, exist_ok=True)
        self.n = 0

    def on(self):
        pass

    def off(self):
        pass

    def close(self):
        pass

    def show(self, img, full: bool = False) -> int:
        import os
        self.n += 1
        img.save(os.path.join(self.out_dir, f"frame_{self.n:05d}.png"))
        return 0
