#!/usr/bin/env python3
"""
Capture frame sequences from the Creality Pika's two UVC functions.

The Pika enumerates as two UVC capture functions on one USB device, and sysfs
plus VIDIOC_QUERYCAP say which is which:

  * "Creality Pika: Creality Pika De" - the infrared camera used for depth.
    Offers GREY (uncompressed) and MJPG at 1280x960, up to 120 fps.
  * "Creality Pika: Creality Pika RG" - the colour camera.
    Offers YUYV and MJPG at 1280x960, up to 60 fps. YUYV is negotiable but not
    usable: the device accepts the format, declares 2457600 bytes a frame, then
    delivers 44011 to 300000 byte payloads that are not JPEG and are not whole
    frames. MJPG delivers complete 1280x960 JPEGs (SOI through EOI), so MJPG is
    the default for this camera.

The "De" camera delivers whole 1228800 byte GREY buffers at every rate tried
(30, 60, 120 fps) - and it delivers *two* of them per frame period, about 3 ms
apart. Kernel timestamps alternate a ~3.1 ms gap and a longer one, and the pair
period is the negotiated frame period: 3.1 + 30.2 ms at 30 fps, 3.1 + 13.5 ms
at 60, 3.1 + 5.2 ms at 120. Every buffer of a run hashes distinct, so they are
not duplicates. With the emitters off the two buffers of a pair are
indistinguishable (mean 15.96-16.11, max 17), so whether a pair is two
exposures is not established - it needs a lit run to settle, and it decides how
a pattern sequence has to be counted.

Each has a paired metadata node carrying 'UVCH' (the UVC payload header the
device puts in front of every frame). Those packets only flow while the paired
video node is streaming. They are runs of fixed 22-byte records, each opening
with a nanosecond clock that matches the kernel's clock to the microsecond, and
they arrive in bursts of a few to about a dozen - not one per frame. The count
attached to a buffer is not stable across rates (11 at 30 fps, 4 at 60, 11-12
at 120) and the overall rate is not constant either. So the record *clock*, not
the record count, is the only sound link between a frame and its metadata,
which is why records are stored verbatim with their clocks rather than
summarised.

Capture is done with mmap'd V4L2 buffers directly rather than by driving
v4l2-ctl, because the frame and metadata queues have to be drained from one
loop to stay correlated.

This is still not a driver. It produces raw frames and the device's metadata;
there is no depth decoder and no calibration reader, so what comes out of the
"De" camera is an infrared image, not a range image.

Usage:
  python3 tools/pika_capture.py --list
  python3 tools/pika_capture.py --camera de --frames 12 --out /tmp/pika_ir
  python3 tools/pika_capture.py --camera rg --format YUYV --frames 5 --out /tmp/pika_rgb
"""

import argparse
import ctypes
import errno
import fcntl
import json
import mmap
import os
import select
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_pika_protocol import PIKA_PRODUCT_ID, PIKA_VENDOR_ID, find_pika_nodes

# ---------------------------------------------------------------------------
# V4L2 ABI
#
# The ioctl numbers are built from the struct sizes, so they follow the structs
# defined here rather than a hard-coded constant. The layouts mirror
# <linux/videodev2.h>; the asserts below fail loudly if this file ever stops
# matching the kernel's ABI.
# ---------------------------------------------------------------------------

V4L2_BUF_TYPE_VIDEO_CAPTURE = 1
V4L2_BUF_TYPE_META_CAPTURE = 13
V4L2_MEMORY_MMAP = 1
V4L2_FIELD_NONE = 1

_IOC_NONE, _IOC_WRITE, _IOC_READ = 0, 1, 2


def _ioc(direction, number, struct_size):
    return ((direction << 30) | (struct_size << 16) |
            (ord('V') << 8) | number)


class Fract(ctypes.Structure):
    _fields_ = [("numerator", ctypes.c_uint32), ("denominator", ctypes.c_uint32)]


