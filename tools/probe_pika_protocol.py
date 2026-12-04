#!/usr/bin/env python3
"""
Activate Creality Pika structured-light projector via the Orbbec vendor protocol
carried over the UVC Extension Unit (V4L2 XU ioctl).

Protocol (OrbbecSDK_v2 src/device/protocol/Protocol.cpp):
  Request  : magic 'MG' (0x4d47), sizeInHalfWords, opcode, request_id, payload
  Response : magic 'BR' (0x4252), sizeInHalfWords, opcode, request_id, error_code
  sizeInHalfWords counts the PAYLOAD ONLY, not the header:
      GET_PROPERTY  payload = uint32 propertyId            -> 2 half-words
      SET_PROPERTY  payload = uint32 propertyId + int32 v  -> 4 half-words
      HEARTBEAT     no payload                             -> 0 half-words
  (Using the total frame size 6/8 instead of 2/4 makes the device answer
   INVALID_REQUEST / UNSUPPORTED -- that was the original blocker.)

Transport: UVC XU via UVCIOC_CTRL_QUERY ioctl on the depth video node.
  unit=4, selector=2, query: 0x85 GET_LEN / 0x81 GET_CUR / 1 SET_CUR
  payload length negotiated as 64 bytes
  (matches dolan-oss/crealityscan-linux-compat src/usb-bridge/control-helper.py
  and tools/pika-recorder/device.py)

Key property ids (OrbbecSDK_v2 Property.h + InternalProperty.hpp):
    3  OB_PROP_LASER_BOOL              blue line laser on-off
    6  OB_PROP_FLOOD_BOOL              IR flood LED on-off
   62  OB_PROP_FAN_WORK_MODE_INT       fan work mode
  110  OB_PROP_FAN_WORK_LEVEL_INT      fan speed setting
   87  OB_PROP_WATCHDOG_BOOL           watchdog enable
  225  OB_PROP_DEVICE_KEEP_ALIVE_INT   heartbeat keep-alive
 2026  IR exposure                     10..3000, step 10, default 1000
  192  projector line/pattern mode     0..6, default 1

Pika illumination gates (verified against the Pika, reference illumination.py):
  gates     3, 6, 152, 153, 156, 157, 158, 219, 221   (0/1)
  modifiers 98, 178, 179, 192                         (192 = 0..6)

Measured on this Pika (fw v1 protocol):
  * OB_PROP_START_IR_STREAM (127) / OB_PROP_START_DEPTH_STREAM (126) are
    rejected with INVALID_REQUEST -- the v2 "start stream" properties do not
    exist on this firmware. The projector is driven by the gates above.
  * Writing a gate that already holds the requested value returns DEVICE_BUSY;
    skip redundant writes.
  * After the gates are written the projector needs ~0.2 s (about 6 frames at
    30 fps) to spin up. Capturing fewer/earlier frames shows only ambient
    (mean ~17, max ~50). Settled laser frames measure mean ~36, max 175-255,
    ~140k pixels > 50 -- matching the reference recorder.
  * The V4L2 frame rate must be negotiated explicitly; the device otherwise
    falls back to its lowest discrete interval.
  * The emitters settle both ways: ~0.2 s to come up after the gates are
    written, and ~0.15 s to go dark after they are cleared. Frames captured
    immediately after either change show the previous state, not the new one.
  * The node numbers move every time the scanner re-enumerates, so they are
    read from sysfs rather than hard-coded.

This is a probe, not a scanner driver: it proves the projector answers, and
measures what the infrared camera sees. Nothing here is wired into the app's
capture path — the Pika has no depth decoder or calibration reader yet.

Usage:
  python3 tools/probe_pika_protocol.py --list-presets
  python3 tools/probe_pika_protocol.py --read-only
  python3 tools/probe_pika_protocol.py --preset mixed-blue --exposure 2000 \
      --fps 30 --frames 12 --skip 8 --pgm /tmp/laser.pgm
  python3 tools/probe_pika_protocol.py --preset off --no-capture --force-clean
"""
import argparse
import ctypes
import os
import struct
import subprocess
import sys
import tempfile
import time

HP_REQUEST_MAGIC = 0x4D47   # 'MG'
HP_RESPONSE_MAGIC = 0x4252  # 'BR'

OPCODE_GET_PROPERTY = 1
OPCODE_SET_PROPERTY = 2
OPCODE_GET_STRUCTURE_DATA = 3
OPCODE_HEARTBEAT_AND_STATE = 5
# The read half of the raw/structure commands. Only the read directions are
# named here: the SDK's SET_STRUCTURE_DATA (4) and the v1.1 write list commands
# (32/33/34) can rewrite factory calibration, and nothing in this project has
# any business sending them.
OPCODE_INIT_READ_RAW_DATA = 17
OPCODE_READ_RAW_DATA = 18
OPCODE_FINISH_READ_RAW_DATA = 19
OPCODE_GET_COMMAND_VERSION_V1_1 = 26
OPCODE_GET_STRUCTURE_DATA_V1_1 = 27
# The one write this project makes. It is scoped to property 1043 (the current
# depth work mode) and nothing else: the SDK's SET_STRUCTURE_DATA (4) and the
# v1.1 write list commands (32/33/34) can rewrite factory calibration, and
# nothing in this project has any business sending those.
OPCODE_SET_STRUCTURE_DATA_V1_1 = 28
OPCODE_INIT_READ_STRUCT_DATA_LIST_V1_1 = 29
OPCODE_READ_STRUCT_DATA_LIST_V1_1 = 30
OPCODE_FINISH_READ_STRUCT_DATA_LIST_V1_1 = 31
OPCODE_GET_PROTOCOL_VERSION = 0xFE
# The device-side parameter window. The SDK's opcode table has no entry for it,
# so this name is ours, taken from what the capture shows it does: a request
# carrying an address and a length, answered with exactly that many bytes. See
# tools/pika_param_store.py and docs/protocol/RE_NOTES.md.
OPCODE_READ_PARAM_STORE = 25

