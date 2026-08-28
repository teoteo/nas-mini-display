# Panel protocol notes

The AOOSTAR panel is a 960×376 LCD behind a USB serial bridge. The manufacturer
documents none of it. Everything below was reverse engineered by **Markus Zehnder** and
**Gabriel Max** for [aoostar-rs](https://github.com/dev-zetta/aoostar-rs) — see their
[`docs/lcd_protocol.md`](https://github.com/dev-zetta/aoostar-rs/blob/main/docs/lcd_protocol.md)
and the `asterctl-lcd` crate, which is the reference implementation. This page records
what a re-implementation needs to know, plus one detail that cost us half a day.

## The wire

| | |
|---|---|
| Device | USB serial, VID:PID `0416:90A1`, usually `/dev/ttyACM0` |
| Line settings | 1,500,000 baud, 8N1 |
| Resolution | 960 × 376 |
| Pixel format | RGB565, little-endian |
| Frame size | 721,920 bytes |

Every command starts with the magic `AA 55 AA 55` followed by a one-byte opcode and
three zero bytes:

| Command | Bytes |
|---|---|
| Display on | `AA 55 AA 55 0B 00 00 00` |
| Display off | `AA 55 AA 55 0A 00 00 00` |
| Image start | `AA 55 AA 55 05 00 00 00 04 00 0F 2F 00 04 0B 00` |
| Image chunk | `AA 55 AA 55 08 00 00 00` + `uint32 offset` (LE) + 47 bytes of pixels |
| Image end | `AA 55 AA 55 06 00 00 00` |

The offset is a **byte** offset into the frame buffer, not a chunk index. 721,920 is
divisible by 47, so a full frame is exactly 15,360 chunks with nothing left over.

The panel answers with `A` after commands; you can ignore it and write blindly, which is
what `write_only` does.

## One command per write

This is the part worth writing down. The chunks must be sent as **separate writes, each
followed by a flush** — one command per USB packet, exactly as `asterctl` does it.

Concatenating the whole frame into a single large `write()` looks equivalent and is much
faster to issue. It does not work. The bytes go out, the kernel splits them into 64-byte
USB packets at arbitrary boundaries, and the firmware — which expects each command to
start at the beginning of a packet — silently discards everything. The symptom is
peculiar and easy to misdiagnose: the log reports thousands of chunks sent, no error
occurs anywhere, and the panel keeps displaying the previous image.

Cost on real hardware, from a Python implementation:

| | |
|---|---|
| Full frame, 15,360 chunks | ~1.26 s |
| Typical partial update | 40–3,000 chunks, 20–250 ms |

`chunk_batch` in the configuration exists to experiment with grouping commands per
write, but the default is 1 and there is no reason to change it unless you have verified
with `--test-pattern` that your firmware tolerates more.

## Differential updates

The panel keeps whatever you last wrote into its framebuffer, so only the chunks that
changed need to be resent. Keep a copy of the previous frame, compare it 47 bytes at a
time, and skip the identical ones. A page whose numbers changed but whose layout did not
typically costs a few kB rather than 900.

Two caveats. The first frame after startup must be complete, because the framebuffer
contains whatever the previous program left there. And it is worth forcing a complete
frame periodically — `full_refresh_seconds`, five minutes by default — so that a lost
packet or another process writing to the panel cannot leave permanent artefacts.

## Converting to RGB565 quickly

Packing pixels one at a time in Python costs about half a second per frame, which is too
slow at 1 fps. numpy does it in 2 ms, but pulling in numpy for one bit-shift is a heavy
dependency on a small container.

Pillow alone does it in about 7 ms, byte-identical:

```python
r, g, b = img.split()
hi = ImageChops.add(r.point(lambda v: v & 0xF8), g.point(lambda v: v >> 5))
lo = ImageChops.add(g.point(lambda v: (v & 0x1C) << 3), b.point(lambda v: v >> 3))
buf = Image.merge("LA", (lo, hi)).tobytes()
```

`LA` is two bytes per pixel, low byte then high byte — which is exactly little-endian
RGB565 once each half is built with the right masks.

## Antialiasing

Pillow does not antialias its drawing primitives, so rounded bars and curves come out
jagged at 960×376. Drawing everything on a 1920×752 canvas and scaling down with
`LANCZOS` at the end is far simpler than any manual smoothing, and costs about 40 ms per
frame in total.