class PixFormat(ctypes.Structure):
    _fields_ = [("width", ctypes.c_uint32), ("height", ctypes.c_uint32),
                ("pixelformat", ctypes.c_uint32), ("field", ctypes.c_uint32),
                ("bytesperline", ctypes.c_uint32), ("sizeimage", ctypes.c_uint32),
                ("colorspace", ctypes.c_uint32), ("priv", ctypes.c_uint32),
                ("flags", ctypes.c_uint32), ("ycbcr_enc", ctypes.c_uint32),
                ("quantization", ctypes.c_uint32), ("xfer_func", ctypes.c_uint32)]


class MetaFormat(ctypes.Structure):
    _fields_ = [("dataformat", ctypes.c_uint32), ("buffersize", ctypes.c_uint32),
                ("width", ctypes.c_uint32), ("height", ctypes.c_uint32),
                ("bytesperline", ctypes.c_uint32)]


class Format(ctypes.Structure):
    # The union is 8-byte aligned (v4l2_window holds a pointer), so it sits at
    # offset 8 with 4 bytes of padding behind `type` — not at offset 4.
    _fields_ = [("type", ctypes.c_uint32), ("_pad", ctypes.c_uint32),
                ("raw", ctypes.c_uint8 * 200)]


class RequestBuffers(ctypes.Structure):
    _fields_ = [("count", ctypes.c_uint32), ("type", ctypes.c_uint32),
                ("memory", ctypes.c_uint32), ("capabilities", ctypes.c_uint32),
                ("flags", ctypes.c_uint8), ("reserved", ctypes.c_uint8 * 3)]

class Timecode(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("blocks", ctypes.c_uint8), ("hours", ctypes.c_uint8),
                ("minutes", ctypes.c_uint8), ("seconds", ctypes.c_uint8),
                ("userbits", ctypes.c_uint8 * 4)]