PROP_LASER = 3
PROP_FLOOD = 6
PROP_FAN_WORK_MODE = 62
PROP_FAN_WORK_LEVEL = 110
PROP_START_DEPTH_STREAM = 126
PROP_START_IR_STREAM = 127
PROP_STOP_DEPTH_STREAM = 38
PROP_STOP_IR_STREAM = 39
PROP_WATCHDOG = 87
PROP_KEEP_ALIVE = 225
PROP_EXPOSURE = 2026
#: OB_STRUCT_CURRENT_DEPTH_ALG_MODE. Read with opcode 27, written with opcode 28
#: using the unit's own 4034 list entry for the mode - never a remembered
#: checksum, which is what makes the sequence survive a firmware that ships
#: different modes.
PROP_CURRENT_DEPTH_ALG_MODE = 1043

# The v2 "start stream" properties, which this firmware does not have. Listed
# so a reader knows they were tried and rejected, not overlooked.
REJECTED_ON_PIKA = (PROP_START_DEPTH_STREAM, PROP_START_IR_STREAM)

# The Pika's own illumination properties, recovered from the reference project
# (doolan-oss/crealityscan-linux-compat, src/usb-bridge/illumination.py) and
# confirmed on this unit: the gates are the on/off switches, the modifiers
# choose how the lit emitters are driven.
#
# The modifiers are not freely writable. Prop 192 is pinned by the unit's work
# mode (prop 4035): in 'Speckle Scan' it reads 6 and refuses every other value,
# in 'Laser Lines Scan' it takes 0, 1, 4 and 6 alike. The refusal code varies -
# DEVICE_BUSY or UNKNOWN - but the value never moves, so a preset that writes
# 192 only works in the work mode that owns that pattern. A restore of 192
# refused in Speckle Scan is therefore the device holding its mode, not a fault;
# what matters is whether a *gate* was left non-zero, which is light.
ILLUMINATION_GATES = (3, 6, 152, 153, 156, 157, 158, 219, 221)
ILLUMINATION_MODIFIERS = (98, 178, 179, 192)


def describe_unrestored(unrestored):
    """Human-readable lines for properties the device left off their target.

    Which property matters, not merely that something is off: a gate left
    non-zero is light, and light is what contaminates the next run. A modifier
    left elsewhere is usually the work mode holding it, which is state rather
    than light, and saying "the unit is lit" about it would send the next person
    chasing the wrong thing.
    """
    if not unrestored:
        return []
    lit = [pid for pid, held, _want in unrestored
           if pid in ILLUMINATION_GATES and held]
    lines = ['left %s off the values it was given' % (unrestored,)]
    if lit:
        lines.append('a gate is still non-zero (%s), so the unit may be '
                     'emitting light' % (lit,))
    else:
        lines.append('every emitter gate reads 0, so the unit is dark')
    if any(pid in ILLUMINATION_MODIFIERS for pid, _held, _want in unrestored):
        lines.append('a modifier is among them, and the work mode pins some of '
                     'those (prop 192 is held at its mode value in Speckle '
                     'Scan) - check the work mode before treating this as a fault')
    return lines

# IR exposure (prop 2026) as the device reports it: 10..3000, step 10, default 1000.
EXPOSURE_MIN, EXPOSURE_MAX, EXPOSURE_STEP, EXPOSURE_DEFAULT = 10, 3000, 10, 1000

# Illumination presets: gate/modifier id -> value. Named after what the
# reference project's presets do. Only 'mixed-blue' has been measured bright on
# hardware; the rest are the reference's combinations, unverified here.
PRESETS = {
    'off': {},
    'laser1': {3: 1},
    'laser2': {152: 1},
    'laser3': {153: 1},
    'laser4': {219: 1},
    'rgb-white': {156: 1},
    'ir-white': {157: 1},
    'ir-blue': {158: 1},
    'flood': {6: 1},
    'long-range': {221: 1},
    'laser-blue': {3: 1, 158: 1},
    'ir-switch': {98: 1, 3: 1},
    'ir-work': {179: 1, 3: 1},
    'ir-mask': {178: 1, 158: 1},
    'mixed-dual': {192: 4, 3: 1, 152: 1},
    'mixed-white': {192: 4, 3: 1, 152: 1, 156: 1},
    'mixed-blue': {192: 4, 3: 1, 152: 1, 158: 1},
    'marker-laser': {192: 0, 3: 1, 158: 1},
    'speckle-gate-off': {192: 6},
    # Measured on this unit, not from the reference: the combination that
    # reliably produces the lit/ambient alternation the De camera delivers
    # (one bright and one dim buffer in every frame period). Reproduced 3/3
    # runs at exposure 2000. 192=6 on its own does nothing; gate 3 is what
    # carries the light.
    'speckle-lit': {192: 6, 3: 1, 152: 1},
}
for _mode in range(7):
    PRESETS['line-mode-%d' % _mode] = {192: _mode, 3: 1}

# The projector only shows up this long after the gates are written, measured
# as ~0.2 s at 30 fps. Frames before this are the spin-up ramp, not signal.
WARMUP_FRAMES = 8

_request_id = [0]


