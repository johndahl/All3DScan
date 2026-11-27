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

--lit writes one of the projector presets over the vendor protocol for the
duration of the capture and puts the device back afterwards in a finally, so a
capture that dies cannot leave the projector on. The measured settling is ~0.2 s
at 30 fps, so --lit also raises --skip to the measured warm-up (8 frames) unless
a larger skip was asked for: a capture that straddles the spin-up dip gives a
median that reads as "the projector did not light" when it did.

Usage:
  python3 tools/pika_capture.py --list
  python3 tools/pika_capture.py --camera de --frames 12 --out /tmp/pika_ir
  python3 tools/pika_capture.py --camera rg --format YUYV --frames 5 --out /tmp/pika_rgb
  python3 tools/pika_capture.py --camera de --frames 24 --lit mixed-blue --exposure 2000
"""

import argparse
import collections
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
from probe_pika_protocol import (
    EXPOSURE_MAX, EXPOSURE_MIN, ILLUMINATION_GATES, ILLUMINATION_MODIFIERS,
    PIKA_PRODUCT_ID, PIKA_VENDOR_ID, PRESETS, PROP_EXPOSURE, PROP_KEEP_ALIVE,
    WARMUP_FRAMES, XuTransport, build_get_property, build_heartbeat,
    build_set_property, describe_error, describe_unrestored, find_pika_nodes,
    property_values, restore_baseline)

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
    to retry makes a second run of the tool look broken when it is not. The
    whole setup path needs it, not just REQBUFS: S_FMT was seen to fail this way
    too, and every ioctl here is one that can be re-issued unchanged.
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
            _ioctl_retrying_busy(self.fd, VIDIOC_S_FMT, fmt)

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
                    _ioctl_retrying_busy(self.fd, VIDIOC_S_PARM, parm)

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
# The seven u16s after the clock are established now, and they are not seven
# independent fields: six of them are the 12-byte payload header the bulk-IN
# stream carries - see decode_meta_record in tools/re_probe/pika_bulk_stream.py.
# Bytes 10-21 are that header, byte 10 being 12 (its own length) in all 399
# records of one run, so the fifth u16 - bytes 16-17 - is the header's state word,
# which is where the exposure tag comes from, and bytes 8-9 are a counter that
# leads the header's last u16 by 0 or 1. The records are still kept verbatim: the
# header's two trailing u16s are not decoded, and a wrong name for a field is
# worse than an unnamed one.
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


# ---------------------------------------------------------------------------
# Illumination
#
# The projector is driven over the vendor XU protocol, which
# tools/probe_pika_protocol.py already speaks, so this reuses that framing
# rather than duplicating it. The XU control path and the video queue are
# independent - the probe tool has always streamed over v4l2-ctl while holding
# its own XU handle - so lighting the projector and streaming from this tool at
# the same time works.
# ---------------------------------------------------------------------------


def write_recording(out_dir, interface, role, info, frames, packets,
                    illumination=None):
    """Write `frames.raw` + `manifest.json` for a capture; return the raw path.

    Split out of main() because a session tool that switches the work mode and
    then streams wants to keep what it streamed: `pika_session.py --out` writes
    the same recording this tool writes, so a laser-mode capture goes straight
    into `pika_replay.py` instead of being described only by a live report.

    Offsets are recorded because MJPG frames are variable-sized, so frames.raw
    cannot be split by arithmetic the way GREY can.

    `illumination` records what the run asked the emitters to do and what the
    device was actually holding when the stream opened. A scene measurement is
    only reusable if the exposure and preset it was taken at travel with it:
    the pattern contribution was measured to run 0.79 levels at exposure 200
    and 7.19 at 3000, so a number read off a recording whose exposure is
    unknown is not a number at all.
    """
    os.makedirs(out_dir, exist_ok=True)
    raw = os.path.join(out_dir, 'frames.raw')
    with open(raw, 'wb') as f:
        for _seq, data, _ts in frames:
            f.write(data)
    manifest = {
        'device': '%04x:%04x' % (PIKA_VENDOR_ID, PIKA_PRODUCT_ID),
        'interface': interface, 'role': role, 'negotiated': info,
        'frames': _frame_records(frames, packets),
    }
    if illumination:
        manifest['illumination'] = illumination
    with open(os.path.join(out_dir, 'manifest.json'), 'w') as f:
        json.dump(manifest, f, indent=1)
    return raw


def teardown_illumination(transport, baseline, force_clean=False):
    """Restore the emitters and release the handle, whatever the restore does.

    The close is in a finally rather than after the restore call: a restore
    that raises would otherwise leave the fd open, and a leaked handle on the
    XU node leaves every later run unable to open the device at all - which
    reads as a dead scanner rather than as a missed write.

    Returns the properties the device left off their target, as
    (prop, value it holds, value wanted). A refused restore is not a restore, so
    the caller is told rather than the line being printed and dropped; what it
    means depends on which property: a gate left non-zero is light, a mode
    selector left elsewhere is only state.
    """
    if transport is None:
        return []
    try:
        unrestored = restore_baseline(transport, baseline, ILLUMINATION_GATES,
                                      ILLUMINATION_MODIFIERS, force_clean=force_clean)
    finally:
        transport.close()
    if unrestored:
        for line in describe_unrestored(unrestored):
            print('  WARNING: %s' % line)
    return unrestored


def readback_mismatch(prop_id, held, val):
    """None when the device holds what was written; the sentence saying it did
    not otherwise. The SET's error code is not consulted: prop 192 refuses every
    write while the unit is in 'Speckle Scan' and answers different codes for
    them (UNKNOWN for 0, DEVICE_BUSY for 1) while holding 6 throughout, so only
    the read-back says what the device is actually doing."""
    if held is None or held == val:
        return None
    return ('prop %d reads %d, not %d - the device did not take the write. The '
            'work mode pins some properties: in Speckle Scan prop 192 is held at '
            'its mode value and gate 152 refuses its own write, while both are '
            'accepted in Laser Lines Scan. Check the work mode before treating '
            'this as a fault' % (prop_id, held, val))


def illuminate(node, preset, exposure=0):
    """Apply an illumination preset; return (transport, baseline) to restore.

    The caller must call restore_baseline() in a finally: a capture that dies
    mid-run must not leave the projector lit. Gates and modifiers are put back
    to dark rather than to whatever was found at connect, so a run that died
    cannot hand a lit scanner to the next one.
    """
    if preset not in PRESETS:
        raise KeyError('unknown preset %r (try: %s)'
                       % (preset, ', '.join(sorted(PRESETS))))
    t = XuTransport(node)
    baseline = {}
    try:
        t.get_len()
        t.transceive(build_heartbeat())
        r = t.transceive(build_get_property(PROP_EXPOSURE))
        values = property_values(r)
        if values:
            baseline[PROP_EXPOSURE] = values[0]
        found = {}
        for pid in ILLUMINATION_GATES + ILLUMINATION_MODIFIERS:
            r = t.transceive(build_get_property(pid))
            values = property_values(r)
            if values:
                found[pid] = values[0]
            # Gates and modifiers are restored to dark, never to whatever was
            # found at connect. A non-zero value found there is not a state
            # worth preserving - it is what an earlier run that died left
            # behind, and treating it as the baseline hands the lit scanner to
            # everything that comes next. Measured: one run left modifier 192 at
            # 6, the next took that as its baseline, and the scanner stayed lit.
            baseline[pid] = 0
        # Everything to zero before the preset is written, so a gate left over
        # from an earlier run cannot be mistaken for part of this one. A
        # property already at zero is skipped: a redundant SET answers
        # DEVICE_BUSY, which would read as a fault here.
        for pid in ILLUMINATION_GATES + ILLUMINATION_MODIFIERS:
            if not found.get(pid):
                continue
            t.transceive(build_set_property(pid, 0))
            time.sleep(0.02)
        if exposure:
            t.transceive(build_set_property(PROP_EXPOSURE, exposure))
        for pid, val in PRESETS[preset].items():
            r = t.transceive(build_set_property(pid, val))
            if r['error']:
                # The numeric code too: the device answers codes the table does
                # not name (one was seen refusing 192=6), and 'UNKNOWN' alone
                # cannot be looked up later.
                print('  SET %-4d = %d err=%s(%d)'
                      % (pid, val, describe_error(r['error']), r['error']))
            # The error code is not the verdict (see readback_mismatch): the
            # value is read back and the run says what the device holds, which
            # is the only thing a lit run can claim to have driven.
            try:
                values = property_values(t.transceive(build_get_property(pid)))
            except Exception:
                values = None
            warning = readback_mismatch(pid, values[0] if values else None, val)
            if warning:
                print('  %s' % warning)
            time.sleep(0.02)
        for _ in range(5):
            try:
                t.transceive(build_set_property(PROP_KEEP_ALIVE, 1))
            except Exception:
                pass
            time.sleep(0.2)
    except Exception:
        # By the time this can fire, some gates may already be written. Closing
        # the handle without putting them back leaves the projector lit with
        # nothing holding the session: the next run reads that as its baseline.
        # Best-effort clean, and a restore failure must not mask the original
        # error, so it is caught here and only reported. teardown_illumination
        # puts the handle back even when the restore itself raises.
        try:
            teardown_illumination(t, baseline, force_clean=True)
        except Exception as e:
            print('  restore after failure failed: %s' % e)
        raise
    return t, baseline


def read_illumination_state(transport):
    """Every illumination property as the device holds it right now.

    Read back rather than echoed from what was written: prop 192 has been
    measured refusing every write while the unit sits in 'Speckle Scan' and
    holding its own value, so the request is not evidence about the device.
    """
    state = {}
    for pid in (PROP_EXPOSURE,) + ILLUMINATION_GATES + ILLUMINATION_MODIFIERS:
        try:
            values = property_values(transport.transceive(build_get_property(pid)))
        except Exception:
            values = None
        state[str(pid)] = values[0] if values else None
    return state


def illumination_record(preset, exposure, applied):
    """What a run asked the emitters to do, next to what the device held.

    Both halves matter: the request says what the run intended, the read-back
    says what the frames were taken under. Neither alone answers a later
    question about a recording.
    """
    if preset is None and not exposure:
        return None
    return {
        'preset': preset,
        'requested_exposure': exposure,
        'requested_properties': {str(k): v
                                 for k, v in (PRESETS.get(preset) or {}).items()},
        'as_read_back': applied or {},
    }


# ---------------------------------------------------------------------------
# The two-buffers-per-period structure
#
# The De camera delivers two buffers per frame period ~3 ms apart. Whether those
# are the same exposure twice or two different exposures decides how a pattern
# sequence has to be counted, and it is measured here rather than assumed: if
# the two are the same exposure, the difference within a period is the same size
# as the difference across periods; if they are different, it is larger.
#
# Pairing is by kernel timestamp gap, never by index parity: one dropped buffer
# shifts every later pairing, and dropped reads are counted for a reason.
# ---------------------------------------------------------------------------


def group_frame_pairs(entries, fps):
    """Group captured buffer entries into frame periods by their timestamps."""
    if fps <= 0:
        return [[e] for e in entries]
    # Half the negotiated period separates the ~3.1 ms intra-pair gap from the
    # ~5.2 ms inter-pair gap even at 120 fps.
    threshold = 1000000.0 / fps / 2.0
    groups = []
    for entry in entries:
        if groups and entry['kernel_ts_us'] - groups[-1][-1]['kernel_ts_us'] <= threshold:
            groups[-1].append(entry)
        else:
            groups.append([entry])
    return groups


def buffer_stats(data, step=97):
    """Mean and max of a subsample of a raw frame - enough to see a lit frame."""
    sample = data[::step]
    if not sample:
        return {'mean': 0.0, 'max': 0}
    return {'mean': round(sum(sample) / len(sample), 2), 'max': max(sample)}


def mean_abs_diff(a, b, step=97):
    """Mean absolute difference between subsamples of two raw frames."""
    sa, sb = a[::step], b[::step]
    n = min(len(sa), len(sb))
    if not n:
        return 0.0
    return round(sum(abs(x - y) for x, y in zip(sa, sb)) / n, 3)


def bimodality(means):
    """Is the set of buffer levels two clusters, or one drifting band?

    Returns (gap, noise, bimodal). Sorting the levels and taking the largest
    jump between neighbours finds the split if there is one; the noise is the
    largest of the remaining jumps. This is the statistic that separates a lit
    run from an unlit one: measured, a lit run sits in two clusters 3.7 apart
    whose own spread is 0.02; a flat scene with the projector driven alternates
    by about 0.45; an unlit run drifts over 0.3 with no jump larger than its own
    spread.

    It exists because counting "one bright and one dim per period" is not
    evidence on its own - splitting a band of pure noise at its midpoint also
    puts one buffer either side of it in every pair.

    The split also has to be roughly balanced: the alternation puts about half
    the buffers on each side, so a flat band with a couple of outliers in it is
    not two exposures and must not read as one.
    """
    s = sorted(means)
    if len(s) < 4:
        return 0.0, 0.0, False
    jumps = [round(s[i + 1] - s[i], 6) for i in range(len(s) - 1)]
    gap = max(jumps)
    rest = [j for j in jumps if j != gap] or [0.0]
    noise = max(rest)
    split = jumps.index(gap)
    balanced = min(split + 1, len(s) - split - 1) >= max(2, len(s) // 4)
    return round(gap, 3), round(noise, 3), (gap > 4 * noise and gap > 0.2 and balanced)


def report_pairs(entries, raw, fps):
    """Print the period structure and whether a period's two buffers differ.

    Measured on hardware with the projector driven: every two-buffer period
    holds exactly one bright and one dim buffer, so the two are two
    illuminations and not one exposure delivered twice. With the emitters off
    the levels collapse together and the pairs come out same/same, which is why
    the level spread is printed rather than a bare pair count.
    """
    pairs = group_frame_pairs(entries, fps)
    sizes = {}
    for g in pairs:
        sizes[len(g)] = sizes.get(len(g), 0) + 1
    print('  %d buffers -> %d frame periods: %s'
          % (len(entries), len(pairs),
             ', '.join('%d-buffer x %d' % (n, c) for n, c in sorted(sizes.items()))))
    two = [g for g in pairs if len(g) == 2]
    if len(two) < 2:
        print('  not enough two-buffer periods to compare within/across periods')
        return

    def buf(entry):
        return raw[entry['offset']:entry['offset'] + entry['bytes']]

    means = [buffer_stats(buf(e))['mean'] for e in entries]
    lo, hi = min(means), max(means)
    gap, noise, bimodal = bimodality(means)
    print('  buffer levels %.2f..%.2f; cluster gap %.2f vs cluster noise %.2f -> %s'
          % (lo, hi, gap, noise,
             'two exposures per period' if bimodal else 'no lit/ambient split'))
    if not bimodal:
        # Without a real split the bright/dim labels below are noise, and so is
        # any count made from them. Saying so is the point.
        print('  the levels are one band, so the two buffers of a period cannot '
              'be told apart by brightness in this run')
        return
    mid = (lo + hi) / 2.0
    cls = ['L' if m > mid else 'd' for m in means]
    mixed = sum(1 for g in two if cls[g[0]['index']] != cls[g[1]['index']])
    order = collections.Counter(''.join(cls[e['index']] for e in g) for g in two)
    print('  %d of %d periods hold one bright and one dim buffer; order: %s'
          % (mixed, len(two), dict(order)))

    intra, cross = [], []
    for i, g in enumerate(two):
        intra.append(mean_abs_diff(buf(g[0]), buf(g[1])))
        if i + 1 < len(two):
            cross.append(mean_abs_diff(buf(g[1]), buf(two[i + 1][0])))
    intra.sort()
    cross.sort()
    print('  within one period: mean abs diff %.2f (median %.2f, n=%d)'
          % (sum(intra) / len(intra), intra[len(intra) // 2], len(intra)))
    print('  across periods:    mean abs diff %.2f (median %.2f, n=%d)'
          % (sum(cross) / len(cross), cross[len(cross) // 2], len(cross)))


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
    ap.add_argument('--lit', default=None, choices=sorted(PRESETS),
                    help='illuminate with this preset for the duration of the '
                         'capture, then put the device back; --skip is raised '
                         'to the measured %d-frame warm-up if it is lower'
                         % WARMUP_FRAMES)
    ap.add_argument('--exposure', type=int, default=0,
                    help='IR exposure (prop %d); 0 leaves it alone, else %d..%d'
                         % (PROP_EXPOSURE, EXPOSURE_MIN, EXPOSURE_MAX))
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
    if args.exposure and not EXPOSURE_MIN <= args.exposure <= EXPOSURE_MAX:
        ap.error('--exposure must be 0 (leave it alone) or %d..%d'
                 % (EXPOSURE_MIN, EXPOSURE_MAX))

    skip = args.skip
    if args.lit and skip < WARMUP_FRAMES:
        # Measured: the emitters take ~0.2 s to settle after the gates are
        # written, and the frames before that are the spin-up ramp - a sample
        # that straddles the dip gives a median reading of "not lit" for a
        # projector that is lit.
        skip = WARMUP_FRAMES
        print('  --lit: raising --skip to %d (measured projector warm-up)' % skip)

    info = None
    transport = None
    baseline = {}
    applied = None
    try:
        if args.lit:
            print('  illuminating: preset %r%s'
                  % (args.lit,
                     '' if not args.exposure else ', exposure %d' % args.exposure))
            transport, baseline = illuminate(pair['capture'], args.lit, args.exposure)
            # Read the emitters back before the stream opens, so the recording
            # says what the frames were taken under rather than what was asked
            # for. This is before capture on purpose: the settle is measured from
            # stream start, so reads here cost nothing the measurement cares about.
            applied = read_illumination_state(transport)
        frames, packets, info = capture(pair, (tag, args.width, args.height),
                                        args.fps, args.frames, skip=skip,
                                        with_meta=not args.no_meta)
    finally:
        # In a finally: a capture that dies mid-run must not leave the
        # projector lit, or the next run reads that as its baseline.
        teardown_illumination(transport, baseline)

    if info['short_frames']:
        print('  %d of %d frames were shorter than the %d bytes %s declares:'
              % (info['short_frames'], len(frames),
                 info['frame_bytes'], info['fourcc']))
        print('  %s accepts %s but does not deliver whole frames of it; the '
              'payloads are partial' % (info['node'], info['fourcc']))

    # Brightness only means anything for an uncompressed format: the bytes of
    # an MJPG frame are entropy-coded, so their mean says nothing about light.
    uncompressed = info['fourcc'] not in COMPRESSED_FORMATS
    for i, (seq, data, _ts) in enumerate(frames):
        note = ''
        if uncompressed:
            st = buffer_stats(data)
            note = '  mean=%6.2f max=%3d' % (st['mean'], st['max'])
        if packets[i]:
            records = split_meta_records(packets[i][1])
            if records:
                note += '  meta=%d bytes, %d records, clock %d ns' % (
                    len(packets[i][1]), len(records), records[0]['device_clock_ns'])
            else:
                note += '  meta=%d bytes, no whole record in it' % len(packets[i][1])
        print('  frame %2d seq=%-5d %d bytes%s' % (i, seq, len(data), note))

    entries = _frame_records(frames, packets)
    if args.out:
        raw = write_recording(args.out, interface, role, info, frames, packets,
                              illumination=illumination_record(args.lit,
                                                               args.exposure,
                                                               applied))
        print('wrote %s (%d frames) and manifest.json' % (raw, len(frames)))

    if uncompressed:
        # Offsets in `entries` are relative to the concatenated buffers, which
        # is exactly how frames.raw is laid out.
        report_pairs(entries, b''.join(d for _s, d, _t in frames), args.fps)
    return 0


if __name__ == '__main__':
    sys.exit(main())