class Buffer(ctypes.Structure):
    _fields_ = [("index", ctypes.c_uint32), ("type", ctypes.c_uint32),
                ("bytesused", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("field", ctypes.c_uint32), ("_pad", ctypes.c_uint32),
                ("timestamp_sec", ctypes.c_long), ("timestamp_usec", ctypes.c_long),
                ("timecode", Timecode), ("sequence", ctypes.c_uint32),
                ("memory", ctypes.c_uint32), ("offset", ctypes.c_uint32),
                ("_padm", ctypes.c_uint32), ("length", ctypes.c_uint32),
                ("reserved2", ctypes.c_uint32), ("reserved", ctypes.c_uint32)]


class CaptureParm(ctypes.Structure):
    _fields_ = [("capability", ctypes.c_uint32), ("capturemode", ctypes.c_uint32),
                ("timeperframe", Fract), ("extendedmode", ctypes.c_uint32),
                ("readbuffers", ctypes.c_uint32), ("reserved", ctypes.c_uint32 * 4)]


class StreamParm(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("raw", ctypes.c_uint8 * 200)]


class Capability(ctypes.Structure):
    _fields_ = [("driver", ctypes.c_char * 16), ("card", ctypes.c_char * 32),
                ("bus_info", ctypes.c_char * 32), ("version", ctypes.c_uint32),
                ("capabilities", ctypes.c_uint32), ("device_caps", ctypes.c_uint32),
                ("reserved", ctypes.c_uint32 * 3)]


assert ctypes.sizeof(PixFormat) == 48, ctypes.sizeof(PixFormat)
assert ctypes.sizeof(Format) == 208, ctypes.sizeof(Format)
assert ctypes.sizeof(RequestBuffers) == 20, ctypes.sizeof(RequestBuffers)
assert ctypes.sizeof(Buffer) == 88, ctypes.sizeof(Buffer)
assert ctypes.sizeof(StreamParm) == 204, ctypes.sizeof(StreamParm)
assert ctypes.sizeof(CaptureParm) == 40, ctypes.sizeof(CaptureParm)
assert ctypes.sizeof(Capability) == 104, ctypes.sizeof(Capability)
# The payload of a union-carrying struct is not where the leading u32 ends:
# v4l2_format's union is pointer-aligned, v4l2_streamparm's is not.
assert getattr(Format, 'raw').offset == 8, getattr(Format, 'raw').offset
assert getattr(StreamParm, 'raw').offset == 4, getattr(StreamParm, 'raw').offset

VIDIOC_QUERYCAP = _ioc(_IOC_READ, 0, ctypes.sizeof(Capability))
VIDIOC_G_FMT = _ioc(_IOC_READ | _IOC_WRITE, 4, ctypes.sizeof(Format))
VIDIOC_S_FMT = _ioc(_IOC_READ | _IOC_WRITE, 5, ctypes.sizeof(Format))
VIDIOC_REQBUFS = _ioc(_IOC_READ | _IOC_WRITE, 8, ctypes.sizeof(RequestBuffers))
VIDIOC_QUERYBUF = _ioc(_IOC_READ | _IOC_WRITE, 9, ctypes.sizeof(Buffer))
VIDIOC_G_PARM = _ioc(_IOC_READ | _IOC_WRITE, 21, ctypes.sizeof(StreamParm))
VIDIOC_S_PARM = _ioc(_IOC_READ | _IOC_WRITE, 22, ctypes.sizeof(StreamParm))
VIDIOC_QBUF = _ioc(_IOC_READ | _IOC_WRITE, 15, ctypes.sizeof(Buffer))
VIDIOC_DQBUF = _ioc(_IOC_READ | _IOC_WRITE, 17, ctypes.sizeof(Buffer))
VIDIOC_STREAMON = _ioc(_IOC_WRITE, 18, ctypes.sizeof(ctypes.c_int))
VIDIOC_STREAMOFF = _ioc(_IOC_WRITE, 19, ctypes.sizeof(ctypes.c_int))


def fourcc(value):
    """'GREY' and friends, as the one u32 the kernel expects."""
    return struct.unpack('<I', value.encode('ascii'))[0]


def fourcc_name(value):
    return struct.pack('<I', value).decode('ascii', 'replace')


# Compressed formats declare sizeimage as an upper bound rather than an exact
# size, so a payload shorter than it is normal and must not be read as damage.
COMPRESSED_FORMATS = frozenset(('MJPG', 'JPEG', 'MPEG', 'H264'))


def _ioctl_retrying_busy(fd, request, arg, tries=5, delay=0.25):
    """One ioctl, retried while the device reports EBUSY.

    Measured on a live Pika: asking for buffers within about a second of a
    previous capture releasing its own fails with EBUSY, and goes through a
    moment later - the kernel is still tearing the earlier stream down. Failing
    to retry makes a second run of the tool look broken when it is not.
    """
    for attempt in range(tries):
        try:
            return fcntl.ioctl(fd, request, arg)
        except OSError as exc:
            if exc.errno != errno.EBUSY or attempt == tries - 1:
                raise
            time.sleep(delay)


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------

class V4l2Stream:
    """One capture queue on one node: negotiate, queue buffers, hand out frames."""

    def __init__(self, node, buf_type, pix=None, fps=None, buffer_count=4):
        """`pix` is (fourcc, width, height) for a video queue, None for metadata."""
        self.node = node
        self.buf_type = buf_type
        self.streaming = False
        self.maps = []
        self.fd = os.open(node, os.O_RDWR | os.O_CLOEXEC)
        try:
            fmt = Format(type=buf_type)
            if pix is not None:
                tag, width, height = pix
                pix_fmt = PixFormat(width=width, height=height,
                                    pixelformat=fourcc(tag), field=V4L2_FIELD_NONE)
                ctypes.memmove(fmt.raw, ctypes.byref(pix_fmt), ctypes.sizeof(pix_fmt))
            fcntl.ioctl(self.fd, VIDIOC_S_FMT, fmt)

            if pix is None:
                meta = MetaFormat.from_buffer_copy(bytes(fmt.raw))
                self.width = self.height = 0
                self.fourcc = fourcc_name(meta.dataformat) if meta.dataformat else 'UVCH'
                self.frame_bytes = meta.buffersize
            else:
                got = PixFormat.from_buffer_copy(bytes(fmt.raw))
                self.width, self.height = got.width, got.height
                self.fourcc = fourcc_name(got.pixelformat)
                self.frame_bytes = got.sizeimage or (got.width * got.height)
                if self.fourcc != pix[0]:
                    raise RuntimeError('%s negotiated %s, not %s'
                                       % (node, self.fourcc, pix[0]))
                if fps:
                    parm = StreamParm(type=buf_type)
                    cap = CaptureParm(timeperframe=Fract(numerator=1,
                                                         denominator=fps))
                    ctypes.memmove(parm.raw, ctypes.byref(cap), ctypes.sizeof(cap))
                    fcntl.ioctl(self.fd, VIDIOC_S_PARM, parm)

            req = RequestBuffers(count=buffer_count, type=buf_type,
                                 memory=V4L2_MEMORY_MMAP)
            _ioctl_retrying_busy(self.fd, VIDIOC_REQBUFS, req)
            for i in range(req.count):
                buf = Buffer(index=i, type=buf_type, memory=V4L2_MEMORY_MMAP)
                fcntl.ioctl(self.fd, VIDIOC_QUERYBUF, buf)
                self.maps.append(mmap.mmap(self.fd, buf.length, mmap.MAP_SHARED,
                                           mmap.PROT_READ | mmap.PROT_WRITE,
                                           offset=buf.offset))
                fcntl.ioctl(self.fd, VIDIOC_QBUF, buf)
            _ioctl_retrying_busy(self.fd, VIDIOC_STREAMON, ctypes.c_int(buf_type))
            self.streaming = True
        except BaseException:
            self.close()
            raise

    def read(self, timeout=2.0):
        """One (sequence, bytes, kernel clock in us), or None if nothing arrived."""
        if not select.select([self.fd], [], [], timeout)[0]:
            return None
        buf = Buffer(type=self.buf_type, memory=V4L2_MEMORY_MMAP)
        fcntl.ioctl(self.fd, VIDIOC_DQBUF, buf)
        data = bytes(self.maps[buf.index][:buf.bytesused])
        info = (buf.sequence, data,
                buf.timestamp_sec * 1000000 + buf.timestamp_usec)
        fcntl.ioctl(self.fd, VIDIOC_QBUF, buf)
        return info

    def close(self):
        if self.streaming:
            try:
                fcntl.ioctl(self.fd, VIDIOC_STREAMOFF, ctypes.c_int(self.buf_type))
            except OSError:
                pass
            self.streaming = False
        for m in self.maps:
            try:
                m.close()
            except (BufferError, OSError):
                pass
        self.maps = []
        try:
            os.close(self.fd)
        except OSError:
            pass


def card_name(node):
    """What the kernel calls this node - 'Creality Pika: Creality Pika De' etc."""
    try:
        fd = os.open(node, os.O_RDWR | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        cap = Capability()
        fcntl.ioctl(fd, VIDIOC_QUERYCAP, cap)
        return cap.card.split(b'\x00')[0].decode('utf-8', 'replace')
    except OSError:
        return None
    finally:
        os.close(fd)


def role_of(card):
    """'de' for the infrared function, 'rg' for the colour one, else None.

    The kernel's card string is the only thing that says which UVC function is
    which: both share one USB device, one serial number and one bus address, so
    neither sysfs topology nor the interface number distinguishes them.
    """
    if not card:
        return None
    tail = card.rsplit(':', 1)[-1].strip().lower()
    if tail.endswith('de'):
        return 'de'
    if tail.endswith('rg'):
        return 'rg'
    return None


def pick_function(nodes, wanted):
    """The {capture, metadata} pair for the 'de' or 'rg' function.

    `nodes` is what find_pika_nodes() returns: {interface: {'capture',
    'metadata'}}. Returns (interface, pair, role), or raises LookupError when
    the wanted function is not on the bus.
    """
    for interface, pair in sorted(nodes.items()):
        if not pair.get('capture'):
            continue
        if role_of(card_name(pair['capture'])) == wanted:
            return interface, pair, wanted
    raise LookupError("no '%s' function among %s" % (wanted, sorted(nodes)))


# ---------------------------------------------------------------------------
# Metadata
#
# A metadata packet is a run of fixed 22-byte records, measured on a live
# Pika: packets came back 220, 242, 286 and 418 bytes - 10, 11, 13 and 19
# records - and consecutive packets differed at a stride of exactly 22 bytes.
# Each record opens with a u64 clock in nanoseconds, and it is the *same clock
# as the kernel's*: a record reading 38512717588269 sits on a buffer whose
# kernel timestamp reads 38512717587 us - the same instant to the microsecond.
#
# The records arrive in bursts of a few to about a dozen spanning 2-4 ms, not
# one per frame. The count attached to a buffer is not stable across rates
# (11 at 30 fps, 4 at 60 fps, 11-12 at 120 fps) and the overall rate is not
# constant either (212/s, 530/s and 231/s over three runs). So a record count
# is neither a frame counter nor a pattern counter, and attaching one packet to
# one frame only attaches whatever transfers happened to land in that frame's
# window. The record clock is the only sound link, which is why the records go
# out verbatim with their clocks rather than summarised.
#
# The seven u16s after the clock are not established, so they are kept verbatim
# rather than named: a wrong name for a field is worse than an unnamed one. The
# first and last track each other (the first leading, stepping roughly once per
# record - 775, 776, 776, 777...) and the sixth reads 4111/4112 here and 0 in
# other states - but "looks like" is not measured.
# ---------------------------------------------------------------------------

META_RECORD_BYTES = 22


def split_meta_records(packet):
    """The 22-byte records in one metadata packet, as dicts of raw values.

    Bytes left over that do not fill a whole record are dropped rather than
    padded, so a short packet cannot invent a record out of a fragment.
    """
    records = []
    for off in range(0, len(packet) - META_RECORD_BYTES + 1, META_RECORD_BYTES):
        rec = packet[off:off + META_RECORD_BYTES]
        records.append({
            'offset': off,
            'device_clock_ns': struct.unpack('<Q', rec[0:8])[0],
            'fields': list(struct.unpack('<7H', rec[8:22])),
        })
    return records


def capture(node_pair, pix, fps, frames, skip=0, with_meta=True):
    """Stream `frames + skip` frames; return (kept frames, metadata, what was set up).

    The metadata queue is drained from the same loop as the video queue, one
    read per frame, so each metadata packet is attached to the frame whose
    arrival window it fell in. That attachment is by arrival, not by count -
    the records inside the packet carry the device's own clock, and that clock
    is what a consumer should correlate on.
    """
    video = V4l2Stream(node_pair['capture'], V4L2_BUF_TYPE_VIDEO_CAPTURE,
                       pix=pix, fps=fps)
    meta = None
    try:
        if with_meta and node_pair.get('metadata'):
            try:
                meta = V4l2Stream(node_pair['metadata'], V4L2_BUF_TYPE_META_CAPTURE)
            except OSError as exc:
                print('metadata node unavailable (%s); capturing video only' % exc)
        kept, packets = [], []
        missed = 0
        while len(kept) < frames + skip:
            got = video.read()
            if got is None:
                missed += 1
                if missed >= 3:
                    raise RuntimeError(
                        'no frame from %s after %d waits - the device may be '
                        'busy, or the format unsupported' % (video.node, missed))
                continue
            kept.append(got)
            packets.append(meta.read(0.0) if meta else None)
        info = {
            'node': video.node, 'fourcc': video.fourcc,
            'width': video.width, 'height': video.height,
            'frame_bytes': video.frame_bytes, 'fps': fps,
            'metadata_node': meta.node if meta else None,
            'metadata_format': meta.fourcc if meta else None,
            'skipped_warmup': skip, 'dropped_reads': missed,
            # A fixed-size format that delivers fewer bytes than it declared is
            # not delivering whole frames. The RG camera does exactly this with
            # YUYV, so it is measured rather than assumed away. Compressed
            # formats are excluded: their sizeimage is an upper bound, so a
            # short payload is normal there, not a fault.
            'short_frames': sum(
                1 for _s, d, _t in kept[skip:]
                if pix is not None and video.fourcc not in COMPRESSED_FORMATS
                and len(d) != video.frame_bytes),
        }
        return kept[skip:], packets[skip:], info
    finally:
        for stream in (video, meta):
            if stream:
                stream.close()


def _frame_records(frames, packets):
    """The manifest entry for each captured frame, with its offset in frames.raw."""
    entries, off = [], 0
    for i, (seq, data, ts) in enumerate(frames):
        entries.append({
            'index': i, 'sequence': seq, 'bytes': len(data), 'offset': off,
            'kernel_ts_us': ts,
            'metadata': None if not packets[i] else {
                'sequence': packets[i][0],
                'bytes': len(packets[i][1]),
                'hex': packets[i][1].hex(),
                'records': split_meta_records(packets[i][1]),
            },
        })
        off += len(data)
    return entries


def main():
    ap = argparse.ArgumentParser(
        description='Capture frames from the Creality Pika infrared (De) or '
                    'colour (RG) camera, with the device metadata alongside.')
    ap.add_argument('--list', action='store_true',
                    help='name the Pika functions on the bus and exit')
    ap.add_argument('--camera', choices=('de', 'rg'), default='de',
                    help="'de' is the infrared camera, 'rg' the colour one")
    ap.add_argument('--format', default=None,
                    help="fourcc to negotiate; defaults to GREY for 'de' and "
                         "MJPG for 'rg'. YUYV can be negotiated on 'rg' but the "
                         "device then delivers partial frames - see below")
    ap.add_argument('--width', type=int, default=1280)
    ap.add_argument('--height', type=int, default=960)
    ap.add_argument('--fps', type=int, default=30,
                    help='frame rate to negotiate; the device falls back to its '
                         'slowest interval if this is not set')
    ap.add_argument('--frames', type=int, default=8,
                    help='buffers to capture; the De camera delivers two per '
                         'frame period, so ask for twice the frames wanted')
    ap.add_argument('--skip', type=int, default=0,
                    help='frames to discard before the ones that are kept')
    ap.add_argument('--no-meta', action='store_true',
                    help='do not stream the paired metadata node')
    ap.add_argument('--out', default=None,
                    help='write frames.raw and manifest.json here')
    args = ap.parse_args()

    nodes = find_pika_nodes(PIKA_VENDOR_ID, PIKA_PRODUCT_ID)
    if not nodes:
        print('No Creality Pika (%04x:%04x) on the bus. Is it plugged in?'
              % (PIKA_VENDOR_ID, PIKA_PRODUCT_ID))
        return 1

    if args.list:
        for interface, pair in sorted(nodes.items()):
            for kind, node in sorted(pair.items()):
                if node:
                    print('iface %-2s %-8s %-4s %s'
                          % (interface, kind, role_of(card_name(node)) or '?', node))
        return 0

    try:
        interface, pair, role = pick_function(nodes, args.camera)
    except LookupError as exc:
        print(exc)
        return 1

    tag = args.format or {'de': 'GREY', 'rg': 'MJPG'}[role]
    print('capturing %s from %s as %s %dx%d @ %d fps'
          % (role, pair['capture'], tag, args.width, args.height, args.fps))
    frames, packets, info = capture(pair, (tag, args.width, args.height),
                                    args.fps, args.frames, skip=args.skip,
                                    with_meta=not args.no_meta)
    if info['short_frames']:
        print('  %d of %d frames were shorter than the %d bytes %s declares:'
              % (info['short_frames'], len(frames),
                 info['frame_bytes'], info['fourcc']))
        print('  %s accepts %s but does not deliver whole frames of it; the '
              'payloads are partial' % (info['node'], info['fourcc']))

    for i, (seq, data, _ts) in enumerate(frames):
        note = ''
        if packets[i]:
            records = split_meta_records(packets[i][1])
            if records:
                note = '  meta=%d bytes, %d records, clock %d ns' % (
                    len(packets[i][1]), len(records), records[0]['device_clock_ns'])
            else:
                note = '  meta=%d bytes, no whole record in it' % len(packets[i][1])
        print('  frame %2d seq=%-5d %d bytes%s' % (i, seq, len(data), note))

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        raw = os.path.join(args.out, 'frames.raw')
        with open(raw, 'wb') as f:
            for _seq, data, _ts in frames:
                f.write(data)
        manifest = {
            'device': '%04x:%04x' % (PIKA_VENDOR_ID, PIKA_PRODUCT_ID),
            'interface': interface, 'role': role, 'negotiated': info,
            # Offsets are recorded because MJPG frames are variable-sized, so
            # frames.raw cannot be split by arithmetic the way GREY can.
            'frames': _frame_records(frames, packets),
        }
        with open(os.path.join(args.out, 'manifest.json'), 'w') as f:
            json.dump(manifest, f, indent=1)
        print('wrote %s (%d frames) and manifest.json' % (raw, len(frames)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