def _next_id():
    _request_id[0] = (_request_id[0] + 1) & 0xFFFF
    return _request_id[0]


def req_header(opcode, payload_half_words):
    return struct.pack('<HHHH', HP_REQUEST_MAGIC, payload_half_words, opcode, _next_id())


def build_get_property(prop_id):
    # payload = propertyId (4 bytes) = 2 half-words  (SDK: sizeInHalfWords=2)
    return req_header(OPCODE_GET_PROPERTY, 2) + struct.pack('<I', prop_id)


def build_set_property(prop_id, value):
    # payload = propertyId + value (8 bytes) = 4 half-words  (SDK: sizeInHalfWords=4)
    return req_header(OPCODE_SET_PROPERTY, 4) + struct.pack('<Ii', prop_id, value)


def build_heartbeat():
    # no payload  (SDK: sizeInHalfWords=0)
    return req_header(OPCODE_HEARTBEAT_AND_STATE, 0)


def build_protocol_version():
    return req_header(OPCODE_GET_PROTOCOL_VERSION, 0)


# --- read-only structure / raw-data requests -------------------------------
# Layouts are the SDK's own (Protocol.cpp initGetStructureDataReq,
# initStartGetStructureDataListReq, initGetStructureDataListReq,
# initReadRawDataReq): a bare propertyId is 2 half-words, and the paged reads
# carry propertyId + offset + size = 6 half-words.

def build_get_structure_data(prop_id):
    return req_header(OPCODE_GET_STRUCTURE_DATA, 2) + struct.pack('<I', prop_id)


def build_get_structure_data_v1_1(prop_id):
    """GET_STRUCTURE_DATA_V1_1 (27): read one v1.1 structure.

    The SDK's initGetStructureDataReqV1_1 sends only the property id; the reply
    carries cmdVer before the structure bytes. This is the read path for
    OB_STRUCT_CURRENT_DEPTH_ALG_MODE (1043), which is not a paged list.
    """
    return req_header(OPCODE_GET_STRUCTURE_DATA_V1_1, 2) + struct.pack('<I', prop_id)


def build_command_version(prop_id):
    return req_header(OPCODE_GET_COMMAND_VERSION_V1_1, 2) + struct.pack('<I', prop_id)


# --- the work-mode write ----------------------------------------------------
#
# The vendor app's laser-mode switch, taken from the capture byte-for-byte:
# opcode 28, property 1043, cmdVer 0, then the 52-byte OBDepthWorkMode_Internal
# it had just read out of the unit's own 4034 list. sizeInHalfWords is 29, so
# the frame is 8 + 58 = 66 bytes - wider than the 64-byte control every small
# property frame uses. That is why the write has to go out on a wide control
# (the app uses selector 1, GET_LEN 512) and why sending it on selector 2 would
# truncate it inside the mode name.

WORK_MODE_CHECKSUM_BYTES = 16
WORK_MODE_NAME_BYTES = 32
WORK_MODE_RECORD_BYTES = WORK_MODE_CHECKSUM_BYTES + WORK_MODE_NAME_BYTES + 4


def build_work_mode_record(name, checksum, option_code):
    """Pack the 52-byte work-mode record the unit reports in property 4034.

    `checksum` is the hex string as 4034 reports it, not raw bytes: the unit
    names its modes by that string, and the record carries it as 16 binary
    bytes. `name` is NUL-padded to 32.
    """
    raw = bytes.fromhex(checksum)
    if len(raw) != WORK_MODE_CHECKSUM_BYTES:
        raise ValueError('work-mode checksum is %d bytes, expected %d'
                         % (len(raw), WORK_MODE_CHECKSUM_BYTES))
    encoded = name.encode('utf-8')
    if len(encoded) >= WORK_MODE_NAME_BYTES:
        raise ValueError('work-mode name %r does not fit %d bytes'
                         % (name, WORK_MODE_NAME_BYTES))
    record = raw + encoded.ljust(WORK_MODE_NAME_BYTES, b'\x00')
    record += struct.pack('<I', option_code)
    if len(record) != WORK_MODE_RECORD_BYTES:
        raise ValueError('work-mode record is %d bytes, expected %d'
                         % (len(record), WORK_MODE_RECORD_BYTES))
    return record


def build_set_structure_data_v1_1(prop_id, record, cmd_ver=0):
    """SET_STRUCTURE_DATA_V1_1 (28): write one v1.1 structure.

    The mirror of build_get_structure_data_v1_1: propertyId + cmdVer + the
    structure bytes, and sizeInHalfWords counts everything after the fixed
    8-byte request header.
    """
    payload = struct.pack('<IH', prop_id, cmd_ver) + record
    return (req_header(OPCODE_SET_STRUCTURE_DATA_V1_1, len(payload) // 2)
            + payload)


def build_set_work_mode(mode, prop_id=PROP_CURRENT_DEPTH_ALG_MODE):
    """Write one 4034 list entry back as the unit's current work mode.

    `mode` is a decoded 4034 entry (name / checksum / option_code) as returned
    by decode_work_modes(). Selecting with the unit's own entry rather than a
    remembered checksum is what keeps the sequence correct on a firmware that
    ships different modes.
    """
    record = build_work_mode_record(mode['name'], mode['checksum'],
                                    mode.get('option_code', 0))
    return build_set_structure_data_v1_1(prop_id, record)


def build_init_structure_list(prop_id):
    return req_header(OPCODE_INIT_READ_STRUCT_DATA_LIST_V1_1, 2) + struct.pack('<I', prop_id)


def build_read_structure_list(prop_id, offset, size):
    return (req_header(OPCODE_READ_STRUCT_DATA_LIST_V1_1, 6)
            + struct.pack('<III', prop_id, offset, size))


def build_finish_structure_list(prop_id):
    return req_header(OPCODE_FINISH_READ_STRUCT_DATA_LIST_V1_1, 2) + struct.pack('<I', prop_id)


def build_init_read_raw(prop_id):
    return req_header(OPCODE_INIT_READ_RAW_DATA, 2) + struct.pack('<I', prop_id)


def build_read_raw(prop_id, offset, size):
    return (req_header(OPCODE_READ_RAW_DATA, 6)
            + struct.pack('<III', prop_id, offset, size))


def build_finish_read_raw(prop_id):
    return req_header(OPCODE_FINISH_READ_RAW_DATA, 2) + struct.pack('<I', prop_id)


# --- the device-side parameter window (opcode 25) ---------------------------
#
# Measured on the laser capture: the request payload is `address:u32,
# sizeInHalfWords:u16` (6 bytes = 3 half-words) and the reply is exactly
# sizeInHalfWords*2 bytes. There is no INIT/FINISH session around it and no
# property id in it, which is why the property table never showed it. The
# vendor app asks for 768-byte pages (384 half-words) except six of 512, and
# takes the reply off the 1024-byte control - on the 64-byte control the page
# would come back silently cut at 54 bytes.
PARAM_STORE_PAGE_HALF_WORDS = 384
PARAM_STORE_MIN_HALF_WORDS = 1
PARAM_STORE_MAX_HALF_WORDS = 0xFFFF


def build_read_param_store(address, size_half_words=PARAM_STORE_PAGE_HALF_WORDS):
    """READ_PARAM_STORE (25): read sizeInHalfWords*2 bytes at a device address.

    Read-only by construction: the request carries an address and a length and
    the device answers with bytes. There is no write form of this opcode in the
    captured traffic, and this project builds none.
    """
    if not 0 <= address <= 0xFFFFFFFF:
        raise ValueError('param-store address %#x does not fit a u32' % address)
    if not PARAM_STORE_MIN_HALF_WORDS <= size_half_words <= PARAM_STORE_MAX_HALF_WORDS:
        raise ValueError('param-store size %d half-words is outside 1..%d'
                         % (size_half_words, PARAM_STORE_MAX_HALF_WORDS))
    return (req_header(OPCODE_READ_PARAM_STORE, 3)
            + struct.pack('<IH', address, size_half_words))


def parse_response(data):
    """Split one reply frame.

    sizeInHalfWords counts what the device puts after the fixed part of the
    reply header, errorCode included, so the payload is sizeInHalfWords*2 - 2
    (the SDK's getStructureDataSize / getStructureDataSizeV1_1 do the same
    subtraction). The XU transfer is a fixed 64 bytes whatever the device
    declares, so the buffer always runs past the answer: `data` is the slice
    the device actually declared, `payload` is everything the ioctl handed back
    including the padding. Anything that decides how much of a reply is real
    must use `declared`/`data`, not len(payload).
    """
    if len(data) < 10:
        return None
    magic, size_hw, opcode, req_id, err = struct.unpack('<HHHHH', data[:10])
    payload = data[10:]
    declared = max(0, size_hw * 2 - 2)
    return {'magic': magic, 'size_hw': size_hw, 'opcode': opcode,
            'req_id': req_id, 'error': err, 'payload': payload,
            'declared': declared, 'data': payload[:declared]}


def property_values(parsed):
    """The five int32s a GET_PROPERTY reply reports, or None if it declares
    fewer.

    The reply buffer is always the full negotiated transfer length, so
    `len(payload) >= 20` says nothing: it stays true when the device declared
    no payload at all and the rest is padding. The declared length is what
    separates the answer from the padding.
    """
    if not parsed or parsed.get('error'):
        return None
    if parsed.get('declared', 0) < 20:
        return None
    return struct.unpack('<5i', parsed['data'][:20])


def describe_error(err):
    return {0x0000: 'OK', 0x0001: 'INVALID_REQUEST', 0x0002: 'UNSUPPORTED',
            0x0003: 'DEVICE_BUSY', 0x0004: 'FORBIDDEN', 0x0005: 'ERROR_COMMAND',
            0x0006: 'NOT_FOUND', 0x8000: 'REPETITIVE(warn)',
            0xFFFF: 'UNKNOWN'}.get(err, hex(err))


# The device answers this when it is still busy with what we asked it to do -
# most often a property written while its stream is being torn down. It is a
# "not yet", not a "no", so the write has to be tried again rather than believed.
ERROR_DEVICE_BUSY = 0x0003

UVC_SET_CUR = 1
UVC_GET_CUR = 0x81
UVC_GET_LEN = 0x85
UVCIOC_CTRL_QUERY = 0xC0107521
XU_UNIT = 4
XU_SELECTOR = 2


class XuStruct(ctypes.Structure):
    _fields_ = [('unit', ctypes.c_ubyte), ('selector', ctypes.c_ubyte),
                ('query', ctypes.c_ubyte), ('size', ctypes.c_ushort),
                ('data', ctypes.c_void_p)]


libc = ctypes.CDLL(None, use_errno=True)


class XuTransport:
    """Vendor protocol over the UVC XU control on a V4L2 node.

    Requests go out on `selector` (2 by default, negotiated length 64). The
    device's XU unit also implements selectors 1 and 3, negotiated 512 and
    1024 - see `_narrowest_control`. Both directions are affected: replies come
    back on whichever control is read, truncated to that control's length, so
    a structure bigger than 64 bytes is only fully readable when the reply is
    taken off a wide enough control, and a request bigger than 64 bytes (the
    work-mode write) cannot be sent on the narrow one at all. Reading a big
    reply off selector 2 does not fail; it silently returns the first 54
    payload bytes.
    """

    def __init__(self, node, unit=XU_UNIT, selector=XU_SELECTOR):
        self.fd = os.open(node, os.O_RDWR | os.O_NONBLOCK)
        self.unit = unit
        self.selector = selector
        self.length = None
        #: Set by use_wide_reply(); None keeps replies on the request selector.
        self.reply_selector = None
        self.reply_length = None
        #: Set by use_wide_request(); None lets set_cur() pick only when a
        #: frame is too wide for the narrow control.
        self.request_selector = None
        self.request_length = None

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def _xu(self, query, length, payload=b'', selector=None):
        buf = ctypes.create_string_buffer(max(length, 1))
        if payload:
            ctypes.memmove(buf, payload, min(length, len(payload)))
        arg = XuStruct(self.unit, self.selector if selector is None else selector,
                       query, length, ctypes.addressof(buf))
        ret = libc.ioctl(self.fd, ctypes.c_ulong(UVCIOC_CTRL_QUERY), ctypes.byref(arg))
        if ret < 0:
            errno = ctypes.get_errno()
            raise OSError(errno, os.strerror(errno))
        return buf.raw[:length]

    def get_len(self, selector=None):
        """Negotiated transfer length of one control on this unit."""
        length = int.from_bytes(
            self._xu(UVC_GET_LEN, 2, selector=self.selector
                     if selector is None else selector), 'little')
        if selector is None or selector == self.selector:
            self.length = length
        return length

    def _narrowest_control(self, min_payload_bytes, max_selector=16):
        """The smallest control on this unit that can carry the payload.

        The XU unit's descriptor declares which selectors exist (`bmControls`),
        and each answers GET_LEN with its own transfer size. Picking the
        smallest that fits rather than the largest keeps the transfer as close
        to what the device expects as it can be. The vendor app picks per
        transfer too - 64-byte controls for the small property frames, 512 for
        the work-mode write and the 26-byte UVC commit block, 1024 for the big
        structure replies - and negotiates GET_LEN every time rather than
        caching it.
        """
        best = None
        for candidate in range(1, max_selector + 1):
            try:
                length = self.get_len(candidate)
            except OSError:
                continue        # the driver has no control at this selector
            if length >= min_payload_bytes and (best is None or length < best[1]):
                best = (candidate, length)
        return best

    def use_wide_reply(self, min_payload_bytes, max_selector=16):
        """Point replies at the narrowest control that can carry the payload.

        Returns (selector, length) or None when no control is wide enough - in
        which case replies stay where they were and the caller has to page.
        """
        best = self._narrowest_control(min_payload_bytes, max_selector)
        if best is None:
            return None
        self.reply_selector, self.reply_length = best
        return best

    def use_wide_request(self, min_payload_bytes, max_selector=16):
        """Pick the control set_cur() will use for a frame this wide.

        A work-mode write is 66 bytes and does not fit the 64-byte control the
        small property frames use. Calling this first makes the choice explicit
        and testable; set_cur() also falls back to it on its own when a frame
        would otherwise be truncated.
        """
        best = self._narrowest_control(min_payload_bytes, max_selector)
        if best is None:
            return None
        self.request_selector, self.request_length = best
        return best

    def get_cur(self, length=None):
        if self.reply_selector is not None:
            return self._xu(UVC_GET_CUR, length or self.reply_length
                            or self.get_len(self.reply_selector),
                            selector=self.reply_selector)
        return self._xu(UVC_GET_CUR, length or self.length or self.get_len())

    def set_cur(self, payload):
        """Send one SET_CUR, widening the control only when the frame needs it.

        Small property frames go out on the request selector (2, 64 bytes) as
        the device expects. A work-mode write is 66 bytes: on a 64-byte control
        the ioctl truncates it inside the mode name and the device never sees a
        complete frame, so the transfer moves to the narrowest control that
        fits and is padded to that control's negotiated length - which is what
        the vendor app does (selector 1, wLength 512).
        """
        length = self.length or self.get_len()
        selector = self.selector
        if len(payload) > length:
            if self.request_selector is None:
                self.use_wide_request(len(payload))
            if self.request_selector is None:
                raise ValueError(
                    'XU frame of %d bytes needs a control wider than any on '
                    'this unit' % len(payload))
            selector, length = self.request_selector, self.request_length
        if len(payload) != length:
            payload = payload.ljust(length, b'\x00')[:length]
        return self._xu(UVC_SET_CUR, length, payload, selector=selector)

    def transceive(self, request, retries=3):
        """Send one framed request and return its reply.

        The reply is matched on requestId. A UVC XU transfer that fails after
        the SET_CUR has reached the device leaves that request's reply sitting
        in the device's out queue, and the next GET_CUR reads *that* instead of
        its own answer — which shows up as a property reporting some other
        property's value, not as an error. Draining until the ids line up is
        what makes a read after a failed write trustworthy.
        """
        want = struct.unpack('<H', request[6:8])[0]
        want_opcode = struct.unpack('<H', request[4:6])[0]
        last = None
        for attempt in range(retries):
            try:
                self.set_cur(request)
                time.sleep(0.01)  # reference project uses 10ms between SET and GET
                for _ in range(8):
                    parsed = parse_response(self.get_cur())
                    if not parsed or parsed['magic'] != HP_RESPONSE_MAGIC:
                        continue
                    if parsed['req_id'] != want:
                        continue  # a stale reply from an earlier request
                    if parsed['opcode'] != want_opcode:
                        # The id alone is not enough. The SDK checks the opcode
                        # of every reply it accepts (Protocol.cpp checkRespHeader
                        # rejects a mismatch); a reply carrying some other
                        # opcode is an answer to a request we did not just
                        # send, whatever its id looks like. Measured on this
                        # Pika: every reply echoes the opcode it answers.
                        continue
                    if parsed['error'] == 0x0003 and attempt < retries - 1:
                        time.sleep(0.1)
                        break
                    return parsed
            except OSError as e:
                last = e
                time.sleep(0.1)
        if last:
            raise last
        # Never hand back None: every caller indexes the result.
        return {'magic': 0, 'size_hw': 0, 'opcode': 0, 'req_id': want,
                'error': 0xFFFF, 'payload': b'', 'declared': 0, 'data': b''}


def capture_frames(node, width=1280, height=960, fps=30, count=8):
    """Negotiate GREY 1280x960 @ fps exactly like the reference capture helper,
    then grab `count` buffers. Frame rate matters: the projector is only driven
    at the negotiated rate, and without --set-parm the device falls back to its
    lowest discrete interval."""
    handle, out = tempfile.mkstemp(prefix='all3dscan-pika-', suffix='.raw')
    os.close(handle)
    try:
        subprocess.run(
            ['v4l2-ctl', '-d', node,
             '--set-fmt-video=width=%d,height=%d,pixelformat=GREY' % (width, height),
             '--set-parm=%d' % fps,
             '--stream-mmap', '--stream-count=%d' % count, '--stream-to=' + out],
            check=False, capture_output=True, timeout=30)
        if not os.path.exists(out):
            return []
        with open(out, 'rb') as stream:
            data = stream.read()
    finally:
        try:
            os.remove(out)
        except OSError:
            pass
    fsz = width * height
    return [data[i * fsz:(i + 1) * fsz] for i in range(len(data) // fsz)]


def save_pgm(path, frame, width=1280, height=960):
    with open(path, 'wb') as f:
        f.write(b'P5\n%d %d\n255\n' % (width, height))
        f.write(frame)


def frame_stats(data):
    n = len(data)
    return {'bytes': n, 'mean': round(sum(data) / n, 1) if n else 0,
            'max': max(data) if data else 0, 'min': min(data) if data else 0,
            'gt50': sum(1 for x in data if x > 50),
            'gt100': sum(1 for x in data if x > 100)}


#: The Pika's USB identity, as `lsusb` reports it (Orbbec-built module).
PIKA_VENDOR_ID = 0x2BC5
PIKA_PRODUCT_ID = 0x0C0B


def find_pika_nodes(vendor_id=PIKA_VENDOR_ID, product_id=PIKA_PRODUCT_ID,
                    root='/sys/class/video4linux'):
    """The Pika's V4L2 capture nodes, found on the bus rather than guessed.

    The scanner enumerates as two UVC capture functions, each with a paired
    metadata node, and the node numbers move every time it re-enumerates — so
    hard-coding /dev/video2 breaks the moment the scanner drops off USB and
    comes back, which it does after sessions. sysfs says which is which:

      * `device/uevent` carries `PRODUCT=vid/pid/...`, which names the scanner;
      * `index` is 0 for a capture node and 1 for its metadata node;
      * the device path ends in `:<config>.<interface>`, and the interface
        number says which UVC function it is.

    The vendor XU channel and the infrared image both live on interface 0,
    which is where the reference project sends its control traffic.

    Returns {interface: {'capture': '/dev/videoN', 'metadata': '/dev/videoM'}}
    — empty when the scanner is not plugged in.
    """
    found = {}
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return found
    for entry in entries:
        node = '/dev/' + entry.name
        try:
            with open(os.path.join(entry.path, 'device', 'uevent')) as handle:
                uevent = handle.read()
            with open(os.path.join(entry.path, 'index')) as handle:
                index = int(handle.read().strip())
            device_path = os.path.realpath(os.path.join(entry.path, 'device'))
        except (OSError, ValueError):
            continue  # not a USB camera, or it went away as we looked
        # sysfs writes PRODUCT=vid/pid/bcd as hex without leading zeros
        # (`2bc5/c0b/419`, not `2bc5/0c0b/419`), so compare as numbers.
        ids = next((line.split('=', 1)[1].split('/')
                    for line in uevent.splitlines() if line.startswith('PRODUCT=')),
                   None)
        if not ids or len(ids) < 2:
            continue
        try:
            if int(ids[0], 16) != vendor_id or int(ids[1], 16) != product_id:
                continue
        except ValueError:
            continue
        # The device directory is named `<busid>:<config>.<interface>`, e.g.
        # `2-1:1.0` for configuration 1 interface 0. That interface number is
        # which UVC function the node belongs to.
        tail = device_path.rsplit(':', 1)
        if len(tail) != 2:
            continue
        parts = tail[1].split('.')
        if len(parts) != 2:
            continue
        try:
            interface = int(parts[1])
        except ValueError:
            continue
        slot = found.setdefault(interface, {'capture': None, 'metadata': None})
        slot['capture' if index == 0 else 'metadata'] = node
    return found


def restore_baseline(transport, baseline, gates, modifiers, force_clean=False,
                     retries=2, retry_delay=0.3):
    """Put every property the run touched back to the value it had at connect.

    Modifiers and exposure first, gates last, so the pattern mode is put back
    while the emitters are still dark — the order the reference project uses.
    A property already holding its baseline value is skipped: a redundant SET
    answers DEVICE_BUSY, which would read as a fault in the restore.

    force_clean puts the emitters to 0 and the exposure to the device's own
    default instead of to what was found at connect. Needed after a run that
    died mid-session: whatever it left lit becomes the "baseline" otherwise,
    and restoring that keeps the projector on.

    Returns the properties still off their target when the restore finished, as
    (prop, value it holds, value wanted). A DEVICE_BUSY answer is retried,
    because the device did not take the value and a restore that was refused is
    not a restore; a refusal that never clears is reported rather than assumed
    away - prop 192 on this unit has been measured refusing every SET, stream
    closed and seconds apart. The caller decides what the leftover means: a gate
    left non-zero means light, a mode selector left elsewhere does not.
    """
    if not baseline and not force_clean:
        return []
    print('\nrestoring baseline...' if not force_clean else '\nforcing clean state...')
    # Reversed below, so list gates first: they go dark before the pattern mode
    # and exposure are put back.
    pending = list(reversed(list(gates) + [PROP_EXPOSURE] + list(modifiers)))
    unrestored = {}
    attempt = 0
    while pending:
        attempt += 1
        refused = []
        for pid in pending:
            if force_clean:
                target = EXPOSURE_DEFAULT if pid == PROP_EXPOSURE else 0
            else:
                if pid not in baseline:
                    continue
                target = baseline[pid]
            current = None
            try:
                r = transport.transceive(build_get_property(pid))
                values = property_values(r)
                if values is None:
                    # Without a declared payload there is no current value to
                    # compare against, so writing the target is the only safe move.
                    print('restore %-4d current value unreadable (%s), writing %d'
                          % (pid, describe_error(r['error']), target))
                else:
                    current = values[0]
                    if current == target:
                        continue
                r = transport.transceive(build_set_property(pid, target))
                print('restore %-4d -> %d err=%s'
                      % (pid, target, describe_error(r['error'])))
                if r['error'] == ERROR_DEVICE_BUSY and attempt <= retries:
                    # The device did not take the value, so it is still in
                    # whatever state the run left it. Some refusals clear on
                    # their own, so the write is tried again before it is given
                    # up on; the retries are bounded because not all of them do.
                    refused.append(pid)
                elif r['error'] != 0x0000:
                    unrestored[pid] = (current, target)
            except Exception as e:
                print('restore prop %d failed: %s' % (pid, e))
                unrestored[pid] = (current, target)
        pending = refused
        if pending and attempt <= retries:
            print('restore: %s refused, retrying in %.2fs (attempt %d of %d)'
                  % (pending, retry_delay, attempt + 1, retries + 1))
            time.sleep(retry_delay)
    for pid in pending:
        # Never took, busy or otherwise. Re-read so what is reported is what the
        # device holds now rather than what it held before the last attempt.
        try:
            values = property_values(transport.transceive(build_get_property(pid)))
            unrestored[pid] = (values[0] if values else None,
                               (EXPOSURE_DEFAULT if force_clean and pid == PROP_EXPOSURE
                                else 0) if force_clean else baseline.get(pid))
        except Exception:
            unrestored[pid] = (None, None)
    return sorted((pid, held, want) for pid, (held, want) in unrestored.items()
                  if held != want)


def main():
    ap = argparse.ArgumentParser(
        description='Activate the Creality Pika projector over its UVC XU '
                    'channel, and measure what the infrared camera sees.')
    ap.add_argument('--node', default=None,
                    help='depth/IR video node; discovered from sysfs when omitted')
    ap.add_argument('--read-only', action='store_true', help='only GET probes')
    ap.add_argument('--no-capture', action='store_true')
    ap.add_argument('--list-presets', action='store_true',
                    help='name the illumination presets and exit')
    ap.add_argument('--preset', default='mixed-blue', choices=sorted(PRESETS),
                    help='illumination preset to apply (default: the one measured bright)')
    ap.add_argument('--exposure', type=int, default=EXPOSURE_DEFAULT,
                    help='IR exposure, prop 2026 (%d-%d step %d; 0 leaves it alone)'
                         % (EXPOSURE_MIN, EXPOSURE_MAX, EXPOSURE_STEP))
    ap.add_argument('--fps', type=int, default=30, help='IR capture frame rate')
    ap.add_argument('--frames', type=int, default=8, help='IR frames to capture')
    ap.add_argument('--skip', type=int, default=WARMUP_FRAMES,
                    help='warm-up frames to ignore (projector needs ~0.2 s to spin up)')
    ap.add_argument('--pgm', default=None, help='write last active frame to this PGM file')
    ap.add_argument('--force-clean', action='store_true',
                    help='on exit set every emitter to 0 and the exposure back to its '
                         'default, instead of back to the values found at connect. '
                         'Use with --no-capture --preset off to recover a scanner a '
                         'crashed run left lit.')
    args = ap.parse_args()

    if args.list_presets:
        for name in sorted(PRESETS):
            print('%-16s %s' % (name, PRESETS[name] or '{} (all off)'))
        return

    if args.exposure and not EXPOSURE_MIN <= args.exposure <= EXPOSURE_MAX:
        ap.error('--exposure must be 0 (leave alone) or %d..%d'
                 % (EXPOSURE_MIN, EXPOSURE_MAX))

    node = args.node
    if node is None:
        nodes = find_pika_nodes()
        if 0 not in nodes or nodes[0]['capture'] is None:
            print('No Creality Pika (%04x:%04x) capture node in /sys/class/video4linux. '
                  'Is it plugged in? (Pass --node to override.)'
                  % (PIKA_VENDOR_ID, PIKA_PRODUCT_ID))
            return 1
        node = nodes[0]['capture']
        print('discovered Pika nodes: %s' % (nodes,))

    print('Pika vendor-protocol probe over UVC XU (unit=%d selector=%d on %s)'
          % (XU_UNIT, XU_SELECTOR, node))
    baseline = {}
    t = XuTransport(node)
    try:
        length = t.get_len()
        print('XU payload length = %d bytes' % length)

        try:
            r = t.transceive(build_protocol_version())
            print('protocol version: err=%s payload=%s'
                  % (describe_error(r['error']), r['payload'][:8].hex()))
        except Exception as e:
            print('protocol version failed: %s' % e)

        try:
            r = t.transceive(build_heartbeat())
            print('heartbeat: err=%s state=%s'
                  % (describe_error(r['error']), r['payload'][:8].hex()))
        except Exception as e:
            print('heartbeat failed: %s' % e)

        for pid in (PROP_LASER, PROP_FLOOD, PROP_FAN_WORK_MODE, PROP_WATCHDOG):
            try:
                r = t.transceive(build_get_property(pid))
                values = property_values(r)
                if values:
                    cur, mx, mn, dflt, step = values
                    print('GET prop %-4d err=%s cur=%s max=%s min=%s def=%s step=%s'
                          % (pid, describe_error(r['error']), cur, mx, mn, dflt, step))
                else:
                    print('GET prop %-4d err=%s declared=%d bytes'
                          % (pid, describe_error(r['error']), r.get('declared', 0)))
            except Exception as e:
                print('GET prop %d failed: %s' % (pid, e))

        if args.read_only:
            return

        # Read + set IR exposure (prop 2026) like the reference recorder.
        try:
            r = t.transceive(build_get_property(PROP_EXPOSURE))
            values = property_values(r)
            if values:
                cur, mx, mn, dflt, step = values
                print('exposure prop 2026: cur=%s max=%s min=%s def=%s step=%s'
                      % (cur, mx, mn, dflt, step))
                baseline[PROP_EXPOSURE] = cur
        except Exception as e:
            print('GET exposure failed: %s' % e)
        if args.exposure:
            try:
                r = t.transceive(build_set_property(PROP_EXPOSURE, args.exposure))
                print('SET exposure = %d err=%s' % (args.exposure, describe_error(r['error'])))
            except Exception as e:
                print('SET exposure failed: %s' % e)

        # Illumination gates + modifiers, as measured (see ILLUMINATION_GATES).
        GATES = ILLUMINATION_GATES
        MODIFIERS = ILLUMINATION_MODIFIERS
        preset = PRESETS[args.preset]

        # Baseline: read every gate/modifier, then zero them all. Do not
        # re-bind `baseline` here: the exposure reading taken above lives in it
        # too, and re-binding would drop it and leave the exposure changed.
        for pid in GATES + MODIFIERS:
            try:
                r = t.transceive(build_get_property(pid))
                values = property_values(r)
                if values:
                    cur = values[0]
                    baseline[pid] = cur
                    print('baseline prop %-4d cur=%d' % (pid, cur))
            except Exception as e:
                print('baseline prop %d failed: %s' % (pid, e))

        for pid in GATES:
            if baseline.get(pid) == 0:
                continue  # already off; redundant write triggers DEVICE_BUSY
            try:
                r = t.transceive(build_set_property(pid, 0))
                print('zero gate %-4d err=%s' % (pid, describe_error(r['error'])))
            except Exception as e:
                print('zero gate %d failed: %s' % (pid, e))
            time.sleep(0.02)
        for pid in MODIFIERS:
            if baseline.get(pid) == 0:
                continue
            try:
                r = t.transceive(build_set_property(pid, 0))
                print('zero mod %-4d err=%s' % (pid, describe_error(r['error'])))
            except Exception as e:
                print('zero mod %d failed: %s' % (pid, e))
            time.sleep(0.02)

        # Apply the chosen preset.
        print('\napplying preset %r = %s' % (args.preset, preset))
        for pid, val in preset.items():
            try:
                r = t.transceive(build_set_property(pid, val))
                print('SET prop %-4d = %d  err=%s' % (pid, val, describe_error(r['error'])))
            except Exception as e:
                print('SET prop %d failed: %s' % (pid, e))
            time.sleep(0.02)

        for _ in range(5):
            try:
                t.transceive(build_set_property(PROP_KEEP_ALIVE, 1))
            except Exception:
                pass
            time.sleep(0.2)

        if not args.no_capture:
            total = args.frames + args.skip
            print('\ncapturing %d IR frames @ %d fps (skipping %d warm-up)...'
                  % (total, args.fps, args.skip))
            frames = capture_frames(node, fps=args.fps, count=total)
            for i, fr in enumerate(frames):
                tag = 'warmup' if i < args.skip else 'active'
                print('  frame %2d [%s]: %s' % (i, tag, frame_stats(fr)))
            if frames and args.pgm:
                settled = frames[args.skip:] or frames
                save_pgm(args.pgm, settled[-1])
                print('  wrote %s (last active frame)' % args.pgm)
    finally:
        # Always put the scanner back: leaving it lit, or with the exposure
        # raised, changes what the vendor software and the next run see. In the
        # `finally` so a capture failure cannot leave the projector on.
        unrestored = restore_baseline(
            t, baseline, ILLUMINATION_GATES, ILLUMINATION_MODIFIERS,
            force_clean=args.force_clean)
        t.close()
    if unrestored:
        for line in describe_unrestored(unrestored):
            print('WARNING: %s' % line)
        return 1
    print('\ndone')
    return 0


if __name__ == '__main__':
    sys.exit(main())


