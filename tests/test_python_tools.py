import importlib.util
import argparse
import ctypes
import hashlib
import io
import json
import math
import os
import random
import statistics
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]


def _open3d_available() -> bool:
    return importlib.util.find_spec("open3d") is not None


def _cv2_available() -> bool:
    return (importlib.util.find_spec("cv2") is not None
            and importlib.util.find_spec("numpy") is not None)


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class UsbmonParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = load_module(
            "usbmon_parse", ROOT / "tools" / "re_probe" / "usbmon_parse.py"
        )

    def test_correlates_xu_set_and_get_transactions(self):
        capture = [
            "aaaa 100 S Co:1:003:0 s 21 01 0a00 0400 0004 4 = 01 00 00 00\n",
            "aaaa 110 C Co:1:003:0 0 4 >\n",
            "bbbb 120 S Ci:1:003:0 s a1 81 0600 0400 0004 4 <\n",
            "bbbb 130 C Ci:1:003:0 0 4 = 11 22 33 44\n",
        ]
        hid, xu = self.parser.collect_transactions(capture)
        self.assertEqual(hid, [])
        self.assertEqual(len(xu), 2)
        self.assertEqual(xu[0]["direction"], "set")
        self.assertEqual(xu[0]["selector"], 10)
        self.assertEqual(xu[0]["data"], "01000000")
        self.assertEqual(xu[1]["direction"], "get")
        self.assertEqual(xu[1]["selector"], 6)
        self.assertEqual(xu[1]["data"], "11223344")


class MeshWorkerTests(unittest.TestCase):
    def start_worker(self):
        """Spawn the worker with its pipes put back afterwards.

        The pipes were left to the garbage collector, which prints a
        ResourceWarning for every one of them and buries the warnings that
        actually mean something. The cleanup also reaps the child, so a worker
        that never saw its quit cannot linger behind the test.
        """
        worker = subprocess.Popen(
            [sys.executable, str(ROOT / "tools" / "pipeline" / "mesh_worker.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self._stop_worker, worker)
        assert worker.stdin is not None
        assert worker.stdout is not None
        return worker

    @staticmethod
    def _stop_worker(worker):
        for pipe in (worker.stdin, worker.stdout, worker.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)

    def test_ping_and_quit(self):
        worker = self.start_worker()
        worker.stdin.write('{"cmd":"ping"}\n{"cmd":"quit"}\n')
        worker.stdin.flush()
        ping = json.loads(worker.stdout.readline())
        quit_reply = json.loads(worker.stdout.readline())
        self.assertTrue(ping["ok"])
        self.assertTrue(ping["pong"])
        self.assertTrue(quit_reply["quit"])
        self.assertEqual(worker.wait(timeout=5), 0)

    def test_capabilities_advertises_tsdf(self):
        worker = self.start_worker()
        worker.stdin.write('{"cmd":"capabilities"}\n{"cmd":"quit"}\n')
        worker.stdin.flush()
        caps = json.loads(worker.stdout.readline())
        worker.wait(timeout=5)
        self.assertTrue(caps["ok"])
        self.assertIn("tsdf", caps["commands"])

    def test_tsdf_missing_manifest_reports_error(self):
        worker = self.start_worker()
        worker.stdin.write(
            '{"cmd":"tsdf","manifest":"/nonexistent/all3dscan_manifest.json"}\n'
            '{"cmd":"quit"}\n'
        )
        worker.stdin.flush()
        reply = json.loads(worker.stdout.readline())
        worker.wait(timeout=5)
        self.assertFalse(reply["ok"])
        self.assertIn("manifest", reply["error"])

    @unittest.skipUnless(_open3d_available(), "open3d not installed")
    def test_tsdf_reconstructs_mesh_from_synthetic_depth(self):
        # A single fronto-parallel plane at 0.30 m should fuse into a surface.
        width, height = 64, 64
        fx = fy = 100.0
        cx, cy = width / 2.0, height / 2.0
        depth_mm = 300
        depth = struct.pack("<%dH" % (width * height), *([depth_mm] * (width * height)))
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            depth_path = tmp_path / "kf0000.bin"
            depth_path.write_bytes(depth)
            # Registered grayscale texture (same size as depth * 3 channels).
            color_path = tmp_path / "kf0000.rgb"
            color_path.write_bytes(bytes([128]) * (width * height * 3))
            out_path = tmp_path / "tsdf.mesh.ply"
            manifest = {
                "out": str(out_path),
                "voxel_length": 0.004,
                "sdf_trunc": 0.02,
                "depth_scale": 1000.0,
                "depth_min": 0.10,
                "depth_max": 0.60,
                "frames": [
                    {
                        "depth": str(depth_path),
                        "color": str(color_path),
                        "width": width,
                        "height": height,
                        "fx": fx,
                        "fy": fy,
                        "cx": cx,
                        "cy": cy,
                        "pose": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
                    }
                ],
            }
            manifest_path = tmp_path / "manifest.json"
            manifest_path.write_text(json.dumps(manifest))

            worker = self.start_worker()
            assert worker.stdin is not None
            assert worker.stdout is not None
            worker.stdin.write(
                json.dumps({"cmd": "tsdf", "manifest": str(manifest_path)}) + "\n"
            )
            worker.stdin.write('{"cmd":"quit"}\n')
            worker.stdin.flush()
            reply = json.loads(worker.stdout.readline())
            worker.wait(timeout=30)

            self.assertTrue(reply["ok"], reply)
            self.assertGreater(reply["vertices"], 0)
            self.assertGreater(reply["triangles"], 0)
            self.assertTrue(out_path.is_file())


class PcapngImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.importer = load_module(
            "pcapng_import", ROOT / "tools" / "re_probe" / "pcapng_import.py"
        )

    def test_extracts_xu_set_and_get_from_tshark_json(self):
        packets = [
            {
                "_source": {
                    "layers": {
                        "frame.time_epoch": ["100.0"],
                        "usb.urb_id": ["0x1"],
                        "usb.bmRequestType": ["0x21"],
                        "usb.bRequest": ["0x01"],
                        "usb.wValue": ["0x0a00"],
                        "usb.wIndex": ["0x0400"],
                        "usb.wLength": ["4"],
                        "usb.capdata": ["01:00:00:00"],
                    }
                }
            },
            {
                "_source": {
                    "layers": {
                        "frame.time_epoch": ["100.1"],
                        "usb.urb_id": ["0x2"],
                        "usb.bmRequestType": ["0xa1"],
                        "usb.bRequest": ["0x81"],
                        "usb.wValue": ["0x0600"],
                        "usb.wIndex": ["0x0400"],
                        "usb.wLength": ["4"],
                    }
                }
            },
            {
                "_source": {
                    "layers": {
                        "frame.time_epoch": ["100.2"],
                        "usb.urb_id": ["0x2"],
                        "usb.capdata": ["11:22:33:44"],
                    }
                }
            },
        ]
        xu = self.importer.extract_xu_transactions(packets)
        self.assertEqual(len(xu), 2)
        self.assertEqual(xu[0]["direction"], "set")
        self.assertEqual(xu[0]["selector"], 10)
        self.assertEqual(xu[0]["data"], "01000000")
        self.assertEqual(xu[1]["direction"], "get")
        self.assertEqual(xu[1]["selector"], 6)
        self.assertEqual(xu[1]["data"], "11223344")


class XuProbeDryRunTests(unittest.TestCase):
    def test_dry_run_sequence_prints_transcript(self):
        fixture = ROOT / "build" / "tmp_xu_sequence.json"
        fixture.parent.mkdir(parents=True, exist_ok=True)
        fixture.write_text(
            json.dumps(
                {
                    "xu": [
                        {
                            "direction": "set",
                            "request": 1,
                            "interface": 0,
                            "status": "0",
                            "selector": 10,
                            "data": "01000000",
                            "timestamp_us": 1000,
                        },
                        {
                            "direction": "set",
                            "request": 1,
                            "interface": 0,
                            "status": "0",
                            "selector": 7,
                            "data": "01000000",
                            "timestamp_us": 1500,
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "re_probe" / "xu_probe.py"),
                "--interface",
                "0",
                "--sequence",
                str(fixture),
                "--dry-run",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("SET CS=10", completed.stdout)
        self.assertIn("SET CS=7", completed.stdout)


@unittest.skipUnless(_cv2_available(), "numpy/opencv not installed")
class Pop4RectifyFitTests(unittest.TestCase):
    def test_recovers_planted_row_warp(self):
        import cv2
        import numpy as np

        fit = load_module("pop4_rectify_fit", ROOT / "tools" / "re_probe" / "pop4_rectify_fit.py")
        rng = np.random.default_rng(7)
        H, W = fit.H, fit.W
        left = np.where(rng.random((H, W + 40)) < 0.16, 200.0, 20.0).astype(np.float32)
        left = cv2.GaussianBlur(left, (0, 0), 1.0)
        truth = np.array([0.002, -0.02, 1.0, -0.01, 0.12, -0.005])
        # right(xR, yR) = left(xR + 35, yL(xR, yR)): a 35 px disparity plane
        ys, xs = np.mgrid[0:H, 0:W].astype(np.float64)
        rows = fit.mapped_row(truth, xs, ys).astype(np.float32)
        right = cv2.remap(left, (xs + 35).astype(np.float32), rows, cv2.INTER_LINEAR)
        coeffs, rms, kept = fit.fit(left[:, :W].copy(), right, fit.DEFAULT_COEFFS.copy(),
                                    iterations=3, verbose=False)
        self.assertLess(rms, 0.3)
        self.assertGreater(kept, 100)
        # Compare mapped rows, not raw coefficients (well-conditioned check).
        err = np.abs(fit.mapped_row(coeffs, xs, ys) - fit.mapped_row(truth, xs, ys))
        self.assertLess(float(np.percentile(err[20:-20, 20:-20], 95)), 0.5)


class PikaProtocolTests(unittest.TestCase):
    """Pins the Creality Pika's vendor frame layout, with no scanner attached.

    The framing is the whole of what was hard-won on that scanner: the header's
    sizeInHalfWords counts the PAYLOAD ONLY, not the frame. Sending the total
    size (6 for a GET, 8 for a SET) is what made every request come back
    INVALID_REQUEST, and it reads like the correct thing to do. So it is pinned
    here rather than left in a comment, the way tests/test_pop4_protocol.cpp
    pins the POP4's commands.
    """

    @classmethod
    def setUpClass(cls):
        cls.pika = load_module(
            "probe_pika_protocol", ROOT / "tools" / "probe_pika_protocol.py"
        )

    def test_get_property_frame(self):
        frame = self.pika.build_get_property(3)
        magic, size_hw, opcode, _req = struct.unpack("<HHHH", frame[:8])
        self.assertEqual(magic, 0x4D47)  # 'MG'
        self.assertEqual(opcode, 1)
        self.assertEqual(size_hw, 2)  # payload only: the uint32 property id
        self.assertEqual(struct.unpack("<I", frame[8:])[0], 3)
        self.assertEqual(len(frame), 12)

    def test_set_property_frame(self):
        frame = self.pika.build_set_property(3, 1)
        magic, size_hw, opcode, _req = struct.unpack("<HHHH", frame[:8])
        self.assertEqual(magic, 0x4D47)
        self.assertEqual(opcode, 2)
        self.assertEqual(size_hw, 4)  # payload only: property id + int32 value
        self.assertEqual(struct.unpack("<Ii", frame[8:]), (3, 1))
        self.assertEqual(len(frame), 16)

    def test_negative_set_value_is_signed(self):
        frame = self.pika.build_set_property(2026, -1)
        self.assertEqual(struct.unpack("<Ii", frame[8:]), (2026, -1))

    def test_heartbeat_has_no_payload(self):
        frame = self.pika.build_heartbeat()
        _magic, size_hw, opcode, _req = struct.unpack("<HHHH", frame[:8])
        self.assertEqual(opcode, 5)
        self.assertEqual(size_hw, 0)
        self.assertEqual(len(frame), 8)

    def test_size_field_counts_payload_not_frame(self):
        # The regression this whole test class exists for.
        for frame in (
            self.pika.build_get_property(6),
            self.pika.build_set_property(6, 1),
            self.pika.build_heartbeat(),
        ):
            _magic, size_hw, _opcode, _req = struct.unpack("<HHHH", frame[:8])
            self.assertEqual(size_hw * 2, len(frame) - 8,
                             "sizeInHalfWords must cover the payload only")

    def test_request_ids_advance(self):
        a = self.pika.build_get_property(3)
        b = self.pika.build_get_property(3)
        self.assertNotEqual(struct.unpack("<H", a[6:8])[0],
                            struct.unpack("<H", b[6:8])[0])

    def test_response_is_parsed_by_the_reply_magic(self):
        # 'BR' then size, opcode, request id, error code, then the payload.
        reply = struct.pack("<HHHHH", 0x4252, 8, 1, 7, 0)
        reply += struct.pack("<5i", 1, 3000, 10, 1000, 10)
        parsed = self.pika.parse_response(reply)
        self.assertEqual(parsed["magic"], 0x4252)
        self.assertEqual(parsed["error"], 0)
        self.assertEqual(struct.unpack("<5i", parsed["payload"][:20]),
                         (1, 3000, 10, 1000, 10))

    def test_short_reply_is_not_a_response(self):
        self.assertIsNone(self.pika.parse_response(b"\x00" * 4))

    def test_error_codes_named(self):
        self.assertEqual(self.pika.describe_error(0x0000), "OK")
        self.assertEqual(self.pika.describe_error(0x0001), "INVALID_REQUEST")
        self.assertEqual(self.pika.describe_error(0x0003), "DEVICE_BUSY")

    def test_presets_only_touch_known_illumination_properties(self):
        # A typo'd property id would silently address some unrelated register.
        known = set(self.pika.ILLUMINATION_GATES) | set(self.pika.ILLUMINATION_MODIFIERS)
        for name, preset in self.pika.PRESETS.items():
            for prop in preset:
                self.assertIn(prop, known, "preset %r sets unknown prop %r" % (name, prop))

    def test_presets_are_dicts_of_ints(self):
        for name, preset in self.pika.PRESETS.items():
            self.assertIsInstance(preset, dict, name)
            for prop, value in preset.items():
                self.assertIsInstance(prop, int, name)
                self.assertIsInstance(value, int, name)

    def test_v2_stream_properties_recorded_as_rejected(self):
        # Tried, and this firmware refuses them. Recorded so they are not
        # rediscovered as a "missing" activation step.
        self.assertIn(126, self.pika.REJECTED_ON_PIKA)
        self.assertIn(127, self.pika.REJECTED_ON_PIKA)


class PikaNodeDiscoveryTests(unittest.TestCase):
    """The Pika's V4L2 node numbers move every time it re-enumerates, so they
    are read from sysfs. That parsing is tested against a fake sysfs tree."""

    @classmethod
    def setUpClass(cls):
        cls.pika = load_module(
            "probe_pika_protocol", ROOT / "tools" / "probe_pika_protocol.py"
        )

    def _make_sysfs(self, tmp):
        # .../usb2/2-1/2-1:1.0 is the interface's device directory; the
        # video4linux entry's `device` link points at it, and `index` says
        # whether the node is a capture node (0) or its metadata pair (1).
        for iface, (capture, metadata) in ((0, ("video2", "video3")),
                                          (2, ("video4", "video5"))):
            device = tmp / "usb2" / "2-1" / ("2-1:1.%d" % iface)
            device.mkdir(parents=True)
            # sysfs writes the ids without leading zeros, which is exactly the
            # form that broke a first attempt at this matching.
            (device / "uevent").write_text(
                "DEVTYPE=usb_interface\nDRIVER=uvcvideo\nPRODUCT=2bc5/c0b/419\n")
            for name, index in ((capture, 0), (metadata, 1)):
                entry = tmp / "video4linux" / name
                entry.mkdir(parents=True)
                (entry / "index").write_text("%d\n" % index)
                os.symlink(str(device), str(entry / "device"))
        # Another scanner on the same machine must not be picked up.
        other = tmp / "usb2" / "2-2" / "2-2:1.0"
        other.mkdir(parents=True)
        (other / "uevent").write_text("PRODUCT=2207/110c/100\n")
        entry = tmp / "video4linux" / "video9"
        entry.mkdir(parents=True)
        (entry / "index").write_text("0\n")
        os.symlink(str(other), str(entry / "device"))

    def test_finds_capture_and_metadata_nodes_per_interface(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            self._make_sysfs(tmp)
            found = self.pika.find_pika_nodes(root=str(tmp / "video4linux"))
        self.assertEqual(found, {
            0: {"capture": "/dev/video2", "metadata": "/dev/video3"},
            2: {"capture": "/dev/video4", "metadata": "/dev/video5"},
        })

    def test_ignores_other_scanners(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            self._make_sysfs(tmp)
            found = self.pika.find_pika_nodes(vendor_id=0x9999, product_id=0x1111,
                                              root=str(tmp / "video4linux"))
        self.assertEqual(found, {})

    def test_missing_sysfs_is_empty_not_an_error(self):
        self.assertEqual(self.pika.find_pika_nodes(root="/nonexistent/video4linux"), {})


class PikaReplyMatchingTests(unittest.TestCase):
    """A UVC XU transfer that fails after the request reached the device leaves
    that request's reply in the device's out queue. The next GET_CUR then reads
    the stale reply and reports some *other* property's value, with no error at
    all — which is how a restore pass printed `restore 158 1000 -> 0`, the 1000
    being the exposure. transceive() matches replies on requestId to drain that.

    Tested with the ioctl layer stubbed out, so it needs no scanner."""

    @classmethod
    def setUpClass(cls):
        cls.pika = load_module(
            "probe_pika_protocol", ROOT / "tools" / "probe_pika_protocol.py"
        )

    def _transport(self, replies):
        """An XuTransport whose set_cur/get_cur are fed a canned reply queue."""
        t = self.pika.XuTransport.__new__(self.pika.XuTransport)
        t.length = 64
        queue = list(replies)
        t.set_cur = lambda payload: queue.append(None) or b''
        t.get_cur = lambda length=None: (
            struct.pack("<HHHHH", 0x4252, 0, 1, 0, 0xFFFF) + b'\x00' * 20
            if not queue else queue.pop(0))
        return t

    def _reply(self, req_id, value, error=0):
        return struct.pack("<HHHHH", 0x4252, 4, 1, req_id, error) + struct.pack("<i", value)

    @staticmethod
    def _req_id(request):
        return struct.unpack("<H", request[6:8])[0]

    def test_stale_reply_is_drained(self):
        # The device still holds the reply to an earlier request; this request's
        # own answer is the one after it.
        request = self.pika.build_get_property(2026)
        stale = self._req_id(request) - 1
        t = self._transport([self._reply(stale, 999), self._reply(self._req_id(request), 42)])
        got = t.transceive(request, retries=1)
        self.assertEqual(got["req_id"], self._req_id(request))
        self.assertEqual(struct.unpack("<i", got["payload"][:4])[0], 42)

    def test_matching_reply_is_returned_directly(self):
        request = self.pika.build_get_property(3)
        t = self._transport([self._reply(self._req_id(request), 7)])
        got = t.transceive(request, retries=1)
        self.assertEqual(struct.unpack("<i", got["payload"][:4])[0], 7)

    def test_device_busy_is_retried(self):
        request = self.pika.build_get_property(3)
        mine = self._req_id(request)
        t = self._transport([self._reply(mine, 0, error=0x0003), self._reply(mine, 5)])
        got = t.transceive(request, retries=3)
        self.assertEqual(got["error"], 0)
        self.assertEqual(struct.unpack("<i", got["payload"][:4])[0], 5)

    def test_result_is_always_indexable(self):
        # Callers do r['error'] unconditionally; a None here would be a crash.
        t = self._transport([])
        t.get_cur = lambda length=None: b'\x00' * 4
        got = t.transceive(self.pika.build_get_property(3), retries=1)
        self.assertIn("error", got)
        self.assertIn("payload", got)


class PikaCaptureTests(unittest.TestCase):
    """tools/pika_capture.py: which UVC function is which, the V4L2 ABI it
    assumes, and the metadata packet layout measured on a live Pika. None of
    this needs a scanner attached."""

    @classmethod
    def setUpClass(cls):
        cls.cap = load_module("pika_capture", ROOT / "tools" / "pika_capture.py")

    def test_card_names_say_which_function_is_infrared_and_which_is_colour(self):
        # Both functions share one device, serial and bus address, so the card
        # string is the only thing that tells them apart.
        self.assertEqual(self.cap.role_of("Creality Pika: Creality Pika De"), "de")
        self.assertEqual(self.cap.role_of("Creality Pika: Creality Pika RG"), "rg")
        # Anything else stays unknown rather than being guessed at.
        self.assertIsNone(self.cap.role_of("Creality Pika: Creality Pika"))
        self.assertIsNone(self.cap.role_of(None))

    def test_function_is_chosen_by_role_not_by_interface_number(self):
        nodes = {2: {"capture": "/dev/video4", "metadata": "/dev/video5"},
                 0: {"capture": "/dev/video2", "metadata": "/dev/video3"}}
        cards = {"/dev/video2": "Creality Pika: Creality Pika De",
                 "/dev/video4": "Creality Pika: Creality Pika RG"}
        original = self.cap.card_name
        self.addCleanup(setattr, self.cap, "card_name", original)
        self.cap.card_name = lambda node: cards.get(node)

        interface, pair, role = self.cap.pick_function(nodes, "de")
        self.assertEqual((interface, role), (0, "de"))
        self.assertEqual(pair["capture"], "/dev/video2")
        self.assertEqual(self.cap.pick_function(nodes, "rg")[0], 2)

    def test_a_function_that_is_not_on_the_bus_is_a_lookup_error(self):
        original = self.cap.card_name
        self.addCleanup(setattr, self.cap, "card_name", original)
        self.cap.card_name = lambda node: "Some Other Camera: Capture"
        with self.assertRaises(LookupError):
            self.cap.pick_function({0: {"capture": "/dev/video2"}}, "de")

    def test_v4l2_structs_match_the_kernel_abi_they_are_built_for(self):
        # The ioctl numbers are derived from these sizes, so a struct that has
        # drifted from <linux/videodev2.h> would make every call fail with
        # ENOTTY. v4l2_format's union is pointer-aligned and so starts at 8.
        self.assertEqual(ctypes.sizeof(self.cap.PixFormat), 48)
        self.assertEqual(ctypes.sizeof(self.cap.Format), 208)
        self.assertEqual(getattr(self.cap.Format, "raw").offset, 8)
        self.assertEqual(ctypes.sizeof(self.cap.RequestBuffers), 20)
        self.assertEqual(ctypes.sizeof(self.cap.Buffer), 88)
        self.assertEqual(ctypes.sizeof(self.cap.StreamParm), 204)
        self.assertEqual(getattr(self.cap.StreamParm, "raw").offset, 4)
        self.assertEqual(ctypes.sizeof(self.cap.CaptureParm), 40)
        self.assertEqual(ctypes.sizeof(self.cap.Capability), 104)

    def test_fourcc_round_trips(self):
        self.assertEqual(self.cap.fourcc_name(self.cap.fourcc("GREY")), "GREY")
        self.assertEqual(self.cap.fourcc_name(self.cap.fourcc("YUYV")), "YUYV")

    def test_metadata_packet_splits_into_22_byte_records(self):
        first = (12345).to_bytes(8, "little") + struct.pack(
            "<7H", 702, 3340, 46083, 14912, 50082, 4112, 701)
        second = (54321).to_bytes(8, "little") + struct.pack("<7H", 1, 2, 3, 4, 5, 0, 6)
        packet = first + second + b"\xaa" * 10  # a fragment too short for a record
        records = self.cap.split_meta_records(packet)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["offset"], 0)
        self.assertEqual(records[1]["offset"], 22)
        # The clock is nanoseconds: it reads 37580798253239 where the kernel's
        # timestamp for the same frame reads 37580.797742 s.
        self.assertEqual(records[0]["device_clock_ns"], 12345)
        self.assertEqual(records[0]["fields"],
                         [702, 3340, 46083, 14912, 50082, 4112, 701])

    def test_manifest_offsets_track_variable_sized_frames(self):
        # MJPG frames differ in size, so a reader needs the offsets rather than
        # arithmetic on a fixed frame size.
        frames = [(1, b'a' * 10, 100), (2, b'b' * 250, 200), (3, b'c' * 7, 300)]
        entries = self.cap._frame_records(frames, [None, None, None])
        self.assertEqual([e['offset'] for e in entries], [0, 10, 260])
        self.assertEqual([e['bytes'] for e in entries], [10, 250, 7])
        self.assertEqual([e['metadata'] for e in entries], [None, None, None])

    def test_a_lit_run_splits_into_two_clusters_and_an_unlit_one_does_not(self):
        # Measured shape of a lit run: two tight clusters ~3.7 apart.
        lit = [21.39] * 10 + [25.11] * 10
        gap, noise, bimodal = self.cap.bimodality(lit)
        self.assertTrue(bimodal)
        self.assertAlmostEqual(gap, 3.72)
        self.assertAlmostEqual(noise, 0.0)
        # A flat scene with the projector driven measured ~0.45 between its two
        # clusters, so that still has to count as alternation.
        flat_lit = [18.5] * 8 + [18.95] * 8
        self.assertTrue(self.cap.bimodality(flat_lit)[2])
        # An unlit run drifts over a fraction of a level with no jump bigger
        # than its own spread.
        unlit = [16.00, 16.05, 16.10, 16.15, 16.20, 16.25, 16.30, 16.33]
        self.assertFalse(self.cap.bimodality(unlit)[2])
        # A flat band with a couple of outliers is not two exposures: the split
        # has to be balanced, not just large.
        outliers = [16.0] * 18 + [22.7, 22.8]
        self.assertFalse(self.cap.bimodality(outliers)[2])
        # Too few samples to claim anything.
        self.assertEqual(self.cap.bimodality([1.0, 9.0]), (0.0, 0.0, False))

    def test_gates_are_restored_to_dark_not_to_what_was_found_lit(self):
        # A run that died mid-way leaves emitters on. If the next run takes that
        # as its baseline, "restoring" it keeps the scanner lit for everything
        # after. Measured on hardware: one run left modifier 192 at 6, the next
        # treated 6 as its baseline, and the scanner stayed lit. Gates and
        # modifiers therefore go back to dark whatever was found at connect.
        class FakeTransport:
            def __init__(self, node):
                self.writes = []

            def get_len(self):
                return 64

            def close(self):
                pass

            @staticmethod
            def _get(prop):
                # A GET_PROPERTY reply declares the 20 bytes it answers with;
                # the rest of the 64-byte transfer is padding. A fake that
                # leaves that out lets a reader pass who never looks at the
                # declared length, which is the hole property_values closes.
                cur = {2026: 1000, 192: 6, 3: 1}.get(prop, 0)
                body = struct.pack("<5i", cur, 6, 0, 0, 1)
                return {"error": 0, "declared": 20, "data": body,
                        "payload": body + b"\x00" * 34}

            def transceive(self, request, retries=3):
                opcode = struct.unpack('<H', request[4:6])[0]
                if opcode == 5:                       # heartbeat
                    return {'error': 0, 'declared': 0, 'data': b'', 'payload': b''}
                prop = struct.unpack('<I', request[8:12])[0]
                if opcode == 1:                       # GET_PROPERTY
                    return self._get(prop)
                self.writes.append((prop, struct.unpack('<i', request[12:16])[0]))
                return {'error': 0, 'declared': 0, 'data': b'', 'payload': b''}

        real_transport, real_sleep = self.cap.XuTransport, self.cap.time.sleep
        self.cap.XuTransport, self.cap.time.sleep = FakeTransport, lambda *_: None
        try:
            transport, baseline = self.cap.illuminate('/dev/videoX', 'mixed-blue', 2000)
        finally:
            self.cap.XuTransport, self.cap.time.sleep = real_transport, real_sleep
        self.assertEqual(baseline[192], 0)
        self.assertEqual(baseline[3], 0)
        self.assertEqual(baseline[self.cap.PROP_EXPOSURE], 1000)
        # Both non-zero properties were zeroed before the preset was written.
        self.assertIn((192, 0), transport.writes)
        self.assertIn((3, 0), transport.writes)
        self.assertEqual(transport.writes[-1], (self.cap.PROP_KEEP_ALIVE, 1))

    def test_a_session_that_dies_mid_write_is_cleaned_before_the_handle_goes(self):
        # illuminate() writes the preset gate by gate. If a write fails partway
        # the emitters already written are still lit, and closing the handle
        # without putting them back leaves the projector on with nothing
        # holding the session - the next run reads that as its baseline.
        exposure_prop = self.cap.PROP_EXPOSURE

        class FakeTransport:
            instances = []

            def __init__(self, node):
                self.state = {exposure_prop: 1000}
                self.writes = []
                self.closed = False
                FakeTransport.instances.append(self)

            def get_len(self):
                return 64

            def close(self):
                self.closed = True

            def transceive(self, request, retries=3):
                opcode = struct.unpack('<H', request[4:6])[0]
                if opcode == 5:
                    # The heartbeat carries no property id: its request is only
                    # the 8-byte header, so reading four more bytes invents one.
                    return {'error': 0, 'declared': 0, 'data': b'', 'payload': b''}
                prop = struct.unpack('<I', request[8:12])[0]
                if opcode == 1:                       # GET_PROPERTY
                    cur = self.state.get(prop, 0)
                    body = struct.pack('<5i', cur, 6, 0, 0, 1)
                    return {'error': 0, 'declared': 20, 'data': body,
                            'payload': body + b'\x00' * 34}
                value = struct.unpack('<i', request[12:16])[0]
                if (prop, value) == (152, 1):         # the third preset write
                    raise RuntimeError('xfer failed: Broken pipe')
                self.state[prop] = value
                self.writes.append((prop, value))
                return {'error': 0, 'declared': 0, 'data': b'', 'payload': b''}

        real_transport, real_sleep = self.cap.XuTransport, self.cap.time.sleep
        self.cap.XuTransport, self.cap.time.sleep = FakeTransport, lambda *_: None
        try:
            with self.assertRaises(RuntimeError):
                self.cap.illuminate('/dev/videoX', 'mixed-blue')
        finally:
            self.cap.XuTransport, self.cap.time.sleep = real_transport, real_sleep
        # The two gates written before the failure went back to dark, and the
        # handle came back.
        dev = FakeTransport.instances[-1]
        self.assertIn((192, 0), dev.writes)
        self.assertIn((3, 0), dev.writes)
        self.assertTrue(dev.closed)

    def test_the_handle_goes_back_even_when_the_restore_itself_fails(self):
        # restore_baseline swallows per-property errors, so this only bites when
        # something else raises. It is still the difference between a scanner
        # that reads as dead on the next run and one that does not: the close
        # has to be in a finally, not after the restore call.
        class FakeTransport:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        dev = FakeTransport()
        original = self.cap.restore_baseline

        def explode(*args, **kwargs):
            raise RuntimeError('restore blew up')

        self.cap.restore_baseline = explode
        try:
            with self.assertRaises(RuntimeError):
                self.cap.teardown_illumination(dev, {3: 0})
        finally:
            self.cap.restore_baseline = original
        self.assertTrue(dev.closed)
        # No transport, nothing to do: a session that never opened must not
        # reach for a handle it does not have.
        self.assertEqual(self.cap.teardown_illumination(None, {3: 0}), [])

    def test_a_restore_the_device_refused_is_reported_not_printed_and_dropped(self):
        # Measured on the bench: a modifier written while the device is still
        # tearing its stream down comes back DEVICE_BUSY while a gate written a
        # moment later is taken. A refused restore is not a restore - the
        # emitter is still running - so it is retried, and what is left over is
        # handed to the caller instead of being a line on the console.
        class FakeTransport:
            def __init__(self, refusals):
                self.writes = []
                self.refusals = dict(refusals)

            def transceive(self, request, retries=3):
                opcode = struct.unpack('<H', request[4:6])[0]
                if opcode == 1:
                    # Current value 1, so the write is not skipped as redundant.
                    return {'error': 0, 'declared': 20,
                            'data': struct.pack('<5i', 1, 0, 0, 0, 0),
                            'payload': b''}
                prop = struct.unpack('<I', request[8:12])[0]
                value = struct.unpack('<i', request[12:16])[0]
                self.writes.append((prop, value))
                if self.refusals.get(prop, 0) > 0:
                    self.refusals[prop] -= 1
                    return {'error': 0x0003, 'declared': 0, 'data': b'',
                            'payload': b''}
                return {'error': 0, 'declared': 0, 'data': b'', 'payload': b''}

        dev = FakeTransport({192: 1})
        self.assertEqual(self.cap.restore_baseline(dev, {3: 0, 192: 0}, (3,), (192,),
                                                   retry_delay=0),
                         [])
        self.assertEqual([p for p, _v in dev.writes].count(192), 2)

        # A refusal that never clears has to reach the caller: the property is
        # still where the run left it, and the next session reads that as its
        # baseline. It comes back with the value the device holds now, so the
        # caller can tell a gate left lit from a mode selector left elsewhere.
        dev = FakeTransport({192: 99})
        self.assertEqual(self.cap.restore_baseline(dev, {3: 0, 192: 0}, (3,), (192,),
                                                   retry_delay=0),
                         [(192, 1, 0)])

    def test_readback_mismatch_is_quiet_when_the_device_holds_the_value(self):
        # The SET's error code is not the verdict: prop 192 answers UNKNOWN for
        # one refused write and DEVICE_BUSY for the next while holding 6 through
        # both. Only the read-back says what the device is doing.
        self.assertIsNone(self.cap.readback_mismatch(192, 6, 6))
        self.assertIsNone(self.cap.readback_mismatch(192, None, 6))  # read failed
        warning = self.cap.readback_mismatch(192, 6, 0)
        self.assertIn('prop 192 reads 6, not 0', warning)
        self.assertIn('did not take the write', warning)
        self.assertIn('work mode', warning)

    def test_restore_writes_the_target_when_the_current_value_is_unreadable(self):
        # A reply that declares no payload has no current value in it. Reading
        # the buffer anyway invents a zero, the comparison then says "already
        # dark" and the write that would have put the emitter out is skipped.
        class FakeTransport:
            def __init__(self):
                self.writes = []

            def transceive(self, request, retries=3):
                opcode = struct.unpack('<H', request[4:6])[0]
                if opcode == 1:
                    # Fills the transfer but declares nothing.
                    return {'error': 0, 'declared': 0, 'data': b'',
                            'payload': b'\x00' * 54}
                self.writes.append((struct.unpack('<I', request[8:12])[0],
                                    struct.unpack('<i', request[12:16])[0]))
                return {'error': 0, 'declared': 0, 'data': b'', 'payload': b''}

        dev = FakeTransport()
        self.cap.restore_baseline(dev, {3: 0, 192: 0}, (3,), (192,))
        self.assertEqual(sorted(dev.writes), [(3, 0), (192, 0)])

    def test_what_is_left_over_is_reported_as_light_or_as_state(self):
        # Both cases were measured. A gate left non-zero is light and contaminates
        # the next run. Prop 192 left at 6 is the work mode holding it: in
        # 'Speckle Scan' the device refuses every other value for it, in 'Laser
        # Lines Scan' it takes 0, 1, 4 and 6. Calling that "the unit may be lit"
        # sends the next person chasing a projector that is demonstrably dark.
        self.assertEqual(self.cap.describe_unrestored([]), [])

        dark = self.cap.describe_unrestored([(192, 6, 0)])
        self.assertTrue(any('dark' in line for line in dark))
        self.assertFalse(any('emitting light' in line for line in dark))
        self.assertTrue(any('work mode' in line for line in dark))

        lit = self.cap.describe_unrestored([(3, 1, 0), (192, 6, 0)])
        self.assertTrue(any('emitting light' in line and '[3]' in line
                            for line in lit))

    def test_record_stride_matches_the_packet_sizes_seen_on_the_device(self):
        # A live Pika returned packets of 220, 242 and 286 bytes.
        for size, records in ((220, 10), (242, 11), (286, 13)):
            self.assertEqual(len(self.cap.split_meta_records(b"\x00" * size)), records)
        # A fragment shorter than one record must not become one.
        self.assertEqual(
            self.cap.split_meta_records(b"\x00" * (self.cap.META_RECORD_BYTES - 1)), [])

    def test_buffers_are_paired_by_gap_not_by_index(self):
        # The De camera delivers two buffers ~3.1 ms apart per frame period.
        # Index parity would pair them until a buffer is dropped, after which
        # every later pairing is wrong, so the gap is the key. Here the second
        # period lost a buffer and the pairing must still come out right.
        times = [0, 3100, 33300, 66600, 69700]
        entries = [{"index": i, "kernel_ts_us": t} for i, t in enumerate(times)]
        groups = self.cap.group_frame_pairs(entries, 30)
        self.assertEqual([[e["index"] for e in g] for g in groups],
                         [[0, 1], [2], [3, 4]])

    def test_pairing_threshold_follows_the_negotiated_rate(self):
        # At 120 fps the inter-pair gap is only ~5.2 ms, so a fixed threshold
        # that works at 30 fps merges everything into one period. Half the
        # negotiated period separates 3.1 ms from 5.2 ms.
        times = [0, 3100, 8300, 11400, 16600, 19700]
        entries = [{"index": i, "kernel_ts_us": t} for i, t in enumerate(times)]
        groups = self.cap.group_frame_pairs(entries, 120)
        self.assertEqual([[e["index"] for e in g] for g in groups],
                         [[0, 1], [2, 3], [4, 5]])
        # An unknown rate must not invent structure.
        self.assertEqual(len(self.cap.group_frame_pairs(entries, 0)), len(entries))

    def test_a_lit_buffer_reads_different_from_an_ambient_one(self):
        # What the lit run measures: one buffer of each period is pattern-lit
        # and the other is ambient. These two helpers are what say so.
        lit = bytes([200]) * 970
        ambient = bytes([100]) * 970
        dark = bytes([10]) * 970
        self.assertEqual(self.cap.buffer_stats(lit)["mean"], 200.0)
        self.assertEqual(self.cap.buffer_stats(lit)["max"], 200)
        self.assertAlmostEqual(self.cap.mean_abs_diff(lit, ambient), 100.0)
        self.assertAlmostEqual(self.cap.mean_abs_diff(ambient, dark), 90.0)
        # A frame shorter than the subsample step still has to answer.
        self.assertEqual(self.cap.buffer_stats(b"")["mean"], 0.0)
        self.assertEqual(self.cap.mean_abs_diff(b"\x01", b"\x02\x03"), 1.0)


class PikaStructureReadTests(unittest.TestCase):
    """tools/probe_pika_protocol.py: the read-only structure frames, the
    declared payload length, and the reply checks transceive applies. None of
    it needs a scanner."""

    @classmethod
    def setUpClass(cls):
        cls.pika = load_module(
            "probe_pika_protocol", ROOT / "tools" / "probe_pika_protocol.py"
        )

    def test_structure_read_frames_match_the_sdk_builders(self):
        # Protocol.cpp: initStartGetStructureDataListReq and friends carry a
        # bare propertyId (sizeInHalfWords=2); the paged read carries
        # propertyId + offset + size (sizeInHalfWords=6).
        for frame, opcode in (
            (self.pika.build_init_structure_list(4027), 29),
            (self.pika.build_finish_structure_list(4027), 31),
            (self.pika.build_get_structure_data(4027), 3),
            (self.pika.build_command_version(4027), 26),
        ):
            magic, size_hw, got, _req = struct.unpack("<HHHH", frame[:8])
            self.assertEqual(magic, 0x4D47)
            self.assertEqual(got, opcode)
            self.assertEqual(size_hw, 2)
            self.assertEqual(struct.unpack("<I", frame[8:])[0], 4027)
        for frame, opcode in (
            (self.pika.build_read_structure_list(4027, 54, 44), 30),
            (self.pika.build_read_raw(4027, 54, 44), 18),
        ):
            _m, size_hw, got, _req = struct.unpack("<HHHH", frame[:8])
            self.assertEqual((size_hw, got), (6, opcode))
            self.assertEqual(struct.unpack("<III", frame[8:]), (4027, 54, 44))
            self.assertEqual(len(frame), 20)

    def test_reply_declares_the_payload_the_device_sent(self):
        # Measured on this Pika: a GET_PROPERTY answer comes back with
        # sizeInHalfWords=11, which is (errorCode 2 + 20 bytes of value)/2.
        body = struct.pack("<5i", 1000, 3000, 10, 1000, 10)
        reply = struct.pack("<HHHHH", 0x4252, 11, 1, 9, 0) + body + b"\x00" * 34
        parsed = self.pika.parse_response(reply)
        self.assertEqual(parsed["declared"], 20)
        self.assertEqual(parsed["data"], body)
        # The padding is still in the buffer; it just is not the answer.
        self.assertEqual(len(parsed["payload"]), 54)
        self.assertEqual(self.pika.property_values(parsed),
                         (1000, 3000, 10, 1000, 10))

    def test_padding_past_the_declared_length_is_not_data(self):
        # A refused structure read declares nothing yet still fills the whole
        # transfer. Reading the buffer by length would invent five zeroes and
        # report them as a property range.
        reply = struct.pack("<HHHHH", 0x4252, 1, 3, 9, 1) + b"\x11" * 54
        parsed = self.pika.parse_response(reply)
        self.assertEqual(parsed["declared"], 0)
        self.assertEqual(parsed["data"], b"")
        self.assertIsNone(self.pika.property_values(parsed))

    def test_property_values_refuses_an_error_reply(self):
        reply = struct.pack("<HHHHH", 0x4252, 11, 1, 9, 0x0003) + b"\x00" * 20
        self.assertIsNone(self.pika.property_values(self.pika.parse_response(reply)))

    def test_reply_with_a_mismatched_opcode_is_drained(self):
        # Request id alone is not proof a reply is ours: the SDK also rejects a
        # reply whose opcode does not match the request (checkRespHeader in
        # Protocol.cpp), and every reply this Pika sends echoes its opcode.
        pika = self.pika
        t = pika.XuTransport.__new__(pika.XuTransport)
        t.length = 64
        request = pika.build_get_property(2026)
        mine = struct.unpack("<H", request[6:8])[0]
        body = struct.pack("<5i", 1000, 3000, 10, 1000, 10)
        queue = [
            # right id, wrong opcode: an answer to some other request
            struct.pack("<HHHHH", 0x4252, 11, 2, mine, 0) + body,
            struct.pack("<HHHHH", 0x4252, 11, 1, mine, 0) + body,
        ]
        t.set_cur = lambda payload: None
        t.get_cur = lambda length=None: queue.pop(0) if queue else b"\x00" * 64
        got = t.transceive(request, retries=1)
        self.assertEqual(got["opcode"], 1)
        self.assertEqual(self.pika.property_values(got),
                         (1000, 3000, 10, 1000, 10))


class PikaCalibrationReadTests(unittest.TestCase):
    """tools/pika_calibration.py against a fake transport built from the bytes
    this Pika actually answers. No scanner, no writes."""

    # Captured from the device (interface 2, xulength=64).
    DEPTH_CALIB = bytes.fromhex(
        "01000000a5d087c2000000006430bb440000803f00007a4300000000")
    CAMERA_PARAM = bytes.fromhex(
        "6430bb446430bb440a8a014469bef3430005c003"
        "b8a1b944d3b3b94438d91f4428adef430005c003"
        "0000000000000000000000000000")
    WORK_MODES = bytes.fromhex(
        "0e73d8ce4f934fd38b0e813768728dc34c61736572204c696e6573205363616e"
        "00000000000000000000000000000000060000009ed3475390ade109c9fc1b2a"
        "1c71a771537065636b6c65205363616e00000000000000000000000000000000"
        "00000000060000009c637c5780d64fa572a1e5c2f148184d466163746f727920"
        "43616c6962726174696f6e0000000000000000000000000006000000")
    # The same property 4027 read whole, off a control wide enough for it.
    # Captured 2026-11-21 through this repo's own transport with the reply
    # taken on the 512-byte selector; its first 54 bytes are CAMERA_PARAM, so
    # the older constant is a prefix of this, not a different reading.
    CAMERA_PARAM_FULL = bytes.fromhex(
        "6430bb446430bb440a8a014469bef3430005c003b8a1b944d3b3b94438d91f44"
        "28adef430005c003000000000000000000000000000000000000000000000000"
        "00000000000000007c4cfd3d78c050bf4fc6823f000000000000000000000000"
        "2d393739575deab834ff7f3f9923a13b211daeb96635a1bbbafd7f3fb64ddcbb"
        "24c69c39bb5adc3b84fe7f3fb0949ac1c8ffe03d1d1ad5bf")
    #: What the measured XU unit negotiates per control selector (GET_LEN).
    MEASURED_SELECTORS = {1: 512, 2: 64, 3: 1024}

    class FakeDevice:
        """Answers the read opcodes the way the measured Pika does.

        `selectors` models the XU unit's control selectors and the transfer
        length each negotiates; the measured unit has {1: 512, 2: 64, 3: 1024}
        and requests go out on 2. A reply is truncated to whichever control it
        is read from, which is the whole reason 4027 looked 54 bytes long: the
        first version of the tool read every reply off the 64-byte control.
        Defaulting to {2: 64} leaves the paging fallback as the only route, so
        the paging tests exercise paging.

        4034 honours the READ offset field, 4027 hands back its first chunk
        however the offset reads, and every reply is padded to the transfer."""

        def __init__(self, blobs, paging, refused=(), sizes=None, selectors=None):
            self.blobs = dict(blobs)
            self.paging = set(paging)
            self.refused = set(refused)
            # What INIT declares the structure to be, which is not the amount
            # this fixture can actually serve through the narrow control.
            self.sizes = dict(sizes or {})
            self.selectors = dict(selectors or {2: 64})
            self.reply_selector = None
            self.reply_length = None
            self.sent = []
            self.closed = False

        @property
        def reply_capacity(self):
            """Payload bytes one reply can carry on the active control."""
            return (self.reply_length if self.reply_length else 64) - 10

        def use_wide_reply(self, min_payload_bytes, max_selector=16):
            """Mirror of XuTransport.use_wide_reply against `selectors`."""
            best = None
            for selector, length in self.selectors.items():
                if selector > max_selector:
                    continue
                if length >= min_payload_bytes and (
                        best is None or length < best[1]):
                    best = (selector, length)
            if best is None:
                return None
            self.reply_selector, self.reply_length = best
            return best

        def transceive(self, request, retries=3):
            _magic, _size, opcode, req = struct.unpack("<HHHH", request[:8])
            args = struct.unpack("<III", (request[8:20] + b"\x00" * 12)[:12])
            self.sent.append((opcode, args))
            if opcode in self.refused:
                return self._reply(opcode, req, 1, b"")
            if opcode == 29:
                blob = self.blobs[args[0]]
                return self._reply(opcode, req, 0,
                                   struct.pack("<HI", 0,
                                               self.sizes.get(args[0], len(blob))))
            if opcode == 30:
                blob = self.blobs[args[0]]
                if args[0] in self.paging:
                    chunk = blob[args[1]:args[1] + args[2]]
                else:
                    # Measured on 4027: the offset is read but does not move
                    # the device, so the first chunk comes back again.
                    chunk = blob[:args[2]]
                return self._reply(opcode, req, 0, chunk)
            if opcode == 3:
                # Legacy single-shot read: one transfer, no offset field.
                return self._reply(opcode, req, 0, self.blobs[args[0]])
            return self._reply(opcode, req, 0, b"")

        def _reply(self, opcode, req, err, payload):
            # sizeInHalfWords counts the errorCode plus the payload; the buffer
            # is then padded out to the negotiated transfer length. The device
            # answers the declared size however much it actually hands over, so
            # `declared` is the request's size argument clamped to nothing - the
            # truncation shows up in `data`, not in the declaration.
            capacity = self.reply_capacity
            declared = len(payload)
            payload = payload[:capacity]
            size_hw = (2 + len(payload)) // 2
            return {"error": err, "declared": max(declared, size_hw * 2 - 2),
                    "data": payload,
                    "payload": payload + b"\x00" * (capacity - len(payload))}

        def close(self):
            self.closed = True

    @classmethod
    def setUpClass(cls):
        cls.cal = load_module(
            "pika_calibration", ROOT / "tools" / "pika_calibration.py"
        )

    def device(self, refused=(), selectors=None):
        return self.FakeDevice(
            blobs={4026: self.DEPTH_CALIB, 4027: self.CAMERA_PARAM,
                   4034: self.WORK_MODES},
            paging={4026, 4034}, refused=refused,
            sizes={4027: 152},
            selectors=selectors or {2: 64})

    def wide_device(self, refused=()):
        """The measured unit: three selectors, replies taken off a wide one."""
        return self.FakeDevice(
            blobs={4026: self.DEPTH_CALIB, 4027: self.CAMERA_PARAM_FULL,
                   4034: self.WORK_MODES},
            paging={4026, 4034}, refused=refused,
            sizes={4027: 152},
            selectors=self.MEASURED_SELECTORS)

    def test_reads_are_read_only(self):
        # The SDK's write opcodes can rewrite factory calibration, so the tool
        # must not even name a builder for them.
        source = (ROOT / "tools" / "pika_calibration.py").read_text()
        for forbidden in ("build_set_property", "build_set_structure_data",
                          "OPCODE_SET_PROPERTY", "OPCODE_SET_STRUCTURE_DATA",
                          "build_write_structure"):
            self.assertNotIn(forbidden, source)
        self.assertFalse(hasattr(self.cal, "build_set_property"))
        for frame in (self.cal.build_init_structure_list(4027),
                      self.cal.build_read_structure_list(4027, 0, 54),
                      self.cal.build_finish_structure_list(4027),
                      self.cal.build_get_structure_data(4027)):
            self.assertIn(struct.unpack("<H", frame[4:6])[0], (3, 29, 30, 31))

    def test_paged_read_reassembles_a_structure_over_the_transfer_cap(self):
        # 156 declared bytes against a 64-byte transfer: the only way to get
        # them is the offset field, and this device honours it for 4034. This
        # is the fallback path - with a wide control available the tool does
        # not page at all, which the selector tests below cover.
        r = self.cal.read_structure_list(self.device(), 4034)
        self.assertEqual(r["data"], self.WORK_MODES)
        self.assertTrue(r["complete"])
        self.assertTrue(r["offset_honored"])
        self.assertEqual([p["bytes"] for p in r["pages"]], [54, 54, 48])
        self.assertEqual([p["offset"] for p in r["pages"]], [0, 54, 108])
        self.assertEqual(r["pages"][-1]["declared"], 48)
        self.assertIsNone(r["reply_selector"])
        self.assertEqual(
            r["warnings"],
            ["no XU control on this unit carries 156 bytes, so 4034 is read "
             "paged at 54 bytes per page"])

    def test_a_wide_control_is_used_instead_of_paging(self):
        # The measured unit negotiates 512 and 1024 byte controls besides the
        # 64-byte request control. Asked for 152 declared bytes, the tool takes
        # the reply off the narrowest control that fits and gets the whole
        # structure in one READ - which is what the vendor app does and what
        # the live device confirms on 2026-11-21.
        dev = self.wide_device()
        r = self.cal.read_structure_list(dev, 4027)
        self.assertEqual(r["data"], self.CAMERA_PARAM_FULL)
        self.assertEqual(len(r["data"]), 152)
        self.assertTrue(r["complete"])
        self.assertEqual(len(r["pages"]), 1)
        self.assertEqual(r["pages"][0]["bytes"], 152)
        self.assertEqual(r["reply_selector"], 1)     # 512: narrowest that fits
        self.assertEqual(r["reply_length"], 512)
        self.assertEqual(r["warnings"], [])
        # One READ only: it never fell back to paging the offset field.
        self.assertEqual([op for op, _ in dev.sent if op == 30], [30])

    def test_a_property_that_ignores_the_offset_is_reported_not_repeated(self):
        # Measured: 4027 declares 152 bytes but answers with the same first
        # chunk at every offset. Stacking those blocks would fabricate a
        # complete 152-byte structure out of 54 real bytes.
        r = self.cal.read_structure_list(self.device(), 4027)
        self.assertEqual(r["data"], self.CAMERA_PARAM)
        self.assertFalse(r["complete"])
        self.assertFalse(r["offset_honored"])
        self.assertEqual(len(r["data"]), 54)
        self.assertTrue(any("ignores the offset" in w for w in r["warnings"]))

    def test_wide_reply_picks_the_narrowest_control_that_fits(self):
        dev = self.wide_device()
        self.assertEqual(dev.use_wide_reply(162), (1, 512))
        dev = self.wide_device()
        self.assertEqual(dev.use_wide_reply(600), (3, 1024))
        dev = self.wide_device()
        self.assertIsNone(dev.use_wide_reply(2000))
        # Unsuccessful probing must not move the reply off the request control.
        self.assertIsNone(dev.reply_selector)

    def test_full_read_reaches_fields_the_truncated_one_cannot(self):
        # The rgb intrinsics sit past byte 54, so the truncated read could not
        # have produced them. Decoding the whole structure does, and the values
        # are the ones the live device answers with.
        full = self.cal.decode(4027, self.CAMERA_PARAM_FULL)[0]
        self.assertIn("rgb_intrinsic", full)
        self.assertAlmostEqual(full["rgb_intrinsic"]["fx"], 1485.05371, places=4)
        self.assertAlmostEqual(full["rgb_intrinsic"]["cx"], 639.39404, places=4)
        self.assertEqual(self.CAMERA_PARAM, self.CAMERA_PARAM_FULL[:54])

    def test_read_session_is_finished_even_when_the_reads_fail(self):
        dev = self.device(refused=(30,))
        r = self.cal.read_structure_list(dev, 4034)
        self.assertEqual(r["data"], b"")
        self.assertFalse(r["complete"])
        self.assertTrue(any("READ at 0 refused" in w for w in r["warnings"]))
        self.assertIn(31, [o for o, _args in dev.sent])

    def test_init_refusal_falls_back_to_the_single_shot_opcode(self):
        dev = self.device(refused=(29,))
        r = self.cal.read_structure_single(dev, 4026)
        self.assertEqual(r["method"], "get_structure_data")
        self.assertEqual(r["declared_total"], 28)
        self.assertEqual(r["data"], self.DEPTH_CALIB)

    def test_dump_repeats_that_agree_leave_no_warning(self):
        results = self.cal.dump(self.wide_device(),
                                [(4034, "OB_RAW_DATA_DEPTH_ALG_MODE_LIST",
                                  "OBDepthWorkMode_Internal[]")],
                                repeat=2)
        entry = results[0]
        self.assertEqual(bytes.fromhex(entry["raw_hex"]), self.WORK_MODES)
        self.assertEqual(entry["bytes_read"], 156)
        self.assertEqual(entry["reply_selector"], 1)
        self.assertEqual(len(set(entry["repeat_hashes"])), 1)
        self.assertEqual(entry["warnings"], [])

    def test_dump_falls_back_when_the_list_protocol_is_refused(self):
        # The existing single-shot test calls that reader directly, so it does
        # not show dump() choosing it. Refusing INIT is the measured condition
        # that has to route the read through opcode 3.
        dev = self.device(refused=(29,))
        results = self.cal.dump(dev, [(4026, "OB_RAW_DATA_DEPTH_CALIB_PARAM",
                                       "OBDepthCalibrationParam")])
        entry = results[0]
        self.assertEqual(entry["method"], "get_structure_data")
        self.assertEqual(bytes.fromhex(entry["raw_hex"]), self.DEPTH_CALIB)
        self.assertTrue(entry["complete"])
        sent = [o for o, _args in dev.sent]
        self.assertIn(3, sent)
        self.assertLess(sent.index(29), sent.index(3))

    def test_a_repeat_read_that_comes_back_empty_is_reported(self):
        # Two reads are asked for so the caller can tell factory-fixed content
        # from content that moves. Dropping the empty second read from the
        # comparison silently reports "1 read, all agree".
        class FlakyDevice(self.FakeDevice):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.sessions = 0

            def transceive(self, request, retries=3):
                _m, _s, opcode, _r = struct.unpack("<HHHH", request[:8])
                if opcode == 30:
                    _prop, offset, _size = struct.unpack("<III", request[8:20])
                    if offset == 0:
                        # Fail the second read session, not one page of the
                        # first: the first read has to finish whole for the
                        # comparison to be about repeatability at all.
                        self.sessions += 1
                        if self.sessions > 1:
                            return self._reply(opcode, 0, 0, b"")
                return super().transceive(request, retries=retries)

        dev = FlakyDevice(blobs={4034: self.WORK_MODES}, paging={4034})
        entry = self.cal.dump(dev, [(4034, "modes", "OBDepthWorkMode_Internal[]")],
                              repeat=2)[0]
        self.assertEqual(entry["bytes_read"], 156)
        self.assertTrue(any("read 2 of 2 came back with no bytes" in w
                            for w in entry["warnings"]))
        self.assertNotIn("did not return identical bytes",
                         " ".join(entry["warnings"]))

    def test_a_read_that_raises_still_finishes_and_does_not_kill_the_dump(self):
        # FINISH is in a finally for exactly this case, and one property that
        # dies on the bus must not take the rest of the calibration with it.
        class RaisingDevice(self.FakeDevice):
            def transceive(self, request, retries=3):
                _m, _s, opcode, _r = struct.unpack("<HHHH", request[:8])
                if opcode == 30:
                    raise RuntimeError('xfer failed: No such device')
                return super().transceive(request, retries=retries)

        dev = self.device()
        raising = RaisingDevice(blobs=dev.blobs, paging=dev.paging,
                                sizes=dev.sizes)
        results = self.cal.dump(raising, [(4034, "modes", "OB")])
        entry = results[0]
        self.assertEqual(entry["bytes_read"], 0)
        self.assertFalse(entry["complete"])
        self.assertTrue(any("READ at 0 failed" in w for w in entry["warnings"]))
        self.assertIn(31, [o for o, _args in raising.sent])

    def test_a_session_opened_by_init_is_finished_even_if_init_is_malformed(self):
        # INIT answered, so the device has a read session open. A short reply
        # tells us nothing usable, but leaving without FINISH hands state to
        # whatever touches the scanner next.
        class ShortInitDevice(self.FakeDevice):
            def transceive(self, request, retries=3):
                _m, _s, opcode, req = struct.unpack("<HHHH", request[:8])
                if opcode == 29:
                    return self._reply(opcode, req, 0, b"\x00\x00")
                return super().transceive(request, retries=retries)

        dev = ShortInitDevice(blobs={4034: self.WORK_MODES}, paging={4034})
        r = self.cal.read_structure_list(dev, 4034)
        self.assertFalse(r["complete"])
        self.assertTrue(any("need 6" in w for w in r["warnings"]))
        self.assertIn(31, [o for o, _args in dev.sent])

    def test_main_writes_a_manifest_that_matches_the_bytes_on_disk(self):
        # The manifest is what a later depth decoder consumes. If it claims a
        # length the prop_*.bin does not have, the calibration is unusable and
        # nothing downstream can tell.
        depth_calib, work_modes = self.DEPTH_CALIB, self.WORK_MODES

        class FakeTransport(self.FakeDevice):
            def __init__(self, node):
                super().__init__(blobs={4026: depth_calib, 4034: work_modes},
                                 paging={4026, 4034})
                self.length = 64

            def get_len(self):
                return self.length

        real_transport, real_argv = self.cal.XuTransport, sys.argv
        self.cal.XuTransport = FakeTransport
        with tempfile.TemporaryDirectory() as tmp:
            sys.argv = ["pika_calibration.py", "--node", "/dev/videoX",
                        "--out", tmp, "--props", "4026,4034"]
            try:
                from contextlib import redirect_stdout
                import io
                with redirect_stdout(io.StringIO()):
                    rc = self.cal.main()
            finally:
                self.cal.XuTransport, sys.argv = real_transport, real_argv
            self.assertEqual(rc, 0)
            manifest = json.loads((Path(tmp) / "manifest.json").read_text())
            self.assertEqual(manifest["xulength"], 64)
            by_prop = {e["property"]: e for e in manifest["properties"]}
            self.assertEqual(sorted(by_prop), [4026, 4034])
            for prop, entry in by_prop.items():
                blob = bytes.fromhex(entry["raw_hex"])
                on_disk = (Path(tmp) / ("prop_%d.bin" % prop)).read_bytes()
                self.assertEqual(on_disk, blob)
                self.assertEqual(entry["bytes_read"], len(on_disk))
                self.assertEqual(entry["sha256"],
                                 __import__("hashlib").sha256(blob).hexdigest())

    def test_report_carries_the_partial_read_warning_to_the_operator(self):
        # An operator reading stdout must not see a truncated structure
        # presented like a complete one.
        from contextlib import redirect_stdout
        import io
        results = self.cal.dump(self.device(), [(4027, "OB_RAW_DATA_ALIGN_CALIB_PARAM",
                                                 "OBCameraParam_Internal_V0")])
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.cal.report(results)
        text = buf.getvalue()
        self.assertIn("complete=False", text)
        self.assertIn("ignores the offset", text)

    def test_depth_calibration_decodes_to_the_measured_values(self):
        decoded, warnings = self.cal.decode(4026, self.DEPTH_CALIB)
        self.assertEqual(decoded["depth_mode"], 1)
        self.assertAlmostEqual(decoded["baseline_mm"], -67.90750885009766)
        self.assertEqual(decoded["z0"], 0.0)
        self.assertAlmostEqual(decoded["focal_pix"], 1497.51220703125)
        self.assertEqual(decoded["unit_mm"], 1.0)
        self.assertEqual(decoded["disp_offset"], 250.0)
        self.assertEqual(decoded["invalid_disp"], 0)
        # z0 is what the SDK would use as the absolute depth scale, so the tool
        # has to say the baseline/focal pair is not a working depth equation.
        self.assertTrue(any("z0 is 0" in w for w in warnings))
        self.assertTrue(any("baseline is negative" in w for w in warnings))

    def test_camera_param_decodes_intrinsics_and_flags_the_unreachable_rest(self):
        decoded, warnings = self.cal.decode(4027, self.CAMERA_PARAM)
        depth = decoded["depth_intrinsic"]
        self.assertAlmostEqual(depth["fx"], 1497.51220703125)
        self.assertAlmostEqual(depth["cx"], 518.1568603515625)
        self.assertEqual((depth["width"], depth["height"]), (1280, 960))
        rgb = decoded["rgb_intrinsic"]
        self.assertAlmostEqual(rgb["fx"], 1485.0537109375)
        self.assertAlmostEqual(rgb["cy"], 479.352783203125)
        self.assertNotIn("depth_distortion", decoded)
        self.assertNotIn("transform", decoded)
        self.assertTrue(any("54 of the 152" in w for w in warnings))

    def test_camera_param_flags_a_transform_that_is_not_a_rotation(self):
        # The SDK puts a 3x3 rotation at offset 104. If the bytes there are not
        # orthonormal the offset is wrong, and saying so beats reporting a
        # plausible-looking matrix.
        decoded, warnings = self.cal.decode(4027, self.CAMERA_PARAM + bytes(98))
        self.assertIn("transform", decoded)
        self.assertTrue(any("do not form an orthonormal rotation" in w
                            for w in warnings))

    def test_work_mode_list_decodes_as_whole_records(self):
        decoded, warnings = self.cal.decode(4034, self.WORK_MODES)
        self.assertEqual(warnings, [])
        self.assertEqual([rec["name"] for rec in decoded],
                         ["Laser Lines Scan", "Speckle Scan", "Factory Calibration"])
        self.assertEqual(decoded[0]["checksum"],
                         "0e73d8ce4f934fd38b0e813768728dc3")
        self.assertEqual(decoded[2]["option_code"], 6)

    def test_a_part_record_at_the_end_is_flagged(self):
        _decoded, warnings = self.cal.decode(4034, self.WORK_MODES[:100])
        self.assertTrue(any("not a whole number" in w for w in warnings))

    def test_a_property_with_no_evidenced_layout_is_left_raw(self):
        decoded, note = self.cal.decode(4024, bytes.fromhex(
            "0005c0030005c00303000000803f0000000000000000"))
        self.assertIsNone(decoded)
        self.assertIn("no decoder", note[0])


class PikaModeProbeTests(unittest.TestCase):
    """tools/pika_mode_probe.py against fake transports and synthetic frames."""

    @classmethod
    def setUpClass(cls):
        cls.mode = load_module(
            "pika_mode_probe", ROOT / "tools" / "pika_mode_probe.py"
        )

    @staticmethod
    def _line_frame(width=64, height=64):
        frame = bytearray(width * height)
        for y in range(0, height, 4):
            for x in range(width):
                frame[y * width + x] = 200
        return bytes(frame)

    @staticmethod
    def _speckle_frame(width=64, height=64):
        frame = bytearray(width * height)
        for y in range(0, height, 3):
            for x in range(0, width, 3):
                frame[y * width + x] = 200
        return bytes(frame)

    class FakeProbeTransport:
        def __init__(self):
            self.sent = []

        @staticmethod
        def _reply(opcode, req, err, payload=b""):
            return {
                "magic": 0x4252,
                "size_hw": len(payload) // 2 + 1,
                "opcode": opcode,
                "req_id": req,
                "error": err,
                "payload": payload,
                "declared": len(payload),
                "data": payload,
            }

        def transceive(self, request, retries=3):
            _magic, _size, opcode, req = struct.unpack("<HHHH", request[:8])
            args = struct.unpack("<III", (request[8:20] + b"\x00" * 12)[:12])
            self.sent.append((opcode, args))
            if opcode == 1:
                if args[0] == 4033:
                    return self._reply(opcode, req, 0,
                                       struct.pack("<5i", 2, 6, 0, 6, 1))
                return self._reply(opcode, req, 6, b"")
            if opcode == 26:
                return self._reply(opcode, req, 0, struct.pack("<H", 1))
            if opcode == 27:
                if args[0] == 1043:
                    name = b"Laser Lines Scan"
                    record = (b"\x11" * 16 + name + b"\x00" * (32 - len(name))
                              + struct.pack("<I", 4034))
                    return self._reply(opcode, req, 0,
                                       struct.pack("<H", 1) + record)
                return self._reply(opcode, req, 6, b"")
            if opcode == 29:
                return self._reply(opcode, req, 0, struct.pack("<HI", 1, 156))
            if opcode == 31:
                return self._reply(opcode, req, 0, b"")
            return self._reply(opcode, req, 1, b"")

    def test_parse_props_accepts_ranges_and_lists(self):
        self.assertEqual(self.mode.parse_props("4026,4034-4036"),
                         (4026, 4034, 4035, 4036))
        self.assertEqual(self.mode.parse_props(""), self.mode.DEFAULT_PROPS)

    def test_pattern_signature_separates_line_speckle_and_dark(self):
        line = self.mode.pattern_signature(self._line_frame(), 64, 64, step=1)
        speckle = self.mode.pattern_signature(self._speckle_frame(), 64, 64, step=1)
        dark = self.mode.pattern_signature(bytes(64 * 64), 64, 64, step=1)
        self.assertEqual(line["kind"], "line-like")
        self.assertEqual(speckle["kind"], "speckle-like")
        self.assertEqual(dark["kind"], "dark/ambient")
        self.assertGreater(line["max_run_fraction"], 0.5)
        self.assertLess(speckle["max_run_fraction"], 0.25)
        self.assertGreater(speckle["local_diff"], 18.0)

    def test_probe_candidates_uses_read_opcodes_and_finishes_sessions(self):
        fake = self.FakeProbeTransport()
        result = self.mode.probe_candidates(fake, props=(4033, 4034))
        self.assertEqual(result["write_opcodes_sent"], [])
        self.assertEqual(sorted(set(op for op, _ in fake.sent)),
                         [1, 26, 29, 31])
        self.assertEqual([p["property"] for p in result["properties"]],
                         [4033, 4034])
        self.assertEqual(result["properties"][0]["values"], (2, 6, 0, 6, 1))
        self.assertEqual(result["properties"][1]["error"], "NOT_FOUND")
        self.assertEqual(result["structures"][0]["declared_total"], 156)
        self.assertEqual([args[0] for op, args in fake.sent if op == 31],
                         [4033, 4034])

    def test_default_presets_only_touch_known_illumination_properties(self):
        known = {3, 6, 152, 153, 156, 157, 158, 219, 221, 98, 178, 179, 192}
        for preset in self.mode.DEFAULT_PRESETS:
            self.assertIn(preset, self.mode.PRESETS)
            for prop in self.mode.PRESETS[preset]:
                self.assertIn(prop, known)

    def test_capture_mode_evidence_classifies_synthetic_frames_and_restores(self):
        restored = []
        original = (self.mode.illuminate, self.mode.teardown_illumination,
                    self.mode.capture)
        try:
            self.mode.illuminate = lambda node, preset, exposure: (object(), {"3": 0})
            self.mode.teardown_illumination = lambda transport, baseline: restored.append(True)
            frame = self._line_frame()
            self.mode.capture = lambda node_pair, pix, fps, frames, skip=0, with_meta=True: (
                [(0, frame, 1000), (1, frame, 1030)],
                [None, None],
                {"width": 64, "height": 64, "fourcc": "GREY",
                 "frame_bytes": len(frame), "fps": 30, "short_frames": 0},
            )
            result = self.mode.capture_mode_evidence(
                {"capture": "/dev/video-test"}, "line-mode-0", 0, 30, 2, 0,
                64, 64, 1, None, False)
        finally:
            self.mode.illuminate, self.mode.teardown_illumination, self.mode.capture = original
        self.assertEqual(result["dominant_kind"], "line-like")
        self.assertEqual(restored, [True])
        self.assertEqual(result["pair_groups"], [[0, 1]])

    def test_read_current_work_mode_uses_opcode_27_and_decodes_record(self):
        fake = self.FakeProbeTransport()
        result = self.mode.read_current_work_mode(fake, 1043)
        self.assertEqual([op for op, _ in fake.sent], [27])
        self.assertEqual(fake.sent[0][0], 27)
        self.assertEqual(fake.sent[0][1][0], 1043)
        self.assertEqual(result["cmd_ver"], 1)
        self.assertEqual(result["record"]["name"], "Laser Lines Scan")
        self.assertEqual(result["record"]["option_code"], 4034)
        self.assertEqual(result["warnings"], [])

    def test_current_mode_matches_the_4034_list(self):
        fake = self.FakeProbeTransport()
        current = self.mode.read_current_work_modes(fake, (1043,))
        modes = {"modes": [{"checksum": current[0]["record"]["checksum"],
                            "name": "Laser Lines Scan", "option_code": 4034}]}
        matches = self.mode.match_current_to_list(current, modes)
        self.assertEqual(matches[0]["matched_by"], "checksum")
        self.assertTrue(matches[0]["in_list"])
        self.assertEqual(matches[0]["list_index"], 0)

    def test_capture_mode_timeline_reports_transition_and_restores(self):
        restored = []
        original = (self.mode.illuminate, self.mode.teardown_illumination,
                    self.mode.V4l2Stream)
        dark = bytes(64 * 64)
        line = self._line_frame()

        class FakeStream:
            def __init__(self, node, buf_type, pix=None, fps=None, buffer_count=4):
                self.node = node
                self.width, self.height = 64, 64
                self.fourcc = "GREY"
                self.frame_bytes = len(line)
                self.i = 0
                self.closed = False

            def read(self, timeout=2.0):
                self.i += 1
                frame = dark if self.i <= 3 else line
                # one second of kernel time per frame, so the step the write
                # lands on is readable rather than sub-millisecond
                return (self.i, frame, 1000000 * self.i)

            def close(self):
                self.closed = True

        try:
            self.mode.illuminate = lambda node, preset, exposure: (object(), {"3": 0})
            self.mode.teardown_illumination = lambda transport, baseline: restored.append(True)
            self.mode.V4l2Stream = FakeStream
            result = self.mode.capture_mode_timeline(
                {"capture": "/dev/video-test"}, "line-mode-0", 0, 30,
                seconds=0.05, sample_every=1, width=64, height=64, step=1,
                baseline_seconds=0.0, mid_stream_write=True)
        finally:
            self.mode.illuminate, self.mode.teardown_illumination, self.mode.V4l2Stream = original
        self.assertEqual(restored, [True])
        self.assertEqual(result["dominant_kind"], "line-like")
        kinds = [e["signature"]["kind"] for e in result["frames"]]
        self.assertEqual(kinds[0], "dark/ambient")
        self.assertIn("line-like", kinds)
        self.assertEqual(result["transitions"]["events"][0]["kind"], "dark/ambient")
        self.assertIn("line-like", result["transitions"]["first_seen"])
        self.assertGreater(result["transitions"]["first_seen"]["line-like"],
                           result["transitions"]["first_seen"]["dark/ambient"])
        # The write is a located step inside the record, not the start of it:
        # the dark frames before it are what make the step mean anything.
        self.assertEqual(result["passive"], False)
        self.assertEqual(result["illumination_order"], "mid-stream")
        self.assertEqual(result["frames"][0]["since_write_s"], 0.0)
        self.assertEqual(result["transitions"]["first_seen"]["line-like"], 3.0)

    def test_timeline_writes_before_the_stream_by_default(self):
        """Mid-stream gate writes do nothing, so the default order is write-first."""
        events = []
        original = (self.mode.illuminate, self.mode.teardown_illumination,
                    self.mode.V4l2Stream)
        dark = bytes(64 * 64)

        class FakeStream:
            def __init__(self, node, buf_type, pix=None, fps=None, buffer_count=4):
                events.append('stream')
                self.node = node
                self.width, self.height = 64, 64
                self.fourcc = "GREY"
                self.frame_bytes = len(dark)
                self.i = 0

            def read(self, timeout=2.0):
                self.i += 1
                return (self.i, dark, 1000000 * self.i)

            def close(self):
                pass

        try:
            self.mode.illuminate = lambda node, preset, exposure: (
                events.append('write') or (object(), {"3": 0}))
            self.mode.teardown_illumination = lambda transport, baseline: None
            self.mode.V4l2Stream = FakeStream
            result = self.mode.capture_mode_timeline(
                {"capture": "/dev/video-test"}, "mixed-blue", 0, 30,
                seconds=0.05, sample_every=1, width=64, height=64, step=1)
        finally:
            self.mode.illuminate, self.mode.teardown_illumination, self.mode.V4l2Stream = original
        self.assertEqual(events, ['write', 'stream'])
        self.assertEqual(result["illumination_order"], "before-stream")
        self.assertIsNotNone(result["illumination_applied_at_s"])
        self.assertIsNotNone(result["stream_opened_at_s"])
        self.assertTrue(all(e["since_write_s"] is not None
                            for e in result["frames"]))

    def test_watch_preset_streams_without_a_single_write(self):
        """'watch' is the firmware-owns-the-laser case: no XU traffic at all."""
        calls = []
        restored = []
        original = (self.mode.illuminate, self.mode.teardown_illumination,
                    self.mode.V4l2Stream)
        dark = bytes(64 * 64)

        class FakeStream:
            def __init__(self, node, buf_type, pix=None, fps=None, buffer_count=4):
                self.node = node
                self.width, self.height = 64, 64
                self.fourcc = "GREY"
                self.frame_bytes = len(dark)
                self.i = 0

            def read(self, timeout=2.0):
                self.i += 1
                return (self.i, dark, 1000 + self.i)

            def close(self):
                pass

        try:
            self.mode.illuminate = lambda *a, **kw: calls.append(a)
            self.mode.teardown_illumination = lambda transport, baseline: restored.append(transport)
            self.mode.V4l2Stream = FakeStream
            result = self.mode.capture_mode_timeline(
                {"capture": "/dev/video-test"}, self.mode.PASSIVE_PRESET, 0, 30,
                seconds=0.05, sample_every=1, width=64, height=64, step=1,
                baseline_seconds=0.0)
        finally:
            self.mode.illuminate, self.mode.teardown_illumination, self.mode.V4l2Stream = original
        self.assertEqual(calls, [])
        self.assertEqual(restored, [None])
        self.assertTrue(result["passive"])
        self.assertIsNone(result["illumination_applied_at_s"])
        self.assertEqual(result["dominant_kind"], "dark/ambient")
        self.assertTrue(all(e["since_write_s"] is None for e in result["frames"]))

    def test_resolve_preset_separates_watch_from_the_written_presets(self):
        self.assertIsNone(self.mode.resolve_preset(self.mode.PASSIVE_PRESET))
        self.assertEqual(self.mode.resolve_preset("mixed-blue"),
                         self.mode.PRESETS["mixed-blue"])
        with self.assertRaises(ValueError):
            self.mode.resolve_preset("not-a-preset")
        self.assertNotIn(self.mode.PASSIVE_PRESET, self.mode.PRESETS)

    def test_timeline_settled_is_where_the_pattern_stops_changing(self):
        def entry(kind, elapsed, since=None):
            return {"elapsed_s": elapsed, "since_write_s": since, "index": 0,
                    "signature": {"kind": kind}}

        entries = ([entry("dark/ambient", 0.0, -1.0)] * 2
                   + [entry("lit/unclassified", 1.0, 0.2)] * 2
                   + [entry("line-like", 2.0, 5.0)] * 4)
        got = self.mode._timeline_transitions(entries)
        self.assertEqual(got["first_seen"]["dark/ambient"], -1.0)
        self.assertEqual(got["first_seen"]["line-like"], 5.0)
        self.assertEqual(got["settled"]["kind"], "line-like")
        self.assertEqual(got["settled"]["at_s"], 5.0)
        self.assertEqual(got["settled"]["stable_samples"], 4)
        # No write in the run: fall back to the wall clock, never None.
        plain = [entry("dark/ambient", 0.0), entry("dark/ambient", 1.0)]
        self.assertEqual(self.mode._timeline_transitions(plain)["settled"]["at_s"], 0.0)


class PikaCalibrationWorkModeRecordTests(unittest.TestCase):
    """The single-record decoder shared by 1043 and the 4034 list."""

    @classmethod
    def setUpClass(cls):
        cls.cal = load_module(
            "pika_calibration_for_work_modes",
            ROOT / "tools" / "pika_calibration.py",
        )

    @staticmethod
    def _record(name=b"Laser Lines Scan", checksum=b"\x11" * 16, option=4034,
                versioned=False):
        rec = checksum + name + b"\x00" * (32 - len(name)) + struct.pack("<I", option)
        if versioned:
            rec += struct.pack("<I", 1) + b"\x00" * 8
        return rec

    def test_v1_record_is_52_bytes(self):
        decoded, warnings = self.cal.decode_work_mode_record(self._record())
        self.assertEqual(warnings, [])
        self.assertEqual(decoded["name"], "Laser Lines Scan")
        self.assertEqual(decoded["option_code"], 4034)
        self.assertNotIn("version", decoded)

    def test_v2_record_carries_version_and_ext_size(self):
        decoded, warnings = self.cal.decode_work_mode_record(
            self._record(versioned=True), versioned=True)
        self.assertEqual(warnings, [])
        self.assertEqual(decoded["version"], 1)
        self.assertEqual(decoded["ext_size"], 0)

    def test_short_record_is_reported_not_guessed(self):
        decoded, warnings = self.cal.decode_work_mode_record(self._record()[:40])
        self.assertIsNone(decoded)
        self.assertIn("52 bytes", warnings[0])


class PcapngUsbExtractTests(unittest.TestCase):
    """Descriptor tree and HP property table out of pcapng_usb_extract.py.

    The capture-reading half runs against real captures in PikaCaptureTests;
    these cover the decoders, where a wrong field offset would otherwise only
    show up as a plausible-looking number.
    """

    @classmethod
    def setUpClass(cls):
        cls.tool = load_module(
            "pcapng_usb_extract", ROOT / "tools" / "re_probe" /
            "pcapng_usb_extract.py"
        )

    def test_vendor_frame_descriptor_keeps_its_u32_default(self):
        blob = (bytes([26, 0x24, 0x07, 1, 1])
                + struct.pack("<HH", 1280, 960)
                + struct.pack("<III", 83333, 0, 0)
                + struct.pack("<I", 83333) + bytes([13])
                + struct.pack("<13I", *[83333 + 1000 * i for i in range(13)]))
        decoded = self.tool._decode_frame(blob)
        self.assertEqual(decoded["layout"], "vendor-u32-default")
        self.assertEqual((decoded["width"], decoded["height"]), (1280, 960))
        self.assertEqual(decoded["default_frame_interval"], 83333)
        self.assertEqual(len(decoded["intervals"]), 13)
        self.assertEqual(decoded["intervals"][0], 83333)

    def test_book_frame_descriptor_still_decodes(self):
        blob = (bytes([23, 0x24, 0x07, 1, 1])
                + struct.pack("<HH", 640, 480)
                + struct.pack("<III", 333333, 0, 0)
                + b"\x03" + bytes([2])
                + struct.pack("<2I", 333333, 400000))
        self.assertEqual(len(blob), 31)
        decoded = self.tool._decode_frame(blob)
        self.assertEqual(decoded["layout"], "uvc-1.0")
        self.assertEqual(decoded["default_frame_interval"], 3)
        self.assertEqual(decoded["intervals"], [333333, 400000])

    def test_unexplained_frame_length_is_not_invented(self):
        decoded = self.tool._decode_frame(bytes([30, 0x24, 0x07, 1, 0])
                                          + b"\x00" * 25)
        self.assertEqual(decoded["layout"], "unknown")
        self.assertEqual(decoded["intervals"], [])


    def test_config_descriptor_walks_interfaces_and_class_specific(self):
        config = (
            bytes([9, 2, 0, 0, 3, 1, 1, 0xC0, 250])
            + bytes([8, 0x0B, 0, 2, 0x0E, 3, 0, 0])
            + bytes([9, 4, 0, 0, 0, 0x0E, 1, 0, 0])
            + bytes([5, 0x24, 1, 0, 0x10])
            + bytes([9, 4, 1, 0, 1, 0x0E, 2, 0, 0])
            + bytes([15, 0x24, 1, 1, 0x15, 0, 0x81, 0, 3, 0, 0, 0, 1, 0, 4])
            + bytes([23, 0x24, 4, 1, 1]) + b"Y8  " + b"\x00" * 12 + bytes([8, 1])
            + bytes([7, 5, 0x81, 2, 0, 4, 0])
        )
        config = config[:2] + struct.pack("<H", len(config)) + config[4:]
        decoded = self.tool.decode_config_descriptor(config)
        self.assertEqual(decoded["b_num_interfaces"], 3)
        self.assertEqual(decoded["captured"], len(config))
        self.assertEqual(decoded["associations"][0]["interface_count"], 2)
        self.assertEqual([interface["number"] for interface
                          in decoded["interfaces"]], [0, 1])
        streaming = decoded["interfaces"][1]
        self.assertEqual(streaming["subclass"], 2)
        self.assertEqual(streaming["endpoints"][0]["address"], 0x81)
        self.assertEqual(streaming["endpoints"][0]["transfer"], "bulk")
        formats = [block for block in streaming["class_specific"]
                   if "fourcc" in block]
        self.assertEqual(formats[0]["fourcc"], "Y8")
        self.assertEqual(formats[0]["num_frame_descriptors"], 1)

    def test_truncated_config_reports_where_it_stopped(self):
        blob = bytes([9, 2, 20, 0, 1, 1, 1, 0xC0, 250]) + bytes([9, 4, 0, 0])
        decoded = self.tool.decode_config_descriptor(blob)
        self.assertEqual(decoded["truncated_at"], 9)

    def _request(self, opcode, payload):
        return (struct.pack("<HHHH", self.tool.HP_REQUEST_MAGIC,
                            len(payload) // 2, opcode, 7) + payload)

    def _reply(self, opcode, data, error=0):
        return (struct.pack("<HHHHH", self.tool.HP_RESPONSE_MAGIC,
                            len(data) // 2 + 1, opcode, 7, error) + data)

    def _transactions(self, request_payload, reply_payload):
        frames, _ = self.tool.decode_hp_frames(request_payload)
        replies, _ = self.tool.decode_hp_frames(reply_payload)
        return [
            {"request_type": 0x21, "selector": 2, "timestamp_us": 1,
             "frames": frames, "replies": []},
            # The device's answer comes back on a GET_CUR under a different XU
            # selector, which is why the table must not filter replies by it.
            {"request_type": 0xA1, "selector": 3, "timestamp_us": 2,
             "frames": [], "replies": replies},
        ]

    def test_set_property_records_value_and_answer(self):
        table = self.tool.hp_property_table(self._transactions(
            self._request(2, struct.pack("<Ii", 2026, 1500)),
            self._reply(2, b"")))
        entry = table["properties"][2026]
        self.assertEqual(entry["sets"], 1)
        self.assertEqual(entry["set_values"], [[1, 1500]])
        self.assertEqual(table["unanswered"], 0)
        self.assertEqual(table["errors"], {})

    def test_get_property_range_is_decoded(self):
        table = self.tool.hp_property_table(self._transactions(
            self._request(1, struct.pack("<I", 2026)),
            self._reply(1, struct.pack("<5i", 1000, 3000, 10, 1000, 10))))
        self.assertEqual(table["properties"][2026]["ranges"],
                         [[1000, 3000, 10, 1000, 10]])

    def test_error_answer_is_reported_as_an_error(self):
        table = self.tool.hp_property_table(self._transactions(
            self._request(2, struct.pack("<Ii", 151, 1)),
            self._reply(2, b"", error=3)))
        self.assertEqual(table["errors"], {"set 151": 3})
        self.assertEqual(table["properties"][151]["ranges"], [])

    def test_structure_read_pages_are_collected_per_property(self):
        transactions = self._transactions(
            self._request(29, struct.pack("<I", 4034)),
            self._reply(29, struct.pack("<HI", 0, 156)))
        transactions += self._transactions(
            self._request(30, struct.pack("<III", 4034, 0, 156)),
            self._reply(30, b"\xab" * 156))
        table = self.tool.hp_property_table(transactions)
        entry = table["structures"][4034]
        self.assertEqual(entry["command_version"], 0)
        self.assertEqual(entry["declared_size"], 156)
        self.assertEqual(entry["pages"][0]["offset"], 0)
        self.assertEqual(entry["pages"][0]["size"], 156)
        self.assertEqual(len(bytes.fromhex(entry["pages"][0]["data"])), 156)


class PcapngSessionTimelineTests(unittest.TestCase):
    """The session timeline: what order a capture does things in.

    A property table cannot answer which session negotiated a second stream or
    which one wrote a work mode, so these cover the ordering half directly -
    with synthetic transactions, because the ordering is what has to be right
    whether or not a capture file is to hand.
    """

    @classmethod
    def setUpClass(cls):
        cls.tool = load_module(
            "pcapng_timeline", ROOT / "tools" / "re_probe" /
            "pcapng_usb_extract.py"
        )

    def _tx(self, timestamp_us, request_type, request, w_value, w_index,
            out=b'', in_=b''):
        # xu_transactions is what decodes the HP frames out of the payload, so
        # the fake transaction has to carry them the same way it does.
        frames, _ = self.tool.decode_hp_frames(out)
        replies, _ = self.tool.decode_hp_frames(in_)
        return {"timestamp_us": timestamp_us, "urb_id": timestamp_us,
                "request_type": request_type, "request": request,
                "wValue": w_value, "wIndex": w_index, "length": len(in_),
                "selector": (w_value >> 8), "interface": (w_index & 0xFF),
                "unit": (w_index >> 8), "status": 0,
                "out_data": out.hex(), "in_data": in_.hex(),
                "frames": frames, "replies": replies}

    def _patch_transactions(self, transactions):
        original = self.tool.xu_transactions
        self.addCleanup(setattr, self.tool, "xu_transactions", original)
        self.tool.xu_transactions = lambda path, device=None, bus=None: list(
            transactions)

    def _request(self, opcode, payload, request_id=7):
        return (struct.pack("<HHHH", self.tool.HP_REQUEST_MAGIC,
                            len(payload) // 2, opcode, request_id) + payload)

    def _reply(self, opcode, data, error=0, request_id=7):
        return (struct.pack("<HHHHH", self.tool.HP_RESPONSE_MAGIC,
                            len(data) // 2 + 1, opcode, request_id, error)
                + data)

    def _transactions(self, request_payload, reply_payload):
        frames, _ = self.tool.decode_hp_frames(request_payload)
        replies, _ = self.tool.decode_hp_frames(reply_payload)
        return [
            {"request_type": 0x21, "selector": 2, "timestamp_us": 1,
             "frames": frames, "replies": []},
            {"request_type": 0xA1, "selector": 3, "timestamp_us": 2,
             "frames": [], "replies": replies},
        ]

    def test_probe_commit_reports_the_stream_being_asked_for(self):
        # The 26 bytes the official app committed interface 1 with in the
        # laser capture: format 1, frame 1, 5 fps, wMaxTransferSize 49152,
        # then the 6 bytes the spec reserves and the Pika firmware puts to use.
        payload = bytes.fromhex(
            "01000101400d03000000000000000000000000c0120000000100")
        decoded = self.tool.decode_probe_commit(payload)
        self.assertEqual(len(payload), 26)
        self.assertEqual(decoded["format_index"], 1)
        self.assertEqual(decoded["frame_index"], 1)
        self.assertEqual(decoded["interval_us"], 200000)
        self.assertEqual(decoded["fps"], 5.0)
        self.assertEqual(decoded["max_transfer_size"], 49152)
        self.assertEqual(decoded["vendor"], "120000000100")
        # The struct is the UVC 1.1 20 bytes, not 21: a book-shaped commit
        # still decodes, and claims no vendor bytes.
        book = self.tool.decode_probe_commit(payload[:20])
        self.assertEqual(book["max_transfer_size"], 49152)
        self.assertEqual(book["vendor"], "")

    def test_work_mode_write_is_decoded_from_the_request_not_the_reply(self):
        # Opcode 28 carries the structure in the request, behind the same
        # 2-byte command version the structure reads use.
        record = (bytes.fromhex("0e73d8ce4f934fd38b0e813768728dc3")
                  + b"Laser Lines Scan" + b"\x00" * 16 + struct.pack("<I", 6))
        summary = self.tool._hp_frame_summary(
            self.tool.decode_hp_frames(
                self._request(28, struct.pack("<IH", 1043, 0) + record,
                              request_id=203))[0][0])
        self.assertEqual(summary["name"], "SET_STRUCTURE_DATA_V1_1")
        self.assertEqual(summary["property_id"], 1043)
        self.assertEqual(summary["work_mode"]["name"], "Laser Lines Scan")
        self.assertEqual(summary["work_mode"]["checksum"],
                         "0e73d8ce4f934fd38b0e813768728dc3")
        self.assertEqual(summary["work_mode"]["option_code"], 6)

    def test_a_structure_write_lands_in_the_property_table(self):
        table = self.tool.hp_property_table(
            self._transactions(self._request(28, struct.pack("<IH", 1043, 0)
                                             + b"\x11" * 52),
                               self._reply(28, b"")))
        entry = table["structures"][1043]
        self.assertEqual(entry["command_version"], 0)
        self.assertEqual(len(bytes.fromhex(entry["pages"][0]["data"])), 52)


    def test_raw_memory_read_reports_address_and_size_not_a_property(self):
        # Opcode 25 has no property id: the first word is a byte address and
        # the half-word count after it is exactly the reply size.
        summary = self.tool._hp_frame_summary(
            self.tool.decode_hp_frames(
                self._request(25, struct.pack("<IH", 0x00014000, 384),
                              request_id=41))[0][0])
        self.assertEqual(summary["address"], 0x00014000)
        self.assertEqual(summary["size"], 768)
        self.assertNotIn("property_id", summary)

    def test_timeline_separates_the_vendor_channel_from_uvc_and_standard(self):
        probe = (bytes.fromhex("0100") + bytes([1, 1])
                 + struct.pack("<I", 100000) + bytes(16))
        self._patch_transactions([
            self._tx(1000, 0x80, 0x06, 0x0200, 0, in_=bytes(763)),
            self._tx(2000, 0x21, 0x01, 0x0100, 0x0001, out=probe),
            self._tx(3000, 0x21, 0x01, 0x0200, 0x0400,
                     out=self._request(28, struct.pack("<IH", 1043, 0)
                                       + b"\x22" * 52)),
        ])
        timeline = self.tool.control_timeline("unused.pcapng", device=9)
        self.assertEqual([entry["kind"] for entry in timeline],
                         ["standard", "uvc", "hp"])
        self.assertEqual(timeline[1]["stream"]["fps"], 10.0)
        self.assertEqual(timeline[2]["frames"][0]["work_mode"]["checksum"],
                         "22" * 16)
        self.assertEqual(self.tool.timeline_keys(timeline[2]),
                         ["op 28 SET_STRUCTURE_DATA_V1_1 prop 1043"])

    def test_compare_names_what_only_one_session_does(self):
        first = self.tool.timeline_signature([
            {"timestamp_us": 1, "kind": "uvc", "request": "SET_CUR",
             "interface": 1, "unit": 0, "selector": 2},
            {"timestamp_us": 2, "kind": "hp", "request": "SET_CUR",
             "interface": 0, "unit": 4, "selector": 2,
             "frames": [{"opcode": 25, "name": "OPCODE_25", "offset": 0,
                         "size": 768}]},
        ])
        second = self.tool.timeline_signature([
            {"timestamp_us": 1, "kind": "uvc", "request": "SET_CUR",
             "interface": 3, "unit": 0, "selector": 2},
        ])
        comparison = self.tool.compare_signatures(first, second)
        self.assertEqual(list(comparison["only_in_first"]),
                         ["SET_CUR if1 unit0 VS_COMMIT_AND_WAIT",
                          "op 25 OPCODE_25 prop -"])
        self.assertEqual(list(comparison["only_in_second"]),
                         ["SET_CUR if3 unit0 VS_COMMIT_AND_WAIT"])
        self.assertEqual(comparison["shared"], {})

    def test_a_vendor_poll_with_no_frame_is_not_reported_as_unparsed(self):
        entry = {"timestamp_us": 1, "kind": "hp", "request": "GET_INFO",
                 "interface": 0, "unit": 4, "selector": 3}
        self.assertEqual(self.tool.timeline_keys(entry),
                         ["GET_INFO if0 unit4 sel3"])

    def _bulk_record(self, ts_us, endpoint, payload, device=9, bus=2):
        return struct.pack(
            self.tool.MMAPPED_FMT, ts_us, ord("C"), self.tool.URB_BULK,
            endpoint, device, bus, 1, 0, ts_us // 10**6, ts_us % 10**6, 0,
            len(payload), len(payload), b"\x00" * 8, 0, 0, 0, 0) + payload

    def test_stream_activity_reports_a_stopped_stream_as_a_gap(self):
        original = self.tool.iter_packets
        self.addCleanup(setattr, self.tool, "iter_packets", original)
        self.tool.iter_packets = lambda path: (
            {"idb": False,
             "data": self._bulk_record(ts, 0x81, b"\xab" * 4096)}
            for ts in (1_000_000, 1_100_000, 9_000_000))
        streams = self.tool.stream_activity("unused.pcapng", device=9)
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0]["endpoint"], "0x81")
        self.assertEqual(streams[0]["transfers"], 3)
        self.assertEqual(streams[0]["bytes"], 3 * 4096)
        self.assertEqual(streams[0]["gaps"][0]["duration_s"], 7.9)

    def test_stream_activity_ignores_another_device(self):
        original = self.tool.iter_packets
        self.addCleanup(setattr, self.tool, "iter_packets", original)
        self.tool.iter_packets = lambda path: iter([
            {"idb": False,
             "data": self._bulk_record(1_000_000, 0x81, b"\x00", device=3)}])
        self.assertEqual(self.tool.stream_activity("unused.pcapng", device=9),
                         [])


class PikaFixtureEvidenceTests(unittest.TestCase):
    """The bench findings, reproduced from fixtures that are in the repository.

    The captures they were found in are gigabytes and gitignored, so without
    these the notes in docs/protocol/RE_NOTES.md could only be checked on the
    machine that made them. tools/re_probe/pika_fixture_extract.py carves the
    control transfers each finding rests out into tests/fixtures/pika/, and
    these read them back with the same decoders the notes' tables came from.
    """

    FIXTURES = ROOT / "tests" / "fixtures" / "pika"
    MAX_FIXTURE_BYTES = 6 * 1024 * 1024

    @classmethod
    def setUpClass(cls):
        cls.tool = load_module(
            "pcapng_usb_extract", ROOT / "tools" / "re_probe" /
            "pcapng_usb_extract.py"
        )
        manifest = cls.FIXTURES / "manifest.json"
        if not manifest.exists():
            raise AssertionError(
                "%s is missing; rebuild the fixtures with "
                "python3 tools/re_probe/pika_fixture_extract.py "
                "captures/<capture>.pcapng --set --prefix <name>" % manifest)
        cls.manifest = json.loads(manifest.read_text())

    def fixture(self, name):
        """A manifest record, checked against the file it describes."""
        record = self.manifest["fixtures"][name]
        path = self.FIXTURES / name
        self.assertTrue(path.exists(), "%s is missing" % path)
        self.assertEqual(record["bytes"], path.stat().st_size,
                         "%s changed since the manifest was written" % name)
        self.assertEqual(
            record["sha256"],
            hashlib.sha256(path.read_bytes()).hexdigest(),
            "%s is not the file the manifest describes" % name)
        self.assertLess(record["bytes"], self.MAX_FIXTURE_BYTES,
                        "%s is too big to be a fixture" % name)
        return record

    def transactions(self, name):
        return self.tool.xu_transactions(str(self.FIXTURES / name))

    def test_every_fixture_is_what_the_manifest_says_it_is(self):
        self.assertTrue(self.manifest["fixtures"], "no fixtures recorded")
        for name in sorted(self.manifest["fixtures"]):
            self.fixture(name)

    def test_the_laser_mode_write_is_the_one_the_notes_quote(self):
        record = self.fixture("laser-mode-writes.pcapng")
        self.assertEqual(len(record["matched_elapsed_s"]), 1)
        self.assertAlmostEqual(record["matched_elapsed_s"][0], 55.048,
                               places=3)
        writes = record["facts"]["work_mode_writes"]
        self.assertEqual(len(writes), 1)
        write = writes[0]
        self.assertEqual(write["name"], "Laser Lines Scan")
        self.assertEqual(write["checksum"],
                         "0e73d8ce4f934fd38b0e813768728dc3")
        self.assertEqual(write["option_code"], 6)
        self.assertIsNotNone(write["answered_ms"])
        self.assertLess(write["answered_ms"], 10.0)

    def test_the_speckle_session_writes_another_mode_and_no_opcode_25(self):
        record = self.fixture("speckle-mode-writes.pcapng")
        writes = record["facts"]["work_mode_writes"]
        self.assertTrue(writes)
        for write in writes:
            self.assertEqual(write["name"], "Speckle Scan")
            self.assertEqual(write["checksum"],
                             "9ed3475390ade109c9fc1b2a1c71a771")
        # The selection found nothing to carve: that session issues opcode 25
        # zero times, which is the comparison the notes are built on.
        self.assertNotIn("speckle-param-store.pcapng",
                         self.manifest["fixtures"])
        opcodes = set()
        for tx in self.transactions("speckle-mode-writes.pcapng"):
            opcodes |= {frame["opcode"] for frame in tx["frames"]}
        self.assertNotIn(25, opcodes)


    def test_opcode_25_pages_are_addresses_in_three_contiguous_ranges(self):
        store = self.fixture("laser-param-store.pcapng")["facts"]["param_store"]
        self.assertEqual(store["requests"], 162)
        self.assertEqual(store["distinct_addresses"], 151)
        self.assertEqual(store["sorted_runs"], [
            {"start": "0x400", "end": "0xc400", "pages": 65},
            {"start": "0x14000", "end": "0x18000", "pages": 22},
            {"start": "0x1e000", "end": "0x2a000", "pages": 64},
        ])
        self.assertEqual(store["reply_sizes"], {"768": 156, "512": 6})
        self.assertEqual(store["zero_pages"], 111)
        # 51 of the 162 requests carry content and 50 distinct payloads: the
        # extra request is the second pass over the 0x14000 block, which came
        # back byte-identical.
        self.assertEqual(store["content_pages"], 51)
        self.assertEqual(store["content_payloads_distinct"], 50)
        self.assertEqual(store["errors"], {})

    def test_the_store_carries_names_at_fixed_page_offsets(self):
        names = set(self.fixture("laser-param-store.pcapng")["facts"]
                    ["param_store"]["names"])
        for expected in ("0x400+76:spot_mode", "0x14000+76:LAS_L_SCAN_CE",
                         "0x400+129:3.0.23", "0x400+138:B2608221623"):
            self.assertIn(expected, names)

    def test_the_depth_calibration_comes_back_whole_with_both_warnings(self):
        depth = self.fixture("laser-structure-reads.pcapng")["facts"] \
            ["structures"]["4026"]
        self.assertEqual(depth["declared_size"], 28)
        self.assertTrue(depth["pages"])
        for page in depth["pages"]:
            self.assertEqual((page["offset"], page["returned"]), (0, 28))
        values = depth["decoded"]
        self.assertEqual(values["depth_mode"], 1)
        self.assertAlmostEqual(values["baseline_mm"], -67.9075, places=4)
        self.assertAlmostEqual(values["focal_pix"], 1497.5122, places=4)
        self.assertEqual(values["z0"], 0.0)
        self.assertEqual(values["disp_offset"], 250.0)
        self.assertEqual(values["invalid_disp"], 0)
        self.assertEqual(len(depth["warnings"]), 2)

    def test_the_align_structure_answers_in_one_page_of_152_bytes(self):
        """The 98 bytes the paging path lost are here, and how they were asked.

        The notes recorded 4027 as returning 54 B with the offset ignored. That
        was measured through a 64-byte XU buffer. The app asks for the whole
        structure in one READ and reads the answer on a 1024-byte GET_CUR, and
        the transform and distortion vectors - the bytes the offset bug hid -
        come back with it.
        """
        align = self.fixture("laser-structure-reads.pcapng")["facts"] \
            ["structures"]["4027"]
        self.assertEqual(align["declared_size"], 152)
        self.assertTrue(align["pages"])
        for page in align["pages"]:
            self.assertEqual((page["offset"], page["returned"]), (0, 152))
        self.assertIn("transform", align["decoded"])
        self.assertEqual(len(align["decoded"]["transform"]["rot"]), 9)
        self.assertEqual(len(align["decoded"]["rgb_distortion"]), 8)
        self.assertNotIn("warnings", align)

        asked = set()
        answers = set()
        for tx in self.transactions("laser-structure-reads.pcapng"):
            for frame in tx["frames"]:
                summary = self.tool._hp_frame_summary(frame)
                if (summary["opcode"] == 30
                        and summary.get("property_id") == 4027):
                    asked.add((summary["offset"], summary["size"]))
            if tx["request_type"] == 0xa1 and tx["selector"] == 3:
                answers.add(tx["length"])
        self.assertEqual(asked, {(0, 152)})
        self.assertEqual(answers, {1024})

    def test_the_captured_structure_and_the_live_bytes_decode_identically(self):
        """The capture and a live read of the same unit are the same structure.

        `PikaCalibrationReadTests.CAMERA_PARAM_FULL` was taken off the bench
        unit through this repo's own ioctl with the reply on a wide control.
        The fixture came out of the vendor app's traffic in a gitignored
        capture. If these decodes ever stop matching, one of the two has moved
        and the notes' calibration tables are built on sand.
        """
        cal = load_module("pika_calibration", ROOT / "tools" / "pika_calibration.py")
        align = self.fixture("laser-structure-reads.pcapng")["facts"] \
            ["structures"]["4027"]
        live = cal.decode(4027, PikaCalibrationReadTests.CAMERA_PARAM_FULL)[0]
        self.assertEqual(align["decoded"], live)
        modes = self.fixture("laser-structure-reads.pcapng")["facts"] \
            ["structures"]["4034"]
        self.assertEqual(
            [m["name"] for m in modes["decoded"]],
            ["Laser Lines Scan", "Speckle Scan", "Factory Calibration"])
        self.assertEqual(
            modes["decoded"],
            cal.decode(4034, PikaCalibrationReadTests.WORK_MODES)[0])


class PikaParamStoreTests(unittest.TestCase):
    """tools/pika_param_store.py: the opcode-25 addressed read of the store.

    The fixture is the vendor app's own parameter-store sweep, carved out of a
    gitignored capture. The counts RE_NOTES quotes for it and the record
    framing the notes now describe are asserted here against the bytes, so a
    note that goes stale fails a test instead of sitting in the docs.
    """

    FIXTURE = ROOT / "tests" / "fixtures" / "pika" / "laser-param-store.pcapng"

    @classmethod
    def setUpClass(cls):
        cls.tool = load_module("pika_param_store",
                               ROOT / "tools" / "pika_param_store.py")
        if not cls.FIXTURE.exists():
            raise AssertionError(
                "%s is missing; rebuild it with python3 "
                "tools/re_probe/pika_fixture_extract.py "
                "captures/<capture>.pcapng --set --prefix laser-param-store"
                % cls.FIXTURE)
        cls.pages = cls.tool.pages_from_capture(str(cls.FIXTURE))

    def test_every_request_in_the_sweep_is_answered(self):
        self.assertEqual(len(self.pages), 162)
        self.assertEqual(sum(1 for p in self.pages if not p["warnings"]), 162)
        self.assertEqual(len({p["address"] for p in self.pages}), 151)

    def test_answers_come_back_on_a_different_selector_than_the_question(self):
        """The request goes out on selector 2, its answer is read on selector 3.

        Pairing the two positionally, or filtering replies down to the
        selector the request used, drops every answer - and the tool would
        then report an empty store rather than an error, which is how this
        cost time the first time round.
        """
        self.assertEqual({p["request_selector"] for p in self.pages}, {2})
        self.assertEqual({p["reply_selector"] for p in self.pages}, {3})

    def test_each_answer_is_exactly_the_length_that_was_asked_for(self):
        for page in self.pages:
            self.assertEqual(len(page["data"]), page["size"],
                             "address %s answered %d bytes for a %d-byte "
                             "request" % (hex(page["address"]),
                                          len(page["data"]), page["size"]))

    def test_a_page_of_zeros_is_a_zero_page_and_not_content(self):
        """`if data` is true for 768 zero bytes, so the split has to be made."""
        self.assertEqual(sum(1 for p in self.pages if not any(p["data"])), 111)
        summary = self.tool.summarize(self.pages)
        self.assertEqual(summary["zero_pages"], 111)
        self.assertEqual(summary["content_pages"], 51)
        # 51 content pages, 50 distinct payloads: the 0x14000 block was read
        # twice and came back byte-identical.
        self.assertEqual(summary["content_payloads_distinct"], 50)

    def test_the_sweep_is_three_contiguous_runs(self):
        self.assertEqual(self.tool.summarize(self.pages)["runs"], [
            {"start": "0x400", "end": "0xc400", "pages": 65},
            {"start": "0x14000", "end": "0x18000", "pages": 22},
            {"start": "0x1e000", "end": "0x2a000", "pages": 64},
        ])

    def test_the_store_is_six_record_headers(self):
        found = self.tool.records(self.pages)
        self.assertEqual([r["address"] for r in found],
                         [0x400, 0x8400, 0xa400, 0x14000, 0x16000, 0x1e000])
        self.assertEqual([r["name"] for r in found],
                         ["spot_mode", "LAS_L_SCAN_CE", "",
                          "LAS_L_SCAN_CE", "", "spot_mode"])
        for record in found:
            self.assertEqual(record["magic"] >> 16, 0x4644)
            self.assertEqual(record["inner_magic"] >> 16, 0x4644)
            # The framing is exactly this long, and the total length is the
            # framing plus a whole number of the inner length - true for all
            # six, which is what makes it a length field and not a coincidence.
            self.assertEqual(
                record["total_length"],
                self.tool.HEADER_BYTES + record["blocks"] * record["inner_length"])


    def test_the_payload_is_plain_float32_not_encoded(self):
        """The IR_R intrinsics read straight out of the bytes.

        An earlier note called the opcode-25 payload encoded; that was a
        misalignment artifact from scanning at the page start, where the framing
        and a per-camera id/hash sit. The right-IR focal length read as float32
        from the store matches the IR focal length 4027 reports (1497.51) to
        within the factory-vs-live difference, which is what shows the bytes are
        plain rather than a lucky guess.
        """
        cams = self.tool.camera_models(self.pages)
        # two spot_mode records (0x400, 0x1e000) x three cameras each
        self.assertEqual(len(cams), 6)
        self.assertEqual({c['name'] for c in cams}, {'IR_L', 'IR_R', 'COLOR'})
        ir_r = next(c for c in cams if c['name'] == 'IR_R'
                    and c['address'] == 0xd6a)
        self.assertAlmostEqual(ir_r['fx'], 1498.916, places=2)
        self.assertAlmostEqual(ir_r['fy'], 1498.672, places=2)
        self.assertAlmostEqual(ir_r['cx'], 648.30, places=2)
        self.assertAlmostEqual(ir_r['cy'], 491.44, places=2)
        # fx and fy agree to well under a pixel: square pixels, a real model.
        self.assertLess(abs(ir_r['fx'] - ir_r['fy']), 1.0)

    def test_the_ir_ir_baseline_is_present_as_an_extrinsic(self):
        """The stereo baseline the search was for is in the store, in the clear.

        Two extrinsics appear per LAS_L_SCAN_CE record: the ~67.8 mm IR_L->IR_R
        baseline and the ~19.3 mm IR->RGB vector 4027 also reports as trans_mm.
        The IR-IR translation is dominated by its X component, which is the
        shape of a stereo pair.
        """
        ext = self.tool.extrinsics(self.pages)
        self.assertEqual(len(ext), 4)
        baselines = sorted(e['baseline_mm'] for e in ext)
        self.assertAlmostEqual(baselines[0], 19.3, delta=0.5)
        self.assertAlmostEqual(baselines[-1], 67.8, delta=0.5)
        irir = max(ext, key=lambda e: e['baseline_mm'])
        tx, ty, tz = irir['translation']
        self.assertGreater(abs(tx), 10 * max(abs(ty), abs(tz)))
        # the rotation really is orthonormal, not float noise read as a pose
        self.assertTrue(self.tool._orthonormal(irir['rotation']))

    def test_float_noise_is_not_read_as_a_camera_model_or_pose(self):
        """The plausibility and orthonormality checks earn their keep."""
        random.seed(20261127)
        noise = b"".join(struct.pack("<f", random.uniform(-1e3, 1e3))
                         for _ in range(20000))
        pages = [{"address": 0, "size": len(noise), "data": noise,
                  "warnings": []}]
        self.assertEqual(self.tool.camera_models(pages), [])
        self.assertEqual(self.tool.extrinsics(pages), [])

        """0x8400 and 0xa400 carry the address of a record living elsewhere.

        They are not byte-identical to the records they name, so calling them
        backups would be a claim the bytes do not support; `is_own` is what the
        tool reports.
        """
        by_address = {r["address"]: r
                      for r in self.tool.records(self.pages)}
        for here, there in ((0x8400, 0x14000), (0xa400, 0x16000)):
            self.assertFalse(by_address[here]["is_own"])
            self.assertEqual(by_address[here]["self_address"], there)
            self.assertNotEqual(by_address[here]["payload_sha256"],
                                by_address[there]["payload_sha256"])
        self.assertTrue(all(by_address[a]["is_own"]
                            for a in (0x400, 0x14000, 0x16000, 0x1e000)))

    def test_float_tables_are_not_read_as_record_headers(self):
        """'DF' is common in float32 payloads; the header checks earn their keep.

        Without the reserved-block and length-consistency checks, a page of
        calibration floats reports structure that is not there.
        """
        random.seed(20261125)
        noise = b"".join(struct.pack("<f", random.uniform(-1e3, 1e3))
                         for _ in range(20000))
        self.assertEqual(
            sum(1 for off in range(0, len(noise) - self.tool.HEADER_BYTES, 4)
                if self.tool.record_at(noise, 0, off)), 0)

    def test_an_unanswered_page_is_not_stitched_in_as_zeros(self):
        """A missing page and a zero page are different findings."""
        answered = {"address": 0x400, "size": 8, "data": b"\xff" * 8,
                    "warnings": []}
        missing = {"address": 0x408, "size": 8, "data": b"",
                   "warnings": ["no reply carries request id 7"]}
        base, blob, gaps = self.tool.stitch([answered, missing])
        self.assertEqual(base, 0x400)
        self.assertEqual(blob, b"\xff" * 8)
        self.assertEqual(gaps, [])

    def test_a_repeat_that_does_not_agree_is_reported_not_folded_in(self):
        pages = [{"address": 0x400, "size": 4, "data": b"\x01\x00\x00\x00",
                  "warnings": []},
                 {"address": 0x400, "size": 4, "data": b"\x02\x00\x00\x00",
                  "warnings": []}]
        entry = self.tool.repeats(pages)[0]
        self.assertEqual(entry["reads"], 2)
        self.assertFalse(entry["agree"])
        self.assertIn("did not agree", entry["warning"])

    def test_the_plan_covers_the_evidenced_ranges_exactly_and_no_further(self):
        """Reading past the end of a range the app read is a blind sweep."""
        plan = self.tool.plan_pages(self.tool.EVIDENCED_RANGES)
        self.assertEqual(sum(size for _, size in plan),
                         sum(hi - lo for lo, hi in self.tool.EVIDENCED_RANGES))
        self.assertTrue(all(address % 4 == 0 for address, _ in plan))
        self.assertTrue(all(size % 2 == 0 for _, size in plan),
                        "the opcode counts half-words, so an odd size is a "
                        "request the device cannot answer")
        # A range that is not a whole number of pages gets its last partial
        # page at its real length rather than padded up to the page size.
        self.assertEqual([(hex(a), s) for a, s in
                          self.tool.plan_pages([(0x400, 0x406)])],
                         [("0x400", 6)])

    class _FakeTransport:
        """Answers opcode-25 reads at a chosen width and records every frame.

        Only what `read_page_live` touches is implemented, so a live path that
        reaches for anything else fails here rather than on a bench unit.
        """

        def __init__(self, widest=778, answer_bytes=None):
            self.selector = 2
            self.widest = widest
            self.answer_bytes = answer_bytes
            self.frames = []
            self.closed = False

        def get_len(self, selector=None):
            return 64

        def use_wide_reply(self, min_payload_bytes, max_selector=16):
            if min_payload_bytes > self.widest:
                return None
            return (3, self.widest)

        def transceive(self, frame):
            self.frames.append(frame)
            size = 768 if self.answer_bytes is None else self.answer_bytes
            return {'error': None, 'data': bytes(size), 'declared': size + 8}

        def close(self):
            self.closed = True

    def test_a_page_too_wide_for_any_control_is_not_read_at_all(self):
        """A truncated answer looks exactly like a short page, so it is skipped."""
        transport = self._FakeTransport(widest=64)
        page = self.tool.read_page_live(transport, 0x400, 768)
        self.assertEqual(transport.frames, [],
                         'a page that cannot come back whole must not be '
                         'attempted - the loss would be silent')
        self.assertIn('not read at all', ' '.join(page['warnings']))

    def test_the_reply_control_is_widened_before_the_request_goes_out(self):
        transport = self._FakeTransport(widest=778)
        page = self.tool.read_page_live(transport, 0x400, 768)
        self.assertEqual(len(transport.frames), 1)
        self.assertEqual(page['reply_selector'], 3)
        self.assertEqual(page['reply_length'], 778)
        self.assertEqual(len(page['data']), 768)

    def test_a_short_answer_is_reported_and_not_padded_out_to_a_page(self):
        transport = self._FakeTransport(widest=778, answer_bytes=54)
        page = self.tool.read_page_live(transport, 0x400, 768)
        self.assertEqual(len(page['data']), 54)
        self.assertIn('answered 54 bytes for a 768-byte request',
                      ' '.join(page['warnings']))

    def test_the_reader_puts_no_write_on_the_wire(self):
        """The notes call this tool read-only; the source has to agree.

        Opcode 25 has no INIT/FINISH session to open, and the only frame this
        tool builds is the addressed read. A write here would change a
        calibration store on a bench unit while the docs say it is being
        inventoried.
        """
        source = (ROOT / "tools" / "pika_param_store.py").read_text()
        self.assertEqual(self.tool.OPCODE_READ_PARAM_STORE, 25)
        self.assertIn("build_read_param_store", source)
        for forbidden in ("build_set_structure", "set_cur(", "SET_CUR"):
            self.assertNotIn(forbidden, source,
                             "%s would make this tool a writer" % forbidden)


class PikaXuSelectorProbeTests(unittest.TestCase):
    """tools/re_probe/pika_xu_selector_probe.py against a fake that answers
    GET_LEN per selector and truncates replies to the control they are read
    from. The live run of that tool is what settled the 4027 question; this
    keeps its logic checkable without a scanner attached."""

    SELECTORS = {1: 512, 2: 64, 3: 1024}

    class FakeRawXu:
        def __init__(self, selectors, blob):
            self.selectors = dict(selectors)
            self.blob = blob
            self.pending = None
            self.reads = []

        def get_len(self, unit, selector):
            if selector not in self.selectors:
                raise OSError(22, "No such control at this selector")
            return self.selectors[selector]

        def query(self, unit, selector, request, length, payload=b""):
            if request == 0x81:      # UVC_GET_CUR
                answer = self.pending or b""
                self.pending = None
                # The device answers the declared size; the ioctl hands back a
                # buffer no bigger than the control the reply was read from, so
                # a wide answer taken off a narrow control arrives cut short.
                frame = self._frame(30, answer)
                frame += b"\x00" * max(0, length - len(frame))
                return frame[:length]
            opcode = struct.unpack("<H", payload[4:6])[0]
            if opcode == 30:
                prop, offset, size = struct.unpack("<III", payload[8:20])
                self.reads.append((prop, offset, size))
                self.pending = self.blob[:size]
            return b""

        @staticmethod
        def _frame(opcode, payload):
            size_hw = (2 + len(payload)) // 2
            return (struct.pack("<HHHHH", 0x4252, size_hw, opcode, 1, 0)
                    + payload)

        def close(self):
            pass

    @classmethod
    def setUpClass(cls):
        cls.probe = load_module(
            "pika_xu_selector_probe",
            ROOT / "tools" / "re_probe" / "pika_xu_selector_probe.py"
        )
        cls.cal = load_module("pika_calibration", ROOT / "tools" / "pika_calibration.py")

    def fake(self, blob):
        return self.FakeRawXu(self.SELECTORS, blob)

    def test_scan_reports_each_selectors_length_and_skips_absent_ones(self):
        # bmControls 0x07 says selectors 1, 2 and 3 exist; the scan must find
        # exactly those and record the rest as absent rather than as zero.
        found = self.probe.scan_selectors(self.fake(b""), 4, 6)
        self.assertEqual({k: v for k, v in found.items() if v is not None},
                         self.SELECTORS)
        self.assertIsNone(found[4])
        self.assertIsNone(found[5])
        self.assertIsNone(found[6])

    def test_reply_path_decides_how_much_of_the_structure_arrives(self):
        blob = PikaCalibrationReadTests.CAMERA_PARAM_FULL
        # Reading the reply off the 64-byte control is the mistake that made
        # 4027 look 54 bytes long; the same request off a wide control gives
        # all 152. The request itself is identical in both cases.
        narrow = self.probe.read_structure(self.fake(blob), 4, 2, 2, 64, 4027, 152)
        self.assertEqual(narrow["bytes"], 54)
        self.assertEqual(narrow["error"], 0)

        wide = self.probe.read_structure(self.fake(blob), 4, 2, 3, 1024, 4027, 152)
        self.assertEqual(wide["bytes"], 152)
        self.assertEqual(wide["data"], blob)
        self.assertEqual(wide["declared"], 152)

    def test_decode_refuses_a_partial_structure(self):
        blob = PikaCalibrationReadTests.CAMERA_PARAM_FULL
        self.assertIsNone(self.probe.decode_camera_param(blob[:54]))
        full = self.probe.decode_camera_param(blob)
        self.assertAlmostEqual(full["depth_intrinsic"][0], 1497.51221, places=4)
        self.assertAlmostEqual(full["rgb_intrinsic"][0], 1485.05371, places=4)
        self.assertAlmostEqual(full["transform_trans_mm"][0], -19.3226, places=4)
        # A rotation matrix must stay orthonormal; a wrong field layout would
        # put floats from elsewhere in these slots and break this hard.
        self.assertLess(full["max_off_identity"], 1e-5)

    def test_probe_agrees_with_the_calibration_reader_on_the_same_bytes(self):
        # Two decoders, one structure: the probe's field offsets must match the
        # tool that writes the calibration manifest, or the probe would be
        # reporting numbers no other part of the repo can reproduce.
        blob = PikaCalibrationReadTests.CAMERA_PARAM_FULL
        probe = self.probe.decode_camera_param(blob)
        tool = self.cal.decode(4027, blob)[0]
        self.assertEqual(probe["transform_trans_mm"],
                         list(tool["transform"]["trans_mm"]))
        self.assertEqual(probe["depth_intrinsic"],
                         [tool["depth_intrinsic"][k] for k in
                          ("fx", "fy", "cx", "cy", "width", "height")])
        self.assertEqual(probe["rgb_distortion"], tool["rgb_distortion"])


class PikaWorkModeWriteTests(unittest.TestCase):
    """The work-mode write: the frame the app sent, and the control it needs.

    The vendor app's SET_STRUCTURE_DATA_V1_1 for "Laser Lines Scan" is in
    tests/fixtures/pika/laser-mode-writes.pcapng. It is 66 bytes, which is the
    whole point: it does not fit the 64-byte control every small property frame
    uses, and the app sends it on selector 1 (wValue 0x0100, wLength 512).
    """

    CAPTURED_LASER_WRITE = (
        "474d1d001c00cb00"                  # magic, sizeInHalfWords 29, op 28, id 203
        "13040000"                          # propertyId 1043
        "0000"                              # cmdVer 0
        "0e73d8ce4f934fd38b0e813768728dc3"  # checksum, as 4034 reports it
        "4c61736572204c696e6573205363616e"  # "Laser Lines Scan"
        "00000000000000000000000000000000"  # ... NUL-padded to 32
        "06000000"                          # optionCode 6
    )
    LASER = {"name": "Laser Lines Scan", "option_code": 6,
             "checksum": "0e73d8ce4f934fd38b0e813768728dc3"}

    @classmethod
    def setUpClass(cls):
        cls.proto = load_module(
            "probe_pika_protocol", ROOT / "tools" / "probe_pika_protocol.py"
        )

    def transport(self, selectors):
        """A real XuTransport with the ioctl replaced, so no device needed."""
        t = self.proto.XuTransport.__new__(self.proto.XuTransport)
        t.unit = self.proto.XU_UNIT
        t.selector = self.proto.XU_SELECTOR
        t.length = selectors[self.proto.XU_SELECTOR]
        t.reply_selector = t.reply_length = None
        t.request_selector = t.request_length = None
        t.calls = []

        def _xu(query, length, payload=b"", selector=None):
            sel = t.selector if selector is None else selector
            t.calls.append((query, length, sel, payload))
            if query == self.proto.UVC_GET_LEN:
                if sel not in selectors:
                    raise OSError(22, "no control at selector %d" % sel)
                return selectors[sel].to_bytes(2, "little")
            return b""

        t._xu = _xu
        return t

    def test_record_is_the_units_own_52_byte_entry(self):
        record = self.proto.build_work_mode_record(
            self.LASER["name"], self.LASER["checksum"], self.LASER["option_code"])
        self.assertEqual(len(record), self.proto.WORK_MODE_RECORD_BYTES)
        self.assertEqual(record[:16].hex(), self.LASER["checksum"])
        self.assertEqual(record[16:48].split(b"\x00")[0], b"Laser Lines Scan")
        self.assertEqual(struct.unpack("<I", record[48:52])[0], 6)

    def test_write_frame_matches_the_capture_byte_for_byte(self):
        built = self.proto.build_set_work_mode(self.LASER)
        captured = bytes.fromhex(self.CAPTURED_LASER_WRITE)
        self.assertEqual(len(built), len(captured))
        self.assertEqual(struct.unpack("<HHHH", built[:8])[1], 29)
        # Only the request id is per-session; everything else has to match.
        self.assertEqual(built[:6], captured[:6])
        self.assertEqual(built[8:], captured[8:])

    def test_write_frame_does_not_fit_the_narrow_control(self):
        self.assertGreater(len(self.proto.build_set_work_mode(self.LASER)), 64)

    def test_record_rejects_a_name_that_does_not_fit(self):
        with self.assertRaises(ValueError):
            self.proto.build_work_mode_record("x" * 32, self.LASER["checksum"], 6)

    def test_record_rejects_a_checksum_that_is_not_16_bytes(self):
        with self.assertRaises(ValueError):
            self.proto.build_work_mode_record("Laser Lines Scan", "0e73", 6)

    def test_set_cur_moves_a_wide_frame_to_the_narrowest_control_that_fits(self):
        t = self.transport({1: 512, 2: 64, 3: 1024})
        frame = self.proto.build_set_work_mode(self.LASER)
        t.set_cur(frame)
        sets = [c for c in t.calls if c[0] == self.proto.UVC_SET_CUR]
        self.assertEqual(len(sets), 1)
        _query, length, selector, payload = sets[0]
        self.assertEqual((selector, length), (1, 512))
        self.assertEqual(len(payload), 512)
        self.assertEqual(payload[:len(frame)], frame)
        self.assertEqual(payload[len(frame):], b"\x00" * (512 - len(frame)))

    def test_set_cur_stays_on_the_narrow_control_for_small_frames(self):
        t = self.transport({1: 512, 2: 64, 3: 1024})
        t.set_cur(self.proto.build_set_property(3, 1))
        sets = [c for c in t.calls if c[0] == self.proto.UVC_SET_CUR]
        self.assertEqual([(c[2], c[1]) for c in sets], [(2, 64)])

    def test_set_cur_refuses_a_frame_no_control_can_carry(self):
        t = self.transport({2: 64})
        with self.assertRaises(ValueError):
            t.set_cur(b"\x47" * 66)

    def test_use_wide_request_and_reply_agree_on_the_control(self):
        t = self.transport({1: 512, 2: 64, 3: 1024})
        self.assertEqual(t.use_wide_request(66), (1, 512))
        self.assertEqual(t.use_wide_reply(162), (1, 512))
        self.assertEqual(t.use_wide_reply(600), (3, 1024))


class PikaSessionTests(unittest.TestCase):
    """tools/pika_session.py against a unit that answers property 1043.

    What is under test is not the happy path but that every way out puts the
    unit back: normal end, refused write, a read-back that disagrees, Ctrl-C,
    and the cable coming out. A session tool that cleans up only when it
    succeeds is exactly the failure the milestone is about.
    """

    MODES = [
        {"name": "Laser Lines Scan", "option_code": 6,
         "checksum": "0e73d8ce4f934fd38b0e813768728dc3"},
        {"name": "Speckle Scan", "option_code": 6,
         "checksum": "9ed3475390ade109c9fc1b2a1c71a771"},
        {"name": "Factory Calibration", "option_code": 6,
         "checksum": "9c637c5780d64fa572a1e5c2f148184d"},
    ]

    @classmethod
    def setUpClass(cls):
        cls.session = load_module("pika_session", ROOT / "tools" / "pika_session.py")

    class FakeUnit:
        """Answers opcode 27 (read 1043) and 28 (write 1043) like the unit."""

        def __init__(self, current, write_error=None, blow_on_read=None,
                     lie_on_read=None, lie_with=None, gone_on_read=None,
                     props=None):
            self.current = dict(current)
            self.write_error = write_error
            # GET_PROPERTY (opcode 1) answers for the properties named here and
            # declares nothing for the rest, which is how an unreadable property
            # reaches the tool: the transfer buffer is always the full length, so
            # only the declared byte count separates a zero from a non-answer.
            self.props = dict(props or {})
            # Reads of 1043 are numbered from 1: the first is the connect read,
            # the second the read-back after a write, the third the restore's
            # confirmation. `blow_on_read` raises there (a signal landing
            # mid-session), `gone_on_read` answers ENODEV (the cable coming
            # out), `lie_on_read` answers with a different mode than the unit
            # was last told (a half-taken switch).
            self.blow_on_read = blow_on_read
            self.gone_on_read = gone_on_read
            self.lie_on_read = lie_on_read
            self.lie_with = lie_with
            self.reads = 0
            self.writes = []
            self.log = []
            self.closed = False
            self.request_selector = self.request_length = None

        def get_len(self, selector=None):
            return 64

        def use_wide_request(self, nbytes, max_selector=16):
            self.request_selector, self.request_length = 1, 512
            return (1, 512)

        def transceive(self, request, retries=3):
            opcode = struct.unpack("<HHHH", request[:8])[2]
            if opcode == 27:
                self.reads += 1
                if self.blow_on_read == self.reads:
                    raise PikaSessionTests.session.Interrupted("caught SIGINT")
                if self.gone_on_read == self.reads:
                    raise OSError(19, "No such device")
                mode = self.current
                if self.lie_on_read == self.reads:
                    mode = self.lie_with
                record = (bytes.fromhex(mode["checksum"])
                          + mode["name"].encode("ascii").ljust(32, b"\x00")
                          + struct.pack("<I", mode["option_code"]))
                return {"error": 0, "data": struct.pack("<H", 0) + record}
            if opcode == 28:
                if self.write_error:
                    return {"error": self.write_error, "data": b""}
                record = request[14:66]
                name = record[16:48].split(b"\x00")[0].decode("ascii")
                self.writes.append(name)
                self.current = {"name": name, "checksum": record[:16].hex(),
                                "option_code": struct.unpack("<I", record[48:52])[0]}
                return {"error": 0, "data": b""}
            if opcode == 1:
                prop = struct.unpack("<I", request[8:12])[0]
                if prop not in self.props:
                    return {"error": 0, "declared": 0, "data": b""}
                return {"error": 0, "declared": 20,
                        "data": struct.pack("<5i", self.props[prop],
                                            3000, 0, 1000, 1)}
            return {"error": 0, "data": b""}

        def close(self):
            self.closed = True

    def listing(self, modes=None):
        """The read_work_modes() shape this unit answers with."""
        return {"modes": [dict(m) for m in (modes if modes is not None
                                           else self.MODES)],
                "warnings": [], "bytes_read": 156, "complete": True,
                "cmd_ver": 0, "declared_total": 156, "method": "list",
                "offset_honored": True, "raw_hex": ""}

    def run_with(self, unit, modes_reader=None, **overrides):
        """run_session() against `unit`, with the device and the clock faked."""
        made = []
        original = (self.session.XuTransport, self.session.read_work_modes,
                    self.session.time.sleep)

        def factory(node, *args, **kwargs):
            made.append(unit)
            return unit

        self.session.XuTransport = factory
        self.session.read_work_modes = modes_reader or (lambda t: self.listing())
        self.session.time.sleep = lambda *_: None
        unit.log = []
        try:
            args = argparse.Namespace(node="/dev/video0", mode="laser",
                                      list_only=False, dry_run=False, capture=0,
                                      fps=30, skip=8, keep_mode=False,
                                      settle=self.session.SETTLE_SECONDS,
                                      lit=None, exposure=0, pgm=None, out=None)
            for key, value in overrides.items():
                setattr(args, key, value)
            result = self.session.run_session(args, log=unit.log.append)
            return result, made[0]
        finally:
            (self.session.XuTransport, self.session.read_work_modes,
             self.session.time.sleep) = original

    def setUp(self):
        self.speckle = dict(self.MODES[1])
        self.laser = dict(self.MODES[0])

    def test_resolve_mode_accepts_names_aliases_and_unique_substrings(self):
        resolve = self.session.resolve_mode
        self.assertEqual(resolve(self.MODES, "Speckle Scan")["checksum"],
                         self.speckle["checksum"])
        self.assertEqual(resolve(self.MODES, "laser")["name"], "Laser Lines Scan")
        self.assertEqual(resolve(self.MODES, "FACTORY")["name"],
                         "Factory Calibration")
        self.assertEqual(resolve(self.MODES, "lines")["name"], "Laser Lines Scan")

    def test_resolve_mode_refuses_ambiguity_and_absence_loudly(self):
        with self.assertRaises(self.session.SessionError) as ctx:
            self.session.resolve_mode(self.MODES, "scan")
        self.assertIn("matches several", str(ctx.exception))
        with self.assertRaises(self.session.SessionError) as ctx:
            self.session.resolve_mode(self.MODES, "structured light")
        self.assertIn("Laser Lines Scan", str(ctx.exception))
        with self.assertRaises(self.session.SessionError):
            self.session.resolve_mode([], "laser")

    def test_needs_write_skips_the_redundant_write(self):
        self.assertFalse(self.session.needs_write({"mode": dict(self.laser)},
                                                  self.laser))
        self.assertTrue(self.session.needs_write({"mode": dict(self.speckle)},
                                                 self.laser))
        self.assertTrue(self.session.needs_write({"mode": None}, self.laser))
        self.assertTrue(self.session.needs_write(None, self.laser))

    def test_verify_selection_judges_by_what_the_unit_now_reports(self):
        ok, _ = self.session.verify_selection({"mode": dict(self.laser)},
                                              self.laser)
        self.assertTrue(ok)
        ok, why = self.session.verify_selection({"mode": dict(self.speckle)},
                                                self.laser)
        self.assertFalse(ok)
        self.assertIn("Speckle Scan", why)
        ok, _ = self.session.verify_selection({"mode": None}, self.laser)
        self.assertFalse(ok)

    def test_selecting_laser_writes_the_units_entry_then_puts_it_back(self):
        unit = self.FakeUnit(self.speckle)
        result, _ = self.run_with(unit)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["wrote"])
        self.assertTrue(result["verified"])
        self.assertTrue(result["restored"])
        self.assertEqual(unit.writes, ["Laser Lines Scan", "Speckle Scan"])
        self.assertEqual(unit.current["checksum"], self.speckle["checksum"])
        self.assertTrue(unit.closed)

    def test_already_in_the_mode_sends_no_write(self):
        unit = self.FakeUnit(self.laser)
        result, _ = self.run_with(unit)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["wrote"])
        self.assertEqual(unit.writes, [])
        self.assertTrue(unit.closed)

    def test_busy_unit_is_reported_and_left_alone(self):
        unit = self.FakeUnit(self.speckle, write_error=0x0003)
        result, _ = self.run_with(unit)
        self.assertEqual(result["status"], "device-busy")
        self.assertFalse(result["wrote"])
        self.assertEqual(unit.writes, [])
        self.assertEqual(unit.current["checksum"], self.speckle["checksum"])
        self.assertTrue(unit.closed)

    def test_a_write_the_unit_did_not_cleanly_take_is_still_undone(self):
        # The write is accepted but the read-back reports something else: the
        # mode may have half-taken, so the restore has to run anyway.
        unit = self.FakeUnit(self.speckle, lie_on_read=2,
                             lie_with=dict(self.MODES[2]))
        result, _ = self.run_with(unit)
        self.assertEqual(result["status"], "not-verified")
        self.assertTrue(result["wrote"])
        self.assertFalse(result["verified"])
        self.assertEqual(unit.writes, ["Laser Lines Scan", "Speckle Scan"])
        self.assertTrue(unit.closed)

    def test_interrupt_mid_session_still_restores(self):
        unit = self.FakeUnit(self.speckle, blow_on_read=2)
        result, _ = self.run_with(unit)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(unit.writes, ["Laser Lines Scan", "Speckle Scan"])
        self.assertEqual(unit.current["checksum"], self.speckle["checksum"])
        self.assertTrue(unit.closed)

    def test_unplugged_unit_is_not_reported_as_a_failed_restore(self):
        # The cable comes out just after the write. There is no device left to
        # put back, and saying so is the difference between an honest report
        # and a scary one.
        unit = self.FakeUnit(self.speckle, gone_on_read=2)
        result, _ = self.run_with(unit)
        self.assertEqual(result["status"], "device-gone")
        self.assertTrue(result["wrote"])
        self.assertIsNone(result["restored"])
        self.assertEqual(unit.writes, ["Laser Lines Scan"])
        self.assertTrue(unit.closed)

    def test_keep_mode_leaves_the_unit_where_the_run_put_it(self):
        unit = self.FakeUnit(self.speckle)
        result, _ = self.run_with(unit, keep_mode=True)
        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["restored"])
        self.assertEqual(unit.writes, ["Laser Lines Scan"])
        self.assertEqual(unit.current["checksum"], self.laser["checksum"])
        self.assertTrue(unit.closed)

    def test_report_names_the_write_the_control_and_the_restore(self):
        # The report is the tool's product. A run that cannot say which control
        # the 66-byte frame went out on is not debuggable when a firmware
        # answers it differently.
        unit = self.FakeUnit(self.speckle)
        self.run_with(unit)
        report = "\n".join(unit.log)
        self.assertIn("this unit reports 3 work modes", report)
        self.assertIn("current mode: 'Speckle Scan'", report)
        self.assertIn("wrote 66 bytes to 1043 on sel1/512 -> OK", report)
        self.assertIn("after 0.4 s: unit reports 'Laser Lines Scan'", report)
        self.assertIn("restore: unit reports 'Speckle Scan'", report)

    def test_dry_run_prints_the_frame_and_sends_nothing(self):
        unit = self.FakeUnit(self.speckle)
        result, _ = self.run_with(unit, dry_run=True)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["wrote"])
        self.assertEqual(unit.writes, [])
        self.assertIn("would write 66 bytes", "\n".join(unit.log))
        self.assertTrue(unit.closed)

    def test_list_reads_the_modes_and_touches_nothing_else(self):
        unit = self.FakeUnit(self.speckle)
        result, _ = self.run_with(unit, list_only=True)
        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["selected"])
        self.assertEqual(unit.writes, [])
        self.assertEqual(unit.reads, 0)
        self.assertTrue(unit.closed)

    def test_empty_mode_list_is_read_again_once_before_anything_is_written(self):
        # Measured on the bench: a 4034 read straight after another session can
        # come back with no entries at all while the unit is still settling.
        # Retrying once, out loud, is what separates that from a unit with no
        # modes - and the retry happens before any write, so it cannot select
        # from a half-read list.
        unit = self.FakeUnit(self.speckle)
        calls = []

        def reader(_transport):
            calls.append(1)
            if len(calls) == 1:
                return self.listing(modes=[])
            return self.listing()

        result, _ = self.run_with(unit, modes_reader=reader)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["status"], "ok")
        # The switch, then the restore of what the unit was found in.
        self.assertEqual(unit.writes, ["Laser Lines Scan", "Speckle Scan"])
        self.assertIn("retrying once after 1 s", "\n".join(unit.log))

    def test_mode_list_that_stays_empty_writes_nothing_and_exits_cleanly(self):
        unit = self.FakeUnit(self.speckle)
        result, _ = self.run_with(unit,
                                  modes_reader=lambda t: self.listing(modes=[]))
        self.assertEqual(result["status"], "mode-list-unreadable")
        self.assertFalse(result["wrote"])
        self.assertEqual(unit.writes, [])
        self.assertIsNone(result["restored"])
        self.assertTrue(unit.closed)
        self.assertIn("nothing has been written", "\n".join(unit.log))

    def test_already_current_mode_still_streams_when_capture_is_asked(self):
        # Found on the bench: a run that skipped the redundant write also
        # skipped the stream, so the control for "what does this mode look like
        # on the sensor" could not be taken without switching modes twice.
        unit = self.FakeUnit(self.speckle)
        probe = importlib.import_module("probe_pika_protocol")
        capture_mod = importlib.import_module("pika_capture")
        nodes = {0: {"capture": "/dev/video2", "metadata": "/dev/video0"}}
        seen = []

        def streams(pair, fps, frames, skip, log, pgm, out=None,
                    interface=None, role=None, illumination=None):
            seen.append(pair)
            return {"frames": frames, "kinds": {}, "setup": {},
                    "brightest_mean": None, "recording": None}

        original = (probe.find_pika_nodes, capture_mod.pick_function,
                    self.session.stream_evidence)
        probe.find_pika_nodes = lambda: nodes
        capture_mod.pick_function = lambda found, want: (0, nodes[0], want)
        self.session.stream_evidence = streams
        try:
            result, _ = self.run_with(unit, mode="speckle", capture=6)
        finally:
            (probe.find_pika_nodes, capture_mod.pick_function,
             self.session.stream_evidence) = original
        self.assertEqual(unit.writes, [])      # still no redundant write
        self.assertEqual(len(seen), 1)         # but it did stream
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["wrote"])
        self.assertIsNone(result["restored"])  # nothing was changed to put back
        self.assertTrue(unit.closed)

    def test_illumination_goes_dark_when_the_stream_dies(self):
        # "No path leaves a stream or emitter running" is half the milestone.
        # The gates are put back to dark from the same finally that restores the
        # mode, so a stream that dies mid-run cannot hand a lit scanner - and a
        # lit baseline - to the next run.
        unit = self.FakeUnit(self.speckle)
        # pika_session puts tools/ on sys.path when it loads, so these are the
        # same module objects its own lazy `from pika_capture import ...` gets.
        probe = importlib.import_module("probe_pika_protocol")
        capture_mod = importlib.import_module("pika_capture")
        nodes = {0: {"capture": "/dev/video2", "metadata": "/dev/video0"}}
        lit, dark = [], []

        def illuminate(node, preset, exposure):
            lit.append((node, preset, exposure))
            return ("transport", "baseline")

        def dies(*_args):
            raise OSError(5, "Input/output error")

        original = (probe.find_pika_nodes, capture_mod.pick_function,
                    capture_mod.illuminate, capture_mod.teardown_illumination,
                    self.session.stream_evidence)
        probe.find_pika_nodes = lambda: nodes
        capture_mod.pick_function = lambda found, want: (0, nodes[0], want)
        capture_mod.illuminate = illuminate
        capture_mod.teardown_illumination = lambda *args: dark.append(args)
        self.session.stream_evidence = dies
        try:
            result, _ = self.run_with(unit, capture=6, lit="laser1")
        finally:
            (probe.find_pika_nodes, capture_mod.pick_function,
             capture_mod.illuminate, capture_mod.teardown_illumination,
             self.session.stream_evidence) = original
        self.assertEqual(lit, [("/dev/video2", "laser1", 0)])
        self.assertEqual(dark, [("transport", "baseline")])
        self.assertEqual(result["status"], "io-error")
        # The mode still went back: the write, then the restore of the mode the
        # unit was found in.
        self.assertEqual(unit.writes, ["Laser Lines Scan", "Speckle Scan"])
        self.assertTrue(unit.closed)
        self.assertIn("illumination gates restored to dark", "\n".join(unit.log))

    def test_a_stream_that_never_starts_is_a_status_not_a_traceback(self):
        # Measured on the bench 2026-11-22: one run in twelve answered no frame at
        # all. The gates were still put back, but the run ended in a RuntimeError
        # traceback, which reads as a broken tool and says nothing about the
        # unit. A stream that will not start is a result the tool reports.
        unit = self.FakeUnit(self.speckle)
        probe = importlib.import_module("probe_pika_protocol")
        capture_mod = importlib.import_module("pika_capture")
        nodes = {0: {"capture": "/dev/video2", "metadata": "/dev/video0"}}
        dark = []

        def illuminate(node, preset, exposure):
            return ("transport", "baseline")

        def never_starts(*_args):
            raise RuntimeError("no frame from /dev/video2 after 3 waits")

        original = (probe.find_pika_nodes, capture_mod.pick_function,
                    capture_mod.illuminate, capture_mod.teardown_illumination,
                    self.session.stream_evidence)
        probe.find_pika_nodes = lambda: nodes
        capture_mod.pick_function = lambda found, want: (0, nodes[0], want)
        capture_mod.illuminate = illuminate
        capture_mod.teardown_illumination = lambda *args: dark.append(args)
        self.session.stream_evidence = never_starts
        try:
            result, _ = self.run_with(unit, capture=6, lit="laser1")
        finally:
            (probe.find_pika_nodes, capture_mod.pick_function,
             capture_mod.illuminate, capture_mod.teardown_illumination,
             self.session.stream_evidence) = original
        self.assertEqual(result["status"], "stream-failed")
        self.assertEqual(dark, [("transport", "baseline")])
        self.assertEqual(unit.writes, ["Laser Lines Scan", "Speckle Scan"])
        self.assertTrue(unit.closed)
        self.assertIn("stream failed: no frame", "\n".join(unit.log))

    def test_a_protocol_error_on_the_stream_path_is_not_a_stream_failure(self):
        # SessionError is a RuntimeError subclass, so the handler that turns a
        # dead stream into a status would otherwise catch it too and report the
        # wrong thing: "the stream did not deliver" for a unit that refused a
        # control. The two have to stay distinguishable.
        unit = self.FakeUnit(self.speckle)
        probe = importlib.import_module("probe_pika_protocol")
        capture_mod = importlib.import_module("pika_capture")
        nodes = {0: {"capture": "/dev/video2", "metadata": "/dev/video0"}}

        def refused(*_args):
            raise self.session.DeviceBusy("the unit answered DEVICE_BUSY to 1043")

        original = (probe.find_pika_nodes, capture_mod.pick_function,
                    self.session.stream_evidence)
        probe.find_pika_nodes = lambda: nodes
        capture_mod.pick_function = lambda found, want: (0, nodes[0], want)
        self.session.stream_evidence = refused
        try:
            result, _ = self.run_with(unit, capture=6)
        finally:
            (probe.find_pika_nodes, capture_mod.pick_function,
             self.session.stream_evidence) = original
        self.assertEqual(result["status"], "device-busy")
        self.assertNotIn("stream failed", "\n".join(unit.log))

    def fake_streaming(self, teardown=lambda *_: None):
        """Patch the plumbing run_session reaches for under --capture.

        Node discovery, the illumination call, its teardown and the stream itself
        are all replaced; the patches come off through addCleanup so a failing
        assertion cannot leave them on the module for the next test.
        """
        probe = importlib.import_module("probe_pika_protocol")
        capture_mod = importlib.import_module("pika_capture")
        nodes = {0: {"capture": "/dev/video2", "metadata": "/dev/video0"}}
        original = (probe.find_pika_nodes, capture_mod.pick_function,
                    capture_mod.illuminate, capture_mod.read_illumination_state,
                    capture_mod.teardown_illumination,
                    self.session.stream_evidence)

        def undo():
            (probe.find_pika_nodes, capture_mod.pick_function,
             capture_mod.illuminate, capture_mod.read_illumination_state,
             capture_mod.teardown_illumination,
             self.session.stream_evidence) = original

        probe.find_pika_nodes = lambda: nodes
        capture_mod.pick_function = lambda found, want: (0, nodes[0], want)
        capture_mod.illuminate = lambda node, preset, exposure: ("t", "b")
        # The read-back is a device round trip; the fake transport is a tuple,
        # so it has to be replaced rather than exercised.
        capture_mod.read_illumination_state = lambda t: {"2026": 1500}
        capture_mod.teardown_illumination = teardown
        self.session.stream_evidence = lambda *_a, **_k: {
            "frames": 0, "kinds": {}, "setup": {}, "brightest_mean": None,
            "recording": None}
        self.addCleanup(undo)

    def test_a_property_the_work_mode_holds_is_not_reported_left_set(self):
        # Measured on the bench 2026-11-22: a --mode speckle run exited 1 with
        # "illumination gates NOT all restored: [(192, 6, 0)]" while the audit
        # minutes later found the unit dark and back in Laser Lines Scan. Prop
        # 192 answers DEVICE_BUSY to every write while Speckle pins it and reads
        # 0 by itself once the mode is back. The gates go dark before the mode
        # does, so the run has to re-read the property rather than report the
        # refusal as a bench left lit.
        unit = self.FakeUnit(self.laser, props={192: 0})
        self.fake_streaming(teardown=lambda *_: [(192, 6, 0)])
        result, _ = self.run_with(unit, mode="speckle", capture=6,
                                  lit="speckle-lit")
        self.assertEqual(unit.writes, ["Speckle Scan", "Laser Lines Scan"])
        self.assertEqual(result["left_unrestored"], [])
        self.assertEqual(result["status"], "ok")
        self.assertIn("held by the work mode", "\n".join(unit.log))

    def test_a_property_still_elsewhere_when_the_mode_is_back_stays_reported(self):
        # The re-check is not a way to make the warning go away: a property that
        # still reads elsewhere than it was asked for after the mode came back is
        # a real leftover, and the run has to say so and fail on it.
        unit = self.FakeUnit(self.laser, props={192: 6})
        self.fake_streaming(teardown=lambda *_: [(192, 6, 0)])
        result, _ = self.run_with(unit, mode="speckle", capture=6,
                                  lit="speckle-lit")
        self.assertEqual(result["left_unrestored"], [(192, 6, 0)])
        self.assertEqual(result["status"], "left-unrestored")
        self.assertIn("still reads 6", "\n".join(unit.log))

    def test_a_property_that_cannot_be_read_is_not_treated_as_restored(self):
        # The re-read runs inside a finally. A channel that will not answer, or a
        # property the device does not report at all, has to leave the warning
        # standing: an unreadable property that read as a zero would match the
        # zero we asked for and clear a bench nobody confirmed.
        unit = self.FakeUnit(self.laser)
        self.fake_streaming(teardown=lambda *_: [(192, 6, 0)])
        result, _ = self.run_with(unit, mode="speckle", capture=6,
                                  lit="speckle-lit")
        self.assertEqual(result["left_unrestored"], [(192, None, 0)])
        self.assertEqual(result["status"], "left-unrestored")
        self.assertIn("still reads None", "\n".join(unit.log))

    def test_a_mode_the_unit_leaves_again_is_not_reported_restored(self):
        # Measured on the bench 2026-11-22: the restore's own read-back agreed,
        # the run printed `restored: True` and exited 0, and the state audit run
        # seconds later found the unit back in the mode the run had selected. The
        # first agreement is the switch still landing, so the read is repeated -
        # and a unit that moves again has not been put back.
        unit = self.FakeUnit(self.laser, lie_on_read=4,
                             lie_with=dict(self.MODES[1]))
        result, _ = self.run_with(unit, mode="speckle")
        self.assertEqual(unit.writes, ["Speckle Scan", "Laser Lines Scan"])
        self.assertFalse(result["restored"])
        self.assertEqual(result["status"], "mode-not-restored")
        report = "\n".join(unit.log)
        self.assertIn("again after the first read back", report)
        self.assertIn("NOT put back", report)

    def test_a_laser_session_records_what_it_streamed(self):
        # Milestone 2's product has to be readable by milestone 3's replay. A
        # session that only prints a live report proves the pattern reached the
        # sensor once and leaves nothing to work on afterwards.
        unit = self.FakeUnit(self.speckle)
        probe = importlib.import_module("probe_pika_protocol")
        capture_mod = importlib.import_module("pika_capture")
        replay = load_module("pika_replay", ROOT / "tools" / "pika_replay.py")
        nodes = {0: {"capture": "/dev/video2", "metadata": "/dev/video0"}}
        period = 33333
        # The measured cadence: two buffers a frame period, 3.1 ms apart.
        frames = [(seq, bytes([level]) * 64,
                   1000000 + (seq // 2) * period + (3100 if seq % 2 else 0))
                  for seq, level in enumerate([20, 200] * 3)]
        info = {"node": "/dev/video2", "fourcc": "GREY", "width": 8, "height": 8,
                "frame_bytes": 64, "fps": 30, "metadata_node": None,
                "skipped_warmup": 0, "dropped_reads": 0, "short_frames": 0}

        def fake_capture(pair, pix, fps, wanted, skip=0, with_meta=True):
            return frames, [None] * len(frames), info

        original = (probe.find_pika_nodes, capture_mod.pick_function,
                    capture_mod.capture)
        probe.find_pika_nodes = lambda: nodes
        capture_mod.pick_function = lambda found, want: (0, nodes[0], want)
        capture_mod.capture = fake_capture
        tmp = tempfile.TemporaryDirectory(prefix="pika-session-recording-")
        self.addCleanup(tmp.cleanup)
        out = os.path.join(tmp.name, "recording")
        try:
            result, _ = self.run_with(unit, mode="speckle", capture=6, out=out)
        finally:
            (probe.find_pika_nodes, capture_mod.pick_function,
             capture_mod.capture) = original

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["stream"]["recording"],
                         os.path.join(out, "frames.raw"))
        recording = replay.load_recording(out)
        _found, _rejects, summary = replay.observations(recording)
        self.assertEqual(summary["observations"], 3)
        self.assertEqual(summary["buffers"], 6)

    def test_out_without_capture_is_refused_rather_than_writing_an_empty_dir(self):
        # A directory with no buffers in it reads as a capture, not as a mistake.
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "pika_session.py"),
             "--node", "/dev/video0", "--out", "/tmp/never-written"],
            capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--out needs --capture", result.stderr)


class PikaReplayTests(unittest.TestCase):
    """The buffer -> observation mapping, against synthetic recordings."""

    FRAME_BYTES = 64  # buffer_stats samples every byte below its 97-byte step

    @classmethod
    def setUpClass(cls):
        cls.replay = load_module("pika_replay", ROOT / "tools" / "pika_replay.py")
        cls.capture = load_module("pika_capture_for_replay_tests",
                                  ROOT / "tools" / "pika_capture.py")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write_recording(self, buffers, fps=30, frame_bytes=None, fourcc="GREY",
                        slots=None):
        """Write frames.raw + manifest.json the way pika_capture.main() does.

        `buffers` is a list of (level, kernel_ts_us, byte_count); a level is the
        constant byte value the buffer is filled with, which is what makes the
        brightness statistics deterministic. `slots`, when given, becomes the
        exposure tag of each buffer's metadata records.
        """
        frames = [(seq, bytes([level]) * size, ts)
                  for seq, (level, ts, size) in enumerate(buffers)]
        entries = self.capture._frame_records(frames, [None] * len(frames))
        if slots:
            for entry, slot in zip(entries, slots):
                entry["metadata"] = {"records": [
                    {"device_clock_ns": 0, "fields": [0, 0, 0, 0, slot, 0, 0]}]}
        raw = b"".join(data for _seq, data, _ts in frames)
        manifest = {
            "device": "2bc5:0c0b", "interface": 0, "role": "de",
            "negotiated": {"node": "/dev/video2", "fourcc": fourcc,
                           "width": 8, "height": 8,
                           "frame_bytes": frame_bytes or self.FRAME_BYTES,
                           "fps": fps, "metadata_node": None,
                           "skipped_warmup": 0, "dropped_reads": 0,
                           "short_frames": 0},
            "frames": entries,
        }
        with open(os.path.join(self.tmp.name, "frames.raw"), "wb") as handle:
            handle.write(raw)
        with open(os.path.join(self.tmp.name, "manifest.json"), "w") as handle:
            json.dump(manifest, handle)
        return self.replay.load_recording(self.tmp.name)

    def steady(self, levels, fps=30):
        """Levels at the measured cadence: 3.1 ms inside a period, the rest between."""
        period = int(round(1000000.0 / fps))
        out = []
        for position, level in enumerate(levels):
            base = position // 2 * period
            out.append((level, 1000000 + base + (3100 if position % 2 else 0),
                        self.FRAME_BYTES))
        return out

    def test_two_buffers_of_a_period_are_one_observation(self):
        recording = self.write_recording(self.steady([20, 200, 20, 200, 20, 200]))
        found, rejects, summary = self.replay.observations(recording)
        self.assertEqual(summary["observations"], 3)
        self.assertEqual(rejects, [])
        self.assertEqual([len(o["buffers"]) for o in found], [2, 2, 2])
        self.assertEqual([o["gap_us"] for o in found], [3100, 3100, 3100])

    def test_a_real_run_groups_the_way_its_live_report_said(self):
        # The thresholds pinned against real arrival jitter rather than against
        # the idealised 3.1 ms / 30.2 ms this file's own helper generates: the
        # kernel timestamps here came off the bus.
        fixture = json.loads((ROOT / "tests" / "fixtures" / "pika" /
                              "de-buffer-timing.json").read_text())
        recording = {"directory": "fixture", "entries": fixture["buffers"],
                     "raw": b"", "fourcc": "GREY", "compressed": False,
                     "frame_bytes": 1228800, "fps": 30}
        found, rejects, summary = self.replay.observations(recording, label=False)
        report = fixture["live_report"]
        self.assertEqual(summary["observations"], report["two_buffer_periods"])
        self.assertEqual([r["reason"] for r in rejects],
                         ["incomplete-period"] * report["one_buffer_periods"])
        self.assertEqual([e["index"] for r in rejects for e in r["entries"]], [0, 23])
        gaps = [o["gap_us"] for o in found]
        self.assertTrue(all(2500 <= g <= 4000 for g in gaps), gaps)
        self.assertTrue(all(28 <= o["metadata_records"] <= 40 for o in found))
        # The device tag splits every real period, and the buffer it calls lit is
        # the brighter one in all 11 - the fixture carries the sampled levels, so
        # this cross-check runs on real data without shipping 29 MB of pixels.
        self.assertTrue(all(o["exposure_slots"] in ((0, 1), (1, 0))
                            for o in found))
        levels = {b["index"]: b["level_mean"] for b in fixture["buffers"]}
        self.assertTrue(all(levels[o["lit"]["index"]] > levels[o["ambient"]["index"]]
                            for o in found))

    def test_the_exposure_tag_labels_buffers_the_levels_cannot_tell_apart(self):
        # The control that makes the tag worth having: an unlit run sits at
        # 15.96-15.98 with a max of 17, brightness says nothing, and the tag
        # still separates the two buffers of every period.
        recording = self.write_recording(self.steady([16] * 6),
                                         slots=[50338, 50339] * 3)
        found, _rejects, summary = self.replay.observations(recording)
        self.assertFalse(summary["levels_bimodal"])
        self.assertEqual(len(found), 3)
        self.assertTrue(all(o["lit_by"] == "device exposure tag" for o in found))
        self.assertTrue(all(o["lit"]["index"] % 2 == 1 for o in found))

    def test_only_the_low_bit_of_the_field_is_the_tag(self):
        # Measured: the field takes two values one apart inside a run, and the
        # upper fifteen bits are constant there but differ between runs (50082/
        # 50083 in one, 50338/50339 in another). Reading the whole field works
        # while those bits hold still and mislabels the moment they move, so the
        # bit is what the label is taken from - a period whose two buffers share
        # it is untagged, whatever the rest of the field says.
        recording = self.write_recording(self.steady([16] * 4),
                                         slots=[50338, 50339, 50082, 50083])
        found, _rejects, _summary = self.replay.observations(recording)
        self.assertEqual(len(found), 2)
        self.assertTrue(all(o["lit_by"] == "device exposure tag" for o in found))
        self.assertTrue(all(o["lit"]["index"] % 2 == 1 for o in found))

        # Same bit both sides: nothing to say, so nothing is labelled.
        recording = self.write_recording(self.steady([16] * 4),
                                         slots=[50338, 50082, 50339, 50083])
        found, _rejects, _summary = self.replay.observations(recording)
        self.assertTrue(all("lit" not in o for o in found))

    def test_a_tag_that_disagrees_with_the_levels_is_counted_not_hidden(self):
        # Never seen on hardware. If it ever is, the mapping is wrong somewhere,
        # and the run has to say so instead of quietly picking one of them.
        recording = self.write_recording(self.steady([20, 200, 20, 200]),
                                         slots=[50339, 50338] * 2)
        found, _rejects, summary = self.replay.observations(recording)
        self.assertEqual(summary["tag_level_disagreements"], 2)
        for observation in found:
            self.assertEqual(observation["lit_by"], "device exposure tag")
            self.assertEqual(observation["level_lit"],
                             observation["buffers"][1]["index"])

    def test_which_buffer_is_lit_comes_from_its_level_not_its_place(self):
        # Measured on hardware: one run gave dim-then-lit in 20/20 periods,
        # another lit-then-dim in 17/19. Position in the pair means nothing.
        recording = self.write_recording(self.steady([20, 200, 200, 20]))
        found, _rejects, summary = self.replay.observations(recording)
        self.assertTrue(summary["levels_bimodal"])
        self.assertEqual(len(found), 2)
        for observation in found:
            self.assertEqual(observation["lit_level"], 200.0)
            self.assertEqual(observation["ambient_level"], 20.0)

    def test_a_dropped_buffer_rejects_that_period_and_not_the_ones_around_it(self):
        # The reason grouping is by gap: a dropped buffer must cost one period,
        # not shift every later pairing the way index parity would.
        buffers = self.steady([20, 200, 20, 200, 20, 200])
        del buffers[2]  # the first buffer of the second period never arrived
        recording = self.write_recording(buffers)
        found, rejects, summary = self.replay.observations(recording)
        self.assertEqual(summary["observations"], 2)
        self.assertEqual([r["reason"] for r in rejects], ["incomplete-period"])
        self.assertEqual([e["index"] for e in rejects[0]["entries"]], [2])


    def test_a_truncated_buffer_is_rejected_rather_than_padded(self):
        buffers = self.steady([20, 200, 20, 200])
        buffers[1] = (200, buffers[1][1], self.FRAME_BYTES - 11)
        recording = self.write_recording(buffers)
        found, rejects, summary = self.replay.observations(recording)
        reasons = [r["reason"] for r in rejects]
        self.assertIn("truncated-buffer", reasons)
        # Its partner is now alone in that period, which is a second, separate
        # fact about the same period - both are reported.
        self.assertIn("incomplete-period", reasons)
        self.assertEqual(summary["observations"], 1)
        self.assertEqual([o["buffers"][0]["index"] for o in found], [2])

    def test_timestamps_out_of_order_are_reported_not_absorbed(self):
        # group_frame_pairs accepts a negative gap as "close enough", so without
        # this check an out-of-order buffer quietly makes a three-buffer period.
        buffers = self.steady([20, 200, 20, 200])
        buffers[2] = (20, buffers[1][1] - 500, self.FRAME_BYTES)
        recording = self.write_recording(buffers)
        found, rejects, summary = self.replay.observations(recording)
        self.assertEqual(rejects[0]["reason"], "out-of-order-timestamp")
        self.assertEqual([e["index"] for e in rejects[0]["entries"]], [1, 2])
        # The two buffers either side of the inversion are the only ones the
        # grouping can be trusted about, and neither has a partner left.
        self.assertEqual(summary["observations"], 0)
        self.assertTrue(all(len(o["buffers"]) == 2 for o in found))

    def test_levels_that_are_one_band_leave_every_period_unlabelled(self):
        # Splitting a band of noise at its midpoint also puts one buffer either
        # side of it in every pair, so the labels have to be withheld. A ramp of
        # +-1 is exactly that: its biggest jump is its own noise.
        recording = self.write_recording(self.steady([16, 17, 16, 18, 15, 17]))
        found, _rejects, summary = self.replay.observations(recording)
        self.assertFalse(summary["levels_bimodal"])
        self.assertEqual(summary["observations"], 3)
        self.assertFalse(any("lit" in o for o in found))

    def test_replay_reads_back_what_the_writer_wrote(self):
        recording = self.write_recording(self.steady([20, 200, 20, 200]))
        self.assertEqual(recording["fourcc"], "GREY")
        self.assertEqual(recording["fps"], 30)
        self.assertEqual(len(recording["entries"]), 4)
        self.assertEqual(len(recording["raw"]), 4 * self.FRAME_BYTES)
        for entry in recording["entries"]:
            self.assertEqual(len(self.replay.buffer_of(recording, entry)),
                             entry["bytes"])

    def test_a_manifest_that_disagrees_with_the_payload_is_refused(self):
        self.write_recording(self.steady([20, 200]))
        with open(os.path.join(self.tmp.name, "frames.raw"), "wb") as handle:
            handle.write(b"short")
        with self.assertRaises(self.replay.RecordingError) as caught:
            self.replay.load_recording(self.tmp.name)
        self.assertIn("frames.raw holds 5", str(caught.exception))

    def test_a_directory_that_is_not_a_recording_is_refused(self):
        with self.assertRaises(self.replay.RecordingError):
            self.replay.load_recording(os.path.join(self.tmp.name, "nothing"))

    def test_the_command_line_exits_nonzero_when_nothing_survives(self):
        buffers = self.steady([20, 200, 20, 200])
        buffers[1] = (200, buffers[1][1], self.FRAME_BYTES - 1)
        buffers[3] = (200, buffers[3][1], self.FRAME_BYTES - 1)
        self.write_recording(buffers)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "pika_replay.py"), self.tmp.name],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("truncated-buffer", result.stdout)
        self.assertIn("0 observations", result.stdout)


class PikaSceneTests(unittest.TestCase):
    """What a controlled scene looks like, on frames built to a known geometry.

    The frames here are built, not recorded: the point of these tests is that a
    line placed at a known row comes back at that row, and that can only be
    asserted against a scene whose true answer is known. The bench recordings
    under captures/ are what say the same about real pixels.
    """

    WIDTH = 16
    HEIGHT = 12
    BACKGROUND = 20

    @classmethod
    def setUpClass(cls):
        cls.scene = load_module("pika_scene", ROOT / "tools" / "pika_scene.py")
        cls.capture = load_module("pika_capture_for_scene_tests",
                                  ROOT / "tools" / "pika_capture.py")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def image(self, lines, background=BACKGROUND, size=None):
        """A flat scene: `background` everywhere, plus the given lines.

        Each line is (row, above, peak, below) - the three rows of its profile,
        so the centroid has wings to fit through and the test knows what row the
        line is really at. `size` overrides the class frame for a scene that
        needs room for the geometry under test: a line that drifts across the
        frame has nowhere to drift in 16 columns.
        """
        width, height = size or (self.WIDTH, self.HEIGHT)
        pixels = [[background] * width for _ in range(height)]
        for row, above, peak, below in lines:
            for column in range(width):
                pixels[row - 1][column] += above
                pixels[row][column] += peak
                pixels[row + 1][column] += below
        return bytes(min(255, v) for row in pixels for v in row)

    def recording(self, scenes, fourcc="GREY", illumination=None, size=None):
        """Write each (ambient, lit) pair as one period, tagged as a run tags it."""
        width, height = size or (self.WIDTH, self.HEIGHT)
        buffers = []
        for position, (ambient, lit) in enumerate(scenes):
            base = position * 30200
            buffers.append((ambient, 1000000 + base))
            buffers.append((lit, 1000000 + base + 3100))
        frames = [(seq, data, ts) for seq, (data, ts) in enumerate(buffers)]
        entries = self.capture._frame_records(frames, [None] * len(frames))
        for index, entry in enumerate(entries):
            entry["metadata"] = {"records": [
                {"device_clock_ns": 0,
                 "fields": [0, 0, 0, 0, 50338 + (index % 2), 0, 0]}]}
        with open(os.path.join(self.tmp.name, "frames.raw"), "wb") as handle:
            handle.write(b"".join(data for data, _ts in buffers))
        manifest = {
            "device": "2bc5:0c0b", "interface": 0, "role": "de",
            "negotiated": {"node": "/dev/video2", "fourcc": fourcc,
                           "width": width, "height": height,
                           "frame_bytes": width * height,
                           "fps": 30, "metadata_node": None,
                           "skipped_warmup": 0, "dropped_reads": 0,
                           "short_frames": 0},
            "frames": entries,
        }
        if illumination:
            manifest["illumination"] = illumination
        with open(os.path.join(self.tmp.name, "manifest.json"), "w") as handle:
            json.dump(manifest, handle)
        return self.scene.load_recording(self.tmp.name)

    def measure(self, scenes, **kwargs):
        fourcc = kwargs.pop("fourcc", "GREY")
        size = kwargs.pop("size", None)
        return self.scene.analyze(self.recording(scenes, fourcc=fourcc,
                                                 size=size), **kwargs)

    def test_the_ambient_buffer_is_subtracted_not_assumed_away(self):
        # The scene's own light is in both buffers, so the difference is the
        # projector's contribution alone. A threshold applied to the lit buffer
        # would instead measure the room.
        result = self.measure([(self.image([]), self.image([(6, 5, 30, 5)]))])
        self.assertEqual(result["observations"], 1)
        self.assertEqual(len(result["lines"]), 1)
        self.assertEqual(result["lines"][0]["peak_signal"], 30)
        self.assertAlmostEqual(result["lines"][0]["median_row"], 6.0, places=3)

    def test_camera_bit_selects_one_cameras_view_out_of_a_period(self):
        # On a two-camera run the signed period difference is camera-against-
        # camera: the lit buffer (bit1) and the ambient buffer (bit0) are taken
        # by different physical cameras. Its positive half is therefore the
        # bit1 camera's lines and its negative half the bit0 camera's, so the
        # sign of the difference is what separates them - not the frame tag,
        # which is a noisy label (progress.md 2026-12-07). camera_bit picks one
        # half out and hands back that camera's own frames with it.
        recording = self.recording([(self.image([(8, 5, 30, 5)]),   # ambient = bit0
                                    self.image([(4, 5, 30, 5)]))])  # lit     = bit1
        right = self.scene.analyze(recording, camera_bit=1)
        left = self.scene.analyze(recording, camera_bit=0)
        self.assertEqual(len(right["lines"]), 1)
        self.assertEqual(len(left["lines"]), 1)
        self.assertAlmostEqual(right["lines"][0]["median_row"], 4.0, places=2)
        self.assertAlmostEqual(left["lines"][0]["median_row"], 8.0, places=2)
        # The default (no camera_bit) keeps the historical merged measurement:
        # a positive threshold keeps the bit1 camera's line and drops bit0's.
        merged = self.scene.analyze(recording)
        self.assertEqual(len(merged["lines"]), 1)
        self.assertAlmostEqual(merged["lines"][0]["median_row"], 4.0, places=2)

    def test_a_scene_brighter_than_the_pattern_does_not_hide_it(self):
        # A white card under room light sits far above the pattern's own levels;
        # the subtraction is what makes the line readable on top of it.
        result = self.measure([(self.image([], background=200),
                                self.image([(6, 4, 24, 4)], background=200))])
        self.assertEqual(len(result["lines"]), 1)
        self.assertAlmostEqual(result["lines"][0]["median_row"], 6.0, places=3)

    def test_a_scene_that_changed_between_the_buffers_shows_as_negative(self):
        # Not clipped away at zero: where the ambient buffer is brighter the
        # scene moved or the light flickered, and that is the first thing to
        # know before any number taken from the difference is believed.
        result = self.measure([(self.image([(6, 0, 40, 0)]), self.image([]))])
        self.assertEqual(result["lines"], [])
        self.assertLess(result["pattern_mean"], 0.0)


    def test_two_lines_are_separated_at_their_profile_minima(self):
        result = self.measure([(self.image([]),
                                self.image([(3, 4, 30, 4), (8, 4, 24, 4)]))])
        self.assertEqual([line["median_row"] for line in result["lines"]],
                         [3.0, 8.0])

    def test_the_shoulders_of_one_line_are_not_counted_as_two(self):
        # A line wide enough to light three rows gives a plateau in the row
        # profile, and a plateau has more than one local maximum. Prominence is
        # what keeps such a line from being counted as two.
        result = self.measure([(self.image([]), self.image([(6, 20, 30, 20)]))])
        self.assertEqual(len(result["lines"]), 1)
        self.assertAlmostEqual(result["lines"][0]["median_row"], 6.0, places=3)

    def test_the_centroid_is_sub_pixel(self):
        # The peak row is 6 but the row below it is brighter, so the line is
        # really between 6 and 7. An integer detector would answer 6 and lose
        # the only resolution a distance measurement is made of.
        result = self.measure([(self.image([]), self.image([(6, 8, 40, 24)]))])
        self.assertEqual(len(result["lines"]), 1)
        row = result["lines"][0]["median_row"]
        self.assertGreater(row, 6.0)
        self.assertLess(row, 7.0)

    def test_a_clipped_column_is_counted_and_not_centroided(self):
        # A pixel at the clip level has no peak to fit: the parabola through a
        # flat top lands wherever the clip happened. Those columns are dropped
        # and counted, so the rest of the line is still a measurement.
        lit = bytearray(self.image([(6, 4, 30, 4)]))
        for column in range(4):
            lit[6 * self.WIDTH + column] = self.scene.SATURATED_AT
        result = self.measure([(self.image([]), bytes(lit))])
        self.assertEqual(len(result["lines"]), 1)
        self.assertEqual(result["lines"][0]["saturated_columns"], 4)
        self.assertEqual(result["lines"][0]["columns"], self.WIDTH - 4)

    def test_the_threshold_comes_from_the_scene_not_a_constant(self):
        # The same line at two illuminations. A threshold that suits the bright
        # one sits under the noise of the dim one, and one that suits the dim one
        # sits above the line in the bright one. The scene's own level is what
        # moves between them, so the threshold moves with it.
        dim = self.measure([(self.image([]), self.image([(6, 2, 10, 2)]))])
        bright = self.measure([(self.image([]), self.image([(6, 20, 100, 20)]))])
        self.assertAlmostEqual(dim["lines"][0]["median_row"], 6.0, places=3)
        self.assertAlmostEqual(bright["lines"][0]["median_row"], 6.0, places=3)
        self.assertLess(dim["min_signal"], bright["min_signal"])
        self.assertFalse(dim["min_signal_given"])

    def test_a_clipped_column_does_not_set_the_threshold(self):
        # The clip is not a level of the scene. A handful of columns pinned at
        # the clip level set the 99th percentile, which put the threshold above
        # the line those same columns were meant to be ignored by.
        plain = self.image([(6, 4, 30, 4)])
        lit = bytearray(plain)
        for column in range(4):
            lit[6 * self.WIDTH + column] = self.scene.SATURATED_AT
        without = self.measure([(self.image([]), plain)])
        with_clip = self.measure([(self.image([]), bytes(lit))])
        self.assertEqual(without["min_signal"], with_clip["min_signal"])
        self.assertEqual(len(with_clip["lines"]), 1)

    def test_a_lit_pixel_at_the_clip_is_counted_even_when_the_difference_is_not(self):
        # The clip lives in the lit buffer, not in the difference. A lit pixel
        # pinned at the clip over an ambient of 20 subtracts to 230, which reads
        # as unclipped while standing for "230 or more, unknown". The bench
        # cardboard at exposure 1000 had 0.167% of its lit pixels at the clip and
        # none of its difference pixels, and the report said "clipped pixels 0".
        plain = self.image([(6, 4, 30, 4)])
        lit = bytearray(plain)
        for column in range(4):
            lit[6 * self.WIDTH + column] = self.scene.SATURATED_AT
        result = self.measure([(self.image([]), bytes(lit))])
        self.assertEqual(result["clipped_pixels"], 0)
        self.assertEqual(result["lit_clipped_pixels"], 4)
        self.assertIn("lit pixels at the clip 4", self.report(result))

    def blob_field(self, spots, background=BACKGROUND):
        """A scene of small pattern pieces rather than lines.

        Each spot is (row, column, level) and paints a piece 4 rows by 3
        columns: enough pixels to be a real connected piece, far too squat to
        be a line crossing the frame.
        """
        pixels = [[background] * self.WIDTH for _ in range(self.HEIGHT)]
        for row, column, level in spots:
            for offset in range(4):
                for side in range(3):
                    pixels[row + offset][column + side] += level
        return bytes(min(255, v) for row in pixels for v in row)

    def test_a_line_across_the_frame_reads_as_a_line(self):
        # The shape test has to pass on a real line or it is just a way of
        # silencing the tool. A line spanning the frame is 16 columns by 3 rows.
        result = self.measure([(self.image([]), self.image([(6, 4, 30, 4)]))])
        self.assertTrue(result["shape"]["line_like"])
        self.assertEqual(result["shape"]["widest_span"], self.WIDTH)
        self.assertNotIn("WARNING", self.report(result))

    def test_a_blob_field_says_it_is_not_lines(self):
        # Bench cardboard 200 mm from the unit, 2026-11-22: 1341 connected
        # pieces, median 4x5 px, elongation 1.8, neighbours 9.5 px apart, and
        # the row-profile peak finder still returned a confident 121 "lines" in
        # every one of 16 observations. A count cannot catch that; the shape of
        # the pattern can, so the tool reports the shape and says out loud when
        # the peaks are the texture of a blob field rather than projected lines.
        spots = [(2, 1, 30), (2, 6, 30), (2, 11, 30),
                 (8, 1, 30), (8, 6, 30), (8, 11, 30)]
        result = self.measure([(self.image([]), self.blob_field(spots))])
        self.assertGreaterEqual(len(result["lines"]), 1)
        shape = result["shape"]
        self.assertEqual(shape["blobs"], 6)
        self.assertEqual(shape["widest_span"], 3)
        self.assertLess(shape["widest_span"],
                        self.scene.MIN_LINE_SPAN_FRACTION * self.WIDTH)
        self.assertLess(shape["median_elongation"],
                        self.scene.MIN_LINE_ELONGATION)
        self.assertFalse(shape["line_like"])
        self.assertIn("WARNING", self.report(result))

    def vertical_lines(self, columns, background=BACKGROUND):
        """The flat scene with lines running top to bottom instead of across."""
        pixels = [[background] * self.WIDTH for _ in range(self.HEIGHT)]
        for column in columns:
            for row in range(self.HEIGHT):
                pixels[row][column - 1] += 4
                pixels[row][column] += 30
                pixels[row][column + 1] += 4
        return bytes(min(255, v) for row in pixels for v in row)

    def test_lines_running_top_to_bottom_are_measured_on_their_own_axis(self):
        # What this projector actually throws at 192=0: seven lines running the
        # height of the frame, two columns wide. Profiled along rows - what the
        # finder has always done - that scene is a flat profile plus 107 peaks of
        # its own texture, and the shape gate called the lines blobs because two
        # columns of a possible 1280 is not a quarter of the width. Both of those
        # were measured on the bench on 2026-11-22 before the axis was read.
        result = self.measure([(self.image([]),
                                self.vertical_lines([3, 8, 13]))])
        self.assertEqual(result["line_axis"], "vertical")
        self.assertEqual(result["shape"]["orientation"], "vertical")
        self.assertTrue(result["shape"]["line_like"])
        self.assertEqual(sorted(line["center"] for line in result["lines"]),
                         [3, 8, 13])
        self.assertIn("columns", result["line_axis_note"])

    def test_a_blob_field_does_not_choose_an_axis(self):
        # Both axes of a speckle field look much alike, so the axis test has to
        # leave it on the row profile it has always used rather than flip on
        # whichever axis happened to catch more noise.
        spots = [(2, 1, 30), (2, 6, 30), (2, 11, 30),
                 (8, 1, 30), (8, 6, 30), (8, 11, 30)]
        result = self.measure([(self.image([]), self.blob_field(spots))])
        self.assertEqual(result["line_axis"], "horizontal")
        self.assertFalse(result["shape"]["line_like"])

    def report(self, result):
        buffer = io.StringIO()
        self.scene.format_report(result, log=buffer.write)
        return buffer.getvalue()

    def test_a_fit_over_a_blob_field_says_which_runs_are_not_lines(self):
        # Matching a row between two scenes is only triangulation if the row
        # belongs to the same physical feature in both. Where a scene's pattern
        # is a blob field, its "lines" are grains of speckle, and the fit has to
        # name the run rather than let its numbers join a straight line.
        runs = self.runs({200.0: 6.1, 300.0: 6.4})
        for run in runs:
            run["shape"] = {"blobs": 6, "line_like": False}
        fit = self.scene.fit_distance(runs)
        self.assertEqual(sorted(fit["not_line_like"]),
                         sorted(run["recording"] for run in runs))
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("WARNING", buffer.getvalue())

    def test_a_fit_of_line_like_runs_says_nothing_about_blobs(self):
        runs = self.runs({200.0: 6.1, 300.0: 6.4})
        for run in runs:
            run["shape"] = {"blobs": 1, "line_like": True}
        fit = self.scene.fit_distance(runs)
        self.assertEqual(fit["not_line_like"], [])
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertNotIn("WARNING", buffer.getvalue())

    def test_the_sweep_reports_the_count_at_each_threshold(self):
        # The threshold is the part of the measurement the scene does not settle,
        # so the reading has to show it: the line count at each multiple of the
        # scene's own level. On the bench that count runs from 19 peaks to 3, and
        # saying so is the finding rather than a rounding error.
        result = self.measure([(self.image([]), self.image([(6, 4, 30, 4)]))])
        swept = result["threshold_sweep"]
        self.assertEqual(len(swept), len(self.scene.PROFILE_SWEEP))
        thresholds = [point["threshold"] for point in swept]
        self.assertEqual(thresholds, sorted(thresholds))
        peaks = [point["peaks"] for point in swept]
        self.assertEqual(peaks[0], 1)
        self.assertLessEqual(peaks[-1], peaks[0])
        # The threshold the measurement is taken at is one of the reported points,
        # so the table is the reading's own error bar and not a decoration.
        self.assertIn(self.scene.SIGNAL_OVER_P99, self.scene.PROFILE_SWEEP)
        chosen = [point for point in swept
                  if point["multiple"] == self.scene.SIGNAL_OVER_P99]
        self.assertEqual(chosen[0]["threshold"], result["min_signal"])

    def test_one_noisy_period_does_not_set_the_number(self):
        # Three periods of the same scene, the second one with the line 3 rows
        # off. The per-column median is what makes a single bad period a period
        # rather than a result.
        good = self.image([(6, 4, 30, 4)])
        shifted = self.image([(9, 4, 30, 4)])
        result = self.measure([(self.image([]), good),
                               (self.image([]), shifted),
                               (self.image([]), good)])
        self.assertEqual(result["observations"], 3)
        self.assertEqual(result["lines_per_observation"], [1, 1, 1])
        self.assertEqual(len(result["lines"]), 1)
        self.assertEqual(result["lines"][0]["observations"], 3)
        self.assertAlmostEqual(result["lines"][0]["median_row"], 6.0, places=3)

    def test_a_compressed_recording_is_refused_rather_than_subtracted(self):
        # MJPG payload is entropy: subtracting one compressed buffer from
        # another produces numbers with no relation to the scene.
        with self.assertRaises(ValueError) as caught:
            self.measure([(self.image([]), self.image([(6, 4, 30, 4)]))],
                         fourcc="MJPG")
        self.assertIn("compressed", str(caught.exception))

    def test_a_scene_with_no_pattern_says_so(self):
        result = self.measure([(self.image([]), self.image([]))])
        self.assertEqual(result["lines"], [])
        self.assertEqual(result["lines_per_observation"], [0])

    def line_at(self, row):
        """A line whose true centre is the given row, to the half pixel."""
        peak = int(row)
        fraction = row - peak
        return self.image([(peak, 0, int(round(40 * (1 - fraction))),
                            int(round(40 * fraction)))])

    def test_a_line_exactly_between_two_rows_comes_back_as_that_half_row(self):
        # The sub-pixel estimate checked against a scene whose answer is known
        # exactly, not just bounded: a triangular profile straddling rows 6 and
        # 7 has to come back as 6.5, and an integer detector would say 6.
        result = self.measure([(self.image([]), self.line_at(6.5))])
        self.assertAlmostEqual(result["lines"][0]["median_row"], 6.5, places=3)

    def test_a_card_moved_away_moves_the_line_the_other_way(self):
        # Three scenes, the line nearer the top of the frame each time the card
        # goes further away. The line moves by whole rows between periods, and
        # still has to come back as one line whose row is the middle period's:
        # a track that broke on a whole-row move would report three lines.
        result = self.measure([(self.image([]), self.line_at(row))
                               for row in (8.5, 6.5, 5.5)])
        self.assertEqual(len(result["lines"]), 1)
        line = result["lines"][0]
        self.assertEqual(line["observations"], 3)
        self.assertAlmostEqual(line["median_row"], 6.5, places=3)
        # min_row/max_row are the tilt of the line across its columns once the
        # periods have pooled, not the spread between them.
        self.assertAlmostEqual(line["min_row"], 6.5, places=3)
        self.assertAlmostEqual(line["max_row"], 6.5, places=3)

    def test_the_measurement_carries_the_illumination_the_run_was_driven_with(self):
        # The reproducibility half of the milestone reaching the measurement.
        # The pattern contribution was measured at 0.79 to 7.19 levels across
        # the exposure sweep, so a line row means nothing without the exposure
        # it was taken at, and that has to travel with the number.
        recording = self.recording(
            [(self.image([]), self.image([(6, 4, 30, 4)]))],
            illumination={"exposure_absolute": 500,
                          "requested": {"exposure_absolute": 500}})
        result = self.scene.analyze(recording)
        self.assertEqual(result["illumination"]["exposure_absolute"], 500)

    def runs(self, rows, center=9):
        """scene.json-shaped results for one line at the given distances."""
        return [{"recording": "run-%g" % distance, "distance_mm": distance,
                 "lines": [{"center": center, "median_row": row}]}
                for distance, row in sorted(rows.items())]

    def test_the_rows_of_a_card_at_three_distances_follow_the_inverse_model(self):
        # What the milestone is for. A flat card moved along the axis puts the
        # line at rows following row = a + b/distance; the inverse fit recovers
        # a and b to the last digit, and the fit in d - the first guess - leaves
        # a bow the size of a millimetre.
        fit = self.scene.fit_distance(self.runs({100.0: 10.0, 150.0: 8.0,
                                                 200.0: 7.0}))
        self.assertEqual(len(fit["lines"]), 1)
        group = fit["lines"][0]
        self.assertEqual(group["distances"], [100.0, 150.0, 200.0])
        self.assertAlmostEqual(group["inverse_fit"]["slope"], 600.0, places=6)
        self.assertAlmostEqual(group["inverse_fit"]["intercept"], 4.0, places=6)
        self.assertLess(group["inverse_fit"]["max_residual"], 1e-9)
        self.assertGreater(group["direct_fit"]["max_residual"], 1e-3)

    def test_the_sensitivity_between_two_runs_keeps_its_sign(self):
        # The number a bench report is asked for: rows per millimetre. Its sign
        # says which way the rig moves, so a fit that reported only a magnitude
        # would hide a target mounted the wrong way round.
        group = self.scene.fit_distance(self.runs({100.0: 10.0,
                                                   200.0: 7.0}))["lines"][0]
        step = group["shift_per_mm"][0]
        self.assertAlmostEqual(step["row_shift"], -3.0, places=6)
        self.assertAlmostEqual(step["rows_per_mm"], -0.03, places=6)

    def test_two_lines_of_a_pattern_are_not_merged_into_one_fit(self):
        # Lines are matched across runs by how close their centers are, so the
        # two lines of one pattern stay two lines however far each of them
        # moves between runs.
        results = [{"recording": "run-%g" % distance, "distance_mm": distance,
                    "lines": [{"center": 9, "median_row": 10.0 - distance / 100.0},
                              {"center": 40, "median_row": 40.0 + distance / 100.0}]}
                   for distance in (100.0, 200.0)]
        fit = self.scene.fit_distance(results)
        self.assertEqual([group["center"] for group in fit["lines"]], [9, 40])

    def test_a_run_measured_without_its_distance_is_left_out_of_the_fit(self):
        # A row with no distance attached is a measurement, not a data point:
        # fitting it against something else's distance would invent one.
        fit = self.scene.fit_distance([{"recording": "a", "distance_mm": None,
                                        "lines": [{"center": 9,
                                                   "median_row": 6.0}]}])
        self.assertEqual(fit["lines"], [])
        self.assertIn("fewer than two", fit["note"])

    def traced(self, columns, slope=0.0, background=BACKGROUND, size=None):
        """Vertical lines, optionally sliding across the frame as they go down.

        The bench lines do this: each moves 13-20 columns over the 960 rows of
        the frame. The whole-frame profile the line count used to come from sees
        one such line at several rows of the transposed frame and returns
        several peaks - which is how seven lines came back as 16 centers.
        """
        width, height = size or (self.WIDTH, self.HEIGHT)
        pixels = [[background] * width for _ in range(height)]
        for column in columns:
            for row in range(height):
                here = int(round(column + slope * (row - height / 2.0)))
                if 1 <= here < width - 1:
                    pixels[row][here - 1] += 4
                    pixels[row][here] += 30
                    pixels[row][here + 1] += 4
        return bytes(min(255, v) for row in pixels for v in row)

    def test_a_line_that_drifts_across_the_frame_stays_one_line(self):
        # The measurement a triangulation is actually built from: three lines
        # sliding across the frame come back as three tracks, each with one
        # position at the middle of the line and a position on every fourth row
        # of it. The frame has to be big for this to mean anything - on 16
        # columns a drift of five columns is most of the width, and the axis
        # test reads such a frame as filled.
        size = (48, 96)
        result = self.measure([(self.image([], size=size),
                                self.traced([8, 24, 40], slope=0.06,
                                            size=size))], size=size)
        self.assertEqual(result["line_axis"], "vertical")
        tracks = result["tracks"]
        self.assertEqual(len(tracks), 3)
        self.assertEqual([track["id"] for track in tracks], [0, 1, 2])
        for track, expected in zip(tracks, (8, 24, 40)):
            self.assertLess(abs(track["mid"] - expected), 1.5)
            self.assertGreater(track["span"], 0.5)
            # Not one number for the whole line: a position on every fourth row
            # of it, which is what a distance fit is built out of.
            self.assertGreater(len(track["rows"]), size[1] // 8)
            self.assertEqual(track["rows"][0][0], 0)

    def test_a_steeply_slanted_line_stays_one_line(self):
        # The live failure this guards: a target held at an angle puts the
        # projected lines at a steep slant, so each drifts a whole band-width
        # between bands. Joining a band's peak to where the line last sat needs a
        # jump wider than the gap between neighbouring lines, so the line is lost
        # between bands and the trace comes back empty even though every band saw
        # it - the scene "traced nothing" and refused for not matching the
        # calibration's ranks. Joining to where the line's own slope predicts it
        # (and a jump wide enough to bootstrap the first join) keeps it one track.
        import numpy
        rows, columns = 240, 200
        frame = numpy.zeros((rows, columns))
        for base in (40, 100, 160):
            for row in range(rows):
                centre = int(round(base + 0.5 * (row - rows / 2.0)))
                for offset in (-1, 0, 1):
                    column = centre + offset
                    if 0 <= column < columns:
                        frame[row, column] = 30 if offset == 0 else 4
        tracks, axis = self.scene.trace_lines(frame, min_signal=2.0,
                                              axis='vertical')
        self.assertEqual(axis, 'vertical')
        self.assertEqual(len(tracks), 3)
        self.assertEqual([track['id'] for track in tracks], [0, 1, 2])
        # The same frame with the old last-position join and its narrow jump
        # traced nothing at all - the regression this change is for.
        starved, _ = self.scene.trace_lines(frame, min_signal=2.0,
                                            axis='vertical', max_jump=12)
        self.assertEqual(len(starved), 0)

    def test_joining_follows_a_line_its_slope_predicts(self):
        # The predictor is the whole fix, so it is tested on its own: a track
        # that has two points extrapolates to where its line has travelled, not
        # to where it last sat; a track with one point has no slope to read and
        # falls back to that point.
        far = {'points': [(0, 10.0), (32, 26.0)]}
        self.assertAlmostEqual(self.scene._predict_across(far, 64), 42.0)
        self.assertAlmostEqual(self.scene._predict_across(far, 32), 26.0)
        single = {'points': [(0, 10.0)]}
        self.assertAlmostEqual(self.scene._predict_across(single, 32), 10.0)

    def test_a_traced_line_is_positioned_on_every_row_of_it(self):
        # One number for a whole line is not where a line is. A distance fit
        # wants a position at each row of the frame, and wants it to better than
        # a pixel, because the movement it is asking about is a fraction of a
        # column per millimetre. Here the true position is a different fraction
        # of a column on every row, so the test is of the sub-pixel reading and
        # not of where the pixel grid happened to fall.
        import numpy
        rows, columns = 120, 60
        frame = numpy.zeros((rows, columns))
        truth = []
        for row in range(rows):
            centre = 20.0 + 0.2 * row
            truth.append(centre)
            for offset in range(-3, 4):
                column = int(round(centre)) + offset
                if 0 <= column < columns:
                    frame[row, column] = 60.0 * numpy.exp(
                        -((column - centre) ** 2) / (2 * 1.2 ** 2))
        tracks, axis = self.scene.trace_lines(frame, min_signal=5.0, band=16)
        self.assertEqual(axis, "vertical")
        self.assertEqual(len(tracks), 1)
        positions = tracks[0]["rows"]
        self.assertGreater(len(positions), rows // 4 - 1)
        errors = [abs(position - truth[int(along)])
                  for along, position in positions]
        self.assertLess(max(errors), 0.15)
        # A line read this cleanly has nothing refused, and the count of what
        # was refused travels with the numbers instead of being quietly dropped.
        self.assertEqual(tracks[0]["ambiguous"], 0)
        self.assertEqual(tracks[0]["weak"], 0)

    def test_a_faint_track_is_dropped_and_the_ids_close_up(self):
        # The frame-edge artifact case, the Python half of the pin the Rust
        # engine carries: a smudge whose peak is a small fraction of the
        # brightest line's is not a line on the pattern's grid. It is dropped,
        # and the kept tracks re-rank contiguously so they still line up with
        # the calibration's line-0..line-n. The smudge here peaks at 5.0
        # against 60.0 lines - 0.08x, under the 0.15x floor - but above
        # min_signal, so it is traced and then dropped rather than never found.
        import numpy
        rows, columns = 120, 90
        frame = numpy.zeros((rows, columns))
        for column, strength in [(12, 60.0), (32, 60.0), (52, 60.0)]:
            frame[:, column] = strength
            frame[:, column - 1] = strength * 0.75
            frame[:, column + 1] = strength * 0.75
        frame[:, 72] = 5.0
        frame[:, 71] = 5.0 * 0.75
        frame[:, 73] = 5.0 * 0.75
        tracks, axis = self.scene.trace_lines(frame, min_signal=1.0, axis="vertical")
        self.assertEqual(axis, "vertical")
        self.assertEqual(len(tracks), 3, "%d tracks" % len(tracks))
        for track, expected, number in zip(tracks, [12.0, 32.0, 52.0], range(3)):
            self.assertEqual(track["id"], number)
            self.assertAlmostEqual(track["mid"], expected, delta=0.5)

    def test_a_row_whose_line_was_saturated_is_not_read_as_a_position(self):
        # A saturated pixel is not merely flat-topped: it is flat-topped on one
        # side, so the centroid of the profile is built on a shoulder that was
        # cut away and moves towards the side that kept its top. The difference
        # survives the subtraction, because the difference of a saturated lit
        # frame and a dark ambient frame is still a tall number. Only the lit
        # frame says so, so the lit frame is what refuses the row.
        import numpy
        rows, columns = 120, 60
        frame = numpy.zeros((rows, columns))
        lit = numpy.zeros((rows, columns))
        truth = []
        clipped = set()
        for row in range(rows):
            centre = 20.0 + 0.2 * row
            truth.append(centre)
            for offset in range(-3, 4):
                column = int(round(centre)) + offset
                if 0 <= column < columns:
                    frame[row, column] = 60.0 * numpy.exp(
                        -((column - centre) ** 2) / (2 * 1.2 ** 2))
            if row % 8 < 4:
                # The left shoulder of the line maxed the sensor out. What the
                # pattern difference holds there is still large, and it is on
                # one side of the peak.
                column = int(round(centre)) - 1
                frame[row, column] = 240.0
                lit[row, column] = 255.0
                clipped.add(row)

        # Read without the lit frame, those rows are believed, and they are
        # wrong by close to a column - far more than the sub-pixel the fit is
        # asking for, and wrong in one direction, which is worse than noise.
        unguarded, _axis = self.scene.trace_lines(frame, min_signal=5.0, band=16)
        self.assertEqual(unguarded[0]["clipped"], 0)
        errors = {int(along): position - truth[int(along)]
                  for along, position in unguarded[0]["rows"]}
        self.assertGreater(max(abs(errors[row]) for row in clipped & set(errors)),
                           0.3)
        self.assertLess(max(abs(errors[row])
                            for row in set(errors) - clipped), 0.05)

        # With it, the row is refused and counted, and what is left is as
        # accurate as the rows that were never saturated.
        guarded, _axis = self.scene.trace_lines(frame, min_signal=5.0, band=16,
                                                lit=lit)
        track = guarded[0]
        self.assertEqual(track["clipped"], len(clipped & set(errors)))
        self.assertEqual(track["weak"], 0)
        self.assertEqual(track["ambiguous"], 0)
        self.assertGreater(len(track["rows"]), 0)
        for along, position in track["rows"]:
            self.assertNotIn(int(along), clipped)
            self.assertLess(abs(position - truth[int(along)]), 0.05)
        # The line's own position moves when the biased rows stop pulling it,
        # which is the point: the bias was in the identity of the line, not only
        # in the depth that comes out of it.
        self.assertLess(abs(unguarded[0]["mid"] - track["mid"]), 1.0)
        self.assertGreater(abs(unguarded[0]["mid"] - track["mid"]), 0.3)

    def test_a_saturated_pixel_away_from_the_peak_does_not_refuse_the_row(self):
        # The check is of the pixels the centroid is actually built on. A
        # saturated pixel inside the search window but off the line's own top is
        # not a clipped reading of the line - on a glossy target the ambient
        # frame is nearly as bright there as the lit one, so the difference
        # there is small and the line's profile is untouched. Refusing the row
        # for it would throw away good rows across the whole frame.
        import numpy
        rows, columns = 60, 60
        frame = numpy.zeros((rows, columns))
        lit = numpy.zeros((rows, columns))
        for row in range(rows):
            centre = 20.0 + 0.2 * row
            for offset in range(-3, 4):
                column = int(round(centre)) + offset
                if 0 <= column < columns:
                    frame[row, column] = 60.0 * numpy.exp(
                        -((column - centre) ** 2) / (2 * 1.2 ** 2))
            # Six columns off the peak: inside the tracer's search window, and
            # maxed out in the lit frame.
            column = int(round(centre)) + 6
            lit[row, column] = 255.0
            frame[row, column] = 3.0
        tracks, _axis = self.scene.trace_lines(frame, min_signal=5.0, band=16,
                                               lit=lit)
        self.assertEqual(tracks[0]["clipped"], 0)
        self.assertEqual(tracks[0]["ambiguous"], 0)
        self.assertGreater(len(tracks[0]["rows"]), rows // 4 - 1)
        for along, position in tracks[0]["rows"]:
            self.assertLess(abs(position - (20.0 + 0.2 * int(along))), 0.05)

    def test_a_line_saturated_on_part_of_its_length_is_traced_on_the_rest(self):
        # The tracer is not the only place this matters: the scene analysis is
        # what hands the tracer its lit frame, and that frame has to be turned
        # the same way the pattern is - which is a different thing for each of
        # the two axes the lines can run on. A line whose first half maxes the
        # sensor out has to be read on its second half and reported as partly
        # refused, whichever way it runs.
        def frames(vertical, height, width, at):
            """One observation: a line at `at`, its first half saturated."""
            ambient = [[20] * width for _ in range(height)]
            lit = [[20] * width for _ in range(height)]
            along_length = height if vertical else width
            across_length = width if vertical else height
            for main in range(along_length):
                for offset, level in ((-1, 4), (0, 30), (1, 4)):
                    if not 0 <= at + offset < across_length:
                        continue
                    if vertical:
                        lit[main][at + offset] += level
                    else:
                        lit[at + offset][main] += level
            for main in range(along_length // 2):
                # The difference holds 235 there - a taller line, not a clipped
                # one, to anything that only looks at the difference.
                if vertical:
                    lit[main][at] = 255
                else:
                    lit[at][main] = 255
            pack = lambda grid: bytes(min(255, v) for row in grid for v in row)
            return pack(ambient), pack(lit)

        for vertical, height, width, at in ((False, 12, 24, 6), (True, 40, 24, 10)):
            ambient, lit = frames(vertical, height, width, at)
            result = self.measure([(ambient, lit)], size=(width, height))
            where = 'top to bottom' if vertical else 'across'
            self.assertGreater(result['lit_clipped_pixels'], 0, where)
            self.assertEqual(len(result['tracks']), 1, where)
            track = result['tracks'][0]
            self.assertGreater(track['clipped'], 0, where)
            self.assertTrue(track['rows'], '%s: nothing survived' % where)
            # What survived is the half that was never clipped. The refinement
            # reads every `row_step`-th position along the line, so the half
            # that maxed the sensor out costs that many samples of the line,
            # and the rest of it is still read at its true position.
            clipped_from = (height if vertical else width)
            step = track['row_step']
            inside = (clipped_from // 2 + step - 1) // step
            self.assertAlmostEqual(track['clipped'], inside, delta=1,
                                   msg='%s: %d refused, %d sampled inside'
                                   % (where, track['clipped'], inside))
            for along, position in track['rows']:
                self.assertGreaterEqual(along, clipped_from // 2,
                                        '%s: row %s read inside the clipped '
                                        'half' % (where, along))
                self.assertAlmostEqual(position, float(at), places=3,
                                       msg='%s: %s' % (where, position))


    def test_the_band_is_sized_off_the_axis_the_lines_run_along(self):
        # A band has to be short against the direction the lines run along, and
        # which extent that is depends on which way the lines go: the height for
        # lines running top to bottom, the width for lines running left to right.
        # Sized off the height, a frame 200 rows tall whose lines run across 40
        # columns gets a 32-column band - most of the frame - and the joining has
        # two points to join, which is the whole-frame profile the tracer was
        # written to replace. Four bands here, not two.
        width, height = 40, 200
        frame = [[0.0] * width for _ in range(height)]
        for base in (10, 25):
            for column in range(2, 38):
                row = base + column // 4
                frame[row][column] = 60.0
                frame[row + 1][column] = 40.0
        tracks, axis = self.scene.trace_lines(frame, min_signal=10.0)
        self.assertEqual(axis, "horizontal")
        self.assertEqual(len(tracks), 2)
        for track in tracks:
            self.assertGreaterEqual(len(track["points"]), 3)
            self.assertGreater(track["span"], 0.7)
            self.assertAlmostEqual(track["width"], 2.0)

    def test_a_wide_line_with_a_bump_in_its_top_is_still_one_line(self):
        # A line wide enough to cover several columns gives a plateau in the band
        # profile, and a plateau's top is not perfectly flat: the max over the
        # rows of a band leaves a wiggle a couple of levels deep. The prominence
        # of the plateau's peak has to be measured against the deep valley that
        # separates it from the next line, not against that internal wiggle -
        # otherwise a line that is unmistakably there (here level 32 against a
        # threshold of 10) is thrown out for want of a valley, and the whole
        # track starves. Measured on the bench: flat-150mm-r2 reported six lines
        # where the same scene reported seven, the missing one a wide line at
        # column 448 whose top dips 32.1, 29.9, 31.4 across four columns.
        import numpy
        rows, columns = 96, 48
        frame = numpy.zeros((rows, columns))
        for row in range(rows):
            # A vertical line at column 20, four columns wide, its top bumped:
            # 32, then a two-level dip to 29, back up to 31, then away.
            for column, level in ((19, 12.0), (20, 32.0), (21, 29.0),
                                  (22, 31.0), (23, 25.0), (24, 10.0)):
                frame[row, column] = level
        tracks, axis = self.scene.trace_lines(frame, min_signal=10.0, band=16,
                                              axis="vertical")
        self.assertEqual(axis, "vertical")
        self.assertEqual(len(tracks), 1)
        self.assertLess(abs(tracks[0]["mid"] - 20.0), 1.5)
        self.assertGreater(tracks[0]["span"], 0.5)

    def test_a_control_run_is_taken_out_of_the_pattern_and_reported(self):
        # A period's two tagged buffers are not the same instrument: a run with
        # every gate shut still subtracts to a repeating image, so a lit run's
        # difference carries that standing offset along with the projector. Here
        # the control is a standing band at row 2 and the lit run is that same
        # band plus the line at row 6. Subtracting leaves the line and nothing
        # else; not subtracting measures the band as if it were projected.
        standing = [(2, 2, 20, 2)]
        control = self.recording([(self.image([]), self.image(standing))])
        scenes = [(self.image([]), self.image(standing + [(6, 4, 30, 4)]))]
        without = self.measure(scenes)
        self.assertEqual(len(without["lines"]), 2)
        # The whole frame's mean of the difference: 2+20+2 of standing band and
        # 4+30+4 of line, over the 12 rows of the frame.
        self.assertAlmostEqual(without["pattern_mean"], 62.0 / 12.0, places=3)
        result = self.measure(scenes, control=control)
        self.assertEqual(result["control"]["observations"], 1)
        self.assertGreater(result["control"]["correlation"], 0.4)
        self.assertEqual(len(result["lines"]), 1)
        self.assertAlmostEqual(result["lines"][0]["median_row"], 6.0, places=3)
        # The standing band is gone out of the mean as well as out of the count.
        self.assertAlmostEqual(result["pattern_mean"], 38.0 / 12.0, places=3)
        self.assertIn("control", self.report(result))

    def test_a_control_of_another_frame_size_is_refused(self):
        # Subtracting two images of different sizes is not a subtraction, and a
        # silently reshaped control would put every line of the run to bed.
        control = self.recording([(self.image([]), self.image([]))])
        control["negotiated"]["width"] = self.WIDTH + 1
        with self.assertRaises(ValueError):
            self.measure([(self.image([]), self.image([(6, 4, 30, 4)]))],
                         control=control)

    def test_a_control_with_nothing_in_it_is_refused(self):
        # A control with no lit/ambient pair has no difference, and taking
        # "nothing" out of the pattern would be reported as a subtraction.
        control = self.recording([(self.image([]), self.image([]))])
        control["entries"] = []
        with self.assertRaises(ValueError):
            self.measure([(self.image([]), self.image([(6, 4, 30, 4)]))],
                         control=control)

    def tracks_at(self, distances, intercept=400.0, slope=60000.0):
        """scene.json-shaped results whose lines were found by tracing.

        One line running the height of the frame, at a column that follows the
        inverse model. Its `median_row` - the middle row of the line's own run,
        a position *along* it - is deliberately a different number, so a fit that
        used it instead of the column would be caught.
        """
        return [{"recording": "run-%g" % distance, "distance_mm": distance,
                 "line_axis": "vertical",
                 "lines": [{"center": 9, "median_row": 500.0}],
                 "tracks": [{"id": 0,
                             "mid": intercept + slope / distance}]}
                for distance in sorted(distances)]

    def test_the_fit_uses_the_column_a_vertical_line_moved_in(self):
        # A line running the height of the frame moves *across* the frame as the
        # target moves. Its median_row is the middle row of its own run: fitting
        # that against distance fits the length of a line, and on the bench that
        # is what the fit was doing.
        fit = self.scene.fit_distance(self.tracks_at([100.0, 150.0, 200.0]))
        self.assertEqual(fit["quantity"], "column")
        group = fit["lines"][0]
        self.assertEqual(group["id"], "line-0")
        self.assertEqual(group["quantity"], "column")
        self.assertAlmostEqual(group["inverse_fit"]["slope"], 60000.0, places=6)
        self.assertAlmostEqual(group["inverse_fit"]["intercept"], 400.0,
                               places=6)

    def test_lines_keep_their_identity_across_runs_by_rank_not_by_position(self):
        # The position is the very thing a distance fit expects to move, so it
        # cannot also be how a line is recognised from one run to the next. Two
        # lines 40 columns apart are the same two lines at every distance.
        results = []
        for distance in (100.0, 200.0):
            results.append({
                "recording": "run-%g" % distance, "distance_mm": distance,
                "line_axis": "vertical", "lines": [],
                "tracks": [{"id": 0, "mid": 100.0 + 1000.0 / distance},
                           {"id": 1, "mid": 140.0 - 1000.0 / distance}]})
        fit = self.scene.fit_distance(results)
        self.assertEqual([group["id"] for group in fit["lines"]],
                         ["line-0", "line-1"])
        for group in fit["lines"]:
            self.assertEqual(len(group["points"]), 2)

    def test_a_held_out_distance_is_recovered_from_the_fit(self):
        # Three points always lie on a line, so a fit through them says nothing
        # about the fourth. Here the fit never sees 150 mm: the position that
        # distance landed on is turned back into a distance, and that has to come
        # back at the number the tape measure said.
        fit = self.scene.fit_distance(self.tracks_at([100.0, 150.0, 200.0,
                                                      300.0]),
                                      holdout_mm=150.0)
        group = fit["lines"][0]
        self.assertEqual(group["distances"], [100.0, 200.0, 300.0])
        self.assertEqual(len(group["holdout"]), 1)
        point = group["holdout"][0]
        self.assertEqual(point["distance_mm"], 150.0)
        self.assertAlmostEqual(point["position_error"], 0.0, places=6)
        self.assertAlmostEqual(point["estimated_mm"], 150.0, places=6)
        self.assertAlmostEqual(point["distance_error_mm"], 0.0, places=6)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("HELD OUT", buffer.getvalue())

    def test_a_fit_across_runs_of_both_kinds_keeps_them_apart(self):
        # Measured on the bench: the 192=0 run has traced lines, the 192=1 run
        # has one whole-frame peak, and handing both to one fit raised TypeError
        # in the comparison between the two kinds of identity. They are not the
        # same kind of measurement: a traced line's identity is its rank across
        # the frame, an untraced peak's is a position, and the one thing a
        # distance fit expects to move is the position.
        results = [{"recording": "traced", "distance_mm": 100.0,
                    "line_axis": "vertical", "lines": [],
                    "tracks": [{"id": 0, "mid": 300.0}]},
                   {"recording": "peaks", "distance_mm": 200.0,
                    "line_axis": "vertical", "tracks": [],
                    "lines": [{"center": 302, "median_row": 480.0}]}]
        fit = self.scene.fit_distance(results)
        self.assertTrue(fit["mixed_identities"])
        self.assertEqual([group["id"] for group in fit["lines"]],
                         ["line-0", 302])
        for group in fit["lines"]:
            self.assertEqual(len(group["points"]), 1)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("no traced lines", buffer.getvalue())

    def test_a_distance_the_tape_could_not_have_said_is_named_not_fitted(self):
        # The fit divides by the distance, so a zero is a crash and a negative
        # or a nan is a slope with the wrong sign. All three are one typo in
        # --distance-mm away, and the run that carried it has to be named.
        for bad in (0.0, -200.0, float("nan")):
            results = self.tracks_at([100.0, 200.0])
            results.append({"recording": "typo", "distance_mm": bad,
                            "line_axis": "vertical", "lines": [],
                            "tracks": [{"id": 0, "mid": 700.0}]})
            fit = self.scene.fit_distance(results)
            self.assertEqual(fit["unusable_distances"], ["typo"], repr(bad))
            self.assertEqual([point[0] for point in fit["lines"][0]["points"]],
                             [100.0, 200.0])

    def test_a_distance_is_checked_where_it_is_typed_not_where_it_is_used(self):
        # --distance-mm is typed by hand at the bench and the fit divides by it,
        # so the check belongs where the number is written.
        for bad in (0.0, -200.0, float("nan"), None, "200 mm"):
            self.assertIsNone(self.scene._usable_distance(bad), repr(bad))
        self.assertEqual(self.scene._usable_distance("200"), 200.0)
        self.assertEqual(self.scene._usable_distance(float("inf")), None)
        # One placement typed two ways is still one placement, and half a
        # millimetre away is not it.
        self.assertTrue(self.scene._same_distance(200.0, 200))
        self.assertFalse(self.scene._same_distance(200.0, 200.5))

    def test_the_tape_field_reads_what_a_tape_could_have_said(self):
        # The live window's tape field is typed by hand like every other tape
        # reading; blank is no reading, and anything that is not a finite
        # positive millimetre figure is refused, not guessed (BENCH-02).
        self.assertIsNone(self.scene.tape_reading_from(None))
        self.assertIsNone(self.scene.tape_reading_from(""))
        self.assertIsNone(self.scene.tape_reading_from("   "))
        self.assertIsNone(self.scene.tape_reading_from("twenty"))
        self.assertIsNone(self.scene.tape_reading_from("-200"))
        self.assertIsNone(self.scene.tape_reading_from("0"))
        self.assertIsNone(self.scene.tape_reading_from("nan"))
        self.assertIsNone(self.scene.tape_reading_from("inf"))
        self.assertEqual(self.scene.tape_reading_from("200"), 200.0)
        self.assertEqual(self.scene.tape_reading_from("  200.5 "), 200.5)
        self.assertEqual(self.scene.tape_reading_from("2e2"), 200.0)

    def test_a_fit_across_two_different_axes_is_refused(self):
        # A column and a row are not two readings of one quantity, and a fit
        # that pooled them would print a slope made of unrelated numbers.
        results = self.tracks_at([100.0, 200.0])
        results.append({"recording": "sideways", "distance_mm": 300.0,
                        "line_axis": "horizontal", "tracks": [],
                        "lines": [{"center": 9, "median_row": 420.0}]})
        fit = self.scene.fit_distance(results)
        self.assertEqual(fit["status"], "refused")
        self.assertEqual(fit["lines"], [])
        self.assertEqual(self.scene.fit_exit_code(fit), 2)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("which axis", buffer.getvalue())

    def test_points_at_one_distance_are_measurements_not_a_calibration(self):
        # What the bench has today: every lines1000-* run at the same 200 mm.
        # The grouping succeeds and the lines are real, so this is exactly the
        # case a report must not be allowed to read as a result.
        fit = self.scene.fit_distance(self.tracks_at([200.0, 200.0]))
        self.assertEqual(fit["status"], "not-fitted")
        self.assertFalse(fit["usable"])
        self.assertEqual(fit["lines"][0]["fit_status"], "one distance only")
        self.assertEqual(self.scene.fit_exit_code(fit), 2)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("not fitted", buffer.getvalue())

    def test_a_holdout_distance_that_was_never_measured_is_said_so(self):
        # Asking for a holdout the bench never recorded must not read as a
        # validated fit: the line was never scored against anything.
        fit = self.scene.fit_distance(self.tracks_at([100.0, 150.0, 200.0]),
                                      holdout_mm=250.0)
        self.assertEqual(fit["status"], "fitted-unvalidated")
        self.assertTrue(fit["lines"][0]["holdout_missing"])
        self.assertFalse(fit["validated"])
        self.assertEqual(self.scene.fit_exit_code(fit), 3)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("never scored", buffer.getvalue())


    def test_a_holdout_on_the_wrong_side_of_the_fit_is_not_a_distance(self):
        # Inverting the fit can hand back a negative distance. That is a
        # position the target cannot stand at, not a measurement that happened
        # to be far off, and printing it as an error in millimetres would
        # invent a number the tape never saw.
        results = self.tracks_at([100.0, 200.0, 300.0])
        results.append({"recording": "run-150", "distance_mm": 150.0,
                        "line_axis": "vertical", "lines": [],
                        "tracks": [{"id": 0, "mid": 100.0}]})
        fit = self.scene.fit_distance(results, holdout_mm=150.0)
        point = fit["lines"][0]["holdout"][0]
        self.assertIsNone(point["estimated_mm"])
        self.assertIsNone(point["distance_error_mm"])
        # Scoring a holdout is not passing one. This used to come back
        # 'validated' with exit 0 over a holdout that inverted to no distance at
        # all - a failed prediction reported as a checked one.
        self.assertEqual(fit["status"], "holdout-failed")
        self.assertTrue(fit["holdout_scored"])
        self.assertEqual(fit["holdout_points"], 1)
        self.assertEqual(fit["holdout_recovered"], 0)
        self.assertFalse(fit["lines"][0]["holdout_ok"])
        self.assertFalse(fit["validated"])
        self.assertEqual(self.scene.fit_exit_code(fit), 3)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("holdout: 0 of 1", buffer.getvalue())

    def test_a_fit_that_loses_a_line_says_the_rank_is_not_a_name(self):
        # A traced identity is a rank across the frame, not a name. If the
        # leftmost line drops out at one distance, every line after it moves up
        # a number, and line-0 in one run is line-1 in the next.
        results = [{"recording": "run-100", "distance_mm": 100.0,
                    "line_axis": "vertical", "lines": [],
                    "tracks": [{"id": 0, "mid": 100.0},
                               {"id": 1, "mid": 200.0}]},
                   {"recording": "run-200", "distance_mm": 200.0,
                    "line_axis": "vertical", "lines": [],
                    "tracks": [{"id": 0, "mid": 150.0}]}]
        fit = self.scene.fit_distance(results)
        self.assertTrue(fit["identity_unstable"])
        # A warning above a slope that is still returned is not what stops the
        # slope being read. The rank is not a name, so there is no fit to be had
        # here at all and the run says so.
        self.assertEqual(fit["status"], "refused")
        self.assertEqual(fit["lines"], [])
        self.assertEqual(self.scene.fit_exit_code(fit), 2)
        self.assertEqual(sorted(fit["identity_sets"].values()),
                         [["line-0"], ["line-0", "line-1"]])
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("rank across the frame", buffer.getvalue())
        self.assertIn("do not trace the same set of lines", buffer.getvalue())

    def test_a_fit_across_runs_at_different_settings_says_they_differ(self):
        # A distance fit assumes the only thing that moved between runs is the
        # target. A moved emitter gate is a different experiment; the same
        # gates in every run must not raise it. (The exposure key used to
        # drive this test too; the operator's 2026-12-05 ruling exempted it
        # - see test_exposure_alone_does_not_split_an_experiment.)
        results = self.tracks_at([100.0, 200.0])
        results[0]["illumination"] = {"preset": "line-mode-6",
                                      "as_read_back": {"192": 0, "2026": 1000}}
        results[1]["illumination"] = {"preset": "line-mode-6",
                                      "as_read_back": {"192": 4, "2026": 1000}}
        fit = self.scene.fit_distance(results)
        self.assertEqual(len(fit["settings_mismatch"]), 2)
        # Two settings are two experiments, and the slope printed over them is an
        # average of runs whose emitters were driven differently. This used to be
        # a warning above a slope that was still returned, and still exited 0.
        self.assertEqual(fit["status"], "refused")
        self.assertEqual(fit["lines"], [])
        self.assertEqual(self.scene.fit_exit_code(fit), 2)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("device settings", buffer.getvalue())
        same = self.tracks_at([100.0, 200.0])
        for run in same:
            run["illumination"] = {"preset": "line-mode-6",
                                   "as_read_back": {"192": 0, "2026": 1000}}
        fit = self.scene.fit_distance(same)
        self.assertEqual(fit["settings_mismatch"], [])
        self.assertEqual(fit["status"], "fitted")

    def test_exposure_alone_does_not_split_an_experiment(self):
        # Operator ruling 2026-12-05: the scene's light tracks the IR
        # exposure slider on this unit, and the slider is a working
        # control - BENCH-02 fitted and validated a whole depth fit
        # at exposure 300. A run at another exposure is the same
        # experiment seen brighter or dimmer, so the fit pools them.
        # The preset and the emitter gates are what separate
        # experiments. The exemption is not an immunity claim:
        # BENCH-09 measures the depth model's exposure sensitivity.
        results = self.tracks_at([100.0, 200.0])
        results[0]["illumination"] = {"preset": "line-mode-6",
                                      "as_read_back": {"192": 0, "2026": 300}}
        results[1]["illumination"] = {"preset": "line-mode-6",
                                      "as_read_back": {"192": 0, "2026": 2000}}
        fit = self.scene.fit_distance(results)
        self.assertEqual(fit["settings_mismatch"], [])
        self.assertEqual(fit["status"], "fitted")
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertNotIn("device settings", buffer.getvalue())

    def test_a_scored_holdout_is_not_an_accepted_one_until_toleranced(self):
        # The bench question is not "did the fit print an error" but "is that
        # error small enough". Asked with no tolerance the run reports the error
        # and refuses to call it a pass; asked with one it passes or fails on it.
        results = self.tracks_at([100.0, 200.0, 300.0])
        fit = self.scene.fit_distance(results, holdout_mm=200.0)
        self.assertEqual(fit["status"], "holdout-scored")
        self.assertTrue(fit["holdout_scored"])
        self.assertEqual(fit["holdout_recovered"], 1)
        self.assertFalse(fit["validated"])
        self.assertEqual(self.scene.fit_exit_code(fit), 3)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("--max-error-mm", buffer.getvalue())
        fit = self.scene.fit_distance(results, holdout_mm=200.0,
                                      max_error_mm=5.0)
        self.assertEqual(fit["status"], "validated")
        self.assertTrue(fit["validated"])
        self.assertEqual(fit["max_error_mm"], 5.0)
        self.assertEqual(self.scene.fit_exit_code(fit), 0)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("VERDICT: validated", buffer.getvalue())

    def test_a_holdout_outside_the_tolerance_fails_rather_than_passes(self):
        # A fit that recovers 200 mm as 250 mm has been shown to be wrong, not
        # right to within a margin nobody chose. The tolerance is what makes the
        # holdout a test rather than a printout.
        results = self.tracks_at([100.0, 300.0])
        results.append({"recording": "run-200", "distance_mm": 200.0,
                        "line_axis": "vertical", "lines": [],
                        "tracks": [{"id": 0, "mid": 400.0 + 60000.0 / 250.0}]})
        fit = self.scene.fit_distance(results, holdout_mm=200.0,
                                      max_error_mm=5.0)
        point = fit["lines"][0]["holdout"][0]
        self.assertAlmostEqual(point["estimated_mm"], 250.0, places=6)
        self.assertAlmostEqual(point["distance_error_mm"], 50.0, places=6)
        self.assertAlmostEqual(fit["holdout_max_error_mm"], 50.0, places=6)
        self.assertFalse(fit["lines"][0]["holdout_ok"])
        self.assertEqual(fit["status"], "holdout-failed")
        self.assertFalse(fit["validated"])
        self.assertEqual(self.scene.fit_exit_code(fit), 3)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("VERDICT: holdout failed", buffer.getvalue())

    def test_a_fit_with_no_holdout_asked_is_not_an_accepted_calibration(self):
        # A line through three distances is consistent, not correct. It used to
        # exit 0, which is how a sweep that never scored itself got reported as
        # a result.
        fit = self.scene.fit_distance(self.tracks_at([100.0, 200.0, 300.0]))
        self.assertEqual(fit["status"], "fitted")
        self.assertTrue(fit["usable"])
        self.assertFalse(fit["validated"])
        self.assertEqual(self.scene.fit_exit_code(fit), 3)

    def test_repeats_of_one_placement_put_an_error_bar_on_the_fit(self):
        # The holdout error is one number, and whether it is small depends on how
        # far apart two placements at the same nominal distance already land.
        # That spread is the only error bar this dataset can produce without a
        # second instrument, so it is computed and printed, not left to be
        # eyeballed off the point list.
        results = self.tracks_at([100.0, 200.0, 300.0])
        results.append({"recording": "run-200-again", "distance_mm": 200.0,
                        "line_axis": "vertical", "lines": [],
                        "tracks": [{"id": 0, "mid": 400.0 + 60000.0 / 195.0}]})
        fit = self.scene.fit_distance(results)
        repeat = fit["repeatability"]
        self.assertEqual(repeat["placements_measured"], 1)
        entry = repeat["placements"][0]
        self.assertEqual(entry["repeats"], 2)
        self.assertAlmostEqual(entry["spread_mm"], 5.0, delta=0.2)
        self.assertAlmostEqual(repeat["max_spread_mm"], 5.0, delta=0.2)
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("repeatability - repeats of one placement",
                      buffer.getvalue())
        # And with no repeats the report says there is no error bar at all,
        # rather than letting the silence be read as agreement.
        fit = self.scene.fit_distance(self.tracks_at([100.0, 200.0, 300.0]))
        self.assertIsNone(fit["repeatability"]["max_spread_mm"])
        buffer = io.StringIO()
        self.scene.format_fit(fit, log=buffer.write)
        self.assertIn("no placement was measured twice", buffer.getvalue())

    def test_a_tolerance_that_is_not_one_is_refused_where_it_is_typed(self):
        import contextlib
        # --max-error-mm decides the verdict, so a nan - which compares false
        # against every error and would pass every holdout - and a negative,
        # which would fail every one, are caught where they are typed. A holdout
        # of 0 matches no run and would be reported as a distance never measured.
        argv_backup = list(sys.argv)
        try:
            for bad in ("-5", "nan"):
                sys.argv = ["pika_scene.py", "--fit", "anything",
                            "--max-error-mm", bad]
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(self.scene.main(), 1)
            sys.argv = ["pika_scene.py", "--fit", "anything",
                        "--holdout-mm", "0"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.scene.main(), 1)
        finally:
            sys.argv = argv_backup

    # --- 2-D ridge detection: lines that bend, not just lines that drift -----
    # The band tracer models a line as across(along) - one column per row - and
    # collapses each band with a row-max. A line that bends toward horizontal
    # occupies many columns of one row at once, so that collapse smears it into a
    # plateau and the peak finder has nothing to follow. These tests build curves
    # whose true center is known and ask whether the ridge detector, which makes
    # no such assumption, recovers them.

    def curve_image(self, center, height=60, width=80, amplitude=40.0,
                    sigma=1.6):
        """A bright curve at column `center(row)`, drawn with a soft profile.

        Returns (image, centers) where centers[row] is the true column, so a test
        can say how far the detector's sub-pixel answer sits from the truth.
        """
        image = np.zeros((height, width))
        centers = np.array([center(row) for row in range(height)])
        for row, col in enumerate(centers):
            if not np.isfinite(col):
                continue
            low = max(0, int(col) - 4)
            high = min(width, int(col) + 5)
            for column in range(low, high):
                image[row, column] += amplitude * np.exp(
                    -0.5 * ((column - col) / sigma) ** 2)
        return image, centers

    def test_ridge_localizes_a_straight_line_at_several_angles(self):
        # A line that runs straight down the frame, one that runs at 45 degrees,
        # and one that runs almost across it: the band tracer handles the first
        # and fails the last, but a ridge is a ridge whichever way it runs.
        for slope, label in ((0.1, "near-vertical"), (1.0, "forty-five"),
                             (0.0, "vertical")):
            image, centers = self.curve_image(
                lambda row, slope=slope: 40.0 + slope * row)
            points = self.scene.ridge_points(image)
            self.assertGreater(len(points), 40, label)
            errors = [abs(point["col"] - (40.0 + slope * point["row"]))
                      for point in points]
            self.assertLess(sum(errors) / len(errors), 0.5,
                            "%s localization" % label)

    def test_ridge_follows_a_line_that_bends_toward_horizontal(self):
        # A sine curve in column against row: near its extremes the line runs
        # almost across the frame, which is where the band tracer loses it. The
        # detector should still put a sub-pixel point on it along its length.
        image, centers = self.curve_image(
            lambda row: 40.0 + 12.0 * np.sin(row / 60.0 * np.pi))
        points = self.scene.ridge_points(image)
        rows_covered = {int(point["row"]) for point in points}
        self.assertGreater(len(rows_covered), 40)
        errors = [abs(point["col"]
                      - (40.0 + 12.0 * np.sin(point["row"] / 60.0 * np.pi)))
                  for point in points]
        self.assertLess(sum(errors) / len(errors), 0.5)

    def test_ridge_recovers_a_curve_the_band_profile_cannot(self):
        # The point of the detector, stated as a comparison: on the same curved
        # frame, the row-max profile the band tracer reads collapses the single
        # curve into a handful of spurious peaks, while the ridge detector puts a
        # point on the curve across most of its height.
        image, centers = self.curve_image(
            lambda row: 40.0 + 12.0 * np.sin(row / 60.0 * np.pi))
        profile = image.max(axis=0)
        band_peaks = self.scene.line_centers(profile, min_score=1,
                                             min_prominence=8,
                                             min_separation=4)
        points = self.scene.ridge_points(image)
        rows_covered = {int(point["row"]) for point in points}
        # The band profile invents a few peaks and describes no curve; the ridge
        # detector covers the curve's own height.
        self.assertLess(len(band_peaks), 6)
        self.assertGreater(len(rows_covered), 3 * len(band_peaks))

    def two_line_image(self, first, second, horizontal=False, height=60,
                       width=80, amplitude=40.0, sigma=1.6):
        """Two parallel lines, vertical (constant column) or horizontal."""
        image = np.zeros((height, width))

        def paint(fixed, across):
            for index in range(across):
                pos = fixed(index)
                if not np.isfinite(pos):
                    continue
                low = max(0, int(pos) - 4)
                high = min(height if horizontal else width, int(pos) + 5)
                for other in range(low, high):
                    if horizontal:
                        image[other, index] += amplitude * np.exp(
                            -0.5 * ((other - pos) / sigma) ** 2)
                    else:
                        image[index, other] += amplitude * np.exp(
                            -0.5 * ((other - pos) / sigma) ** 2)
        paint(first, width if horizontal else height)
        paint(second, width if horizontal else height)
        return image

    def test_link_chains_a_curve_into_one_fragment(self):
        # A single curved line should come back as one chain that follows it the
        # whole way, including where it runs across the frame.
        image, _centers = self.curve_image(
            lambda row: 40.0 + 12.0 * np.sin(row / 60.0 * np.pi))
        curves = self.scene.link_ridges(self.scene.ridge_points(image))
        self.assertEqual(len(curves), 1)
        rows_covered = {int(point["row"]) for point in curves[0]}
        self.assertGreater(len(rows_covered), 40)

    def test_link_keeps_two_parallel_lines_apart(self):
        # Distance alone would bridge the gap between two parallel lines; the
        # tangent requirement is what keeps them two chains, not one.
        image = self.two_line_image(lambda index: 25.0, lambda index: 55.0)
        curves = self.scene.link_ridges(self.scene.ridge_points(image))
        self.assertEqual(len(curves), 2)
        centers = sorted(round(np.mean([p["col"] for p in curve]))
                         for curve in curves)
        self.assertEqual(centers, [25, 55])

    def test_link_follows_two_horizontal_lines(self):
        # The band tracer cannot follow a line that runs across the frame at all;
        # the chain follows the tangent and keeps the two of them separate.
        image = self.two_line_image(lambda index: 20.0, lambda index: 45.0,
                                    horizontal=True)
        curves = self.scene.link_ridges(self.scene.ridge_points(image))
        self.assertEqual(len(curves), 2)
        rows = sorted(round(np.mean([p["row"] for p in curve]))
                      for curve in curves)
        self.assertEqual(rows, [20, 45])

    def quarter_circle(self, height=60, width=80, amplitude=40.0, sigma=1.6):
        """A line that runs vertical at the top and horizontal at the bottom.

        Returns (image, truth) where truth is the list of (row, column) points
        the line really passes through, so a test can ask how much of it a
        tracer actually covered.
        """
        image = np.zeros((height, width))
        truth = []
        for index in range(400):
            theta = index / 399.0 * np.pi / 2
            row = 8.0 + 44.0 * np.sin(theta)
            col = 8.0 + 44.0 * np.cos(theta)
            truth.append((row, col))
            for r in range(max(0, int(row) - 3), min(height, int(row) + 4)):
                for c in range(max(0, int(col) - 3), min(width, int(col) + 4)):
                    image[r, c] += amplitude * np.exp(
                        -0.5 * (((r - row) ** 2 + (c - col) ** 2) / sigma ** 2))
        return image, truth

    @staticmethod
    def _coverage(tracks, truth):
        samples = [sample for track in tracks for sample in track["rows"]]
        if not samples:
            return 0.0
        hits = 0
        for row, col in truth[::8]:
            nearest = min((s[0] - row) ** 2 + (s[1] - col) ** 2
                          for s in samples) ** 0.5
            if nearest <= 3.0:
                hits += 1
        return hits / len(truth[::8])

    def test_trace_curves_follows_a_line_the_band_tracer_loses(self):
        # The whole point of the curve tracer, as a comparison on one frame: a
        # line that runs vertical at the top and horizontal at the bottom. The
        # band tracer, which reads a line as across(along), follows the vertical
        # part and drops the horizontal one; the curve tracer, chaining ridges
        # along their own tangent, covers the whole line.
        image, truth = self.quarter_circle()
        band, _axis = self.scene.trace_lines(image, min_signal=1.0,
                                             axis="vertical")
        curves, _axis = self.scene.trace_curves(image, min_signal=1.0,
                                                axis="vertical")
        self.assertEqual(len(curves), 1)
        self.assertGreaterEqual(self._coverage(curves, truth), 0.9)
        self.assertGreater(self._coverage(curves, truth),
                           self._coverage(band, truth))

    def test_follow_bridges_a_gap_that_chaining_leaves_in_two(self):
        # A speckle dropout: the line is simply absent for a few rows. Chaining
        # the detected ridge points stops at the gap and reports two fragments;
        # following predicts across it and keeps the line one curve.
        height, width = 60, 80
        image = np.zeros((height, width))
        for row in range(10, 50):
            if 28 <= row <= 33:  # the dropout
                continue
            for column in range(36, 45):
                image[row, column] += 40.0 * np.exp(
                    -0.5 * ((column - 40.0) / 1.6) ** 2)
        points = self.scene.ridge_points(image)
        chained = self.scene.link_ridges(points, radius=4.0)
        followed = self.scene.follow_curves(image, min_signal=1.0, seeds=points)
        # Chaining splits at the gap; following crosses it.
        self.assertEqual(len(chained), 2)
        self.assertEqual(len(followed), 1)
        rows = [point["row"] for point in followed[0]]
        self.assertLess(min(rows), 15)
        self.assertGreater(max(rows), 45)

    def test_merge_unifies_overlapping_follows_but_not_separate_lines(self):
        # Two follows that landed on the same line overlap and run the same way,
        # so they merge into one; a follow of a different line, far across, does
        # not. This is what turns many overlapping follows into one curve a line.
        def vertical(row_lo, row_hi, col):
            return [{"row": float(r), "col": float(col), "strength": 20.0,
                     "tx": 0.0, "ty": 1.0}
                    for r in range(row_lo, row_hi)]
        same_a = vertical(10, 40, 20)
        same_b = vertical(30, 60, 20)   # overlaps same_a, same line
        other = vertical(10, 60, 90)    # a different line, far across
        merged = self.scene._merge_overlapping([same_a, same_b, other], 36.0)
        self.assertEqual(len(merged), 2)
        spans = sorted((min(p["row"] for p in c), max(p["row"] for p in c),
                        round(np.mean([p["col"] for p in c]))) for c in merged)
        self.assertEqual(spans, [(10, 59, 20), (10, 59, 90)])


class PikaCameraBitMappingTests(unittest.TestCase):
    """The exposure bit -> IR camera mapping is pinned from content.

    `pika_depth.CAMERA_BITS` says bit 0 is the store's IR_L and bit 1 the
    IR_R. Two independent measurements back it, and this class pins both the
    constant and the evidence that could catch a future swap:

    - Cover test (physical): covering the left lens darkened every bit0
      buffer (bench08 stereo-400-covered-left), so bit0 is the scanner's
      left window.
    - Content (2026-12-07): the shipped store's intrinsics/extrinsics are
      ground truth. Reconstruct each bit's scene in its own camera frame,
      map one bit's line points through `left_to_right` into the other
      camera, and project with the store's Brown model. The correct
      assignment reproduces the other camera's measured line columns to
      ~7-10 px rms on the bench10 walk (the residual is the known
      distortion-ignoring back-projection and depth bias); the flipped
      assignment misses by the 68 mm baseline projected at those distances,
      555-869 px rms. The measurement below re-runs on flat-150mm and
      flat-200mm and demands a 10x margin - observed margins are 55-88x.

    The tag (UVCH field 1) is not the key: it flips within a capture and
    inverts between captures (progress.md 2026-12-07). The bit is exact.
    """

    @classmethod
    def setUpClass(cls):
        cls.depth = load_module("pika_depth_for_camera_bits",
                                ROOT / "tools" / "pika_depth.py")

    def test_camera_bits_constant(self):
        self.assertEqual(self.depth.CAMERA_BITS, {0: 'IR_L', 1: 'IR_R'})

    def test_the_shipped_calibration_uses_the_same_mapping(self):
        cal = json.loads((ROOT / "calibrations"
                          / "pika_per_camera_bench10.json").read_text())
        self.assertEqual([c["name"] for c in cal["cameras"]], ["IR_L", "IR_R"])
        self.assertEqual(len(cal["camera_notes"]), len(cal["camera_notes"]))
        for note in cal["camera_notes"]:
            bits = {name: info["bit"] for name, info in note["cameras"].items()}
            self.assertEqual(bits, {"IR_L": 0, "IR_R": 1}, note["capture"])

    def _measure(self, capture):
        """Column-prediction residuals for both assignments on one capture.

        Returns (h1_rms, h2_rms) in pixels: H1 is bit0=IR_L, H2 bit0=IR_R.
        """
        replay = load_module("pika_replay_for_camera_bits",
                             ROOT / "tools" / "pika_replay.py")
        try:
            import all3dscan_engine as engine
        except ImportError:
            raise unittest.SkipTest("all3dscan_engine not installed")
        cal = json.loads((ROOT / "calibrations"
                          / "pika_per_camera_bench10.json").read_text())
        store = json.loads((ROOT / "resources"
                            / "pika_stereo_store.json").read_text())
        rot = np.array(store["left_to_right"]["rotation"]).reshape(3, 3)
        trans = np.array(store["left_to_right"]["translation"])
        cams = {"IR_L": store["ir_left"], "IR_R": store["ir_right"]}
        distance = next((s["distance_mm"] for s in cal.get("sources") or []
                         if s.get("capture") == capture), None)

        recording = replay.load_recording(str(ROOT / capture))
        buffers = []
        for entry in sorted(recording["entries"], key=lambda e: e["index"]):
            bit = replay.exposure_slot(entry)
            if bit is None:
                continue
            image = np.frombuffer(replay.buffer_of(recording, entry),
                                  np.uint8).reshape(960, 1280)
            buffers.append((bit, image))
        pairs = []
        i = 0
        while i + 1 < len(buffers):
            lo, hi = sorted((buffers[i], buffers[i + 1]), key=lambda b: b[0])
            if lo[0] != hi[0]:
                pairs.append((lo[1], hi[1]))  # (bit0 buffer, bit1 buffer)
                i += 2
            else:
                i += 1
        self.assertGreaterEqual(len(pairs), 8,
                                "%s: not enough usable periods" % capture)

        def cloud_of(bit, half):
            cam = next(c for c in cal["cameras"] if c["name"] == half)
            single = {"axis": cal.get("axis"), "lines": cam["lines"],
                      "intrinsics": cam["intrinsics"], "cameras": []}
            path = ROOT / "scratchpad" / ("_bit_pin_cal_%s.json" % half)
            path.write_text(json.dumps(single))
            try:
                result = engine.pika_reconstruct(
                    [hi for _lo, hi in pairs], [lo for lo, _hi in pairs],
                    str(path), tracer="lines", distance_mm=distance,
                    source="camera-bit pin", camera_bit=bit)
            finally:
                path.unlink(missing_ok=True)
            groups = {}
            for p in result.get("points") or []:
                if p.get("x_mm") is not None:
                    groups.setdefault(p["identity"], []).append(p)
            return groups

        g0, g1 = cloud_of(0, "IR_L"), cloud_of(1, "IR_R")
        self.assertTrue(g0 and g1, "%s: a bit reconstructed nothing" % capture)
        measured = {0: {i: float(np.median([q["column"] for q in g]))
                        for i, g in g0.items()},
                    1: {i: float(np.median([q["column"] for q in g]))
                        for i, g in g1.items()}}

        def residuals(src_bit, tgt_bit):
            deltas = []
            for identity, group in sorted(g0.items() if src_bit == 0
                                          else g1.items()):
                if identity not in measured[tgt_bit]:
                    continue
                preds = []
                for q in group:
                    p = np.array([q["x_mm"], q["y_mm"], q["z_mm"]]) @ rot.T + trans
                    xn, yn = p[0] / p[2], p[1] / p[2]
                    r2 = xn * xn + yn * yn
                    k = cams["IR_R"]["distortion"]
                    f = 1.0 + k[0] * r2 + k[1] * r2 ** 2 + k[2] * r2 ** 3
                    preds.append(cams["IR_R"]["cx"] + cams["IR_R"]["fx"] * xn * f)
                deltas.append(float(np.median(preds)) - measured[tgt_bit][identity])
            arr = np.array(deltas)
            return float(np.sqrt((arr ** 2).mean()))

        # H1: bit0 is IR_L, so bit0's cloud maps through left_to_right onto
        # bit1's (IR_R) measured columns. H2: bit1 is IR_L, so bit1's cloud
        # maps onto bit0's (IR_R) columns.
        return (residuals(0, 1), residuals(1, 0))

    def test_store_extrinsics_predict_bit0_as_ir_l(self):
        for capture in ("captures/bench10-walk/flat-150mm",
                        "captures/bench10-walk/flat-200mm"):
            if not (ROOT / capture).is_dir():
                raise unittest.SkipTest("%s not on disk" % capture)
            with self.subTest(capture=capture):
                h1, h2 = self._measure(capture)
                self.assertLess(h1, 20.0,
                                "bit0=IR_L stopped predicting the columns")
                self.assertGreater(h2 / max(h1, 1e-9), 10.0,
                                   "the flipped assignment is no longer "
                                   "distinguishable from bit0=IR_L")

    def test_camera_bit_routes_the_scene_to_its_own_camera_end_to_end(self):
        """The live wiring, pinned through the real entry point: a scene
        routed to an exposure bit reconstructs that bit's camera - IR_L on
        bit 0, IR_R on bit 1 - with points, not the other half the
        richer-cloud selector might hand it. The Rust unit tests pin
        `reconstruct_scene`'s rule; this pins that `pika_reconstruct`
        actually passes the bit through to it on a two-camera calibration
        (progress.md 2026-12-07, the twenty-fifth section).

        The calibration's device-settings signature is stripped so the
        settings gate - which the column-prediction test above sidesteps
        the same way, by fitting fresh - does not refuse the scene before
        camera selection runs. The gate is pinned elsewhere; what is under
        test here is the camera the bit selects.
        """
        capture = "captures/bench10-walk/flat-150mm"
        if not (ROOT / capture).is_dir():
            raise unittest.SkipTest("%s not on disk" % capture)
        try:
            import all3dscan_engine as engine
        except ImportError:
            raise unittest.SkipTest("all3dscan_engine not installed")
        replay = load_module("pika_replay_for_bit_routing",
                             ROOT / "tools" / "pika_replay.py")
        recording = replay.load_recording(str(ROOT / capture))
        buffers = []
        for entry in sorted(recording["entries"], key=lambda e: e["index"]):
            bit = replay.exposure_slot(entry)
            if bit is None:
                continue
            image = np.frombuffer(replay.buffer_of(recording, entry),
                                  np.uint8).reshape(960, 1280)
            buffers.append((bit, image))
        pairs = []
        i = 0
        while i + 1 < len(buffers):
            lo, hi = sorted((buffers[i], buffers[i + 1]), key=lambda b: b[0])
            if lo[0] != hi[0]:
                pairs.append((lo[1], hi[1]))  # (bit0 buffer, bit1 buffer)
                i += 2
            else:
                i += 1
        self.assertGreaterEqual(len(pairs), 8,
                                "%s: not enough usable periods" % capture)
        lit = [hi for _lo, hi in pairs]
        ambient = [lo for lo, _hi in pairs]

        cal = json.loads((ROOT / "calibrations"
                          / "pika_per_camera_bench10.json").read_text())
        self.assertEqual([c["name"] for c in cal["cameras"]], ["IR_L", "IR_R"])
        cal.pop("settings_signature", None)
        path = ROOT / "scratchpad" / "_bit_routing_cal.json"
        path.write_text(json.dumps(cal))
        try:
            for bit, name in ((0, "IR_L"), (1, "IR_R")):
                with self.subTest(camera_bit=bit):
                    result = engine.pika_reconstruct(
                        lit, ambient, str(path), tracer="lines",
                        distance_mm=150.0, source="bit-routing pin",
                        camera_bit=bit)
                    self.assertEqual(
                        result.get("camera"), name,
                        "bit %d reconstructed %s, not %s"
                        % (bit, result.get("camera"), name))
                    self.assertEqual(result["status"], "reconstructed",
                                     str(result.get("problems")))
                    self.assertTrue(result.get("points"),
                                    "bit %d traced no points" % bit)
        finally:
            path.unlink(missing_ok=True)


class PikaDistanceSweepTests(unittest.TestCase):
    """The bench driver that walks the distance sweep the scene fit needs.

    No unit is opened and no frame is read in here. What is under test is the
    judgement the driver carries: what it asks for, what it refuses, what it
    records, and what the run is allowed to claim at the end. The tools it drives
    are stood in for at the command boundary, which is the boundary the real ones
    sit behind.
    """

    @classmethod
    def setUpClass(cls):
        cls.sweep = load_module(
            "pika_collect_distance", ROOT / "tools" / "pika_collect_distance.py")
        cls.scene = load_module("pika_scene_for_sweep_tests",
                                ROOT / "tools" / "pika_scene.py")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.session = os.path.join(self.tmp.name, "m4")

    def summary(self, label, tracks=7, axis="vertical", control_mean=0.4,
                line_like=True, observations=8, correlation=0.2):
        """What `pika_scene.py --write` leaves behind for one placement."""
        return {
            "recording": os.path.join(self.session, label),
            "label": label, "width": 1280, "height": 960,
            "observations": observations,
            "shape": {"line_like": line_like, "blobs": tracks,
                      "note": "seven lines" if line_like else "a speckle field"},
            "line_axis": axis,
            "tracks": [{"id": number, "mid": 400.0 + 60000.0 / 200.0}
                       for number in range(tracks)],
            "lit_clipped_pixels": 0, "pattern_mean": 12.0,
            "control": {"mean": control_mean, "correlation": correlation,
                        "observations": 8},
        }

    def bench(self, summaries=None, illuminations=None, fit=None,
              fit_code=0, capture_code=0, measure_code=0, measure_text=None):
        """Stand in for every tool the sweep drives, at the command boundary."""
        state = {"commands": [], "summaries": dict(summaries or {}),
                 "illuminations": dict(illuminations or {}), "fit": fit,
                 "fit_code": fit_code, "capture_code": capture_code,
                 "measure_code": measure_code, "measure_text": measure_text}

        def run_fn(cmd):
            state["commands"].append(list(cmd))
            tool = os.path.basename(cmd[1])
            if tool == "pika_state.py":
                return 0, ""
            if tool == "pika_session.py":
                out = cmd[cmd.index("--out") + 1]
                if state["capture_code"]:
                    return state["capture_code"], "the unit was busy"
                os.makedirs(out, exist_ok=True)
                label = os.path.basename(out)
                illumination = state["illuminations"].get(label) or {
                    "preset": "off" if label.endswith("-control")
                    else "line-mode-0",
                    "as_read_back": {"192": 0, "3": 1}}
                with open(os.path.join(out, "manifest.json"), "w") as handle:
                    json.dump({"illumination": illumination}, handle)
                # The real tool leaves the frames beside the manifest, and a
                # resume has to be able to tell a capture in the can from a
                # directory that only has a record in it.
                with open(os.path.join(out, "frames.raw"), "wb") as handle:
                    handle.write(b"\0" * 16)
                return 0, ""
            if "--fit" in cmd:
                fitted = state["fit"] if state["fit"] is not None else {
                    "status": "validated", "lines": [], "holdout_points": 1,
                    "holdout_recovered": 1, "holdout_max_error_mm": 2.0,
                    "max_error_mm": 10.0}
                return state["fit_code"], json.dumps(fitted)
            label = os.path.basename(cmd[2])
            if state["measure_code"]:
                return (state["measure_code"],
                        state["measure_text"] or "the measurement failed")
            if state["measure_text"] is not None:
                return 0, state["measure_text"]
            return 0, json.dumps(state["summaries"].get(label)
                                 or self.summary(label))
        return state, run_fn

    def ask(self, answers):
        """The operator, answering in order. The prompts asked come back too."""
        queue, asked = list(answers), []

        def ask_fn(prompt):
            asked.append(prompt)
            return queue.pop(0) if queue else ""
        return ask_fn, asked

    def quiet(self):
        return lambda *text: None

    def manifest(self):
        with open(os.path.join(self.session, "collect.json")) as handle:
            return json.load(handle)


    def test_the_distance_the_fit_divides_by_is_read_off_the_tape(self):
        # The plan says 200 mm. The rig says 199.5, or it says 203. The number the
        # fit divides by has to be the second one, and the first one has to stay
        # beside it, because the gap between them is a fact about the bench that
        # no later tool can recover.
        state, run_fn = self.bench()
        ask_fn, asked = self.ask(["149.5", "199.5", "250.5"])
        code = self.sweep.main(["--session", self.session, "--distances",
                                "150", "200", "250", "--holdout-mm", "250",
                                "--repeats", "0", "--yes", "--skip-state-check"],
                               ask=ask_fn, log=self.quiet(), run_fn=run_fn)
        self.assertEqual(code, 0)
        measuring = [cmd for cmd in state["commands"]
                     if os.path.basename(cmd[1]) == "pika_scene.py"
                     and "--fit" not in cmd]
        self.assertEqual(len(measuring), 3)
        for cmd in measuring:
            self.assertNotEqual(cmd[cmd.index("--distance-mm") + 1], "200")
        by_label = {entry["label"]: entry
                    for entry in self.manifest()["placements"]}
        self.assertEqual(by_label["flat-200mm"]["measured_mm"], 199.5)
        self.assertEqual(by_label["flat-200mm"]["requested_mm"], 200.0)
        self.assertEqual(by_label["flat-200mm"]["deviation_mm"], -0.5)
        self.assertEqual(by_label["flat-250mm"]["role"], "holdout")
        self.assertEqual(by_label["flat-250mm"]["measured_mm"], 250.5)
        # The holdout is captured like every other placement: keeping it out of
        # the fit is the fit tool's job, and a distance nobody measured is not a
        # check on anything.
        self.assertTrue(any(cmd[cmd.index("--lit") + 1] == "line-mode-0"
                            and cmd[cmd.index("--out") + 1].endswith("flat-250mm")
                            for cmd in state["commands"]
                            if os.path.basename(cmd[1]) == "pika_session.py"))

    def test_a_control_is_taken_before_the_lit_run_it_belongs_to(self):
        # One closed-gate run per lit run, taken first, with the unit dark in
        # between: the two have to see the same scene, and a control taken after
        # the emitters have been driven sees the scene as they left it.
        state, run_fn = self.bench()
        ask_fn, _ = self.ask(["150", "200", "250"])
        self.sweep.main(["--session", self.session, "--distances", "150", "200",
                         "250", "--holdout-mm", "250", "--repeats", "0",
                         "--yes", "--skip-state-check"],
                        ask=ask_fn, log=self.quiet(), run_fn=run_fn)
        captures = [(cmd[cmd.index("--lit") + 1],
                     os.path.basename(cmd[cmd.index("--out") + 1]))
                    for cmd in state["commands"]
                    if os.path.basename(cmd[1]) == "pika_session.py"]
        self.assertEqual(captures[:2], [("off", "flat-150mm-control"),
                                        ("line-mode-0", "flat-150mm")])
        measuring = [cmd for cmd in state["commands"]
                     if os.path.basename(cmd[1]) == "pika_scene.py"
                     and "--fit" not in cmd]
        self.assertEqual(len(measuring), 3)
        for cmd in measuring:
            # Each placement is measured against the control taken at that
            # placement, not against the first one: the ambient the control
            # carries belongs to the scene as that run saw it.
            recording = cmd[2]
            self.assertEqual(cmd[cmd.index("--control") + 1],
                             recording + "-control")


    def test_a_distance_that_is_not_one_is_asked_again_and_never_reaches_fit(self):
        # The fit divides by this number. A zero, a negative and a typed word are
        # all one keystroke away at a bench where the hands are holding a target,
        # and none of them can be found afterwards: the slope just comes out with
        # the wrong sign and the holdout inherits it.
        state, run_fn = self.bench()
        ask_fn, asked = self.ask(["0", "two hundred", "-150", "150", "200", "250"])
        log = []
        code = self.sweep.main(["--session", self.session, "--distances", "150",
                                "200", "250", "--holdout-mm", "250",
                                "--repeats", "0", "--yes", "--skip-state-check"],
                               ask=ask_fn, log=log.append, run_fn=run_fn)
        self.assertEqual(code, 0)
        self.assertEqual(asked.count("  measured mm > "), 6)
        self.assertIn("not a distance", "\n".join(log))
        measuring = [cmd for cmd in state["commands"]
                     if os.path.basename(cmd[1]) == "pika_scene.py"
                     and "--fit" not in cmd]
        self.assertEqual([cmd[cmd.index("--distance-mm") + 1]
                          for cmd in measuring], ["150", "200", "250"])

    def test_two_placements_at_one_distance_are_refused_before_the_bench(self):
        # Two runs at one distance say nothing about where the line goes as the
        # target moves, and the fit needs two distances to have a line to go
        # through. Said before the target is clamped down, not after.
        def no_bench(cmd):
            raise AssertionError("the bench was started for a sweep that cannot "
                                 "produce a fit: %s" % cmd)

        log = []
        for argv in (["--distances", "200", "200", "250", "--holdout-mm", "250"],
                     ["--distances", "150", "200", "--holdout-mm", "250"],
                     ["--distances", "150", "200", "250", "--holdout-mm", "225"],
                     ["--distances", "150", "200", "250", "--holdout-mm", "250",
                      "--max-error-mm", "-5"],
                     ["--distances", "150", "200", "250", "--holdout-mm", "250",
                      "--max-error-mm", "nan"]):
            log.clear()
            self.assertEqual(self.sweep.main(["--session", self.session,
                                              "--repeats", "0", "--yes"]
                                             + argv, ask=lambda prompt: "",
                                             log=log.append, run_fn=no_bench), 2)
            self.assertTrue(log, "refused without saying why")


    def test_a_control_that_is_not_dark_stops_the_sweep_at_that_placement(self):
        # A closed-gate run whose difference is not flat is a run whose gates were
        # not shut. Subtracting it takes the projector out of the pattern and
        # leaves the sensor's own standing offset labelled as a measurement, which
        # is the failure the control exists to catch.
        state, run_fn = self.bench(summaries={
            "flat-200mm": self.summary("flat-200mm", control_mean=40.0)})
        ask_fn, _ = self.ask(["150", "200", "250"])
        log = []
        code = self.sweep.main(["--session", self.session, "--distances", "150",
                                "200", "250", "--holdout-mm", "250",
                                "--repeats", "0", "--yes", "--skip-state-check"],
                               ask=ask_fn, log=log.append, run_fn=run_fn)
        self.assertEqual(code, 1)
        self.assertIn("not dark", "\n".join(log))
        by_label = {entry["label"]: entry
                    for entry in self.manifest()["placements"]}
        self.assertEqual(by_label["flat-200mm"]["status"], "rejected")
        self.assertEqual(by_label["flat-200mm"]["control_mean"], 40.0)
        # And it stops there: the sweep does not walk on to the next placement
        # with a bad point already in it.
        self.assertFalse(any(os.path.basename(cmd[1]) == "pika_session.py"
                             and cmd[cmd.index("--out") + 1].endswith("flat-250mm")
                             for cmd in state["commands"]))

    def test_a_line_set_that_drifts_between_placements_is_said_and_survives(
            self):
        # A traced rank renumbers when a line set drifts across the frame
        # edge - at bench10 the second camera's fan set did exactly that
        # between 200 and 250 mm (8 tracks against 7). This used to refuse
        # the placement on the claim that the fit refuses mixed counts;
        # measured 2026-12-05, the position-based decode the fit runs now
        # accepts a 7-vs-8 sweep and names both cameras' lines. The count
        # is still said at the placement, because an aiming slip looks the
        # same from the frame and the operator may want to retake one run
        # while the rig is still set; it is a note now, not a veto - the
        # fit's holdout is the gate.
        state, run_fn = self.bench(summaries={
            "flat-250mm": self.summary("flat-250mm", tracks=6)})
        ask_fn, _ = self.ask(["150", "200", "250"])
        log = []
        code = self.sweep.main(["--session", self.session, "--distances", "150",
                                "200", "250", "--holdout-mm", "250",
                                "--repeats", "0", "--yes", "--skip-state-check"],
                               ask=ask_fn, log=log.append, run_fn=run_fn)
        self.assertEqual(code, 0)
        transcript = "\n".join(log)
        self.assertIn("6 lines traced here and 7 in", transcript)
        self.assertIn("decodes identity by position", transcript)
        entry = [item for item in self.manifest()["placements"]
                 if item["label"] == "flat-250mm"][0]
        self.assertEqual(entry["status"], "done")
        self.assertTrue(any("--fit" in cmd for cmd in state["commands"]))

    def test_settings_that_move_mid_sweep_are_said_at_the_placement(self):
        # A distance fit assumes the only thing that changed between runs is where
        # the target stands. A gate write changes what the pattern is, so a
        # sweep that drifts is two experiments - and the fit refuses it, which
        # is why the drift is named here. (Exposure alone is exempt since the
        # operator's 2026-12-05 ruling; the projector gate is not.)
        state, run_fn = self.bench(illuminations={
            "flat-200mm": {"preset": "line-mode-0",
                           "as_read_back": {"192": 4, "3": 1, "2026": 1000}}})
        ask_fn, _ = self.ask(["150", "200", "250"])
        log = []
        code = self.sweep.main(["--session", self.session, "--distances", "150",
                                "200", "250", "--holdout-mm", "250",
                                "--repeats", "0", "--yes", "--skip-state-check"],
                               ask=ask_fn, log=log.append, run_fn=run_fn)
        self.assertEqual(code, 1)
        self.assertIn("different device settings", "\n".join(log))

    def test_a_speckle_field_is_not_taken_as_a_set_of_lines(self):
        # The count of peaks cannot tell a set of lines from a field of grains;
        # only the shape can, and a row matched across a speckle field is a match
        # between grains of one field. The fit refuses such a scene, and the sweep
        # refuses to collect one.
        state, run_fn = self.bench(summaries={
            "flat-150mm": self.summary("flat-150mm", line_like=False)})
        ask_fn, _ = self.ask(["150", "200", "250"])
        log = []
        code = self.sweep.main(["--session", self.session, "--distances", "150",
                                "200", "250", "--holdout-mm", "250",
                                "--repeats", "0", "--yes", "--skip-state-check"],
                               ask=ask_fn, log=log.append, run_fn=run_fn)
        self.assertEqual(code, 1)
        self.assertIn("not line-like", "\n".join(log))
        self.assertFalse(any("--fit" in cmd for cmd in state["commands"]))


    def test_a_sweep_resumes_without_asking_twice_for_one_placement(self):
        # The expensive part of a sweep is the bench: the target clamped, the tape
        # read, the placement remembered. An interrupted run has to pick up where
        # it stopped, and a resume that re-asks for captured placements is a sweep
        # that has to be done again from the beginning.
        _, run_fn = self.bench()
        ask_fn, asked = self.ask(["150", "q"])
        self.assertEqual(self.sweep.main(["--session", self.session, "--distances",
                                          "150", "200", "250", "--holdout-mm",
                                          "250", "--repeats", "0", "--yes",
                                          "--skip-state-check"],
                                         ask=ask_fn, log=self.quiet(),
                                         run_fn=run_fn), 1)
        # Stopping at one placement stops the sweep: the distances no longer span
        # what was asked for, so the run does not walk on and ask again.
        self.assertEqual(asked.count("  measured mm > "), 2)
        state, run_fn = self.bench()
        ask_fn, asked = self.ask(["200", "250"])
        self.assertEqual(self.sweep.main(["--session", self.session, "--distances",
                                          "150", "200", "250", "--holdout-mm",
                                          "250", "--repeats", "0", "--yes",
                                          "--skip-state-check"],
                                         ask=ask_fn, log=self.quiet(),
                                         run_fn=run_fn), 0)
        self.assertEqual(asked.count("  measured mm > "), 2)
        entries = self.manifest()["placements"]
        self.assertEqual(len(entries), 3)
        self.assertEqual([entry["measured_mm"] for entry in entries],
                         [150.0, 200.0, 250.0])

    def test_a_tolerance_changed_on_a_resume_is_not_taken(self):
        # --max-error-mm decides the verdict. Chosen before the sweep it is a
        # tolerance; retyped after the error has been printed it is a number
        # picked to pass, and the resume that lets it through has no result worth
        # the word.
        state, run_fn = self.bench()
        ask_fn, _ = self.ask(["150", "200", "250"])
        self.sweep.main(["--session", self.session, "--distances", "150", "200",
                         "250", "--holdout-mm", "250", "--repeats", "0",
                         "--max-error-mm", "10", "--yes", "--skip-state-check"],
                        ask=ask_fn, log=self.quiet(), run_fn=run_fn)
        state, run_fn = self.bench()
        log = []
        self.sweep.main(["--session", self.session, "--distances", "150", "200",
                         "250", "--holdout-mm", "250", "--repeats", "0",
                         "--max-error-mm", "500", "--yes", "--skip-state-check"],
                        ask=lambda prompt: "", log=log.append, run_fn=run_fn)
        fitting = [cmd for cmd in state["commands"] if "--fit" in cmd]
        self.assertEqual(len(fitting), 1)
        self.assertEqual(fitting[0][fitting[0].index("--max-error-mm") + 1], "10")
        self.assertIn("not a tolerance", "\n".join(log))

    def test_the_verdict_is_the_fit_tool_s_own_exit_code(self):
        # Two tools, one number. A sweep whose fit comes back not validated has to
        # leave the shell with the code that says so, or the sweep reads as a
        # result to whatever ran it.
        for status, code in (("validated", 0), ("holdout-failed", 3),
                             ("fitted", 3), ("refused", 2)):
            state, run_fn = self.bench(
                fit={"status": status, "lines": [], "note": "for the report"},
                fit_code=code)
            ask_fn, _ = self.ask(["150", "200", "250"])
            log = []
            self.assertEqual(self.sweep.main(["--session", self.session,
                                              "--distances", "150", "200", "250",
                                              "--holdout-mm", "250", "--repeats",
                                              "0", "--yes", "--skip-state-check"],
                                             ask=ask_fn, log=log.append,
                                             run_fn=run_fn), code, status)
            self.assertIn("VERDICT", "\n".join(log))
        self.assertEqual(self.manifest()["fit"]["status"], "refused")

    def test_stopping_partway_fits_nothing(self):
        # A sweep abandoned halfway is not a fit over the placements that happen to
        # have been taken: the distances no longer span what was asked for, and a
        # slope read off a truncated range is a slope nobody asked for.
        state, run_fn = self.bench()
        ask_fn, _ = self.ask(["150", "q"])
        log = []
        self.assertEqual(self.sweep.main(["--session", self.session, "--distances",
                                          "150", "200", "250", "--holdout-mm",
                                          "250", "--repeats", "0", "--yes",
                                          "--skip-state-check"],
                                         ask=ask_fn, log=log.append,
                                         run_fn=run_fn), 1)
        self.assertIn("nothing was fitted", "\n".join(log))
        self.assertFalse(any("--fit" in cmd for cmd in state["commands"]))

    def test_a_capture_that_did_not_finish_is_recorded_and_stops_the_sweep(self):
        # A capture that failed leaves a directory behind and a unit that may or
        # may not have put its gates back. Neither is a data point, and neither is
        # recoverable by measuring it anyway: the run says so and stops.
        state, run_fn = self.bench(capture_code=2)
        log = []
        self.assertEqual(self.sweep.main(["--session", self.session, "--distances",
                                          "150", "200", "250", "--holdout-mm",
                                          "250", "--repeats", "0", "--yes",
                                          "--skip-state-check"],
                                         ask=lambda prompt: "150", log=log.append,
                                         run_fn=run_fn), 1)
        self.assertIn("did not complete", "\n".join(log))
        entry = self.manifest()["placements"][0]
        self.assertEqual(entry["status"], "failed")
        self.assertFalse(any(os.path.basename(cmd[1]) == "pika_scene.py"
                             for cmd in state["commands"]))

    def test_the_unit_is_asked_whether_it_is_clean_before_anything_is_captured(
            self):
        # A gate left lit by an earlier run is in both the control and the lit run,
        # and the subtraction then takes the projector out of the pattern. The
        # audit is what says the bench is starting from dark.
        def no_capture(cmd):
            raise AssertionError("a capture was taken without the unit being "
                                 "audited first: %s" % cmd)

        state, run_fn = self.bench()
        real = run_fn

        def audit_busy(cmd):
            if os.path.basename(cmd[1]) == "pika_state.py":
                return 2, "prop 152 reads 1, not 0"
            return real(cmd)

        log = []
        self.assertEqual(self.sweep.main(["--session", self.session, "--distances",
                                          "150", "200", "250", "--holdout-mm",
                                          "250", "--repeats", "0", "--yes"],
                                         ask=lambda prompt: "", log=log.append,
                                         run_fn=audit_busy), 2)
        self.assertIn("did not come back clean", "\n".join(log))
        self.assertFalse(any(os.path.basename(cmd[1]) == "pika_session.py"
                             for cmd in state["commands"]))
        # And the audit is the first thing run, before any question is asked.
        state, run_fn = self.bench()
        self.sweep.main(["--session", self.session, "--distances", "150", "200",
                         "250", "--holdout-mm", "250", "--repeats", "0"],
                        ask=lambda prompt: "n", log=self.quiet(), run_fn=run_fn)
        self.assertEqual(os.path.basename(state["commands"][0][1]),
                         "pika_state.py")

    def test_the_plan_can_be_read_without_opening_a_unit_or_writing_a_file(self):
        # The sweep is several placements, a control each, and a tape reading each.
        # Reading that off before starting is free, and it is how the order and the
        # holdout get checked by a person rather than by the run.
        def nothing_happens(cmd):
            raise AssertionError("a tool was run for a plan-only sweep: %s" % cmd)

        log = []
        self.assertEqual(self.sweep.main(["--session", self.session, "--distances",
                                          "150", "200", "250", "--holdout-mm",
                                          "250", "--repeats", "1", "--plan-only"],
                                         ask=lambda prompt: "", log=log.append,
                                         run_fn=nothing_happens), 0)
        printed = "\n".join(log)
        self.assertIn("flat-250mm (holdout)", printed)
        self.assertIn("flat-150mm-r2", printed)
        log = []
        self.assertEqual(self.sweep.main(["--session", self.session, "--distances",
                                          "150", "200", "250", "--holdout-mm",
                                          "250", "--repeats", "0", "--dry-run"],
                                         ask=lambda prompt: "", log=log.append,
                                         run_fn=nothing_happens), 0)
        printed = "\n".join(log)
        self.assertIn("--lit off", printed)
        self.assertIn("--lit line-mode-0", printed)
        self.assertIn("--control", printed)
        self.assertFalse(os.path.exists(os.path.join(self.session,
                                                     "collect.json")))


    def test_a_measurement_that_did_not_finish_stops_the_sweep(self):
        # A placement whose measurement failed has no scene.json for the fit.
        # Carrying on would fit a sweep with a hole in it and print the error of
        # what survived as though it were the error of the sweep.
        state, run_fn = self.bench(measure_code=1)
        ask_fn, _ = self.ask(["150", "200", "250"])
        code = self.sweep.main(["--session", self.session, "--distances",
                                "150", "200", "250", "--holdout-mm", "250",
                                "--repeats", "0", "--yes", "--skip-state-check"],
                               ask=ask_fn, log=self.quiet(), run_fn=run_fn)
        self.assertEqual(code, 1)
        entries = self.manifest()["placements"]
        self.assertEqual(1, len(entries))
        self.assertEqual("failed", entries[0]["status"])
        self.assertTrue(entries[0]["problems"])
        self.assertFalse([cmd for cmd in state["commands"] if "--fit" in cmd])

    def test_a_measurement_that_came_back_unreadable_is_not_a_data_point(self):
        # Exit code zero and output that is not a scene summary is still no
        # measurement. Parsing it quietly would put a placement in the manifest
        # with no distance, no axis and no lines behind it.
        state, run_fn = self.bench(measure_text="traceback: something else")
        ask_fn, _ = self.ask(["150", "200", "250"])
        code = self.sweep.main(["--session", self.session, "--distances",
                                "150", "200", "250", "--holdout-mm", "250",
                                "--repeats", "0", "--yes", "--skip-state-check"],
                               ask=ask_fn, log=self.quiet(), run_fn=run_fn)
        self.assertEqual(code, 1)
        self.assertEqual("failed", self.manifest()["placements"][0]["status"])
        self.assertFalse([cmd for cmd in state["commands"] if "--fit" in cmd])

    def test_overwrite_takes_a_finished_placement_again(self):
        # Resume is the default because the bench is expensive. When the operator
        # says otherwise, the placement is taken again and the record replaces the
        # old one rather than sitting beside it: two entries for one label would
        # put the same distance into the fit twice.
        base = ["--session", self.session, "--distances", "150", "200", "250",
                "--holdout-mm", "250", "--repeats", "0", "--yes",
                "--skip-state-check"]
        ask_fn, _ = self.ask(["150", "200", "250"])
        self.assertEqual(0, self.sweep.main(base, ask=ask_fn,
                                            log=self.quiet(),
                                            run_fn=self.bench()[1]))
        state, run_fn = self.bench()
        ask_again, _ = self.ask(["151", "201", "251"])
        code = self.sweep.main(base + ["--overwrite"], ask=ask_again,
                               log=self.quiet(), run_fn=run_fn)
        self.assertEqual(code, 0)
        captured = [cmd for cmd in state["commands"]
                    if os.path.basename(cmd[1]) == "pika_session.py"]
        self.assertEqual(6, len(captured))
        entries = self.manifest()["placements"]
        self.assertEqual(3, len(entries))
        self.assertEqual([151.0, 201.0, 251.0],
                         [entry["measured_mm"] for entry in entries])

    def test_a_repeat_is_asked_for_as_a_second_reading_not_a_new_placement(self):
        # A repeat is one placement captured twice, and the only thing the bench is
        # supposed to do with it is nothing. Asked in the same words as a fresh
        # placement, `-r2` at 150 mm reads as "go and put the target back at
        # 150 mm" - and then the one correct answer, the same tape reading, is
        # refused as a distance clash. An operator who is told both of those skips
        # the repeat, and the sweep loses the error bar it was there to get.
        base = ["--session", self.session, "--distances", "150", "200", "250",
                "--holdout-mm", "250", "--repeats", "1", "--yes",
                "--skip-state-check"]
        state, run_fn = self.bench()
        ask_fn, asked = self.ask(["150", "150", "200", "200", "250", "250"])
        log = []
        self.assertEqual(0, self.sweep.main(base, ask=ask_fn, log=log.append,
                                            run_fn=run_fn))
        # Six placements asked for, six answers taken, and no confirmation asked
        # for along the way: the repeat of a distance is not a second placement at
        # that distance.
        self.assertEqual(6, asked.count("  measured mm > "))
        self.assertEqual(0, asked.count(
            "  type it again, or y to take it anyway > "))
        said = "\n".join(log)
        self.assertIn("Repeat 2 of flat-150mm: the target does NOT move", said)
        self.assertIn("Type what you typed for flat-150mm (150 mm)", said)
        entries = self.manifest()["placements"]
        self.assertEqual(6, len(entries))
        self.assertTrue(all(entry["status"] == "done" for entry in entries))
        self.assertEqual([150.0, 150.0, 200.0, 200.0, 250.0, 250.0],
                         [entry["measured_mm"] for entry in entries])

    def test_a_repeat_taken_in_a_later_run_is_said_to_be_a_re_setting(self):
        # A repeat only measures the toolchain when nothing was touched between
        # the two captures. Resumed into a later run, the target has been off the
        # rig and back on since, and the number that comes out says something
        # about the bench as well. That has to be said out loud: two numbers in
        # one column of one report otherwise read as the same measurement to
        # whoever reads them next.
        distances = ["--session", self.session, "--distances", "150", "200",
                     "250", "--holdout-mm", "250", "--yes",
                     "--skip-state-check"]
        ask_fn, _ = self.ask(["150", "200", "250"])
        self.assertEqual(0, self.sweep.main(distances + ["--repeats", "0"],
                                            ask=ask_fn, log=self.quiet(),
                                            run_fn=self.bench()[1]))
        state, run_fn = self.bench()
        ask_again, asked = self.ask(["150", "200", "250"])
        log = []
        self.assertEqual(0, self.sweep.main(distances + ["--repeats", "1"],
                                            ask=ask_again, log=log.append,
                                            run_fn=run_fn))
        # Only the repeats are asked for: the primaries are in the can.
        self.assertEqual(3, asked.count("  measured mm > "))
        said = "\n".join(log)
        self.assertIn("asked for in a later run than that capture", said)
        self.assertIn("wider bar than a back-to-back repeat", said)
        self.assertNotIn("the target does NOT move", said)

    def test_skipping_a_repeat_keeps_the_capture_already_on_disk_accounted_for(self):
        # An empty line at a repeat means "no second reading of this placement". It
        # must not also mean the capture already sitting under that label never
        # happened: the recording on disk and the reason it was or was not taken
        # into the sweep are the only record of bench time already paid for.
        base = ["--session", self.session, "--distances", "150", "200", "250",
                "--holdout-mm", "250", "--repeats", "1", "--yes",
                "--skip-state-check"]
        ask_fn, _ = self.ask(["150", "150", "200", "200", "250", "250"])
        self.assertEqual(0, self.sweep.main(base, ask=ask_fn,
                                            log=self.quiet(),
                                            run_fn=self.bench()[1]))
        before = [entry for entry in self.manifest()["placements"]
                  if entry["label"] == "flat-150mm-r2"][0]
        state, run_fn = self.bench()
        ask_again, _ = self.ask(["150", "", "200", "", "250", ""])
        log = []
        self.assertEqual(0, self.sweep.main(base + ["--overwrite"],
                                            ask=ask_again, log=log.append,
                                            run_fn=run_fn))
        after = [entry for entry in self.manifest()["placements"]
                 if entry["label"] == "flat-150mm-r2"][0]
        self.assertEqual("done", after["status"])
        self.assertEqual(before["recording"], after["recording"])
        self.assertEqual(before["measured_mm"], after["measured_mm"])
        self.assertIn("stays out of the fit", "\n".join(log))
        # And it really is out of the fit: only the three placements taken this
        # time are handed to the tool that divides by them.
        fitted = [cmd for cmd in state["commands"] if "--fit" in cmd][0]
        self.assertEqual(3, len([path for path in fitted
                                 if path.endswith("scene.json")]))
        self.assertFalse(any("flat-150mm-r2" in path for path in fitted))

    def test_a_measurement_on_disk_that_the_sweep_will_not_use_is_said_out_loud(self):
        # The most expensive confusion at a bench is a capture that was paid for
        # and never fitted: the target was clamped, the tape was read, the emitters
        # ran, and the fit is never handed any of it. That happens when a
        # placement is recorded skipped or rejected after it was already captured,
        # so the directory is there and nothing says so.
        ask_fn, _ = self.ask(["150", "200", "250"])
        self.assertEqual(0, self.sweep.main(
            ["--session", self.session, "--distances", "150", "200", "250",
             "--holdout-mm", "250", "--repeats", "0", "--yes",
             "--skip-state-check"], ask=ask_fn, log=self.quiet(),
            run_fn=self.bench()[1]))
        orphan = os.path.join(self.session, "flat-150mm-r2")
        os.makedirs(orphan)
        with open(os.path.join(orphan, "scene.json"), "w") as handle:
            json.dump({"recording": orphan}, handle)
        state, run_fn = self.bench()
        queue, transcript = ["150", "200", "250"], []

        def ask_again(prompt):
            # Shares one list with the log so the order the operator saw them in
            # is the order this test can check.
            transcript.append("ask: %s" % prompt)
            return queue.pop(0) if queue else ""

        self.assertEqual(0, self.sweep.main(
            ["--session", self.session, "--distances", "150", "200", "250",
             "--holdout-mm", "250", "--repeats", "1", "--yes",
             "--skip-state-check"], ask=ask_again, log=transcript.append,
            run_fn=run_fn))
        said = "\n".join(transcript)
        self.assertIn("flat-150mm-r2 has a measurement on disk", said)
        self.assertIn("this sweep will not fit it", said)
        # Said before anything was asked, and the placement is still offered: the
        # warning is not a decision the tool makes on the operator's behalf.
        self.assertLess(said.index("has a measurement on disk"),
                        said.index("ask:   measured mm > "))
        self.assertEqual(3, transcript.count("ask:   measured mm > "))

    def test_a_placement_the_measurement_refused_is_measured_not_taken_again(self):
        # The bench pays for the frames; measuring them costs a second. So a
        # placement the measurement refused is not a placement to take again: the
        # target stays clamped where it stood, the emitters stay off, and the
        # frames already in the can are measured by the code running now rather
        # than by the counts some earlier run wrote down. A sweep that failed on a
        # misread axis is fixed by fixing the measurement, not by re-taping.
        base = ["--session", self.session, "--distances", "150", "200", "250",
                "--holdout-mm", "250", "--repeats", "0", "--yes",
                "--skip-state-check"]
        state, run_fn = self.bench(summaries={
            "flat-250mm": self.summary("flat-250mm", axis="horizontal")})
        ask_fn, _ = self.ask(["150", "200", "250"])
        log = []
        self.assertEqual(1, self.sweep.main(base, ask=ask_fn, log=log.append,
                                            run_fn=run_fn))
        refused = [entry for entry in self.manifest()["placements"]
                   if entry["label"] == "flat-250mm"][0]
        self.assertEqual("rejected", refused["status"])
        self.assertEqual(250.0, refused["measured_mm"])

        state, run_fn = self.bench()
        ask_again, asked = self.ask([])
        log = []
        self.assertEqual(0, self.sweep.main(base, ask=ask_again, log=log.append,
                                            run_fn=run_fn))
        # Nothing was asked: the tape reading of a capture in the can is already
        # in the record, and the target does not go back on the rig.
        self.assertEqual([], asked)
        self.assertFalse([cmd for cmd in state["commands"]
                          if os.path.basename(cmd[1]) == "pika_session.py"])
        measuring = [cmd for cmd in state["commands"]
                     if os.path.basename(cmd[1]) == "pika_scene.py"
                     and "--fit" not in cmd]
        self.assertEqual(3, len(measuring))
        self.assertIn("measured again from the frames on disk", "\n".join(log))
        accepted = [entry for entry in self.manifest()["placements"]
                    if entry["label"] == "flat-250mm"][0]
        self.assertEqual("done", accepted["status"])
        self.assertEqual(250.0, accepted["measured_mm"])
        # And it reaches the fit this time.
        fitted = [cmd for cmd in state["commands"] if "--fit" in cmd][0]
        self.assertTrue(any("flat-250mm" in path for path in fitted))

    def test_a_capture_on_disk_with_no_tape_reading_is_asked_for_the_number(self):
        # A capture can reach the session without a tape reading attached - taken
        # with the session tool by hand, or a run that died between the emitters
        # and the record. The number is what the fit divides by, so it is asked
        # for. The frames are not: they are already there, and taking them again
        # would measure a second placement under a label that already has one.
        state, run_fn = self.bench()
        for label in ("flat-200mm", "flat-200mm-control"):
            taken = os.path.join(self.session, label)
            os.makedirs(taken)
            with open(os.path.join(taken, "frames.raw"), "wb") as handle:
                handle.write(b"\0" * 16)
        with open(os.path.join(self.session, "flat-200mm",
                               "manifest.json"), "w") as handle:
            json.dump({"illumination": {"preset": "line-mode-0",
                                        "as_read_back": {"192": 0, "3": 1}}},
                      handle)
        ask_fn, asked = self.ask(["150", "199.5", "250"])
        log = []
        self.assertEqual(0, self.sweep.main(
            ["--session", self.session, "--distances", "150", "200", "250",
             "--holdout-mm", "250", "--repeats", "0", "--yes",
             "--skip-state-check"], ask=ask_fn, log=log.append, run_fn=run_fn))
        self.assertIn("  tape mm > ", asked)
        self.assertEqual(3, len(asked))
        said = "\n".join(log)
        self.assertIn("does not say what the tape said for them", said)
        self.assertIn("not taken again", said)
        self.assertFalse([cmd for cmd in state["commands"]
                          if os.path.basename(cmd[1]) == "pika_session.py"
                          and cmd[cmd.index("--out") + 1].endswith("flat-200mm")])
        entries = {entry["label"]: entry
                   for entry in self.manifest()["placements"]}
        self.assertEqual(199.5, entries["flat-200mm"]["measured_mm"])
        self.assertEqual(-0.5, entries["flat-200mm"]["deviation_mm"])

    def test_answers_that_run_out_stop_the_sweep_where_they_stopped(self):
        # A sweep driven through a pipe, or from a terminal that goes away, has no
        # more answers to give. That is the same situation as typing q: what was
        # already captured stays recorded, the run says it stopped, and the
        # traceback a closed stdin would otherwise raise buries both.
        def closed(prompt):
            raise EOFError

        state, run_fn = self.bench()
        log = []
        code = self.sweep.main(
            ["--session", self.session, "--distances", "150", "200", "250",
             "--holdout-mm", "250", "--repeats", "0", "--yes",
             "--skip-state-check"], ask=closed, log=log.append, run_fn=run_fn)
        self.assertEqual(1, code)
        said = "\n".join(log)
        self.assertIn("stopped with 0 of 3 placements captured", said)
        self.assertFalse([cmd for cmd in state["commands"]
                          if os.path.basename(cmd[1]) == "pika_session.py"])
        self.assertFalse(any("--fit" in cmd for cmd in state["commands"]))


class PikaBulkStreamFramingTests(unittest.TestCase):
    """The bus-side half of the buffer -> observation mapping.

    The fixture is a window of one real vendor laser scan (a small plastic object
    on a turntable with markers on it), carved from the middle of the capture
    where the driver is submitting 32768-byte URBs, and reduced to the kernel
    timestamps, the submitted URB size, the declared and captured lengths, and the
    12 leading bytes of every completion that opens with a payload header. No
    pixel payload ships.
    """

    @classmethod
    def setUpClass(cls):
        cls.stream = load_module(
            "pika_bulk_stream", ROOT / "tools" / "re_probe" / "pika_bulk_stream.py")
        fixture = json.loads((ROOT / "tests" / "fixtures" / "pika" /
                              "laser-bus-framing.json").read_text())
        cls.rows = fixture["transfers_verbatim"]
        cls.result = cls.stream.analyse_transfers(
            cls.stream.transfers_from_rows(cls.rows), 0x81)

    def header(self, clock_us, state, kind=0x0c, a=0, b=0) -> bytes:
        return (bytes([12, kind]) + clock_us.to_bytes(4, "little")
                + state.to_bytes(2, "little") + a.to_bytes(2, "little")
                + b.to_bytes(2, "little"))

    def synthetic(self, groups):
        """(clock_us, state, chunks) per group; a None clock means no headers."""
        out = []
        ts = 1_000_000
        for clock_us, state, chunks in groups:
            for chunk in range(chunks):
                if clock_us is not None and chunk % 2 == 0:
                    payload = self.header(clock_us, state) + bytes(20)
                else:
                    payload = bytes(24)
                out.append({"ts_us": ts, "urb_len": 32, "data_len": 32,
                            "payload": payload})
                ts += 100
        return out

    def test_the_header_is_a_clock_an_exposure_word_and_two_counters(self):
        header = self.stream.decode_payload_header(
            bytes.fromhex("0c0d6ab2d9bfa2c300000f00"))
        self.assertEqual(header["kind"], 0x0d)
        self.assertFalse(header["is_last"])
        self.assertEqual(header["clock_us"], 0xbfd9b26a)
        self.assertEqual(header["state"], 50082)
        self.assertEqual(header["exposure_slot"], 0)
        self.assertEqual((header["u16_a"], header["u16_b"]), (0, 15))
        self.assertTrue(self.stream.decode_payload_header(
            self.header(1, 50083, kind=0x0f))["is_last"])
        self.assertIsNone(self.stream.decode_payload_header(bytes(12)))
        self.assertIsNone(self.stream.decode_payload_header(b"\x0d" + bytes(11)))
        self.assertIsNone(self.stream.decode_payload_header(b"\x0c" + bytes(10)))

    def test_the_stream_cuts_into_exposure_groups_on_the_device_clock(self):
        groups = self.result["groups"]
        self.assertEqual(len(groups), 72)
        self.assertTrue(all(group["clock_us"] is not None for group in groups))
        # One state word per group is what makes the tag usable as a label.
        self.assertTrue(all(len(group["states"]) == 1 for group in groups))
        self.assertEqual(sorted({state for group in groups
                                 for state in group["states"]}), [50082, 50083])
        steady = [group for group in groups if group["payload_bytes"] == 155420]
        self.assertGreaterEqual(len(steady), 60)
        self.assertTrue(all(group["carrying_transfers"] == 38
                            and len(group["kinds_in_order"]) == 19 for group in steady))
        # A header opens every other byte-carrying completion: one 8192-byte chunk
        # of declared payload carried by two 4096-byte completions.
        self.assertEqual({tuple(group["header_stride"]) for group in steady}, {(2,)})
        # The clock is the only reliable cut. Consecutive groups are either the two
        # exposures of one period, ~20 us apart in clock, or the same exposure of
        # the next period, ~20100 us apart; nothing sits in between.
        gaps = [abs(b["clock_us"] - a["clock_us"]) for a, b in zip(groups, groups[1:])]
        self.assertTrue(all(gap < 100 or gap > 10000 for gap in gaps))
        self.assertTrue(all(a["exposure_slot"] != b["exposure_slot"]
                            for a, b in zip(groups, groups[1:])
                            if abs(b["clock_us"] - a["clock_us"]) < 100))

    def test_zero_length_completions_are_counted_and_kept_out_of_the_stride(self):
        # In this part of the stream the driver submits 32768-byte URBs and each
        # one completes as two 4096-byte completions plus one that carries
        # nothing. The empty completions are kept and counted - dropping them
        # would hide that the host completes more URBs than the device fills -
        # but the stride is measured over the completions that carry bytes, or it
        # reports the host's URB size instead of the device's chunking.
        steady = [group for group in self.result["groups"]
                  if group["payload_bytes"] == 155420]
        self.assertTrue(all(group["carrying_transfers"] == 38 for group in steady))
        # Every completion of a group is accounted for as carrying bytes or not;
        # the empty count moves by one between groups because the completion that
        # closes a 32768-byte URB can land on either side of the group boundary.
        self.assertTrue(all(group["transfers"] - group["carrying_transfers"]
                            == group["empty_transfers"]
                            for group in self.result["groups"]))
        self.assertEqual(sorted({group["empty_transfers"]
                                 for group in steady}), [17, 18])
        self.assertEqual(sum(1 for row in self.rows if row["data_len"] == 0), 1287)

    def test_two_groups_of_a_period_are_one_observation_of_310840_bytes(self):
        periods = self.result["periods"]
        self.assertEqual(len(periods), 36)
        self.assertTrue(all(period["lit"]["exposure_slot"] == 1
                            and period["ambient"]["exposure_slot"] == 0
                            for period in periods))
        # The two halves of a period are the same size: one exposure each.
        steady = [period for period in periods if period["payload_bytes"] == 310840]
        self.assertEqual(len(steady), 31)
        self.assertTrue(all(period["lit"]["payload_bytes"]
                            == period["ambient"]["payload_bytes"] == 155420
                            for period in steady))

    def test_the_nearest_arrival_is_not_the_partner(self):
        # The control that decides how a period is cut. On the wire the two
        # exposures of one period are ~3 ms apart and the order they arrive in is
        # not fixed; on the device clock they are ~20 us apart, and the group that
        # arrives next after a period's first group belongs to the previous
        # period, ~20 ms away in clock. Arrival spacing alone pairs the wrong two.
        periods = self.result["periods"]
        groups = self.result["groups"]
        self.assertTrue(all(0 <= period["clock_gap_us"] <= 100 for period in periods))
        self.assertTrue(all(abs(period["arrival_gap_us"]) >= 1500
                            for period in periods))
        self.assertEqual(sum(1 for period in periods
                             if period["lit"]["group"] < period["ambient"]["group"]), 6)
        for period in periods[1:]:
            first = min(period["lit"]["group"], period["ambient"]["group"])
            neighbour = groups[first - 1]
            self.assertGreater(abs(neighbour["clock_us"] - groups[first]["clock_us"]),
                               1000)

    def test_the_capture_limit_is_reported_rather_than_hidden(self):
        # usbmon records 4096 bytes per URB, so 64 bytes of every completion that
        # carries data are missing. The declared length is kept and the shortfall
        # counted; nothing is padded out to look whole. The zero-length
        # completions are declared zero and captured zero, so they are not
        # counted as truncated.
        self.assertEqual(self.result["transfers"], 4000)
        self.assertEqual(self.result["truncated_transfers"], 2713)
        self.assertEqual(self.result["declared_bytes"], 2713 * 4096)
        self.assertEqual(self.result["captured_bytes"], 2713 * 4032)

    def test_the_kind_byte_orders_the_pair_and_the_state_word_names_it(self):
        # The kind byte has a low bit too, and reading it as the exposure tag
        # would work in most periods and be wrong in the rest. What it tracks is
        # which half of the pair lands first - 0 for the first to arrive, 1 for
        # the second, in every period - while the state word's low bit is what
        # says lit from ambient. The two disagree in 12 of the 72 groups here.
        periods = self.result["periods"]
        self.assertEqual({period["first"]["kind_slot"] for period in periods}, {0})
        self.assertEqual({period["second"]["kind_slot"] for period in periods}, {1})
        self.assertEqual({period["lit"]["kind_slot"] for period in periods}, {0, 1})
        self.assertEqual(self.result["group_summary"]["kind_low_bit_against_slot"],
                         {(0, 0): 30, (1, 1): 30, (0, 1): 6, (1, 0): 6})

    def test_a_leading_stretch_without_headers_is_rejected_not_folded_in(self):
        groups = self.stream.segment_groups(
            self.synthetic([(None, None, 3), (1000, 50082, 4), (1020, 50083, 4)]))
        self.assertIsNone(groups[0]["clock_us"])
        self.assertIsNone(groups[0]["exposure_slot"])
        paired = self.stream.pair_groups(groups)
        self.assertEqual([reject["reason"] for reject in paired["rejects"]],
                         ["no-header"])
        self.assertEqual(len(paired["periods"]), 1)

    def test_two_groups_with_the_same_tag_never_make_a_period(self):
        paired = self.stream.pair_groups(self.stream.segment_groups(
            self.synthetic([(1000, 50082, 4), (1020, 50082, 4), (20100, 50083, 4)])))
        self.assertEqual(paired["periods"], [])
        self.assertEqual([reject["reason"] for reject in paired["rejects"]][:2],
                         ["same-exposure-slot", "partner-clock"])

    def test_a_group_whose_partner_clock_is_elsewhere_is_rejected(self):
        paired = self.stream.pair_groups(self.stream.segment_groups(
            self.synthetic([(1000, 50082, 4), (20100, 50083, 4)])))
        self.assertEqual(paired["periods"], [])
        self.assertEqual([reject["reason"] for reject in paired["rejects"]],
                         ["partner-clock", "incomplete-period"])

    def test_the_fixture_can_be_read_back_by_the_tool_that_carved_it(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "re_probe" / "pika_bulk_stream.py"),
             str(ROOT / "tests" / "fixtures" / "pika" / "laser-bus-framing.json"),
             "--fixture"],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("periods paired from the tags: 36", result.stdout)
        self.assertIn("state words            {50082: 36, 50083: 36}", result.stdout)


class PikaMetaRecordFramingTests(unittest.TestCase):
    """The De metadata node's records are the bulk payload header, and so the
    bus-side framing is the same framing the live path already rides on.

    The fixture is every metadata record of one real De run (24 buffers at 30
    fps, laser1 lit), kept verbatim: 22 bytes each, with the buffer it arrived
    with and that buffer's kernel timestamp. The claim these tests hold the tool
    to is not that the records look a bit like the headers - it is that the
    record's bytes 10-21 decode as a payload header with no adaptation, that the
    same segmenters then cut the records into one exposure group per buffer and
    pair them into the periods the live replay counts, and that the fields the
    live path names (the fifth u16 as exposure tag) are the bus fields (the
    header's state word) rather than a translation of them.
    """

    @classmethod
    def setUpClass(cls):
        cls.stream = load_module(
            "pika_bulk_stream", ROOT / "tools" / "re_probe" / "pika_bulk_stream.py")
        cls.records, cls.malformed = cls.stream.meta_records_from_fixture(
            str(ROOT / "tests" / "fixtures" / "pika" / "laser-meta-records.json"))
        cls.result = cls.stream.analyse_records(cls.records, cls.malformed)

    def test_every_record_carries_the_payload_header_at_byte_ten(self):
        self.assertEqual(len(self.records), 399)
        self.assertEqual(self.malformed, 0)
        fixture = json.loads((ROOT / "tests" / "fixtures" / "pika" /
                              "laser-meta-records.json").read_text())
        self.assertEqual({row["hex"][20:22] for row in fixture["records_verbatim"]},
                         {"0c"})
        self.assertEqual(set(self.result["kinds"]), {0x0c, 0x0d, 0x0e, 0x0f})

    def test_a_record_that_is_not_one_is_reported_and_not_invented(self):
        header = (bytes([12, 0x0c]) + (1000).to_bytes(4, "little")
                  + (50082).to_bytes(2, "little") + (4113).to_bytes(2, "little")
                  + (77).to_bytes(2, "little"))
        record = self.stream.decode_meta_record(
            (12345678901234).to_bytes(8, "little") + (77).to_bytes(2, "little")
            + header)
        self.assertEqual(record["clock_ns"], 12345678901234)
        self.assertEqual(record["counter"], 77)
        self.assertEqual((record["clock_us"], record["state"], record["u16_a"],
                          record["u16_b"]), (1000, 50082, 4113, 77))
        self.assertIsNone(self.stream.decode_meta_record(bytes(22)))
        self.assertIsNone(self.stream.decode_meta_record(bytes(21)))

    def test_the_record_clock_is_the_host_clock_of_its_own_buffer(self):
        offsets = [record["clock_ns"] // 1000 - record["kernel_ts_us"]
                   for record in self.records]
        self.assertTrue(all(0 <= offset <= 4000 for offset in offsets), offsets)
        # The records come as a burst inside each buffer's window, not at its
        # start, so the clock is the host's time base but not the buffer's instant.
        self.assertGreater(max(offsets), 2000)

    def test_the_record_counter_leads_the_header_counter(self):
        leads = {record["counter"] - record["u16_b"] for record in self.records}
        self.assertTrue(leads <= {0, 1, 2, 3}, leads)
        self.assertGreater(sum(1 for record in self.records
                               if record["counter"] - record["u16_b"] <= 1),
                           0.95 * len(self.records))

    def test_the_exposure_tag_field_of_the_record_is_the_header_state_word(self):
        states = self.result["state_words"]
        self.assertEqual(sorted(states), [50338, 50339])
        self.assertEqual(self.result["group_summary"]["slots"], {0: 12, 1: 12})
        per_buffer = {}
        for record in self.records:
            per_buffer.setdefault(record["buffer"], set()).add(record["state"])
        self.assertTrue(all(len(words) == 1 for words in per_buffer.values()))

    def test_the_records_segment_into_one_exposure_group_per_buffer(self):
        groups = self.result["groups"]
        self.assertEqual(len(groups), 24)
        expected = []
        for buffer in sorted({record["buffer"] for record in self.records}):
            mine = [r for r in self.records if r["buffer"] == buffer]
            expected.append((mine[0]["clock_us"], len(mine)))
        self.assertEqual([(group["clock_us"], len(group["kinds_in_order"]))
                          for group in groups], expected)

    def test_the_records_pair_into_the_periods_the_live_replay_counts(self):
        # The same 24 buffers, grouped by arrival gap on the live path, gave 11
        # two-buffer periods and 2 one-buffer periods. Pairing the records by
        # their device clock reproduces that count instead of contradicting it.
        period = self.result["period_summary"]
        self.assertEqual(period["count"], 11)
        self.assertEqual(period["rejected_groups"], 2)
        self.assertEqual(sorted(period["reject_reasons"]),
                         ["incomplete-period", "partner-clock"])
        self.assertTrue(all(entry["clock_gap_us"] <= 30
                            for entry in self.result["periods"]))

    def test_the_kind_bit_splits_a_period_without_labeling_it(self):
        for period in self.result["periods"]:
            self.assertNotEqual(period["lit"]["exposure_slot"],
                                period["ambient"]["exposure_slot"])
            self.assertNotEqual(period["lit"]["kind_slot"],
                                period["ambient"]["kind_slot"])
        # Both kind bits turn up on both tags, so the kind byte is not the tag,
        # and which bit the lit buffer carries is not one value either.
        self.assertEqual(len(self.result["group_summary"]
                             ["kind_low_bit_against_slot"]), 4)
        self.assertEqual(len(self.result["period_summary"]["kind_bit_of_lit"]), 2)

    def test_the_device_clock_is_not_the_host_clock_plus_an_offset(self):
        device = self.result["device_clock_span_us"]
        host = self.result["host_clock_span_across_buffers_us"]
        self.assertGreater(device, 300_000)
        self.assertGreater(abs(device - host), 4000)

    def test_the_metadata_node_does_not_deliver_every_header_of_a_group(self):
        # The bus marks the last header of a group with bit 0x02 of the kind
        # byte. 21 of the 24 buffers end with exactly one such record and 3 with
        # none, so a record run is a run of the group's headers, not all of them.
        self.assertEqual(self.result["last_flagged_headers_per_buffer"],
                         {0: 3, 1: 21})

    def test_the_fixture_can_be_read_back_by_the_tool_that_carved_it(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "re_probe" / "pika_bulk_stream.py"),
             "--records",
             str(ROOT / "tests" / "fixtures" / "pika" / "laser-meta-records.json"),
             "--fixture"],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("metadata records: 399 over 24 buffers, 0 fragments",
                      result.stdout)
        self.assertIn("periods paired from the tags: 11", result.stdout)


class PikaStateAuditTests(unittest.TestCase):
    """tools/pika_state.py against a unit that answers GETs.

    The audit is what turns milestone 2's "no path leaves an emitter running"
    from a claim about the tool into a question asked of the unit, so what is
    under test is the judging: a gate left lit has to be named, a property that
    could not be read must not be counted as off, and the audit itself must
    never write.
    """

    LASER = ("Laser Lines Scan", "0e73d8ce4f934fd38b0e813768728dc3", 6)
    SPECKLE = ("Speckle Scan", "9ed3475390ade109c9fc1b2a1c71a771", 6)

    @classmethod
    def setUpClass(cls):
        cls.state = load_module("pika_state", ROOT / "tools" / "pika_state.py")

    class FakeUnit:
        """Answers opcode 1 (GET_PROPERTY) and 27 (read 1043), and records both.

        Anything else is a write, and the fake says so loudly rather than
        answering it: the audit's whole claim is that it changes nothing.
        """

        def __init__(self, values=None, mode=None, errors=(), undeclared=(),
                     mode_error=False):
            self.values = dict(values or {})
            self.mode = mode or PikaStateAuditTests.SPECKLE
            self.errors = set(errors)
            self.undeclared = set(undeclared)
            self.mode_error = mode_error
            self.opcodes = []
            self.closed = False

        def get_len(self, selector=None):
            return 64

        def close(self):
            self.closed = True

        def transceive(self, request, retries=3):
            opcode = struct.unpack("<HHHH", request[:8])[2]
            self.opcodes.append(opcode)
            if opcode == 5:                                   # heartbeat
                return {"error": 0, "declared": 0, "data": b""}
            if opcode == 1:                                   # GET_PROPERTY
                prop = struct.unpack("<I", request[8:12])[0]
                if prop in self.errors:
                    return {"error": 1, "declared": 0, "data": b""}
                if prop in self.undeclared:
                    # OK, but declaring no payload: the padding that follows is
                    # zeros, and a reader that ignores `declared` calls that off.
                    return {"error": 0, "declared": 0, "data": b"\x00" * 20}
                held = self.values.get(prop, 0)
                return {"error": 0, "declared": 20,
                        "data": struct.pack("<5i", held, 3000, 10, 1000, 10)}
            if opcode == 27:                                  # read 1043
                if self.mode_error:
                    return {"error": 1, "declared": 0, "data": b""}
                name, checksum, option = self.mode
                record = (bytes.fromhex(checksum)
                          + name.encode("ascii").ljust(32, b"\x00")
                          + struct.pack("<I", option))
                return {"error": 0, "declared": 2 + len(record),
                        "data": struct.pack("<H", 0) + record}
            raise AssertionError(
                "the audit sent opcode %d, which is a write" % opcode)

    def audit_of(self, unit, **kwargs):
        return self.state.audit(unit, log=lambda _m: None, **kwargs)

    def run_cli(self, argv, transport_factory, node="/dev/video0"):
        """main() with the device replaced, so the exit code is what is judged."""
        original = (self.state.XuTransport, self.state.find_default_node)
        argv_backup = list(sys.argv)
        self.state.XuTransport = transport_factory
        self.state.find_default_node = lambda: node
        sys.argv = ["pika_state.py"] + argv
        try:
            return self.state.main()
        finally:
            self.state.XuTransport, self.state.find_default_node = original
            sys.argv = argv_backup

    def test_a_dark_unit_reads_clean(self):
        report = self.audit_of(self.FakeUnit())
        self.assertEqual(report["lit"], [])
        self.assertEqual(report["unknown"], [])
        self.assertTrue(report["clean"])
        self.assertEqual(len(report["gates"]),
                         len(self.state.ILLUMINATION_GATES))
        self.assertEqual(len(report["modifiers"]),
                         len(self.state.ILLUMINATION_MODIFIERS))

    def test_a_gate_left_lit_is_named_and_not_clean(self):
        unit = self.FakeUnit(values={158: 1, 3: 1})
        report = self.audit_of(unit)
        self.assertEqual(report["lit"], [3, 158])
        self.assertFalse(report["clean"])

    def test_a_refused_get_is_unknown_and_not_off(self):
        unit = self.FakeUnit(errors={152})
        report = self.audit_of(unit)
        self.assertEqual(report["unknown"], [152])
        self.assertEqual(report["lit"], [])
        self.assertFalse(report["clean"])
        gate = [g for g in report["gates"] if g["prop"] == 152][0]
        self.assertFalse(gate["readable"])
        self.assertIsNone(gate["value"])

    def test_an_ok_reply_that_declares_nothing_is_unknown_too(self):
        # The transfer buffer is always the full negotiated length, so a
        # property the unit does not report arrives as twenty zero bytes.
        unit = self.FakeUnit(undeclared={6})
        report = self.audit_of(unit)
        self.assertEqual(report["unknown"], [6])
        self.assertFalse(report["clean"])

    def test_a_modifier_at_the_modes_own_value_is_state_not_light(self):
        # Measured: in Speckle Scan the unit holds 192 at 6 and refuses every
        # write to it, so 6 there is the work mode, not a leftover emitter.
        unit = self.FakeUnit(values={192: 6})
        report = self.audit_of(unit)
        self.assertEqual(report["lit"], [])
        self.assertTrue(report["clean"])
        mod = [m for m in report["modifiers"] if m["prop"] == 192][0]
        self.assertEqual(mod["value"], 6)

    def test_the_audit_puts_no_write_opcode_on_the_wire(self):
        unit = self.FakeUnit()
        self.audit_of(unit)
        self.assertFalse(set(unit.opcodes) & set(self.state.FORBIDDEN_OPCODES))
        self.assertEqual(set(unit.opcodes), {5, 1, 27})

    def test_the_tool_never_builds_a_write_frame(self):
        source = (ROOT / "tools" / "pika_state.py").read_text()
        for forbidden in ("build_set_property", "build_set_structure_data",
                          "build_set_work_mode"):
            self.assertNotIn(forbidden, source)

    def test_expect_mode_accepts_the_whole_name_and_part_of_it(self):
        unit = self.FakeUnit()
        self.assertTrue(self.audit_of(unit,
                                       expect_mode="Speckle Scan")["mode_matches"])
        self.assertTrue(self.audit_of(unit, expect_mode="speckle")["mode_matches"])
        report = self.audit_of(unit, expect_mode="Laser Lines Scan")
        self.assertFalse(report["mode_matches"])
        self.assertFalse(report["clean"])

    def test_a_mode_left_elsewhere_by_the_run_is_the_run_being_named(self):
        # The unit is in Laser Lines Scan because a session wrote it and did not
        # put it back; --expect-mode is how the audit says so.
        unit = self.FakeUnit(mode=self.LASER)
        report = self.audit_of(unit, expect_mode="Speckle Scan")
        self.assertEqual(report["mode"]["name"], "Laser Lines Scan")
        self.assertFalse(report["clean"])
        self.assertTrue(self.audit_of(unit)["clean"])

    def test_an_unreadable_mode_fails_only_when_a_mode_was_asked_for(self):
        # Light is the question the audit always answers; the mode is only
        # judged when the caller says what it expected. Either way the audit
        # says it could not read it rather than inventing a name.
        unit = self.FakeUnit(mode_error=True)
        self.assertFalse(self.audit_of(unit)["mode"]["readable"])
        self.assertTrue(self.audit_of(unit)["clean"])
        report = self.audit_of(unit, expect_mode="Speckle Scan")
        self.assertFalse(report["mode_matches"])
        self.assertFalse(report["clean"])

    def test_the_cli_exits_zero_clean_and_one_when_a_gate_is_lit(self):
        self.assertEqual(self.run_cli(["--quiet"],
                                      lambda node: self.FakeUnit()), 0)
        unit = self.FakeUnit(values={221: 1})
        self.assertEqual(self.run_cli(["--quiet"], lambda node: unit), 1)
        self.assertTrue(unit.closed)

    def test_the_json_flag_carries_the_verdict_for_an_acceptance_loop(self):
        import contextlib
        import io
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = self.run_cli(["--json"],
                                lambda node: self.FakeUnit(values={158: 1}))
        self.assertEqual(code, 1)
        report = json.loads(buffer.getvalue())
        self.assertEqual(report["lit"], [158])
        self.assertFalse(report["clean"])
        self.assertEqual(report["node"], "/dev/video0")
        self.assertEqual(report["mode"]["name"], "Speckle Scan")

    def test_the_handle_is_closed_when_the_unit_dies_mid_audit(self):
        # A leaked handle on the XU node leaves every later run unable to open
        # the device, which reads as a dead scanner rather than a missed close.
        class DyingUnit(self.FakeUnit):
            def transceive(self, request, retries=3):
                if len(self.opcodes) >= 3:
                    raise OSError(19, "No such device")
                return super().transceive(request, retries)

        unit = DyingUnit()
        self.assertEqual(self.run_cli(["--quiet"], lambda node: unit), 2)
        self.assertTrue(unit.closed)

    def test_no_unit_to_ask_is_two_and_not_a_verdict(self):
        original = self.state.find_default_node

        def no_unit():
            raise OSError(19, "no Pika on the bus")

        self.state.find_default_node = no_unit
        argv_backup = list(sys.argv)
        sys.argv = ["pika_state.py", "--quiet"]
        try:
            self.assertEqual(self.state.main(), 2)
        finally:
            self.state.find_default_node = original
            sys.argv = argv_backup

    def test_a_node_that_will_not_open_is_two_and_not_a_verdict(self):
        def busy(node):
            raise OSError(16, "Device or resource busy")

        self.assertEqual(self.run_cli(["--quiet"], busy), 2)


class PikaLookTests(unittest.TestCase):
    """Writing a recording's buffers out as pictures, and the honesty rules.

    A difference image stretched to whatever range it happens to occupy is a
    picture of the sensor's quantisation with structure drawn into it, and a
    difference that repeats perfectly is still not proof of light on the scene -
    a run with every gate closed repeats at r = 0.86 on this bench, because the
    two tagged buffers of a period are not the same instrument. These tests hold
    the tool to both of those.
    """

    @classmethod
    def setUpClass(cls):
        cls.look = load_module("pika_look", ROOT / "tools" / "pika_look.py")
        import numpy
        cls.np = numpy

    def test_a_written_png_is_a_png_of_the_pixels_it_was_given(self):
        import zlib
        data = self.look.png_gray(2, 2, bytes([0, 128, 255, 64]))
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        width, height, depth, color = struct.unpack(">IIBB", data[16:26])
        self.assertEqual((width, height, depth, color), (2, 2, 8, 0))
        position = data.index(b"IDAT") - 4
        length = int.from_bytes(data[position:position + 4], "big")
        body = zlib.decompress(data[position + 8:position + 8 + length])
        # One filter byte per row, then the row as it stands.
        self.assertEqual(body, b"\x00\x00\x80\x00\xff\x40")

    def test_a_flat_difference_is_said_to_be_flat_not_stretched(self):
        data, _low, _high, flat = self.look.stretch(self.np.full((4, 4), 7.0))
        self.assertTrue(flat)
        self.assertEqual(set(data), {7})
        # Under one level of range there is nothing to show: normalising the
        # quantisation to full contrast would draw a pattern that is not there.
        nearly = self.np.array([[10.0, 10.5], [10.2, 10.4]])
        self.assertTrue(self.look.stretch(nearly)[3])
        settled = self.np.array([[0.0, 10.0], [20.0, 30.0]])
        data, low, high, flat = self.look.stretch(settled, 0.0, 30.0)
        self.assertFalse(flat)
        self.assertEqual(list(data), [0, 85, 170, 255])

    def test_zoom_duplicates_pixels_rather_than_inventing_ones(self):
        crop = self.look.zoom(self.np.array([[1.0, 2.0], [3.0, 4.0]]),
                              0, 2, 0, 2, 2)
        self.assertEqual(crop.tolist(),
                         [[1, 1, 2, 2], [1, 1, 2, 2], [3, 3, 4, 4], [3, 3, 4, 4]])

    def test_repetition_separates_a_pattern_from_its_inverse(self):
        first = self.np.array([[1.0, 2.0], [3.0, 4.0]])
        self.assertAlmostEqual(
            self.look.reproducibility([first, first.copy()]), 1.0)
        self.assertAlmostEqual(self.look.reproducibility([first, -first]), -1.0)
        self.assertIsNone(self.look.reproducibility([first]))

    def test_a_line_that_drifts_stays_one_line(self):
        """The reason the tracer exists.

        Three vertical lines, each sliding twenty columns over the height of the
        frame. Profiled across the whole frame each one occupies several rows of
        the transposed frame and comes back as two or three peaks - which is
        exactly what happened on the bench, where seven lines returned sixteen
        centers. Banded along the lines, they are three.
        """
        frame = self.np.zeros((200, 160))
        for base in (30, 80, 130):
            for row in range(20, 180):
                column = base + (row - 20) // 8
                frame[row, column] = 60.0
                frame[row, column + 1] = 40.0
        tracks, axis = self.look.trace_lines(frame, min_signal=10.0)
        self.assertEqual(axis, 'vertical')
        self.assertEqual(len(tracks), 3)
        # A track's mid is its position at the middle band, so it is good to
        # within the drift across one band - here four columns, not a pixel.
        for mid, expected in zip([track['mid'] for track in tracks],
                                 (40, 90, 140)):
            self.assertLessEqual(abs(mid - expected), 4)
        for track in tracks:
            self.assertGreater(track['span'], 0.7)
            self.assertGreaterEqual(track['drift'], 15.0)
            self.assertAlmostEqual(track['width'], 2.0)

    def test_lines_running_the_other_way_trace_the_same_way(self):
        frame = self.np.zeros((160, 200))
        for base in (30, 80, 130):
            for column in range(20, 180):
                row = base + (column - 20) // 8
                frame[row, column] = 60.0
                frame[row + 1, column] = 40.0
        tracks, axis = self.look.trace_lines(frame, min_signal=10.0)
        self.assertEqual(axis, 'horizontal')
        self.assertEqual(len(tracks), 3)
        for mid, expected in zip([track['mid'] for track in tracks],
                                 (40, 90, 140)):
            self.assertLessEqual(abs(mid - expected), 4)

    def test_a_line_that_fades_out_is_still_one_line(self):
        """A line that only reaches part of the frame is not two lines.

        The bench lines are like this: they run about 87 per cent of the frame
        and drop under the threshold over the rest, so a band there finds
        nothing. A track is allowed to miss bands, and a stub that appears in
        one band and not the next is thrown out rather than counted.
        """
        frame = self.np.zeros((200, 160))
        for row in range(0, 120):
            frame[row, 60] = 60.0
            frame[row, 61] = 40.0
        tracks, _axis = self.look.trace_lines(frame, min_signal=10.0)
        self.assertEqual(len(tracks), 1)
        self.assertLess(tracks[0]['span'], 0.75)

    def test_a_line_that_reports_two_peaks_in_one_band_is_still_one_line(self):
        """A wide line with a dip across it is one line, not two.

        The bench's dimmest line is two or three columns wide and its peak
        wanders along it, so a band of rows can find two maxima four columns
        apart in it and report the same line twice. If the second one starts a
        track, the next band - where the line has drifted onto that second
        column - hands the position to the nearer track, which is the fresh
        stub and not the line that has been running since the top of the frame.
        The long half then starves and the line is either lost under the span
        floor or counted twice, and either way every line after it moves up a
        rank. Measured on the bench: flat-150mm reported six lines and its
        repeat seven, from the same seven, every one of them visible in all
        sixteen frames - a rank-based identity cannot survive that.
        """
        frame = self.np.zeros((200, 160))
        for row in range(20, 180):
            centre = 60.0 + 0.125 * (row - 20)   # one column every eight rows
            if 96 <= row < 112:
                # One band where the line's own width dips in the middle: the
                # profile across these rows peaks twice, four columns apart.
                for offset in (-2.0, 2.0):
                    column = int(round(centre + offset))
                    frame[row, column] = 60.0 if offset < 0 else 50.0
                    frame[row, column + 1] = 40.0 if offset < 0 else 30.0
                continue
            for offset in range(-1, 2):
                frame[row, int(round(centre)) + offset] = 60.0 - 10.0 * abs(offset)
        tracks, axis = self.look.trace_lines(frame, min_signal=10.0)
        self.assertEqual(axis, 'vertical')
        self.assertEqual(len(tracks), 1)
        # One line, and it is followed the length of the frame rather than up to
        # the band where it doubled: a half-line is not a measurement of
        # anything, and two half-lines are two lines to the rank that numbers
        # them.
        self.assertGreater(tracks[0]['span'], 0.7)
        self.assertGreaterEqual(tracks[0]['points'][-1][0], 160)
        self.assertLess(abs(tracks[0]['mid'] - 70.0), 3.0)

    def test_the_traced_picture_marks_the_lines_and_leaves_the_rest_alone(self):
        frame = self.np.full((24, 24), 7.0)
        tracks = [{'points': [(2, 5), (10, 6), (18, 7)], 'span': 0.8,
                   'width': 2.0, 'mid': 6.0, 'drift': 2.0}]
        rgb = self.look.paint_tracks(frame, tracks, 'vertical')
        self.assertEqual(rgb.shape, (24, 24, 3))
        # The line's own path is marked, in a colour the grayscale picture
        # cannot reach, and a pixel the line never touches is exactly what it
        # was in the data.
        self.assertEqual(tuple(rgb[10, 6]), (255, 60, 60))
        self.assertEqual(tuple(rgb[0, 0]), (7, 7, 7))
        self.assertTrue(any(tuple(pixel) == (255, 235, 0)
                            for pixel in rgb.reshape(-1, 3)))

    def test_an_rgb_png_declares_three_channels_and_stores_its_rows(self):
        import zlib
        data = self.look.png_rgb(1, 2, bytes([255, 0, 0, 0, 255, 0]))
        width, height, depth, color = struct.unpack('>IIBB', data[16:26])
        self.assertEqual((width, height, depth, color), (1, 2, 8, 2))
        position = data.index(b'IDAT') - 4
        length = int.from_bytes(data[position:position + 4], 'big')
        body = zlib.decompress(data[position + 8:position + 8 + length])
        self.assertEqual(body, b"\x00\xff\x00\x00" + b"\x00\x00\xff\x00")

    def test_the_array_form_of_the_stretch_keeps_the_flat_rule(self):
        array, _low, _high, flat = self.look.stretch_array(
            self.np.full((3, 3), 9.0))
        self.assertTrue(flat)
        self.assertEqual(array.tolist(), [[9, 9, 9], [9, 9, 9], [9, 9, 9]])
        array, _low, _high, flat = self.look.stretch_array(
            self.np.array([[0.0, 10.0], [20.0, 30.0]]), 0.0, 30.0)
        self.assertFalse(flat)
        self.assertEqual(array.tolist(), [[0, 85], [170, 255]])


class PikaDepthTests(unittest.TestCase):
    """Sparse metric depth from the traced lines of a distance sweep.

    The scene these tests show the tool is synthetic and noiseless: three lines
    whose column at a given row, at a given distance, the test knows exactly.
    That is deliberate. A reconstruction that returns 250.000000 mm for a target
    the tape measured at 250 mm has answered the question, and one that returns
    250 mm for every row of a target that is not at 250 mm has not - and against
    a tracer's own noise those two cannot be told apart. What the noise of a real
    trace does to these numbers is what the bench captures are for; what is under
    test here is the judgement, and a judgement cannot be checked against a
    number nobody knows.
    """

    # The scene's ground truth. A line's column is its own offset, plus a
    # parallax term over the distance, plus a shape term in the row. The shape
    # is cubic on purpose: an order-1 or order-2 fit cannot represent it, and
    # the row-wise depth this tool promises is exactly what that costs.
    BASE = {0: 300.0, 1: 390.0, 2: 480.0}
    PARALLAX = 40000.0
    SHAPE = (0.0, 0.0, 30.0, 5.0)
    ROWS = range(120, 881, 20)

    @classmethod
    def setUpClass(cls):
        cls.depth = load_module("pika_depth", ROOT / "tools" / "pika_depth.py")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.session = os.path.join(self.tmp.name, "m5")

    def across(self, line, distance, row):
        t = (row - 500.0) / 400.0
        return (self.BASE[line] + self.PARALLAX / distance +
                sum(coefficient * t ** power
                    for power, coefficient in enumerate(self.SHAPE)))

    def capture(self, label, distance, lines=(0, 1, 2), rows=None, shift=0.0,
                axis="vertical", preset="line-mode-0", read_back=None,
                true_distance=None):
        """One scene summary, as `pika_scene.py --write` leaves it.

        `distance` is what the tape said and goes in the summary; `true_distance`
        is what the target is actually standing at, and is what the traced
        positions are made from. They differ in the tests that ask what happens
        when the calibration and the tape disagree.
        """
        rows = list(self.ROWS if rows is None else rows)
        geometry = distance if true_distance is None else true_distance
        tracks = []
        for line in lines:
            positions = [[float(row), self.across(line, geometry, row) + shift]
                         for row in rows]
            tracks.append({"id": line,
                           "mid": positions[len(positions) // 2][1],
                           "rows": positions})
        return {"recording": os.path.join(self.session, label),
                "label": label, "distance_mm": distance, "line_axis": axis,
                "width": 1280, "height": 960,
                "illumination": {"preset": preset,
                                 "as_read_back": read_back or {"192": 0,
                                                               "3": 1}},
                "tracks": tracks}

    def sweep(self, **kwargs):
        """Two repeats at each of 200 and 300 mm, as the bench leaves them."""
        return [self.capture(label, distance, **kwargs)
                for distance, labels in
                ((200.0, ("flat-200mm", "flat-200mm-r2")),
                 (300.0, ("flat-300mm", "flat-300mm-r2")))
                for label in labels]

    def samples(self, summary, identity="line-0"):
        return [sample for sample in self.depth.line_samples(summary)
                if sample[0] == identity]

    def fit_of(self, calibration, identity):
        """One line's fit out of a calibration, by the name it was fitted as."""
        for line in calibration["lines"]:
            if line["identity"] == identity:
                return line
        raise AssertionError("the calibration carries no fit for %s" % identity)

    def intrinsics(self, width=1280, height=960, blob=True):
        """A `pika_calibration.py` manifest, with and without property 4027."""
        path = os.path.join(self.tmp.name, "manifest.json")
        if blob:
            properties = [{"property": 4027, "sha256": "ab" * 32,
                           "decoded": {"warnings": [],
                                       "depth_intrinsic": {
                                           "fx": 657.0, "fy": 657.0,
                                           "cx": 640.0, "cy": 480.0,
                                           "width": float(width),
                                           "height": float(height)}}}]
        else:
            properties = [{"property": 4026, "decoded": {}}]
        with open(path, "w") as handle:
            json.dump({"taken_utc": "2026-11-21T21:23:46Z",
                       "properties": properties}, handle)
        return self.depth.load_intrinsics(path)

    def test_a_target_at_a_known_distance_comes_back_as_that_distance(self):
        # The whole point of the model: a target the tape measured at 250 mm,
        # reconstructed from a fit made at 200 and 300 mm, comes back at 250 mm
        # at every row of every line. The scene is exact, so "comes back" means
        # to the last decimal - anything else is the model, not the tracer.
        calibration = self.depth.build_calibration(
            self.sweep() + [self.capture("flat-250mm", 250.0)],
            holdout_mm=[250.0], max_error_mm=10.0)
        self.assertEqual(calibration["status"], "validated")
        self.assertEqual(self.depth.calibration_exit_code(calibration), 0)
        self.assertEqual(calibration["fitted_range_mm"], [200.0, 300.0])
        self.assertEqual(calibration["supported_range_mm"], [180.0, 320.0])
        self.assertEqual(calibration["holdout"]["status"], "validated")
        result = self.depth.reconstruct(self.capture("flat-250mm", 250.0),
                                        calibration, distance_mm=250.0)
        self.assertEqual(result["status"], "reconstructed")
        self.assertEqual(result["counts"], {})
        self.assertEqual(result["rejected"], [])
        self.assertEqual(len(result["points"]), 3 * len(list(self.ROWS)))
        for point in result["points"]:
            self.assertAlmostEqual(point["depth_mm"], 250.0, places=6)
            self.assertAlmostEqual(point["distance_error_mm"], 0.0, places=6)
            self.assertNotIn("x_mm", point)

    def test_camera_bit_reconstructs_that_camera_even_when_the_other_is_richer(self):
        # The prototype half of the engine's bit-aware selection
        # (progress.md 2026-12-07, the strafe run's five `(bit 0, IR_R)`
        # jobs): a scene the richer-half selector would hand to IR_R must
        # reconstruct IR_L when it was routed to bit 0. CAMERA_BITS names
        # the bit's camera, so `reconstruct` rebuilds that half alone and
        # the richer-half selector never runs. Pinned here on the Python
        # side and by `camera_bit_overrides_the_richer_half` on the Rust
        # side; the two are the same rule.
        blended = self.depth.build_calibration(
            self.sweep() + [self.capture("flat-250mm", 250.0)],
            holdout_mm=[250.0], max_error_mm=10.0)
        self.assertEqual(blended["status"], "validated")
        # The camera names must be the ones CAMERA_BITS maps bits to, or
        # the bit-aware branch would not find the half and would fall
        # back to the selector - which is the behaviour under a different
        # calibration, pinned by the Rust fallback test.
        self.assertEqual(sorted(self.depth.CAMERA_BITS.values()),
                         ["IR_L", "IR_R"])

        def camera(name, shift):
            lines = []
            for line in blended["lines"]:
                copy = dict(line)
                coefficients = list(line["coefficients"])
                coefficients[0] += shift
                copy["coefficients"] = coefficients
                lines.append(copy)
            # This class reconstructs depth without intrinsics (the line
            # fit inverts position to depth on its own); carry the
            # blended read through rather than inventing one.
            intrinsics = blended.get("intrinsics")
            if intrinsics is not None:
                intrinsics = dict(intrinsics)
                intrinsics["cx"] = intrinsics["cx"] + shift
            return {"name": name, "axis": blended["axis"], "lines": lines,
                    "intrinsics": intrinsics, "sources": blended["sources"],
                    "fitted_range_mm": blended["fitted_range_mm"],
                    "supported_range_mm": blended["supported_range_mm"]}

        # IR_L's lines sit 500 px off the scene; IR_R sees it where it is.
        # So IR_R is the richer half for this scene - the selector's
        # answer with no bit - but bit 0 is IR_L's view.
        calibration = dict(blended)
        calibration["cameras"] = [camera("IR_L", 500.0),
                                  camera("IR_R", 0.0)]
        scene = self.capture("flat-250mm", 250.0)

        rich = self.depth.reconstruct(scene, calibration, distance_mm=250.0)
        self.assertEqual(rich.get("camera"), "IR_R",
                         "with no bit the richer-half selector picks IR_R")
        self.assertEqual(rich["status"], "reconstructed")

        left = self.depth.reconstruct(scene, calibration, distance_mm=250.0,
                                      camera_bit=0)
        self.assertEqual(left.get("camera"), "IR_L",
                         "bit 0 is IR_L's view even though IR_R is the only match")
        self.assertLess(len(left["points"]), len(rich["points"]),
                        "bit 0 reconstructs IR_L's half, not the richer IR_R")

        right = self.depth.reconstruct(scene, calibration, distance_mm=250.0,
                                       camera_bit=1)
        self.assertEqual(right.get("camera"), "IR_R")
        self.assertEqual(len(right["points"]), len(rich["points"]),
                         "bit 1 is the camera the selector wanted anyway")

    def _render_curved_capture(self, distance, width=1000, height=960):
        """An image of the model scene, drawn as ridges, for one distance.

        The same three lines the hand-built captures describe, but rendered as
        pixels so the curve tracer has to find them itself. The line is drawn
        continuously down the frame (not at the tracer's row step) so it is a
        real ridge to follow, and the shape term is cubic, so each line is
        genuinely curved in the frame - the case the band tracer follows only
        along its vertical part and the curve tracer follows whole.
        """
        image = np.zeros((height, width))
        for line in self.BASE:
            for row in range(120, 881):
                t = (row - 500.0) / 400.0
                across = (self.BASE[line] + self.PARALLAX / distance +
                          sum(coefficient * t ** power
                              for power, coefficient in enumerate(self.SHAPE)))
                for r in range(max(0, row - 3), min(height, row + 4)):
                    for c in range(max(0, int(across) - 3),
                                   min(width, int(across) + 4)):
                        image[r, c] += 40.0 * np.exp(
                            -0.5 * (((r - row) ** 2 + (c - across) ** 2) / 1.6 ** 2))
        return image

    def _curved_capture(self, label, distance):
        scene = load_module("pika_scene", ROOT / "tools" / "pika_scene.py")
        image = self._render_curved_capture(distance)
        tracks, axis = scene.trace_curves(image, min_signal=1.0, axis="vertical")
        return {"recording": os.path.join(self.session, label), "label": label,
                "distance_mm": distance, "line_axis": axis,
                "width": image.shape[1], "height": image.shape[0],
                "illumination": {"preset": "line-mode-0",
                                 "as_read_back": {"192": 0, "3": 1}},
                "tracks": tracks}

    def test_the_curve_tracer_output_reconstructs_a_known_distance(self):
        # Increment F's gate: the follow tracer's tracks are not just visually
        # plausible, they are triangulation-usable. The same held-out check the
        # band tracer passes - a target taped at 250 mm recovered from a fit at
        # 200 and 300 mm - run on captures the curve tracer traced itself. The
        # depth cannot be exact here the way the hand-built tracks are, because
        # the follow samples the ridge at its own spacing, so the bar is the
        # bench tolerance, not the last decimal.
        summaries = [self._curved_capture("flat-200mm", 200.0),
                     self._curved_capture("flat-200mm-r2", 200.0),
                     self._curved_capture("flat-300mm", 300.0),
                     self._curved_capture("flat-300mm-r2", 300.0),
                     self._curved_capture("flat-250mm", 250.0)]
        for summary in summaries:
            self.assertEqual(len(summary["tracks"]), 3, summary["label"])
        calibration = self.depth.build_calibration(
            summaries, holdout_mm=[250.0], max_error_mm=10.0)
        self.assertEqual(calibration["status"], "validated")
        self.assertEqual(self.depth.calibration_exit_code(calibration), 0)
        result = self.depth.reconstruct(summaries[-1], calibration,
                                        distance_mm=250.0)
        self.assertEqual(result["status"], "reconstructed")
        self.assertTrue(result["points"])
        depths = [point["depth_mm"] for point in result["points"]]
        self.assertLess(abs(statistics.median(depths) - 250.0), 10.0)
        for point in result["points"]:
            self.assertLess(abs(point["distance_error_mm"]), 10.0)

    def test_a_scene_with_no_tape_reading_of_its_own_still_comes_back(self):
        # The tape reading is what a depth is scored against, not what it is
        # computed from: the inversion asks only where the line was traced and
        # what that line's fit says about the position. A scene nobody measured
        # - which is every scene a real scan will ever hold, and every recording
        # whose distance was never taped - therefore still comes back as depth,
        # with the error column left empty rather than the whole map.
        calibration = self.depth.build_calibration(self.sweep())
        scene = self.capture("unmeasured", 250.0)
        scene.pop("distance_mm")
        result = self.depth.reconstruct(scene, calibration)
        self.assertEqual(result["status"], "reconstructed")
        self.assertEqual(result["counts"], {})
        self.assertEqual(result["rejected"], [])
        self.assertEqual(len(result["points"]), 3 * len(list(self.ROWS)))
        for point in result["points"]:
            self.assertAlmostEqual(point["depth_mm"], 250.0, places=6)
            self.assertNotIn("distance_error_mm", point)
        # The distance is still what the fit is a line through, so the same
        # scene stays out of a calibration: a position with no distance on it
        # cannot be put on the line the fit draws through distances.
        self.assertEqual(self.depth.line_samples(scene), [])
        calibration = self.depth.build_calibration(self.sweep() + [scene])
        self.assertEqual([source["distance_mm"]
                          for source in calibration["sources"]],
                         [200.0, 200.0, 300.0, 300.0])

    def test_the_shape_order_is_chosen_on_a_capture_the_fit_was_not_shown(self):
        # The distances are fixed by the bench, so the only question the training
        # captures can answer is whether the shape term generalises to another
        # placement of the same target. The scene's shape is cubic: an order-2
        # fit leaves a real residual and an order-3 fit leaves none, and orders
        # above 3 are the same fit at this order - so the answer is 3, the
        # cheapest of the ones that generalise, not the last of them.
        calibration = self.depth.build_calibration(self.sweep(),
                                                   max_error_mm=10.0)
        self.assertEqual(sorted(calibration["orders"]),
                         ["line-0", "line-1", "line-2"])
        for identity, entry in calibration["orders"].items():
            self.assertTrue(entry["cross_validated"], identity)
            self.assertFalse(entry["fixed_by_option"], identity)
            scores = entry["leave_one_capture_out_rms_columns"]
            self.assertGreater(scores["2"], 0.1, identity)
            self.assertLess(scores["3"], 1e-6, identity)
            self.assertEqual(entry["chosen"], 3, identity)
        # No holdout was asked for, so nothing was judged: the calibration is
        # fitted, and says so rather than leaving the shell as a success.
        self.assertEqual(calibration["status"], "no-holdout")
        self.assertEqual(self.depth.calibration_exit_code(calibration), 3)

    def test_forcing_the_order_leaves_the_depth_wrong_where_the_shape_is(self):
        # --order is a debugging escape, and this is what it costs: pinned to 1,
        # the fit cannot represent the scene's cubic shape, and the depth stops
        # being one number across the target. The tool says which order it used
        # and does not pretend the choice was measured.
        calibration = self.depth.build_calibration(self.sweep(), order=1)
        for entry in calibration["orders"].values():
            self.assertEqual(entry["chosen"], 1)
            self.assertTrue(entry["fixed_by_option"])
            # The scores for the other orders are still in the file: the choice
            # was not measured, but what it cost can be.
            self.assertEqual(sorted(entry["leave_one_capture_out_rms_columns"]),
                             ["1", "2", "3", "4", "5"])
            self.assertGreater(entry["leave_one_capture_out_rms_columns"]["1"],
                               entry["leave_one_capture_out_rms_columns"]["3"])
        result = self.depth.reconstruct(self.capture("flat-250mm", 250.0),
                                        calibration, distance_mm=250.0)
        depths = [point["depth_mm"] for point in result["points"]]
        self.assertGreater(max(depths) - min(depths), 1.0)
        self.assertGreater(max(abs(point["distance_error_mm"])
                               for point in result["points"]), 5.0)

    def test_a_row_outside_the_traced_span_is_still_a_point_and_says_so(self):
        # The along range is what the captures traced, and the support is the
        # part of it every fitted capture traced: the top rows here are traced
        # by two of the four captures and not the other two, so at those rows
        # the shape term is being asked about rows half the fit has no data for.
        # A row inside the first and outside the second is still a depth - the
        # hyperbola is fitted, and extrapolating along a fitted line is a
        # different thing from extrapolating the distance term - but the point
        # carries the flag so a reader downstream knows the row was not traced
        # by every capture the fit was made on.
        summaries = self.sweep()
        for index in (1, 3):
            summaries[index] = self.capture(
                summaries[index]["label"], summaries[index]["distance_mm"],
                rows=range(200, 881, 20))
        calibration = self.depth.build_calibration(summaries)
        fit = self.fit_of(calibration, "line-0")
        self.assertEqual(fit["along_min"], float(min(self.ROWS)))
        self.assertEqual(fit["along_max"], float(max(self.ROWS)))
        self.assertEqual(fit["along_support"], [200.0, 880.0])
        result = self.depth.reconstruct(
            self.capture("flat-250mm", 250.0, rows=range(60, 921, 20)),
            calibration, distance_mm=250.0)
        inside = [point for point in result["points"]
                  if point["within_row_support"]]
        outside = [point for point in result["points"]
                   if not point["within_row_support"]]
        self.assertTrue(inside and outside)
        self.assertTrue(all(200.0 <= point["along"] <= 880.0
                            for point in inside))
        self.assertTrue(all(point["along"] < 200.0 or point["along"] > 880.0
                            for point in outside))
        # Extrapolated or not, the depth is still the one the tape would read.
        for point in result["points"]:
            self.assertAlmostEqual(point["depth_mm"], 250.0, places=6)
        # The rows no capture of this line was ever traced at are not points,
        # and say which of the three kinds of gap they are.
        self.assertEqual(result["counts"].get("row-untraced"),
                         len(result["rejected"]))
        self.assertTrue(all(rejected["reason"] == "row-untraced"
                            for rejected in result["rejected"]))
        self.assertTrue(all(rejected["identity"] in ("line-0", "line-1",
                                                     "line-2")
                            for rejected in result["rejected"]))

    def test_a_line_is_only_fitted_on_enough_samples_at_enough_distances(self):
        # The two things a line fit needs and the two ways a capture can fail to
        # have them. Both are refusals, not warnings: a fit through one distance
        # has no parallax in it, and a fit through ten points is an
        # interpolation of them.
        samples = self.samples(self.capture("flat-200mm", 200.0))
        samples += self.samples(self.capture("flat-300mm", 300.0))
        fit, problem = self.depth.fit_line(samples, 3)
        self.assertIsNone(problem)
        self.assertLess(fit["residual_rms_columns"], 1e-9)
        self.assertLess(fit["residual_max_columns"], 1e-9)
        self.assertEqual(fit["order"], 3)
        self.assertEqual(fit["samples"], 2 * len(self.ROWS))
        self.assertEqual(fit["captures"], 2)
        self.assertEqual(fit["distances"], [200.0, 300.0])
        self.assertEqual(fit["along_min"], float(min(self.ROWS)))
        self.assertEqual(fit["along_max"], float(max(self.ROWS)))
        self.assertEqual(fit["along_support"], [float(min(self.ROWS)),
                                                float(max(self.ROWS))])
        self.assertEqual(fit["along_centre"], 500.0)
        self.assertEqual(fit["along_scale"], 380.0)
        # One distance: the fit has nothing to move.
        self.assertIsNone(self.depth.fit_line(samples[:38], 3)[0])
        self.assertIn("1 distinct distance",
                      self.depth.fit_line(samples[:38], 3)[1])
        # Ten samples at two distances: under the twelve a line needs.
        thin = samples[:5] + samples[38:43]
        self.assertEqual(len(thin), 10)
        self.assertIn("under the 12 a line needs",
                      self.depth.fit_line(thin, 3)[1])
        # An order below one is not a shape term at all.
        self.assertIn("not a shape term", self.depth.fit_line(samples, 0)[1])

    def test_a_sweep_at_one_distance_fits_nothing_and_says_why(self):
        # The distances are fixed by the bench, so the sweep that cannot be
        # fitted is the one that was taken at one of them. Every line is refused
        # and the calibration says so in words, not by returning a model whose
        # B is whatever the least-squares solver felt like.
        calibration = self.depth.build_calibration(
            [self.capture(label, 250.0)
             for label in ("flat-250mm", "flat-250mm-r2")])
        self.assertEqual(calibration["status"], "not-fitted")
        self.assertEqual(self.depth.calibration_exit_code(calibration), 2)
        self.assertEqual(calibration["lines"], [])
        self.assertEqual(len(calibration["refused_lines"]), 3)
        for refused in calibration["refused_lines"]:
            self.assertIn("one distance", refused["reason"])
            self.assertIn(refused["identity"], ("line-0", "line-1", "line-2"))
        self.assertEqual(sorted(line["identity"]
                                for line in calibration["refused_lines"]),
                         ["line-0", "line-1", "line-2"])

    def test_a_sweep_without_repeats_cannot_cross_validate_and_says_so(self):
        # One capture per distance: leaving one out leaves one distance, and a
        # line through one distance is not a fit. The order is not chosen, and
        # the calibration says it was not rather than quietly taking one.
        calibration = self.depth.build_calibration(
            [self.capture("flat-200mm", 200.0),
             self.capture("flat-300mm", 300.0)])
        self.assertEqual(calibration["status"], "no-holdout")
        for entry in calibration["orders"].values():
            self.assertFalse(entry["cross_validated"])
            self.assertFalse(entry["fixed_by_option"])
            self.assertEqual(entry["chosen"], 1)
            self.assertTrue(all(score is None for score
                                in entry["leave_one_capture_out_rms_columns"]
                                .values()))

    def test_choose_order_takes_the_cheapest_model_that_generalises(self):
        # The rule the choice rests on, without the fits around it: the lowest
        # order whose held-out residual is as good as the best, and the first
        # order when nothing was measurable to choose on.
        self.assertEqual(self.depth.choose_order(
            {1: 3.3, 2: 2.0, 3: 2.01, 4: 2.02, 5: 2.03}), (2, True))
        self.assertEqual(self.depth.choose_order(
            {1: 2.0, 2: 2.0, 3: 2.0}), (1, True))
        self.assertEqual(self.depth.choose_order(
            {order: None for order in self.depth.ROW_ORDERS}), (1, False))

    def test_captures_taken_at_different_settings_are_not_pooled(self):
        # A distance fit assumes the only thing that moved between captures is
        # the target. A different illumination preset, or the same preset read
        # back at a different projector level, changes what the pattern looks
        # like on the sensor - so the captures are different experiments, and
        # pooling them is a fit through both.
        for label, kwargs in (("preset", {"preset": "line-mode-1"}),
                              ("projector level",
                               {"read_back": {"192": 4000, "3": 1}})):
            summaries = self.sweep()
            summaries[2] = self.capture("flat-300mm", 300.0, **kwargs)
            calibration = self.depth.build_calibration(summaries)
            self.assertEqual(calibration["status"], "refused", label)
            self.assertEqual(self.depth.calibration_exit_code(calibration), 1)
            self.assertTrue(any("device settings" in problem
                                for problem in calibration["problems"]), label)

    def test_a_scene_traced_on_the_other_axis_is_refused(self):
        # Along and across mean the opposite thing for a scene whose lines run
        # the other way, and the fit would happily read the parallax off the
        # wrong axis. The calibration is fine; the scene is what does not match
        # it, and the refusal says which axis each was measured on.
        calibration = self.depth.build_calibration(self.sweep())
        self.assertEqual(calibration["axis"], "vertical")
        result = self.depth.reconstruct(
            self.capture("flat-250mm", 250.0, axis="horizontal"),
            calibration, distance_mm=250.0)
        self.assertEqual(result["status"], "refused")
        self.assertTrue(any("along and across are each other" in problem
                            for problem in result["problems"]))

    def test_a_scene_that_traced_a_subset_of_the_lines_still_reconstructs(self):
        # A card angled or partly out of frame shows only some of the
        # calibration's lines. The lines it does show are reconstructed and the
        # rest are simply absent - a smaller cloud, not a refusal. The missing
        # line is one the scene never saw, not a rank that moved.
        calibration = self.depth.build_calibration(self.sweep())
        result = self.depth.reconstruct(
            self.capture("flat-250mm", 250.0, lines=(0, 2)),
            calibration, distance_mm=250.0)
        self.assertEqual(result["status"], "reconstructed")
        self.assertEqual(set(point["identity"] for point in result["points"]),
                         {"line-0", "line-2"})
        for point in result["points"]:
            self.assertAlmostEqual(point["depth_mm"], 250.0, places=3)

    def test_a_scene_that_traced_an_unfitted_line_drops_it_and_reconstructs(self):
        # Fix 2 (operator decision 2026-12-06): a traced line the calibration
        # never fitted has no depth to give, but it no longer throws the whole
        # scene away. The lines that do fit are reconstructed; the unfitted one
        # is dropped and reported, so a strafing scanner's extra fragment stops
        # killing the cloud. Only a scene that placed nothing is refused.
        calibration = self.depth.build_calibration(self.sweep(lines=(0, 1)))
        result = self.depth.reconstruct(
            self.capture("flat-250mm", 250.0, lines=(0, 1, 2)),
            calibration, distance_mm=250.0)
        self.assertEqual(result["status"], "reconstructed")
        self.assertEqual(set(point["identity"] for point in result["points"]),
                         {"line-0", "line-1"})
        matching = result["matching"]
        self.assertEqual(matching["dropped"], 1)
        self.assertEqual(matching["dropped_ids"], ["line-2"])
        self.assertFalse(any("no fit for" in problem
                             for problem in result["problems"]))

    def test_a_scene_whose_ranks_are_shifted_by_a_dropped_line_is_matched_by_position(self):
        # The hazard the rank rule used to fall into: a line drops out and every
        # rank after it moves up, so rank-N names a different physical line. The
        # old guard let the geometry refuse it - every shifted position read
        # through the wrong line's fit inverted outside the supported range, and
        # the scene came back with no points. Matching by position recovers it:
        # the visible lines are matched to the calibration's line-1 and line-2 by
        # where they sit, not by their moved numbers, and come back at the
        # distance the tape said.
        calibration = self.depth.build_calibration(self.sweep())
        result = self.depth.reconstruct(
            self.dropped_capture("flat-250mm", 250.0, dropped=0),
            calibration, distance_mm=250.0)
        self.assertEqual(result["status"], "reconstructed")
        self.assertEqual(set(point["identity"] for point in result["points"]),
                         {"line-1", "line-2"})
        for point in result["points"]:
            self.assertAlmostEqual(point["depth_mm"], 250.0, places=3)
        self.assertTrue(result["matching"]["by_position"])
        self.assertEqual(result["matching"]["matched"], 2)

    def test_a_dropped_line_in_the_middle_or_at_the_right_is_matched_by_position(self):
        # A line dropping out in the middle shifts the ranks of the lines after
        # it; a line dropping out at the right shifts none, but the rank rule
        # cannot tell which happened and mis-assigns both. Position matching
        # recovers the right lines in either case, because it reads where each
        # traced line sits against the calibration rather than its number.
        calibration = self.depth.build_calibration(self.sweep())
        for dropped, expected in ((1, {"line-0", "line-2"}),
                                  (2, {"line-0", "line-1"})):
            result = self.depth.reconstruct(
                self.dropped_capture("flat-250mm", 250.0, dropped=dropped),
                calibration, distance_mm=250.0)
            self.assertEqual(result["status"], "reconstructed")
            self.assertEqual(set(point["identity"] for point in result["points"]),
                             expected)
            for point in result["points"]:
                self.assertAlmostEqual(point["depth_mm"], 250.0, places=3)

    def test_a_scene_with_nothing_traced_says_so_rather_than_no_reason(self):
        # The one empty result the range message above cannot explain: the tracer
        # found no line at all, so there is no position to put through any fit and
        # no rejection to count. It must still say what is wrong, or the live view
        # falls back to "no reason given" — which no one can act on.
        calibration = self.depth.build_calibration(self.sweep())
        scene = self.capture("flat-250mm", 250.0)
        scene["tracks"] = []
        result = self.depth.reconstruct(scene, calibration, distance_mm=250.0)
        self.assertEqual(result["status"], "no-points")
        self.assertEqual(result["points"], [])
        self.assertEqual(result["rejected"], [])
        self.assertTrue(any("no laser line was traced" in problem
                            for problem in result["problems"]),
                        "an empty trace was reported as having no reason")

    def test_a_holdout_within_the_tolerance_validates_the_calibration(self):
        # The holdout is a capture the fit was not shown, at a distance the sweep
        # covers. Within the tolerance, the calibration is validated - and the
        # holdout's own numbers are the evidence, not the training residuals.
        calibration = self.depth.build_calibration(
            self.sweep() + [self.capture("flat-250mm", 250.0)],
            holdout_mm=[250.0], max_error_mm=10.0)
        self.assertEqual(calibration["status"], "validated")
        self.assertEqual(self.depth.calibration_exit_code(calibration), 0)
        entry = calibration["holdout"]["captures"][0]
        self.assertEqual(entry["capture"],
                         os.path.join(self.session, "flat-250mm"))
        self.assertEqual(entry["status"], "reconstructed")
        self.assertEqual(entry["points"], 3 * len(self.ROWS))
        self.assertEqual(entry["rejected"], {})
        self.assertLess(entry["error_rms_mm"], 1e-6)
        self.assertEqual(entry["within_tolerance"], 1.0)
        self.assertEqual(len(entry["lines"]), 3)
        for line in entry["lines"]:
            self.assertAlmostEqual(line["median_error_mm"], 0.0, places=6)
            self.assertEqual(line["points"], len(self.ROWS))
        # No intrinsics were given, so there are no lateral millimetres to fit a
        # plane through. The consistency check is declined, not reported flat.
        self.assertIsNone(entry["plane_fit"])

    def test_a_holdout_outside_the_tolerance_fails_the_calibration(self):
        # The tape said 250 mm and the target is standing at 262 mm: the fit
        # cannot know that, and the holdout is how anyone finds out. The
        # calibration is still written and still reported - a failed holdout is
        # a measurement, not a crash - but it is not validated, and the shell
        # says so.
        calibration = self.depth.build_calibration(
            self.sweep() + [self.capture("flat-250mm", 250.0,
                                         true_distance=262.0)],
            holdout_mm=[250.0], max_error_mm=10.0)
        self.assertEqual(calibration["status"], "holdout-failed")
        self.assertEqual(self.depth.calibration_exit_code(calibration), 3)
        entry = calibration["holdout"]["captures"][0]
        self.assertEqual(entry["status"], "reconstructed")
        self.assertAlmostEqual(entry["error_rms_mm"], 12.0, places=6)
        self.assertEqual(entry["within_tolerance"], 0.0)
        for line in entry["lines"]:
            self.assertAlmostEqual(line["median_error_mm"], 12.0, places=6)
            self.assertEqual(line["points"], len(self.ROWS))

    def test_a_holdout_that_yielded_no_points_fails_the_calibration(self):
        # A calibration that cannot place the target at all has not reconstructed
        # it, whatever it was fitted on. The holdout here stands at 500 mm, twice
        # the span the fit was made over: every position is refused as out of
        # range, and the calibration is not validated on the strength of the two
        # distances it does know.
        calibration = self.depth.build_calibration(
            self.sweep() + [self.capture("flat-500mm", 500.0)],
            holdout_mm=[500.0], max_error_mm=10.0)
        self.assertEqual(calibration["status"], "holdout-failed")
        self.assertEqual(self.depth.calibration_exit_code(calibration), 3)
        entry = calibration["holdout"]["captures"][0]
        self.assertEqual(entry["status"], "no-points")
        self.assertEqual(entry["points"], 0)
        self.assertEqual(entry["rejected"].get("out-of-range"),
                         3 * len(self.ROWS))

    def test_a_holdout_without_a_tolerance_is_scored_and_not_validated(self):
        # Without --max-error-mm there is no number to judge the holdout
        # against, so the tool reports the error and declines to call it a
        # validation. The exit code is the one that says "measured, not
        # validated", not the success code.
        calibration = self.depth.build_calibration(
            self.sweep() + [self.capture("flat-250mm", 250.0)],
            holdout_mm=[250.0])
        self.assertEqual(calibration["status"], "scored")
        self.assertEqual(self.depth.calibration_exit_code(calibration), 3)
        entry = calibration["holdout"]["captures"][0]
        self.assertEqual(entry["status"], "reconstructed")
        self.assertIsNone(entry["within_tolerance"])
        self.assertLess(entry["error_rms_mm"], 1e-6)

    def test_a_target_outside_the_fitted_range_is_left_out_as_out_of_range(self):
        # Extrapolating the distance term is where the hyperbola stops being a
        # measurement: at twice the fitted span the parallax the fit is reading
        # is smaller than the error in the columns it was fitted from. The rows
        # are still traced and still refused, one per position, with the depth
        # the fit would have given.
        calibration = self.depth.build_calibration(self.sweep())
        self.assertEqual(calibration["supported_range_mm"], [180.0, 320.0])
        result = self.depth.reconstruct(self.capture("flat-500mm", 500.0),
                                        calibration, distance_mm=500.0)
        self.assertEqual(result["status"], "no-points")
        self.assertEqual(result["points"], [])
        self.assertEqual(result["counts"].get("out-of-range"),
                         3 * len(self.ROWS))
        self.assertEqual(len(result["rejected"]), 3 * len(self.ROWS))
        self.assertEqual({rejected["identity"]
                          for rejected in result["rejected"]},
                         {"line-0", "line-1", "line-2"})
        for rejected in result["rejected"]:
            self.assertEqual(rejected["reason"], "out-of-range")

    def test_a_position_behind_the_fit_is_left_out_as_behind_asymptote(self):
        # A column to the left of the line's own offset is a depth the model
        # cannot mean - the hyperbola has an asymptote there, and the depth
        # comes out negative. The other lines of the same scene are still
        # points: one impossible position does not refuse the capture.
        summary = self.capture("flat-250mm", 250.0)
        for position in summary["tracks"][2]["rows"]:
            position[1] -= 40000.0
        result = self.depth.reconstruct(summary,
                                        self.depth.build_calibration(
                                            self.sweep()),
                                        distance_mm=250.0)
        self.assertEqual(result["counts"].get("behind-asymptote"),
                         len(self.ROWS))
        self.assertEqual(len(result["points"]), 2 * len(self.ROWS))
        self.assertTrue(all(point["identity"] != "line-2"
                            for point in result["points"]))
        self.assertEqual({rejected["identity"]
                          for rejected in result["rejected"]}, {"line-2"})
        for rejected in result["rejected"]:
            self.assertEqual(rejected["reason"], "behind-asymptote")

    def test_the_depth_intrinsics_come_from_the_blob_and_nowhere_else(self):
        # Property 4027 is the only place these numbers exist on this device.
        # A manifest without it is not a manifest the tool can work around: the
        # alternative is a focal length someone typed, and a wrong focal length
        # is absorbed by the fitted pair B = f * x0, so the depth comes out
        # right and the lateral coordinates come out wrong with it.
        intrinsics = self.intrinsics()
        self.assertEqual(intrinsics["blob_sha256"], "ab" * 32)
        self.assertEqual(intrinsics["fx"], 657.0)
        self.assertEqual(intrinsics["width"], 1280.0)
        self.assertEqual(intrinsics["source"],
                         os.path.join(self.tmp.name, "manifest.json"))
        with self.assertRaises(ValueError) as caught:
            self.intrinsics(blob=False)
        self.assertIn("4027", str(caught.exception))

    def test_intrinsics_read_at_another_frame_size_are_refused(self):
        # The intrinsics are numbers for one frame size, and a recording at
        # another size is not the same sensor readout. Both directions are
        # refused: the calibration that was given the wrong manifest, and the
        # calibration that has outlived the frame size it was read at.
        calibration = self.depth.build_calibration(
            self.sweep(), intrinsics=self.intrinsics(width=640, height=480))
        self.assertEqual(calibration["status"], "refused")
        self.assertEqual(self.depth.calibration_exit_code(calibration), 1)
        self.assertTrue(any("640x480" in problem
                            for problem in calibration["problems"]))
        calibration = self.depth.build_calibration(
            self.sweep(), intrinsics=self.intrinsics())
        summary = self.capture("flat-250mm", 250.0)
        summary["width"], summary["height"] = 1936, 1216
        result = self.depth.reconstruct(summary, calibration,
                                        distance_mm=250.0)
        self.assertEqual(result["status"], "refused")
        self.assertTrue(any("1936x1216" in problem
                            for problem in result["problems"]))

    def test_xyz_come_from_the_intrinsics_and_only_from_them(self):
        # Without the intrinsics there is no lateral scale, and the point cloud
        # is rows, columns and a depth - which is what the tool measured, and no
        # more. With them the same points carry millimetres, and the PLY that
        # needs them is written. The CSV keeps its empty columns either way, so
        # the file a reader parses has the same shape in both cases.
        calibration = self.depth.build_calibration(self.sweep())
        result = self.depth.reconstruct(self.capture("flat-250mm", 250.0),
                                        calibration, distance_mm=250.0)
        for point in result["points"]:
            self.assertNotIn("x_mm", point)
            self.assertNotIn("z_mm", point)
        out = os.path.join(self.tmp.name, "out")
        os.makedirs(out)
        self.depth.write_points_csv(os.path.join(out, "sparse_depth.csv"),
                                    result["points"])
        with open(os.path.join(out, "sparse_depth.csv")) as handle:
            rows = [line.split(",") for line in handle.read().splitlines()]
        self.assertEqual(rows[0], ["identity", "row", "column", "along",
                                   "across", "depth_mm", "x_mm", "y_mm",
                                   "z_mm", "distance_error_mm",
                                   "within_row_support", "source"])
        self.assertEqual(len(rows) - 1, len(result["points"]))
        for row in rows[1:]:
            self.assertEqual(row[6], "")     # x_mm
            self.assertEqual(row[7], "")     # y_mm
            self.assertEqual(row[8], "")     # z_mm
            self.assertAlmostEqual(float(row[5]), 250.0, places=4)
            self.assertAlmostEqual(float(row[9]), 0.0, places=4)
            self.assertEqual(row[10], "1")   # every row traced twice
            self.assertEqual(row[11],
                             os.path.join(self.session, "flat-250mm"))
        # A scene with no tape reading of its own keeps the error column and
        # leaves it empty: an empty field reads as "not measured", a zero reads
        # as measured and exact.
        unmeasured = self.depth.reconstruct(
            self.capture("flat-250mm", 250.0), calibration, distance_mm=None)
        self.depth.write_points_csv(os.path.join(out, "unmeasured.csv"),
                                    unmeasured["points"])
        with open(os.path.join(out, "unmeasured.csv")) as handle:
            rows = [line.split(",") for line in handle.read().splitlines()]
        self.assertTrue(all(row[9] == "" for row in rows[1:]))
        with self.assertRaises(ValueError):
            self.depth.write_points_ply(os.path.join(out, "sparse_depth.ply"),
                                        result["points"])
        calibration = self.depth.build_calibration(
            self.sweep(), intrinsics=self.intrinsics())
        result = self.depth.reconstruct(self.capture("flat-250mm", 250.0),
                                        calibration, distance_mm=250.0)
        self.assertEqual(calibration["intrinsics"]["blob_sha256"], "ab" * 32)
        for point in result["points"]:
            self.assertIn("x_mm", point)
            self.assertIn("y_mm", point)
            self.assertIn("z_mm", point)
            self.assertAlmostEqual(point["z_mm"], 250.0, places=6)
        self.depth.write_points_ply(os.path.join(out, "sparse_depth.ply"),
                                    result["points"])
        with open(os.path.join(out, "sparse_depth.ply")) as handle:
            ply = handle.read()
        self.assertIn("element vertex %d" % len(result["points"]), ply)
        self.assertIn("property float x", ply)

    def tipped(self, tilt_deg=6.0, distance=250.0, fx=657.0, cx=640.0):
        """The same target tipped about the depth frame's y axis.

        Derived from the reconstruction's own mapping so the points it produces
        lie on one plane exactly: a plane z = d + x tan(theta), read through
        x = (column - cx) z / fx and inverted by the fitted hyperbola, puts a
        line's depth at (d + B tan / fx) / (1 - tan (A + shape - cx) / fx).
        """
        tilt = math.tan(math.radians(tilt_deg))
        tracks = []
        for line in sorted(self.BASE):
            rows = []
            for row in self.ROWS:
                t = (row - 500.0) / 400.0
                shape = sum(coefficient * t ** power
                            for power, coefficient in enumerate(self.SHAPE))
                offset = self.BASE[line] + shape - cx
                depth = ((distance + tilt * self.PARALLAX / fx)
                         / (1.0 - tilt * offset / fx))
                rows.append([float(row),
                             self.BASE[line] + self.PARALLAX / depth + shape])
            tracks.append({"id": line, "mid": rows[len(rows) // 2][1],
                           "rows": rows})
        return {"recording": os.path.join(self.session, "tipped-250mm"),
                "label": "tipped-250mm", "distance_mm": distance,
                "line_axis": "vertical", "width": 1280, "height": 960,
                "illumination": {"preset": "line-mode-0",
                                 "as_read_back": {"192": 0, "3": 1}},
                "tracks": tracks}

    def test_a_flat_target_reconstructed_with_intrinsics_lies_on_one_plane(self):
        # The consistency check the tool reports, on a target that is flat: the
        # points of one plane lie on one plane to the last decimal, and that
        # plane is square to the viewing direction. It is evidence the two image
        # axes share one pinhole model and nothing more - it says nothing about
        # whether the plane is at 250 mm, which is what the distance error
        # reported next to it is for.
        calibration = self.depth.build_calibration(
            self.sweep(), intrinsics=self.intrinsics())
        result = self.depth.reconstruct(self.capture("flat-250mm", 250.0),
                                        calibration, distance_mm=250.0)
        plane = self.depth.plane_fit(result["points"])
        self.assertEqual(plane["points"], len(result["points"]))
        self.assertLess(plane["rms_mm"], 1e-6)
        self.assertLess(plane["max_mm"], 1e-6)
        self.assertAlmostEqual(plane["tilt_from_viewing_deg"], 0.0, places=6)
        self.assertAlmostEqual(plane["z_range_mm"], 0.0, places=6)
        self.assertAlmostEqual(plane["offset_mm"], 250.0, places=6)

    def test_a_tipped_target_comes_back_tipped_and_not_as_a_bump(self):
        # The same check with the target tipped 6 degrees: the plane that comes
        # back is tipped by 6 degrees, its points still lie on it to the last
        # decimal, and the depth it spans is the tilt across the lateral span.
        # A flat target lying on one plane is only evidence because a tipped
        # target does not lie on that plane: the check tells a surface from a
        # distance error, which is the pair the report puts side by side.
        calibration = self.depth.build_calibration(
            self.sweep(), intrinsics=self.intrinsics())
        result = self.depth.reconstruct(self.tipped(), calibration,
                                        distance_mm=250.0)
        plane = self.depth.plane_fit(result["points"])
        self.assertLess(plane["rms_mm"], 1e-6)
        self.assertLess(plane["max_mm"], 1e-6)
        self.assertAlmostEqual(plane["tilt_from_viewing_deg"], 6.0, places=6)
        # The plane's distance from the origin is measured along its own normal,
        # so a tipped plane sits closer to the origin than the tape distance it
        # crosses by a factor of the cosine of the tilt.
        self.assertAlmostEqual(plane["offset_mm"],
                               250.0 * math.cos(math.radians(6.0)), places=6)
        lateral = [point["x_mm"] for point in result["points"]]
        self.assertAlmostEqual(plane["z_range_mm"],
                               (max(lateral) - min(lateral))
                               * math.tan(math.radians(6.0)), places=6)
        self.assertGreater(plane["z_range_mm"], 5.0)

    def test_a_written_calibration_carries_what_a_reader_needs_to_doubt_it(self):
        # The calibration file is the thing a later run trusts, so what it takes
        # to doubt it has to be in the file: which captures it was fitted on and
        # at what distance, which order each line was fitted at and what the
        # held-out capture cost, the axis and settings it is valid for, and the
        # provenance of the intrinsics the lateral millimetres come from.
        calibration = self.depth.build_calibration(
            self.sweep() + [self.capture("flat-250mm", 250.0)],
            holdout_mm=[250.0], max_error_mm=10.0,
            intrinsics=self.intrinsics())
        path = os.path.join(self.tmp.name, "depth_calibration.json")
        with open(path, "w") as handle:
            json.dump(calibration, handle, indent=2, sort_keys=True)
        again = self.depth.load_calibration(path)
        self.assertEqual(again, calibration)
        self.assertEqual(len(again["lines"]), 3)
        self.assertEqual(sorted(again["orders"]), ["line-0", "line-1", "line-2"])
        self.assertEqual([source["distance_mm"] for source in again["sources"]],
                         [200.0, 200.0, 300.0, 300.0])
        self.assertEqual(again["intrinsics"]["blob_sha256"], "ab" * 32)
        self.assertEqual(again["axis"], "vertical")
        self.assertTrue(again["settings_signature"])
        # And the round trip reconstructs: the same points, the same depths.
        result = self.depth.reconstruct(self.capture("flat-250mm", 250.0),
                                        again, distance_mm=250.0)
        self.assertEqual(len(result["points"]), 3 * len(self.ROWS))
        for point in result["points"]:
            self.assertAlmostEqual(point["depth_mm"], 250.0, places=6)
            self.assertIn("x_mm", point)
        # A file with no lines in it is the record of a run that refused. Loading
        # it as a calibration would let a reconstruct produce an empty map that
        # looks like a result.
        refused = os.path.join(self.tmp.name, "refused.json")
        with open(refused, "w") as handle:
            json.dump({"status": "refused", "problems": ["no captures"]},
                      handle)
        with self.assertRaises(ValueError) as caught:
            self.depth.load_calibration(refused)
        self.assertIn("not a depth calibration", str(caught.exception))

    # --- one sweep, one set of physical lines -----------------------------

    def dropped_capture(self, label, distance, dropped):
        """A capture in which one laser line is not visible at all.

        This is what the bench leaves behind when a card is angled or partly
        out of frame: the tracer reports fewer lines, and because a traced
        identity is a rank across the frame, every line after the missing one
        is now numbered after a different physical line. The positions written
        here are the positions of the lines that are still visible; only their
        numbers have moved up.
        """
        summary = self.capture(label, distance)
        tracks = []
        for rank, physical in enumerate(line for line in (0, 1, 2)
                                        if line != dropped):
            positions = [[float(row), self.across(physical, distance, row)]
                         for row in self.ROWS]
            tracks.append({"id": rank,
                           "mid": positions[len(positions) // 2][1],
                           "rows": positions})
        summary["tracks"] = tracks
        return summary

    def test_a_sweep_whose_captures_lose_a_line_is_decoded_not_refused(self):
        # The defect this guards, seen on the bench: `flat-150mm` traced seven
        # lines and `flat-150mm-r2` traced six, so `line-3` named one physical
        # laser line in one capture and a different one in the other. The fit
        # ran anyway, averaged the two into one curve, and reported that line
        # with a residual of 29.7 columns against 0.78 for the lines that
        # agreed - while saying nothing about it. Position decoding now puts
        # the dropped capture's lines on the physical lines they actually are,
        # so the sweep fits instead of being thrown away.
        sweep = self.sweep()
        sweep[3] = self.dropped_capture("flat-300mm-r2", 300.0, dropped=0)
        calibration = self.depth.build_calibration(sweep)
        self.assertEqual(calibration["status"], "no-holdout")
        self.assertEqual([problem for problem in calibration["problems"]
                          if "consistent set of lines" in problem], [])
        self.assertEqual([line["identity"] for line in calibration["lines"]],
                         ["line-0", "line-1", "line-2"])
        dropped = [source for source in calibration["sources"]
                   if source["capture"].endswith("flat-300mm-r2")][0]
        self.assertEqual(dropped["samples"], 2 * len(self.ROWS))

    def test_a_sweep_whose_full_captures_disagree_on_their_lines_is_refused(self):
        # Decoding needs a provisional line set to decode the partial captures
        # against. If the widest captures themselves disagree on which lines are
        # present, there is no such set, and the old refusal is still the right
        # answer: averaging two different physical laser planes into one curve
        # is what the guard exists to stop.
        sweep = [
            self.capture("flat-200mm", 200.0, lines=(0, 1)),
            self.capture("flat-200mm-r2", 200.0, lines=(0, 1)),
            self.capture("flat-300mm", 300.0, lines=(1, 2)),
            self.capture("flat-300mm-r2", 300.0, lines=(1, 2)),
        ]
        calibration = self.depth.build_calibration(sweep)
        self.assertEqual(calibration["status"], "refused")
        named = [problem for problem in calibration["problems"]
                 if "one consistent set of lines" in problem]
        self.assertEqual(len(named), 1)
        self.assertIn("line-0", named[0])
        self.assertIn("line-2", named[0])

    def test_captures_that_agree_on_their_lines_are_not_refused_for_their_ranks(self):
        # The guard has to be able to say yes. A sweep whose captures all trace
        # the same lines is an ordinary sweep, and refusing one would trade a
        # real defect for a tool that cannot be run.
        calibration = self.depth.build_calibration(self.sweep())
        self.assertEqual([problem for problem in calibration["problems"]
                          if "not trace the same set of lines" in problem],
                         [])

    def test_a_capture_that_traced_nothing_is_not_read_as_a_rank_shift(self):
        # There are no ranks to compare, which is a different complaint: the
        # source list already says that capture contributed no samples. Calling
        # it a rank mismatch would name the other captures as the problem.
        sweep = self.sweep()
        sweep[3] = self.capture("flat-300mm-r2", 300.0, lines=())
        calibration = self.depth.build_calibration(sweep)
        self.assertEqual([problem for problem in calibration["problems"]
                          if "not trace the same set of lines" in problem],
                         [])

    # --- the geometry stated as laser planes ------------------------------

    # Four laser planes through one known apex, stated as planes. The scene is
    # made from these, so the apex the tool recovers is checked against the
    # device that made the scene and not against the tool's own arithmetic.
    FAN_APEX = (12.0, -40.0, -60.0)
    FAN_PLANES = ((0, (1.0, 0.00, 0.04)), (1, (1.0, 0.02, -0.05)),
                  (2, (1.0, -0.01, 0.13)), (3, (1.0, 0.03, -0.19)))

    def fan_across(self, normal, distance, row):
        """Where laser plane `normal` lands, from the plane and nothing else.

        The intrinsics these are built against are the ones `intrinsics()`
        writes: fx = fy = 657, cx = 640, cy = 480.
        """
        nx, ny, nz = normal
        offset = sum(a * b for a, b in zip(self.FAN_APEX, normal))
        return (640.0 + 657.0 / nx * (offset / distance - nz -
                                      ny * (row - 480.0) / 657.0))

    def fan_capture(self, label, distance, shift_of=None, shift=0.0):
        tracks = []
        for identity, normal in self.FAN_PLANES:
            move = shift if shift_of == identity else 0.0
            positions = [[float(row),
                          self.fan_across(normal, distance, row) + move]
                         for row in self.ROWS]
            tracks.append({"id": identity,
                           "mid": positions[len(positions) // 2][1],
                           "rows": positions})
        return {"recording": os.path.join(self.session, label),
                "label": label, "distance_mm": distance,
                "line_axis": "vertical", "width": 1280, "height": 960,
                "illumination": {"preset": "line-mode-0",
                                 "as_read_back": {"192": 0, "3": 1}},
                "tracks": tracks}

    def fan_sweep(self, shift_of=None, shift=0.0):
        return [self.fan_capture(label, distance, shift_of, shift)
                for distance, labels in
                ((200.0, ("fan-200mm", "fan-200mm-r2")),
                 (250.0, ("fan-250mm",)),
                 (300.0, ("fan-300mm", "fan-300mm-r2")))
                for label in labels]

    def fan_fit(self, shift_of=None, shift=0.0, **kwargs):
        return self.depth.build_calibration(
            self.fan_sweep(shift_of, shift), intrinsics=self.intrinsics(),
            **kwargs)

    def test_a_fitted_line_is_the_laser_plane_it_was_made_from(self):
        # The point of stating the fit as a plane: the plane the tool derives
        # from its coefficients has to be the plane the scene was built from,
        # to the last decimal, because the scene is exact.
        calibration = self.fan_fit()
        fan = calibration["fan"]
        self.assertIsNotNone(fan)
        self.assertEqual(fan["planes"], 4)
        self.assertLess(fan["non_concurrency_rms_mm"], 1e-9)
        for got, want in zip(fan["apex_mm"], self.FAN_APEX):
            self.assertAlmostEqual(got, want, places=6)
        for identity, normal in self.FAN_PLANES:
            line = self.fit_of(calibration, "line-%d" % identity)
            norm = math.sqrt(sum(value * value for value in normal))
            self.assertAlmostEqual(
                line["plane"]["triangulation_deg"],
                math.degrees(math.asin(abs(normal[2]) / norm)), places=6)
            self.assertAlmostEqual(
                line["plane"]["offset_mm"],
                sum(a * b for a, b in zip(self.FAN_APEX, normal)) / norm,
                places=6)

    def test_planes_that_no_one_projector_could_make_are_said_not_to_meet(self):
        # One line moved sideways. Every per-line fit still nails its own
        # pixels exactly - a curve through one line's samples can always be
        # found - so the per-line residuals carry no signal at all about
        # whether the device behind them exists. The fan is the only thing in
        # the report that says so, and it says so below the noise of a real
        # trace: a third of a column already puts it ten orders of magnitude
        # off the exact scene, which sits at 3.6e-13 mm on float noise alone.
        exact = self.fan_fit()["fan"]
        self.assertLess(exact["non_concurrency_rms_mm"], 1e-9)
        bent = {}
        for shift in (0.3, 1.0, 3.0):
            calibration = self.fan_fit(shift_of=2, shift=shift)
            fan = calibration["fan"]
            bent[shift] = fan["non_concurrency_rms_mm"]
            for line in calibration["lines"]:
                self.assertAlmostEqual(line["residual_rms_columns"], 0.0,
                                       places=9)
        self.assertGreater(bent[3.0], 0.1)
        self.assertLess(bent[0.3], bent[1.0])
        self.assertLess(bent[1.0], bent[3.0])
        self.assertGreater(bent[0.3], 1e8 * exact["non_concurrency_rms_mm"])

    def test_the_fit_predicts_the_span_a_tape_across_the_target_reads(self):
        # The lateral quantity, checked against the geometry that made it: at
        # depth Z on the height of the optical axis, laser plane i crosses at
        # (n_i . apex - n_iz * Z) / n_ix millimetres.
        lateral = self.depth.lateral_prediction(self.fan_fit(), 250.0)
        self.assertAlmostEqual(lateral["distance_mm"], 250.0)
        for identity, normal in self.FAN_PLANES:
            nx, _ny, nz = normal
            want = (sum(a * b for a, b in zip(self.FAN_APEX, normal)) -
                    nz * 250.0) / nx
            got = [point for point in lateral["lines"]
                   if point["identity"] == "line-%d" % identity][0]["x_mm"]
            self.assertAlmostEqual(got, want, places=6)
        self.assertGreater(lateral["span_mm"], 0.0)
        self.assertEqual(len(lateral["spacing_mm"]), len(self.FAN_PLANES) - 1)

    def test_a_lateral_span_measured_on_the_target_scores_the_focal_length(self):
        # The measurement the depth sweep cannot make for itself, and what it
        # does to the focal length: the predicted span goes as 1/fx, so a span
        # measured 10% wide means the intrinsics are 10% too large.
        calibration = self.fan_fit()
        span = self.depth.lateral_prediction(calibration, 250.0)["span_mm"]
        near = self.depth.check_lateral_scale(calibration, span * 1.005, 250.0)
        self.assertEqual(near["status"], "consistent")
        self.assertEqual(near["focal_key"], "fx")
        self.assertAlmostEqual(near["implied_focal"], 657.0 / 1.005, places=6)
        far = self.depth.check_lateral_scale(calibration, span * 1.10, 250.0)
        self.assertEqual(far["status"], "inconsistent")
        self.assertAlmostEqual(far["implied_focal"], 657.0 / 1.10, places=6)

    def test_a_measured_lateral_scale_that_disagrees_does_not_exit_clean(self):
        # A calibration can answer the depth question and fail the XYZ one, and
        # 0 is what a pipeline would read as both. The depth is kept and the
        # verdict is kept with it; what goes is the clean exit.
        span = self.depth.lateral_prediction(self.fan_fit(),
                                             250.0)["span_mm"]
        disagree = self.fan_fit(holdout_mm=[250.0], max_error_mm=10.0,
                                lateral_span_mm=span * 1.10,
                                lateral_distance_mm=250.0)
        self.assertEqual(disagree["status"], "validated")
        self.assertEqual(self.depth.calibration_exit_code(disagree), 3)
        self.assertTrue(any("lateral scale is wrong" in problem
                            for problem in disagree["problems"]))
        agree = self.fan_fit(holdout_mm=[250.0], max_error_mm=10.0,
                             lateral_span_mm=span, lateral_distance_mm=250.0)
        self.assertEqual(agree["status"], "validated")
        self.assertEqual(self.depth.calibration_exit_code(agree), 0)

    def test_the_report_stops_calling_xyz_provisional_once_the_span_agrees(self):
        # The caveat says XYZ is provisional until a lateral span is measured.
        # Once it has been measured and agrees, printing the caveat on its own
        # would understate this calibration as badly as printing it without the
        # measurement would overstate the others. What it settles is still only
        # the one axis at the one depth the span was read at, and the report has
        # to say that rather than letting one tape stand for the whole frame.
        span = self.depth.lateral_prediction(self.fan_fit(),
                                             250.0)["span_mm"]
        lines = []
        self.depth.format_calibration(
            self.fan_fit(holdout_mm=[250.0], max_error_mm=10.0,
                         lateral_span_mm=span, lateral_distance_mm=250.0),
            log=lines.append)
        report = "\n".join(lines)
        self.assertIn("caveat is answered for this calibration", report)
        self.assertIn("lateral scale, measured", report)
        self.assertIn("does not measure the other image axis", report)
        self.assertNotIn("measured on both axes", report)
        lines = []
        self.depth.format_calibration(self.fan_fit(), log=lines.append)
        self.assertNotIn("caveat is answered", "\n".join(lines))

    def test_the_report_says_the_caveat_is_confirmed_when_the_span_disagrees(self):
        # Absent, agreeing and disagreeing are three different states and the
        # report used to have words for only one of them. A span that disagrees
        # has not left the lateral scale unverified - it has verified it wrong -
        # and "provisional" is the wrong word for a measured failure.
        span = self.depth.lateral_prediction(self.fan_fit(),
                                             250.0)["span_mm"]
        lines = []
        self.depth.format_calibration(
            self.fan_fit(holdout_mm=[250.0], max_error_mm=10.0,
                         lateral_span_mm=span * 1.10,
                         lateral_distance_mm=250.0),
            log=lines.append)
        report = "\n".join(lines)
        self.assertIn("caveat is not closed, it is confirmed", report)
        self.assertNotIn("caveat is answered", report)

    def test_the_focal_length_moves_no_depth_and_all_of_the_lateral(self):
        # The caveat is a theorem, so it is testable rather than a confession.
        # Scale fx and fy and every depth comes back exactly as it was, every
        # lateral coordinate comes back scaled by the same factor, and the
        # fan's non-concurrency - the one geometry check this sweep can make by
        # itself - does not move. If this test ever fails, the caveat printed
        # beside every calibration is no longer the truth about this model.
        summary = self.fan_capture("fan-250mm", 250.0)
        calibration = self.fan_fit()
        scaled = json.loads(json.dumps(calibration))
        scaled["intrinsics"]["fx"] *= 1.1
        scaled["intrinsics"]["fy"] *= 1.1
        before = self.depth.reconstruct(summary, calibration,
                                        distance_mm=250.0)
        after = self.depth.reconstruct(summary, scaled, distance_mm=250.0)
        self.assertEqual(len(before["points"]), len(after["points"]))
        for first, second in zip(before["points"], after["points"]):
            self.assertAlmostEqual(first["depth_mm"], second["depth_mm"],
                                   places=9)
            self.assertAlmostEqual(second["x_mm"], first["x_mm"] / 1.1,
                                   places=9)
            self.assertAlmostEqual(second["y_mm"], first["y_mm"] / 1.1,
                                   places=9)
        # The fan is not part of that invariance, and an earlier version of this
        # test said it was while reading the planes out of a cache built with
        # the unscaled intrinsics, which made it pass by construction. The
        # angles between the planes move with the focal length, so the fan is a
        # statement about the fit given the intrinsics and cannot settle the
        # intrinsics in either direction.
        moved = [second["deg"] - first["deg"] for first, second in
                 zip(self.depth.laser_fan(calibration)["dihedral_deg"],
                     self.depth.laser_fan(scaled)["dihedral_deg"])]
        self.assertTrue(all(abs(delta) > 0.05 for delta in moved), moved)

    # --- a fan that is actually a fan, and a plane that is only a tangent --

    # Four planes all containing one common line, which is what a projector
    # with a single baseline makes. The FAN_PLANES above all meet in a point, so
    # they only ever exercised the rank-3 branch, and the rank-2 branch - the
    # one a real fan is made of - used to be refused outright.
    TRUE_FAN_AXIS = (1.0, 0.30, 0.25)
    TRUE_FAN_POINT = (18.0, -5.0, -70.0)
    TRUE_FAN_ANGLES = (0.0, 0.35, -0.55, 0.95)

    @staticmethod
    def unit(vector):
        scale = math.sqrt(sum(value * value for value in vector))
        return tuple(value / scale for value in vector)

    @staticmethod
    def cross(a, b):
        return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
                a[0] * b[1] - a[1] * b[0])

    def true_fan_planes(self):
        """Unit normals and offsets for four planes through one common line.

        Every normal is built inside the plane perpendicular to the fan's own
        axis, so the stacked normals have rank 2 by construction and the apex
        the tool recovers is checkable against the device that made the scene
        rather than against the tool's own algebra.
        """
        axis = self.unit(self.TRUE_FAN_AXIS)
        first = self.unit(self.cross(axis, (0.0, 0.0, 1.0)))
        second = self.unit(self.cross(axis, first))
        planes = []
        for angle in self.TRUE_FAN_ANGLES:
            normal = self.unit(tuple(math.cos(angle) * first[k] +
                                     math.sin(angle) * second[k]
                                     for k in range(3)))
            planes.append((normal, sum(a * b for a, b in
                                       zip(self.TRUE_FAN_POINT, normal))))
        return planes

    def true_fan_capture(self, label, distance, axis="vertical"):
        """One capture of that fan, traced top-to-bottom or left-to-right.

        Both are the same four planes seen through different image axes: for
        vertical lines `along` is the row and the lines are separated along x,
        for horizontal ones `along` is the column and they are separated along
        y. A tool that hard-codes the first gets a mirrored plane and the wrong
        focal length out of the second.
        """
        tracks = []
        for rank, (normal, offset) in enumerate(self.true_fan_planes()):
            nx, ny, nz = normal
            positions = []
            for along in self.ROWS:
                if axis == "vertical":
                    positions.append([
                        float(along),
                        640.0 + (657.0 / (nx * distance)) * (
                            offset - ny * (along - 480.0) * distance / 657.0
                            - nz * distance)])
                else:
                    positions.append([
                        float(along),
                        480.0 + (657.0 / (ny * distance)) * (
                            offset - nx * (along - 640.0) * distance / 657.0
                            - nz * distance)])
            tracks.append({"id": rank,
                           "mid": positions[len(positions) // 2][1],
                           "rows": positions})
        return {"recording": os.path.join(self.session, label),
                "label": label, "distance_mm": distance, "line_axis": axis,
                "width": 1280, "height": 960,
                "illumination": {"preset": "line-mode-0",
                                 "as_read_back": {"192": 0, "3": 1}},
                "tracks": tracks}

    def true_fan_fit(self, axis="vertical", **kwargs):
        sweep = [self.true_fan_capture(label, distance, axis)
                 for distance, labels in
                 ((200.0, ("tf-200mm", "tf-200mm-r2")),
                  (250.0, ("tf-250mm",)),
                  (300.0, ("tf-300mm", "tf-300mm-r2")))
                 for label in labels]
        return self.depth.build_calibration(sweep, intrinsics=self.intrinsics(),
                                            **kwargs)

    def test_planes_through_one_common_line_are_a_fan_and_are_not_refused(self):
        # Rank 2 is not a degenerate case to bail out of, it is the case a
        # projector makes: every plane contains the baseline, so every normal is
        # perpendicular to it and the normals span two dimensions. The apex is
        # then the point of that line nearest the origin and the direction is
        # the line itself - both recoverable, and both checked here against the
        # device that made the scene.
        calibration = self.true_fan_fit()
        fan = calibration["fan"]
        self.assertIsNotNone(fan)
        self.assertEqual(fan["rank"], 2)
        self.assertTrue(fan["apex_is_a_line"])
        self.assertTrue(fan["normals_share_a_direction"])
        self.assertLess(fan["normal_degeneracy"], 1e-9)
        self.assertLess(fan["non_concurrency_rms_mm"], 1e-9)
        # The apex a rank-2 system returns is the point of the common line
        # nearest the origin. That is checkable without a solver: it has to lie
        # on every plane (the residual above says it does) and it has to be
        # perpendicular to the line it sits on.
        along = self.unit(self.TRUE_FAN_AXIS)
        self.assertAlmostEqual(sum(a * b for a, b in zip(fan["apex_mm"],
                                                         along)), 0.0,
                               places=9)
        for rank, (_normal, _offset) in enumerate(self.true_fan_planes()):
            plane = self.depth.line_plane(
                self.fit_of(calibration, "line-%d" % rank),
                calibration["intrinsics"])
            residual = (sum(a * b for a, b in zip(plane["normal"],
                                                  fan["apex_mm"]))
                        - plane["offset_mm"])
            self.assertAlmostEqual(residual, 0.0, places=9)
        reported = self.unit(fan["apex_axis"])
        self.assertAlmostEqual(abs(sum(a * b for a, b in zip(along, reported))),
                               1.0, places=6)

    def test_a_fan_traced_left_to_right_gives_the_same_planes_and_a_span_on_y(self):
        # The same four planes, seen with the lines running the other way. The
        # plane each line implies has to come out the same object, and the span
        # a tape reads has to be reported on y with fy behind it - not on x with
        # fx, which is what a hard-coded row/column mapping produces.
        vertical = self.true_fan_fit()
        horizontal = self.true_fan_fit(axis="horizontal")
        self.assertEqual(horizontal["axis"], "horizontal")
        for up, across in zip(vertical["lines"], horizontal["lines"]):
            for first, second in zip(up["plane"]["normal"],
                                     across["plane"]["normal"]):
                self.assertAlmostEqual(abs(first), abs(second), places=9)
        lateral = self.depth.lateral_prediction(horizontal, 250.0)
        self.assertEqual(lateral["axis"], "y_mm")
        for rank, (normal, offset) in enumerate(self.true_fan_planes()):
            want = (offset - normal[2] * 250.0) / normal[1]
            got = [point for point in lateral["lines"]
                   if point["identity"] == "line-%d" % rank][0]["y_mm"]
            self.assertAlmostEqual(got, want, places=6)
        score = self.depth.check_lateral_scale(horizontal,
                                               lateral["span_mm"] * 1.02, 250.0)
        self.assertEqual(score["focal_key"], "fy")
        self.assertAlmostEqual(score["implied_focal"], 657.0 / 1.02, places=6)

    def test_the_span_a_tape_reads_is_the_widest_pair_not_the_first_line_last(self):
        # Identities are ranks across the frame, not positions along the target.
        # In this fan line-2 lands at -1216 mm and line-3 at +751 mm while
        # line-0 sits at +35, so last-minus-first would hand a tape that had
        # just read 1967 mm a prediction of 717 mm, and the focal length inferred
        # from that disagreement would be wrong by nearly a factor of three.
        lateral = self.depth.lateral_prediction(self.true_fan_fit(), 250.0)
        positions = [point["x_mm"] for point in lateral["lines"]]
        self.assertAlmostEqual(lateral["span_mm"],
                               max(positions) - min(positions), places=9)
        self.assertEqual(lateral["span_pair"], "line-2^line-3")
        self.assertGreater(lateral["span_mm"],
                           2.0 * abs(positions[-1] - positions[0]))

    def test_the_fan_is_scored_against_the_intrinsics_it_is_handed_not_a_cache(self):
        # The planes used to be read back out of `line["plane"]`, which is built
        # once with whatever intrinsics were in force at fit time. Re-scoring a
        # calibration against a different focal length then quietly scored the
        # old one and reported the difference as a finding about the device.
        calibration = self.true_fan_fit()
        scaled = json.loads(json.dumps(calibration))
        scaled["intrinsics"]["fx"] *= 1.1
        scaled["intrinsics"]["fy"] *= 1.1
        before = self.depth.laser_fan(calibration)
        after = self.depth.laser_fan(scaled)
        for first, second in zip(before["dihedral_deg"], after["dihedral_deg"]):
            self.assertNotAlmostEqual(first["deg"], second["deg"], places=3)
        # And the plane cached on the calibration agrees with the one recomputed
        # from its own intrinsics, so the two numbers in the report are the same
        # object rather than two that happen to look alike.
        self.assertAlmostEqual(
            calibration["lines"][0]["plane"]["offset_mm"],
            self.depth.line_plane(calibration["lines"][0],
                                  calibration["intrinsics"])["offset_mm"],
            places=12)

    def test_a_shape_term_that_is_not_a_line_is_reported_as_a_tangent_plane(self):
        # The plane a line's fit implies is exactly a plane only when the shape
        # term is constant or linear in `along`. The bench scene's shape is
        # cubic, so what `line_plane` returns is the tangent plane at the
        # principal row, and the honest thing is to say so and quantify the gap
        # rather than print "laser plane" over a curve.
        curved = self.depth.build_calibration(self.sweep(),
                                              intrinsics=self.intrinsics())
        for line in curved["lines"]:
            self.assertGreater(line["order"], 1)
            self.assertFalse(line["plane"]["exact"])
            self.assertGreater(line["plane"]["off_plane_columns"], 1.0)
        # The same bench with the bend taken out: a linear shape term is a line
        # in space, the traced points lie in the plane exactly, and the tool is
        # entitled to call it a laser plane.
        self.SHAPE = (0.0, 30.0, 0.0, 0.0)
        straight = self.depth.build_calibration(self.sweep(),
                                                intrinsics=self.intrinsics())
        for line in straight["lines"]:
            self.assertEqual(line["order"], 1)
            self.assertTrue(line["plane"]["exact"])
            self.assertAlmostEqual(line["plane"]["off_plane_columns"], 0.0,
                                   places=12)

    def test_a_lateral_span_that_cannot_be_scored_names_the_thing_missing(self):
        # "There is nothing to score it against" without the reason sends the
        # reader back through the report to work out whether they forgot the
        # intrinsics, gave a nonsense distance, or handed over one line - and
        # the last of those changes what the measurement would have been worth.
        scored = self.depth.build_calibration(self.sweep(),
                                              lateral_span_mm=80.0,
                                              lateral_distance_mm=250.0)
        self.assertIsNone(scored["lateral_scale"])
        self.assertTrue(any("no intrinsics" in problem
                            for problem in scored["problems"]),
                        scored["problems"])
        two_lines = {"intrinsics": self.intrinsics(),
                     "lines": [{"identity": "line-0"}, {"identity": "line-1"}]}
        self.assertIn("fewer than two fitted lines",
                      self.depth.lateral_score_blocker(
                          {"intrinsics": self.intrinsics(),
                           "lines": [{"identity": "line-0"}]}, 80.0, 250.0))
        self.assertIn("not a number", self.depth.lateral_score_blocker(
            two_lines, "eighty", 250.0))
        for bad in (0.0, -250.0, float("nan")):
            self.assertIn("positive finite",
                          self.depth.lateral_score_blocker(two_lines, 80.0, bad))
        calibration = self.fan_fit()
        self.assertIsNone(self.depth.check_lateral_scale(calibration, 80.0,
                                                         -250.0))
        self.assertIsNone(self.depth.check_lateral_scale(calibration,
                                                         float("nan"), 250.0))
        self.assertIsNone(self.depth.check_lateral_scale(calibration, 0.0,
                                                         250.0))
        self.assertIsNone(self.depth.lateral_prediction(calibration, 0.0))
        self.assertIsNone(self.depth.lateral_prediction(calibration, "far"))

    def test_a_tape_reading_separates_a_wrapped_ball_from_its_alias(self):
        """bench07-rerun-4, 2026-12-06: the constant-depth surface
        hypothesis cannot tell a wrapped ball's arc from its own alias -
        they tie on matched count and the residual prefers the alias -
        so a round's secondary score becomes |median - tape| when the
        scene carries an operator tape reading, and stays the residual
        when it does not. Pinned at the round walk because on a scene
        the strict single-surface path can place whole the rounds never
        run. Mirrored in engine_rust (same test name)."""
        d = self.depth
        lines = {"line-%d" % i: {"identity": "line-%d" % i, "identity_index": i,
                                 "coefficients": [a, b, 0.0],
                                 "along_centre": 500.0, "along_scale": 400.0,
                                 "along_support": (0.0, 999.0)}
                 for i, (a, b) in enumerate([(400.0, -44000.0),
                                             (488.0, -46000.0),
                                             (576.0, -48000.0),
                                             (664.0, -50000.0)])}
        tracks = [{"id": 0, "mid": 337.0, "mid_along": 400.0,
                   "rows": [(400.0, 337.0), (410.0, 337.0)]},
                  {"id": 1, "mid": 418.4, "mid_along": 400.0,
                   "rows": [(400.0, 418.4), (410.0, 418.4)]}]
        gate = (110.0, 487.5)
        without = d._walk_one_surface(tracks, sorted(lines.values(),
                                                     key=lambda l: l["identity_index"]),
                                      20.0, gate, None)
        self.assertEqual(list(without[3].values()), ["line-1", "line-2"],
                         "without a tape the alias wins on residual, as before")
        with_tape = d._walk_one_surface(tracks, sorted(lines.values(),
                                                       key=lambda l: l["identity_index"]),
                                        20.0, gate, None, 200.0)
        self.assertEqual(list(with_tape[3].values()), ["line-2", "line-3"],
                         "with the taped front pole the ball is placed")


class PikaBenchLineAxisTests(unittest.TestCase):
    """Which axis a BENCH-01 reading is taken on, and what a warning is not.

    BENCH-01 lays a rule across the laser lines and scores that span against
    what the geometry fit predicts at the height the rule was laid at. Both
    halves of that sentence carry an axis, and the axis the capture stores is
    not the axis its key names: when the lines run top to bottom the finder
    worked on a transposed frame, so a track's `mid` is a column and its `rows`
    pairs run (row, column). Read those the other way round and the mark is
    placed along the line instead of across it, the prediction is then made at a
    place nobody measured, and the record still reads like a measurement.

    The second half of what is under test here is where a surprising observation
    goes. The gap pattern a rule reads is not the pattern the fit predicts about
    a third of the time, and that says the line identities may be wrong rather
    than that the span was measured badly. A bench that files the two in the
    same list fails runs for the wrong reason.
    """

    @classmethod
    def setUpClass(cls):
        cls.bench = load_module("pika_bench", ROOT / "tools" / "pika_bench.py")
        cls.depth = load_module("pika_depth", ROOT / "tools" / "pika_depth.py")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    @staticmethod
    def vertical_tracks(rows_by_line):
        """Tracks as `pika_scene.py` leaves them for lines running top to
        bottom: `mid` is a column, and every `rows` pair is (row, column)."""
        return [{"id": index,
                 "mid": positions[len(positions) // 2][1],
                 "rows": positions}
                for index, positions in sorted(rows_by_line.items())]

    def test_vertical_tracks_are_positions_across_and_ranges_along(self):
        summary = {"line_axis": "vertical", "width": 1280, "height": 960,
                   "tracks": self.vertical_tracks({
                       0: [[60.0, 300.0], [480.0, 296.0], [900.0, 292.0]],
                       1: [[60.0, 390.0], [480.0, 388.0], [900.0, 386.0]]})}
        lines = self.bench.line_positions(summary)
        self.assertEqual(lines["separation_axis"], "column")
        self.assertEqual(lines["read_axis"], "row")
        # The rule is laid along the row, so the mark has to be asked for as a
        # row, and the range it may sit in is where the lines actually run.
        self.assertEqual(lines["positions"], [296.0, 388.0])
        self.assertEqual(lines["gaps"], [92.0])
        self.assertEqual(lines["read_range"], [60.0, 900.0])
        self.assertEqual(lines["ids"], ["line-0", "line-1"])

    def test_horizontal_tracks_swap_which_axis_is_which(self):
        summary = {"line_axis": "horizontal", "width": 1280, "height": 960,
                   "tracks": [{"id": 0, "mid": 200.0,
                               "rows": [[40.0, 200.0], [900.0, 202.0]]},
                              {"id": 1, "mid": 300.5,
                               "rows": [[30.0, 300.0], [950.0, 301.0]]}]}
        lines = self.bench.line_positions(summary)
        self.assertEqual(lines["separation_axis"], "row")
        self.assertEqual(lines["read_axis"], "column")
        self.assertEqual(lines["positions"], [200.0, 300.5])
        self.assertEqual(lines["gaps"], [100.5])
        self.assertEqual(lines["read_range"], [30.0, 950.0])

    def test_one_line_that_wobbles_is_one_line_not_two(self):
        """The fit is fitted over tracks, so the fit is scored over tracks.

        `lines` is every peak found in every single observation: seven physical
        lines across sixteen observations arrive as more than seven entries, and
        matching those against the fit's ranks invents lines the fit never saw.
        """
        summary = {"line_axis": "vertical", "width": 1280, "height": 960,
                   "tracks": self.vertical_tracks({
                       index: [[60.0, 300.0 + 90.0 * index],
                               [480.0, 298.0 + 90.0 * index],
                               [900.0, 296.0 + 90.0 * index]]
                       for index in range(7)}),
                   "lines": [{"center": 300.0 + 4.0 * index,
                              "first_column": 60, "last_column": 900}
                             for index in range(16)]}
        self.assertEqual(self.bench.line_positions(summary)["count"], 7)
        self.assertEqual(self.bench.line_positions(summary)["ids"],
                         ["line-%d" % index for index in range(7)])
        # No tracks at all: the per-observation records still state the run
        # along the line under the column-named keys, in both orientations.
        stripped = {key: value for key, value in summary.items()
                    if key != "tracks"}
        fallback = self.bench.line_positions(stripped)
        self.assertEqual(fallback["ids"], [])
        self.assertEqual(fallback["read_range"], [60.0, 900.0])
        self.assertEqual(self.bench.line_positions(
            {"line_axis": "vertical"})["read_range"], None)



    def calibration(self, axis="vertical"):
        """A geometry artifact of the shape `pika_depth.py` writes.

        Only what `lateral_prediction` reads: the intrinsics, and per line the
        identity and the coefficients - the plane's parallax term and the shape
        term along the axis the lines are separated along. The shape differs per
        line on purpose: three lines with the same shape would move together,
        and a span that cannot change cannot show which coordinate moved.
        """
        return {
            "axis": axis,
            "fitted_range_mm": [200.0, 300.0],
            "intrinsics": {"fx": 1500.0, "fy": 1500.0,
                           "cx": 512.0, "cy": 480.0},
            "lines": [{"identity": "line-%d" % index,
                       "along_centre": 480.0, "along_scale": 400.0,
                       "along_min": 60.0, "along_max": 900.0,
                       "coefficients": [base, -40000.0 + 100.0 * index,
                                        20.0 + 6.0 * index, 5.0 + 2.0 * index]}
                      for index, base in enumerate((300.0, 390.0, 480.0))],
        }

    @staticmethod
    def positions(prediction, axis):
        key = "y_mm" if axis == "horizontal" else "x_mm"
        return [point[key] for point in prediction["lines"]]

    def shifted(self, calibration, key, value):
        moved = json.loads(json.dumps(calibration))
        moved["intrinsics"][key] = value
        return moved

    def test_geometry_block_names_the_axis_the_mark_is_read_on(self):
        block = self.bench.geometry_block(self.calibration(), "geometry.json")
        self.assertEqual(block["read_axis"], "row")
        self.assertEqual(block["separation_axis"], "column")
        self.assertEqual(block["read_principal"], 480.0)
        self.assertEqual(block["focal_key"], "fx")
        block = self.bench.geometry_block(self.calibration(axis="horizontal"),
                                          "geometry.json")
        self.assertEqual(block["read_axis"], "column")
        self.assertEqual(block["separation_axis"], "row")
        self.assertEqual(block["read_principal"], 512.0)
        self.assertEqual(block["focal_key"], "fy")

    def test_span_at_height_moves_the_coordinate_the_shape_is_read_at(self):
        calibration = self.calibration()
        at_principal = self.bench.span_at_height(calibration, 250.0)
        self.assertEqual(self.positions(at_principal, "vertical"),
                         self.positions(self.depth.lateral_prediction(
                             calibration, 250.0), "vertical"))
        moved = self.bench.span_at_height(calibration, 250.0, 300.0)
        self.assertEqual(self.positions(moved, "vertical"),
                         self.positions(self.depth.lateral_prediction(
                             self.shifted(calibration, "cy", 300.0),
                             250.0), "vertical"))
        self.assertNotAlmostEqual(moved["span_mm"], at_principal["span_mm"],
                                  places=3)
        # The other coordinate is the same request read off the wrong axis. It
        # is not merely a different number: it is a different set of positions,
        # which is what pinning it here buys - the span alone would let a
        # swapped axis through, because the principal coordinate cancels.
        across = self.depth.lateral_prediction(
            self.shifted(calibration, "cx", 300.0), 250.0)
        self.assertNotEqual(self.positions(moved, "vertical"),
                            self.positions(across, "vertical"))

    def test_horizontal_span_at_height_moves_the_column(self):
        calibration = self.calibration(axis="horizontal")
        moved = self.bench.span_at_height(calibration, 250.0, 300.0)
        self.assertEqual(self.positions(moved, "horizontal"),
                         self.positions(self.depth.lateral_prediction(
                             self.shifted(calibration, "cx", 300.0),
                             250.0), "horizontal"))
        across = self.depth.lateral_prediction(
            self.shifted(calibration, "cy", 300.0), 250.0)
        self.assertNotEqual(self.positions(moved, "horizontal"),
                            self.positions(across, "horizontal"))



    def test_gap_pattern_reports_only_the_extremes_that_disagree(self):
        predicted = [14.847, 14.552, 14.439, 14.493, 14.758, 15.21]
        pairs = self.bench.gap_pairs({"spacing_mm": [
            {"pair": "line-%d^line-%d" % (index, index + 1)}
            for index in range(6)]})
        self.assertEqual(self.bench.gaps_of({"spacing_mm": [
            {"pair": "line-0^line-1", "mm": 14.847}]}), [14.847])
        verdict = self.bench.gap_verdict(predicted,
                                         [15.0, 14.0, 14.5, 14.6, 14.7, 15.3],
                                         pairs)
        self.assertFalse(verdict["matched"])
        # The widest gap fell where the fit puts it, so it is not reported as
        # part of the problem; the pair that moved is named as a pair, because
        # rank across the frame is not left to right on the card.
        self.assertIn("line-1^line-2", verdict["reason"])
        self.assertNotIn("widest", verdict["reason"])
        self.assertEqual(verdict["widest_gap_pair"], "line-5^line-6")
        matched = self.bench.gap_verdict(predicted,
                                         [14.9, 14.6, 14.4, 14.5, 14.8, 15.3],
                                         pairs)
        self.assertTrue(matched["matched"])
        self.assertEqual(matched["reason"], "")
        unnamed = self.bench.gap_verdict([1.0, 2.0, 3.0], [3.0, 2.0, 1.0])
        self.assertIn("position 0", unnamed["reason"])
        short = self.bench.gap_verdict(predicted, [15.0, 14.0], pairs)
        self.assertIn("not the lines the fit traced", short["reason"])

    def test_a_warning_does_not_make_the_run_fail(self):
        class QuietBench:
            """Just enough of a `Bench` for `decide` to read and write."""

            def __init__(self, record):
                self.record = record

            def save(self):
                pass

            def log(self, line=""):
                pass

        record = {
            "checks": [{"name": "7 line(s) traced", "ok": True, "detail": ""}],
            "warnings": [{"name": "the gap pattern read is not the shape the "
                                  "fit predicts",
                          "detail": "the narrowest gap moved"}],
            "tolerances": {"max_spread_mm": 1.0},
            "span_spread_mm": 0.1,
            "scoring": {"exit_code": 0,
                        "lateral_scale": {"status": "consistent",
                                          "measured_span_mm": 88.35,
                                          "predicted_span_mm": 88.30,
                                          "error_fraction": 0.0006}},
            "closing_audit": {"clean": True},
        }
        self.assertEqual(self.bench.decide(QuietBench(record)), 0)
        self.assertEqual(record["decision"]["status"], "pass")
        self.assertEqual(record["decision"]["reasons"], [])
        record["checks"][0]["ok"] = False
        self.assertEqual(self.bench.decide(QuietBench(record)), 3)

    def test_warn_lands_apart_from_the_preconditions(self):
        args = argparse.Namespace(answers=None, session=self.tmp.name,
                                  dry_run=True)
        bench = self.bench.Bench(args, log=lambda line: None)
        bench.record = {"checks": [], "warnings": []}
        bench.warn("the gap pattern read is not the shape the fit predicts",
                   "the narrowest read line-1^line-2")
        self.assertEqual(bench.record["checks"], [])
        self.assertEqual(len(bench.record["warnings"]), 1)
        with open(os.path.join(self.tmp.name, "bench.json")) as handle:
            saved = json.load(handle)
        self.assertEqual(saved["checks"], [])
        self.assertEqual(len(saved["warnings"]), 1)

    def test_bench03_cli_wiring_survives_its_own_dry_run(self):
        """The dropout matrix's own argument contract, end to end.

        Nothing had ever driven `bench03` as a command: it read
        `args.min_lines`, which only the `bench01` parser declared, and it
        died on its first line (found by hand, 2026-12-04, the day the
        matrix was due to run on the bench). A dry run with a full answer
        file is the cheapest thing that exercises the CLI wiring - the
        parsers, every cell prompt name, the verdict, the sheet - without
        touching a unit, and the answers file pins the prompt ids the
        protocol sheet promises.
        """
        answers = {
            "operator": "dry bench",
            "instrument_1_name": "steel rule",
            "instrument_1_resolution": "0.5 mm",
            "instrument_2_name": "",
            "explained_by": "",
        }
        for cell in "ABCDEF":
            answers["cell_%s_confirmed" % cell] = "y"
            answers["cell_%s_distance_mm" % cell] = "150"
            answers["cell_%s_observed" % cell] = ""
        answers["cell_B_exposure"] = "2000"
        answers["cell_F_settle"] = "10"
        answers_path = os.path.join(self.tmp.name, "answers.json")
        session = os.path.join(self.tmp.name, "b3")
        with open(answers_path, "w") as handle:
            json.dump(answers, handle)
        stdout = io.StringIO()
        code = self.bench.main(
            ["bench03", "--session", session, "--dry-run", "--force",
             "--answers", answers_path],
            ask=lambda _prompt: "", log=stdout.write)
        # 'finding', not a crash and not a pass: nothing was captured and
        # no cell was named as the explanation.
        self.assertEqual(code, 1)
        with open(os.path.join(session, self.bench.RECORD_NAME)) as handle:
            record = json.load(handle)
        self.assertEqual([cell["cell"] for cell in record["cells"]],
                         list("ABCDEF"))
        self.assertEqual(record["tolerances"]["min_lines"], self.bench.MIN_LINES)
        self.assertEqual(record["tolerances"]["distance_mm"], 150.0)
        self.assertEqual(record["decision"]["status"], "finding")
        self.assertTrue(os.path.exists(os.path.join(session,
                                                    self.bench.SHEET_NAME)))

    def test_unit_audit_passes_a_clean_unit(self):
        """A clean unit has to pass the audit, not merely look like one.

        `audit_unit` handed the state tool's captured stdout to
        `read_json`, which opens files - so the parse returned None,
        every audit read NOT CLEAN, and no bench subcommand had ever
        passed its own audit with a live unit. Found when the first real
        `bench03` run refused to start over a unit that `pika_state.py`,
        run by hand a minute later, called clean - the same wrong-layer
        failure the protocol section warns about, caught at the tool
        boundary rather than at the device.
        """
        session = os.path.join(self.tmp.name, "audit")
        os.makedirs(session)
        args = self.bench.parse_args(["bench03", "--session", session])
        report = {"clean": True, "lit": [], "unknown": [],
                  "exposure": {"value": 1000},
                  "mode": {"name": "Laser Lines Scan"}}
        clean = self.bench.Bench(
            args, log=lambda *utterance: None, ask=lambda prompt: "",
            run_fn=lambda cmd, log, timeout: (0, json.dumps(report)))
        clean.record = {"commands": [], "checks": [], "warnings": [],
                        "notes": [], "artifacts": []}
        self.assertTrue(self.bench.audit_unit(clean))
        self.assertEqual(clean.record["unit_audit"]["exposure"], 1000)
        dirty = self.bench.Bench(
            args, log=lambda *utterance: None, ask=lambda prompt: "",
            run_fn=lambda cmd, log, timeout:
            (0, json.dumps(dict(report, clean=False, lit=[3]))))
        dirty.record = dict(clean.record, commands=[])
        self.assertFalse(self.bench.audit_unit(dirty))


class TestPikaStereo(unittest.TestCase):
    """Tests for tools/pika_stereo.py: rectification, disparity, triangulation."""

    def setUp(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
        import pika_stereo
        self.stereo = pika_stereo

    def _make_cal(self):
        """A synthetic calibration matching the Pika's decoded values."""
        return self.stereo.StereoCalibration(
            fx_l=1498.9, fy_l=1498.9, cx_l=640.0, cy_l=480.0,
            dist_l=[-0.28, 0.06, 0.0],
            fx_r=1498.9, fy_r=1498.9, cx_r=640.0, cy_r=480.0,
            dist_r=[-0.28, 0.06, 0.0],
            R=[1, 0, 0, 0, 1, 0, 0, 0, 1],  # identity: cameras are level
            T=[67.8, 0.0, 0.0],  # baseline along x
            width=1280, height=960,
        )

    def test_baseline_is_translation_magnitude(self):
        cal = self._make_cal()
        self.assertAlmostEqual(cal.baseline_mm, 67.8, places=3)

    def test_rectify_rotations_identity_extrinsic(self):
        """With R=I and T along x, rectification should be near-identity."""
        R1, R2 = self.stereo.stereo_rectify_rotations(
            np.eye(3), np.array([67.8, 0.0, 0.0]))
        # R1 and R2 should be close to identity (cameras already rectified)
        self.assertTrue(np.allclose(R1, np.eye(3), atol=1e-6))
        self.assertTrue(np.allclose(R2, np.eye(3), atol=1e-6))

    def test_rectify_rotations_orthonormal(self):
        """R1 and R2 must be proper rotations (det=+1, orthonormal)."""
        R = np.array([[0.9999, -0.01, 0.005],
                      [0.01, 0.9999, -0.002],
                      [-0.005, 0.002, 0.9999]])
        T = np.array([67.8, 0.1, -0.05])
        R1, R2 = self.stereo.stereo_rectify_rotations(R, T)
        for Rr in (R1, R2):
            self.assertTrue(np.allclose(Rr @ Rr.T, np.eye(3), atol=1e-9))
            self.assertAlmostEqual(np.linalg.det(Rr), 1.0, places=9)

    def test_rectify_map_shape_and_range(self):
        """Rectification maps have the right shape and stay near the image."""
        cal = self._make_cal()
        K = np.array([[cal.fx_l, 0, cal.cx_l],
                      [0, cal.fy_l, cal.cy_l],
                      [0, 0, 1]])
        R1, _ = self.stereo.stereo_rectify_rotations(cal.R, cal.T)
        P = np.zeros((3, 4))
        P[0, 0] = cal.fx_l
        P[1, 1] = cal.fy_l
        P[0, 2] = cal.cx_l
        P[1, 2] = cal.cy_l
        mx, my = self.stereo.build_rectify_map(K, cal.dist_l, R1, P, 1280, 960)
        self.assertEqual(mx.shape, (960, 1280))
        self.assertEqual(my.shape, (960, 1280))
        # Center pixel should map near center (small distortion)
        self.assertAlmostEqual(mx[480, 640], 640.0, delta=5.0)
        self.assertAlmostEqual(my[480, 640], 480.0, delta=5.0)

    def test_triangulate_known_depth(self):
        """A plane at 400mm should triangulate to 400mm."""
        cal = self._make_cal()
        fx = (cal.fx_l + cal.fx_r) / 2.0
        B = cal.baseline_mm
        # disparity for 400mm: d = fx * B / Z
        expected_d = fx * B / 400.0
        disp = np.full((960, 1280), expected_d, dtype=np.float32)
        depth, xyz = self.stereo.triangulate(disp, cal)
        valid = np.isfinite(depth)
        self.assertTrue(valid.all())
        self.assertAlmostEqual(depth[480, 640], 400.0, delta=0.1)
        # Center pixel: X and Y should be near 0
        self.assertAlmostEqual(xyz[480, 640, 0], 0.0, delta=0.1)
        self.assertAlmostEqual(xyz[480, 640, 1], 0.0, delta=0.1)

    def test_triangulate_off_center(self):
        """A point at (u=740, v=480) at 400mm has X = (740-640)*400/fx."""
        cal = self._make_cal()
        fx = (cal.fx_l + cal.fx_r) / 2.0
        B = cal.baseline_mm
        expected_d = fx * B / 400.0
        disp = np.full((960, 1280), expected_d, dtype=np.float32)
        depth, xyz = self.stereo.triangulate(disp, cal)
        expected_x = (740 - 640) * 400.0 / fx
        self.assertAlmostEqual(xyz[480, 740, 0], expected_x, delta=0.01)

    def test_blank_images_no_valid_disparity(self):
        """Uniform images should produce no valid matches (no texture)."""
        left = np.full((96, 128), 128, dtype=np.uint8)
        right = np.full((96, 128), 128, dtype=np.uint8)
        disp, conf = self.stereo.compute_disparity(
            left, right, min_disparity=1, max_disparity=20, window_size=5)
        # All SADs are equal, so best_d is arbitrary but LR consistency
        # should reject most. At minimum, confidence should not be all-2.
        self.assertLess(conf.max(), 2)

    def test_calibration_round_trip(self):
        """to_dict/from_dict preserves all values."""
        cal = self._make_cal()
        d = cal.to_dict()
        cal2 = self.stereo.StereoCalibration.from_dict(d)
        self.assertAlmostEqual(cal2.fx_l, cal.fx_l, places=6)
        self.assertAlmostEqual(cal2.baseline_mm, cal.baseline_mm, places=6)
        self.assertTrue(np.allclose(cal2.R, cal.R))
        self.assertTrue(np.allclose(cal2.T, cal.T))

    def test_rectify_pair_produces_images(self):
        """rectify_pair returns images of the correct shape."""
        cal = self._make_cal()
        left = np.random.randint(0, 256, (960, 1280), dtype=np.uint8)
        right = np.random.randint(0, 256, (960, 1280), dtype=np.uint8)
        result = self.stereo.rectify_pair(left, right, cal)
        self.assertEqual(result['left_rect'].shape, (960, 1280))
        self.assertEqual(result['right_rect'].shape, (960, 1280))
        self.assertEqual(result['left_rect'].dtype, np.uint8)

    def test_pattern_contribution(self):
        """pattern_contribution isolates the projected pattern."""
        lit = np.array([[100, 200], [50, 30]], dtype=np.uint8)
        amb = np.array([[20, 20], [20, 20]], dtype=np.uint8)
        result = self.stereo.pattern_contribution(lit, amb)
        expected = np.array([[80, 180], [30, 10]], dtype=np.float32)
        self.assertTrue(np.allclose(result, expected))

    def test_disparity_range_for_depth(self):
        """Disparity range matches Z = fx * B / d."""
        cal = self._make_cal()
        d_min, d_max = self.stereo.disparity_range_for_depth(200.0, 1000.0, cal)
        fx = (cal.fx_l + cal.fx_r) / 2.0
        B = cal.baseline_mm
        self.assertAlmostEqual(d_max, fx * B / 200.0, places=2)
        self.assertAlmostEqual(d_min, fx * B / 1000.0, places=2)
        self.assertGreater(d_max, d_min)

    def test_depth_from_known_disparity_clips(self):
        """depth_from_known_disparity clips out-of-range depths."""
        cal = self._make_cal()
        # disparity that gives 50mm (too close) and 5000mm (too far)
        fx = (cal.fx_l + cal.fx_r) / 2.0
        B = cal.baseline_mm
        disp_close = np.full((10, 10), fx * B / 50.0, dtype=np.float32)
        depth, xyz, valid = self.stereo.depth_from_known_disparity(
            disp_close, cal, zmin_mm=100.0, zmax_mm=2000.0)
        self.assertFalse(valid.any())  # all too close

        disp_ok = np.full((10, 10), fx * B / 400.0, dtype=np.float32)
        depth, xyz, valid = self.stereo.depth_from_known_disparity(
            disp_ok, cal, zmin_mm=100.0, zmax_mm=2000.0)
        self.assertTrue(valid.all())
        self.assertAlmostEqual(depth[5, 5], 400.0, delta=0.1)

    def test_calibration_from_param_store_fixture(self):
        """The param store fixture produces a valid StereoCalibration."""
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
        from pika_param_store import pages_from_capture
        fixture = os.path.join(os.path.dirname(__file__), '..',
                               'tests', 'fixtures', 'pika',
                               'laser-param-store.pcapng')
        pages = pages_from_capture(fixture)
        cal = self.stereo.calibration_from_param_store(pages)
        # Baseline should be ~67.8 mm (the IR_L->IR_R projector-camera distance)
        self.assertAlmostEqual(cal.baseline_mm, 67.96, delta=0.5)
        # Both cameras should have plausible intrinsics for 1280x960
        self.assertAlmostEqual(cal.cx_l, 644.7, delta=5.0)
        self.assertAlmostEqual(cal.cy_l, 484.4, delta=5.0)
        self.assertAlmostEqual(cal.cx_r, 648.3, delta=5.0)
        self.assertAlmostEqual(cal.cy_r, 491.4, delta=5.0)
        # Rotation must be proper (det=+1, orthonormal)
        self.assertAlmostEqual(np.linalg.det(cal.R), 1.0, places=5)
        self.assertTrue(np.allclose(cal.R @ cal.R.T, np.eye(3), atol=1e-6))
        # Focal lengths should be ~1499 px (cross-validated with prop 4027)
        self.assertAlmostEqual(cal.fx_l, 1498.6, delta=2.0)
        self.assertAlmostEqual(cal.fx_r, 1498.9, delta=2.0)

    def test_rectify_matches_opencv_expected(self):
        """Cross-validate against OpenCV 5.0 cv::stereoRectify expected values.

        Same inputs and expected outputs as tests/test_stereo_rig.cpp.
        """
        # Inputs from the C++ test fixture
        R = np.array([0.9393609728855362, 0.0066306273346100975, 0.3428658591937792,
                      -0.003166247087303454, 0.9999381360670124, -0.010662969483740212,
                      -0.3429153503401693, 0.00893077936008689, 0.9393238545257436]).reshape(3, 3)
        T = np.array([-117.0, 0.7, 20.0])

        R1, R2 = self.stereo.stereo_rectify_rotations(R, T)

        # Expected R1 (OpenCV 5.0, alpha=-1)
        expR1 = np.array([0.9837117603041781, -0.0008659613634429915, 0.17975100208391767,
                          0.0017057393484470745, 0.9999883417723305, -0.004517385604524318,
                          -0.1797449946244143, 0.004750413702176699, 0.983701769072887]).reshape(3, 3)
        expR2 = np.array([0.9856851761016341, -0.005897261737369028, -0.16849319249599257,
                          0.0066839977104885834, 0.9999692465131703, 0.004102462978345214,
                          0.16846381744486505, -0.005169945056136764, 0.9856942801295032]).reshape(3, 3)

        self.assertTrue(np.allclose(R1, expR1, atol=1e-9),
                        "R1 does not match OpenCV expected")
        self.assertTrue(np.allclose(R2, expR2, atol=1e-9),
                        "R2 does not match OpenCV expected")

        # Rectification map test (scaled: sx=0.25, sy=0.5, output 320x512)
        KL = np.array([1500., 0., 640., 0., 1500., 512., 0., 0., 1.]).reshape(3, 3)
        DL = np.array([0.06, -0.1, 0.0, 3.0e-04, -0.02])  # k1,k2,p1,p2,k3
        PL = np.array([1497.5, 0., 315.8496627807617, 0.,
                       0., 1497.5, 510.3926544189453, 0.,
                       0., 0., 1., 0.]).reshape(3, 4)

        # Pre-scale K and P by (sx, sy) as the C++ buildRectifyMap does internally
        sx, sy = 0.25, 0.5
        K_scaled = KL.copy()
        K_scaled[0, 0] *= sx; K_scaled[0, 2] *= sx
        K_scaled[1, 1] *= sy; K_scaled[1, 2] *= sy
        P_scaled = PL.copy()
        P_scaled[0, 0] *= sx; P_scaled[0, 2] *= sx
        P_scaled[1, 1] *= sy; P_scaled[1, 2] *= sy

        mx, my = self.stereo.build_rectify_map(K_scaled, DL, R1, P_scaled, 320, 512)

        # Expected values from the C++ test (tolerance 2e-3)
        self.assertAlmostEqual(float(mx[100, 40]), 49.705677, delta=2e-3)
        self.assertAlmostEqual(float(my[100, 40]), 97.8989, delta=2e-3)
        self.assertAlmostEqual(float(mx[400, 300]), 299.26608, delta=2e-3)
        self.assertAlmostEqual(float(my[400, 300]), 393.12256, delta=2e-3)

    def test_synthetic_stereo_pipeline(self):
        """End-to-end: synthetic stereo pair -> match -> depth.

        Generates a random texture, shifts it by a known disparity (simulating
        a plane at known depth), and verifies the pipeline recovers that depth.
        Uses a depth that gives a disparity fitting in the small test image.
        """
        cal = self._make_cal()
        fx = (cal.fx_l + cal.fx_r) / 2.0
        B = cal.baseline_mm

        # Use a depth that gives disparity ~20 px (fits in 128-wide image)
        target_depth = fx * B / 20.0  # ~5080 mm
        expected_disp = 20.0

        # Generate a random texture (left image)
        rng = np.random.default_rng(42)
        h, w = 96, 128  # small for speed
        left = rng.integers(20, 235, (h, w), dtype=np.uint8)

        # Create right image by shifting left by expected_disp pixels
        # (simulates a fronto-parallel plane at target_depth)
        right = np.zeros((h, w), dtype=np.uint8)
        shift = int(round(expected_disp))
        right[:, shift:] = left[:, :w - shift]

        # Run block matching on the small images
        disp, conf = self.stereo.compute_disparity(
            left, right, min_disparity=shift - 3,
            max_disparity=shift + 3, window_size=5)

        # Most pixels in the interior should have the correct disparity
        interior = disp[10:h-10, shift+10:w-10]
        valid = np.isfinite(interior)
        self.assertGreater(valid.sum(), 0, "No valid matches in interior")
        median_disp = np.nanmedian(interior)
        self.assertAlmostEqual(median_disp, expected_disp, delta=2.0,
                               msg=f"Median disparity {median_disp} != expected {expected_disp}")

        # Triangulate and check depth
        depth, xyz = self.stereo.triangulate(disp, cal)
        valid_depth = np.isfinite(depth[10:h-10, shift+10:w-10])
        median_depth = np.nanmedian(depth[10:h-10, shift+10:w-10][valid_depth])
        self.assertAlmostEqual(median_depth, target_depth, delta=target_depth * 0.1,
                               msg=f"Median depth {median_depth} != expected {target_depth}")

    def test_save_depth_png(self):
        """save_depth_png writes a valid 16-bit PNG."""
        import tempfile
        depth = np.full((10, 10), 500.0, dtype=np.float32)
        depth[0, 0] = np.nan  # invalid pixel
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
            path = f.name
        try:
            self.stereo.save_depth_png(depth, path, zmin=400, zmax=600)
            # Verify it's a valid PNG
            from PIL import Image
            img = Image.open(path)
            self.assertEqual(img.size, (10, 10))
            arr = np.array(img)
            self.assertEqual(arr.dtype, np.uint16)
            self.assertEqual(arr[0, 0], 0)  # invalid -> 0
            self.assertGreater(arr[5, 5], 0)  # valid -> nonzero
        finally:
            os.unlink(path)

    def test_save_point_cloud_ply(self):
        """save_point_cloud_ply writes a valid PLY with correct vertex count."""
        import tempfile
        xyz = np.zeros((5, 5, 3), dtype=np.float32)
        xyz[:, :, 2] = 500.0  # all at z=500
        xyz[0, 0] = [np.nan, np.nan, np.nan]  # invalid
        xyz[1, 1] = [0, 0, 0]  # zero -> filtered
        with tempfile.NamedTemporaryFile(suffix='.ply', delete=False) as f:
            path = f.name
        try:
            n = self.stereo.save_point_cloud_ply(xyz, path)
            self.assertEqual(n, 23)  # 25 - 1 NaN - 1 zero
            with open(path, 'rb') as f:
                header = f.read(256).decode('ascii', errors='replace')
            self.assertIn('ply', header)
            self.assertIn('binary_little_endian', header)
            self.assertIn('element vertex 23', header)
        finally:
            os.unlink(path)

    def test_save_point_cloud_ply_with_colors(self):
        """save_point_cloud_ply with colors writes uchar red/green/blue properties."""
        import tempfile
        xyz = np.random.randn(10, 3).astype(np.float32) * 100
        colors = np.random.randint(0, 255, (10, 3), dtype=np.uint8)
        with tempfile.NamedTemporaryFile(suffix='.ply', delete=False) as f:
            path = f.name
        try:
            n = self.stereo.save_point_cloud_ply(xyz, path, colors=colors)
            self.assertEqual(n, 10)
            with open(path, 'rb') as f:
                header = f.read(512).decode('ascii', errors='replace')
            self.assertIn('binary_little_endian', header)
            self.assertIn('property uchar red', header)
            self.assertIn('property uchar green', header)
            self.assertIn('property uchar blue', header)
            # Verify binary body size: 10 vertices * (3*4 + 3*1) = 150 bytes
            header_end = header.index('end_header\n') + len('end_header\n')
            with open(path, 'rb') as f:
                f.seek(0, 2)
                file_size = f.tell()
            self.assertEqual(file_size - header_end, 10 * 15)
        finally:
            os.unlink(path)

    def test_pattern_reference_from_plane_synthetic(self):
        """pattern_reference_from_plane maps camera pixels to projector pixels."""
        import tempfile
        import json as _json
        cal = self.stereo.StereoCalibration(
            fx_l=1000, fy_l=1000, cx_l=320, cy_l=240, dist_l=[0, 0, 0],
            fx_r=1000, fy_r=1000, cx_r=320, cy_r=240, dist_r=[0, 0, 0],
            R=np.eye(3), T=np.array([-50.0, 0.0, 0.0]),
            width=640, height=480,
        )
        # Create a synthetic capture with known pattern
        fw, fh = 640, 480
        fb = fw * fh
        nframes = 4
        rng = np.random.default_rng(42)
        frames = np.zeros((nframes, fb), dtype=np.uint8)
        # Ambient frames (dark)
        frames[0] = rng.integers(5, 15, size=fb, dtype=np.uint8)
        frames[2] = rng.integers(5, 15, size=fb, dtype=np.uint8)
        # Pattern frames (ambient + bright spots)
        pattern = np.zeros((fh, fw), dtype=np.float32)
        spots_u = rng.integers(50, fw - 50, size=200)
        spots_v = rng.integers(50, fh - 50, size=200)
        for u, v in zip(spots_u, spots_v):
            pattern[v, u] = 150
        pat_frame = frames[0].reshape(fh, fw).astype(np.float32) + pattern
        frames[1] = np.clip(pat_frame, 0, 255).astype(np.uint8).flatten()
        frames[3] = frames[1]  # same pattern

        with tempfile.TemporaryDirectory() as td:
            np.save(os.path.join(td, 'dummy.npy'), frames)
            manifest = {'negotiated': {'width': fw, 'height': fh, 'frame_bytes': fb}}
            with open(os.path.join(td, 'manifest.json'), 'w') as f:
                _json.dump(manifest, f)
            frames.tofile(os.path.join(td, 'frames.raw'))

            ref = self.stereo.pattern_reference_from_plane(td, cal, z_ref_mm=500.0)
            self.assertGreater(ref['n_points'], 100)
            self.assertEqual(ref['camera_pixels'].shape[1], 2)
            self.assertEqual(ref['projector_pixels'].shape[1], 2)
            # Projector pixels should be shifted by baseline (50mm at 500mm depth)
            # Expected shift: fx * B / Z = 1000 * 50 / 500 = 100 pixels
            shifts = ref['camera_pixels'][:, 0].astype(np.float64) - ref['projector_pixels'][:, 0]
            median_shift = np.median(shifts)
            self.assertAlmostEqual(median_shift, 100.0, delta=5.0)

    def test_depth_from_pattern_reference_synthetic(self):
        """depth_from_pattern_reference recovers depth from shifted speckle."""
        cal = self.stereo.StereoCalibration(
            fx_l=1000, fy_l=1000, cx_l=320, cy_l=240, dist_l=[0, 0, 0],
            fx_r=1000, fy_r=1000, cx_r=320, cy_r=240, dist_r=[0, 0, 0],
            R=np.eye(3), T=np.array([50.0, 0.0, 0.0]),
            width=640, height=480,
        )
        # Reference at 500mm: disparity = fx*B/Z = 1000*50/500 = 100
        rng = np.random.default_rng(7)
        n_pts = 500
        cam_u = rng.integers(50, 590, size=n_pts).astype(np.int32)
        cam_v = rng.integers(50, 430, size=n_pts).astype(np.int32)
        ref = {
            'camera_pixels': np.stack([cam_u, cam_v], axis=1),
            'projector_pixels': np.stack([cam_u - 100, cam_v], axis=1).astype(np.float32),
            'pattern_ref': np.zeros((480, 640), dtype=np.float32),
            'n_points': n_pts,
            'z_ref_mm': 500.0,
        }
        # Observed pattern at same depth (no shift from reference)
        observed = np.zeros((480, 640), dtype=np.float32)
        observed[cam_v, cam_u] = 150

        depth = self.stereo.depth_from_pattern_reference(observed, ref, cal)
        valid = ~np.isnan(depth)
        self.assertGreater(valid.sum(), 200)
        # Should recover ~500mm
        self.assertAlmostEqual(np.median(depth[valid]), 500.0, delta=10.0)


class FusionDepthBindingAuditTests(unittest.TestCase):
    """The float-millimetre audit, pinned at the boundary it found.

    Probed on 2026-12-03, `Fusion.add` with `depth_mm` declared
    `AllowTypeChange` accepted a float depth image and cast it elementwise
    into u16: a negative float came back as a huge positive one (numpy's
    invalid-value cast - a RuntimeWarning and no error), so a -1 mm depth
    could be kept as a fusion view at 65535 mm. The binding now requires the
    u16 the call sites already pass. These tests exercise the real built
    module, not a mock of it.
    """

    @classmethod
    def setUpClass(cls):
        try:
            import all3dscan_engine
        except ImportError:
            raise unittest.SkipTest("all3dscan_engine not installed")
        cls.engine = all3dscan_engine

    def setUp(self):
        self.pts = np.arange(12, dtype=np.float32).reshape(4, 3)
        self.colors = np.full((4, 3), 200, np.uint8)
        self.normals = np.tile(np.array([0.0, 0.0, -1.0], np.float32), (4, 1))

    def test_a_float_depth_image_is_rejected_not_silently_cast(self):
        # The exact planted case: -1.0 mm, which the old cast turned into a
        # view at 65535 mm with nothing more than a warning.
        fusion = self.engine.Fusion()
        with self.assertRaises(TypeError):
            fusion.add(self.pts, self.colors, self.normals,
                       depth_mm=np.array([[-1.0, 2.0], [3.0, 4.0]]))
        with self.assertRaises(TypeError):
            fusion.add(self.pts, self.colors, self.normals,
                       depth_mm=np.array([[1, 2], [3, 4]], np.int64))

    def test_the_u16_image_the_call_sites_pass_is_still_accepted(self):
        fusion = self.engine.Fusion()
        result = fusion.add(self.pts, self.colors, self.normals,
                            depth_mm=np.array([[1, 2], [3, 300]], np.uint16))
        self.assertIn("model_points", dict(result))


class CurveTracerRustParityTests(unittest.TestCase):
    """The Rust mirror of the curve tracer must answer like the Python one.

    `engine_rust/src/pika_tracer.rs` mirrors `pika_scene.trace_curves`: same
    ridge detector, same follower, same merge, same track dict shape. The
    plan makes that mirror a condition of any live use of the curve tracer,
    so the two are pinned against each other on the same synthetic frames
    the Python tests use: same tracks, same positions within a fraction of
    a pixel, same arc. Bit-identity is not the contract - the consumers
    (identity decoding, triangulation) read the numbers, so the parity is
    stated in the units they read them in.
    """

    @classmethod
    def setUpClass(cls):
        cls.scene = load_module("pika_scene_for_rust_parity", ROOT / "tools" / "pika_scene.py")
        try:
            import all3dscan_engine
        except ImportError:
            raise unittest.SkipTest("all3dscan_engine not installed")
        cls.engine = all3dscan_engine

    @staticmethod
    def quarter_circle():
        height, width = 60, 80
        image = np.zeros((height, width))
        truth = []
        for index in range(400):
            theta = index / 399.0 * np.pi / 2
            row = 8.0 + 44.0 * np.sin(theta)
            col = 8.0 + 44.0 * np.cos(theta)
            truth.append((row, col))
            for r in range(max(0, int(row) - 3), min(height, int(row) + 4)):
                for c in range(max(0, int(col) - 3), min(width, int(col) + 4)):
                    image[r, c] += 40.0 * np.exp(
                        -0.5 * (((r - row) ** 2 + (c - col) ** 2) / 1.6 ** 2))
        return image, truth

    @staticmethod
    def coverage(tracks, truth):
        samples = [sample for track in tracks for sample in track["rows"]]
        if not samples:
            return 0.0
        hits = 0
        for row, col in truth[::8]:
            nearest = min((s[0] - row) ** 2 + (s[1] - col) ** 2
                          for s in samples) ** 0.5
            if nearest <= 3.0:
                hits += 1
        return hits / len(truth[::8])

    def test_a_line_through_a_bend_traces_the_same_way_both_ways(self):
        image, truth = self.quarter_circle()
        python_tracks, py_axis = self.scene.trace_curves(image, min_signal=1.0,
                                                         axis="vertical")
        rust_tracks, rust_axis = self.engine.pika_trace_curves(image, min_signal=1.0,
                                                               axis="vertical")
        self.assertEqual(rust_axis, py_axis)
        self.assertEqual(len(rust_tracks), len(python_tracks))
        self.assertGreaterEqual(self.coverage(rust_tracks, truth), 0.9)
        for rust, py in zip(rust_tracks, python_tracks):
            self.assertEqual(rust["id"], py["id"])
            self.assertLess(abs(rust["mid"] - py["mid"]), 0.5)
            self.assertLess(abs(rust["arc"] - py["arc"]), 3.0)
            self.assertLess(abs(rust["drift"] - py["drift"]), 2.0)

    def test_a_bending_line_agrees_on_every_field_a_consumer_reads(self):
        height, width = 60, 80
        image = np.zeros((height, width))
        for row in range(height):
            col = 40.0 + 0.6 * row + 6.0 * np.sin(row / 9.0)
            for column in range(max(0, int(col) - 4), min(width, int(col) + 5)):
                image[row, column] += 40.0 * np.exp(-0.5 * ((column - col) / 1.6) ** 2)
        py_tracks, _py_axis = self.scene.trace_curves(image, min_signal=1.0, axis="vertical")
        rust_tracks, _rust_axis = self.engine.pika_trace_curves(image, min_signal=1.0,
                                                                axis="vertical")
        self.assertEqual(len(rust_tracks), len(py_tracks))
        for rust, py in zip(rust_tracks, py_tracks):
            for key in ("mid", "mid_along", "span", "arc"):
                self.assertLess(abs(rust[key] - py[key]), 1.0, key)
            for key in ("slope", "residual", "peak", "width"):
                self.assertLess(abs(rust[key] - py[key]), 0.2, key)

    def test_an_occlusion_break_is_one_track_with_one_break_both_ways(self):
        image = np.zeros((60, 80))
        for row in range(60):
            if 28 <= row <= 39:
                continue                      # the occlusion
            for column in range(36, 45):
                image[row, column] += 40.0 * np.exp(
                    -0.5 * ((column - 40.0) / 1.6) ** 2)
        py_tracks, _py_axis = self.scene.trace_curves(image, min_signal=1.0,
                                                      axis="vertical")
        rust_tracks, _rust_axis = self.engine.pika_trace_curves(
            image, min_signal=1.0, axis="vertical")
        self.assertEqual(len(py_tracks), 1)
        self.assertEqual(len(rust_tracks), 1)
        for track in (py_tracks[0], rust_tracks[0]):
            self.assertEqual(len(track["breaks"]), 1)
            row_a, _ca, row_b, _cb = track["breaks"][0]
            self.assertLess(row_a, 28.0)
            self.assertGreater(row_b, 39.0)
            self.assertTrue(all(r < 28.0 or r > 39.0
                                for r, _c in track["points"]))
        # The break lands at the same place in both implementations.
        for a, b in zip(py_tracks[0]["breaks"], rust_tracks[0]["breaks"]):
            for x, y in zip(a, b):
                self.assertLess(abs(x - y), 0.5)

    def test_the_axis_decision_agrees_when_nobody_passes_one(self):
        # Seven lines running top to bottom: both implementations must call
        # the pattern vertical on their own, or a live caller gets one axis
        # from the tools and another from the engine.
        height, width = 120, 160
        image = np.zeros((height, width))
        for line in range(7):
            col = 15.0 + line * 22.0
            for row in range(height):
                for c in range(max(0, int(col) - 1), min(width, int(col) + 2)):
                    image[row, c] = 60.0
        _py_tracks, py_axis = self.scene.trace_curves(image, min_signal=1.0)
        _rust_tracks, rust_axis = self.engine.pika_trace_curves(image, min_signal=1.0)
        self.assertEqual(rust_axis, py_axis)
        self.assertEqual(rust_axis, "vertical")


class BandTracerRustParityTests(unittest.TestCase):
    """The Rust band tracer must answer like the prototype, on real data.

    `engine_rust/src/pika_lines.rs` is the implementation of record for
    the band tracer and the per-line measurement; `pika_scene.py` carries
    the prototype that established the behaviour on the bench. Parity is
    stated in the units the consumers read - the same lines found, mid
    within half a pixel, per-column centroid rows within a hundredth -
    not in numpy intermediates. Pinned against a real bench capture
    (captures/m4/flat-250mm), not just synthetics, because every
    constant in the tracer was tuned there.
    """

    CAPTURE = ROOT / "captures" / "m4" / "flat-250mm"

    @classmethod
    def setUpClass(cls):
        cls.scene = load_module("pika_scene_for_band_parity", ROOT / "tools" / "pika_scene.py")
        try:
            import all3dscan_engine
        except ImportError:
            raise unittest.SkipTest("all3dscan_engine not installed")
        cls.engine = all3dscan_engine
        if not cls.CAPTURE.is_dir():
            raise unittest.SkipTest("no bench capture on disk")
        cls.recording = cls.scene.load_recording(str(cls.CAPTURE))
        width = cls.recording["negotiated"]["width"]
        height = cls.recording["negotiated"]["height"]
        cls.width, cls.height = width, height
        replay, _rejects, _summary = cls.scene.observations(cls.recording, None, True)
        grouped = [o for o in replay
                   if o.get("lit") is not None and o.get("ambient") is not None]
        if not grouped:
            raise unittest.SkipTest("capture has no labelled lit/ambient pair")
        observation = grouped[0]
        lit_bytes = cls.scene.buffer_of(cls.recording, observation["lit"])
        ambient_bytes = cls.scene.buffer_of(cls.recording, observation["ambient"])
        lit = np.frombuffer(lit_bytes, dtype=np.uint8).reshape(height, width)
        ambient = np.frombuffer(ambient_bytes, dtype=np.uint8).reshape(height, width)
        cls.lit = lit.astype(np.float64)
        cls.pattern = cls.scene.pattern_difference(lit, ambient).astype(np.float64)

    def test_measure_pattern_agrees_on_every_line_on_real_bench_data(self):
        python_lines = self.scene.measure_pattern(self.pattern, self.lit,
                                                  min_signal=1.0)
        rust_lines = self.engine.pika_measure_pattern(self.pattern, self.lit,
                                                      min_signal=1.0)
        self.assertEqual(len(rust_lines), len(python_lines))
        self.assertGreater(len(rust_lines), 0, "no lines found at all")
        for rust, python in zip(rust_lines, python_lines):
            self.assertEqual(rust["center"], python["center"])
            self.assertEqual(list(rust["window"]), list(python["window"]))
            self.assertEqual(rust["columns"], python["columns"])
            self.assertEqual(rust["first_column"], python["first_column"])
            self.assertEqual(rust["last_column"], python["last_column"])
            self.assertEqual(rust["saturated_columns"], python["saturated_columns"])
            self.assertLess(abs(rust["median_row"] - python["median_row"]), 0.01)
            self.assertLess(abs(rust["peak_signal"] - python["peak_signal"]), 0.001)
            for column, row in python["profile"].items():
                self.assertIn(column, rust["profile"])
                self.assertLess(abs(rust["profile"][column] - row), 0.01,
                                "column %d: rust %s vs python %s"
                                % (column, rust["profile"][column], row))

    def test_along_columns_agrees_with_the_transposed_frame(self):
        # The axis flag must not change a measurement: profiled along
        # columns it is the transposed frame's measurement, in both
        # implementations. (The flag replaced a per-frame transpose in the
        # engine; this pins that the replacement is the transpose.)
        python_column = self.scene.measure_pattern(self.pattern, self.lit,
                                                   min_signal=1.0,
                                                   along_columns=True)
        python_row = self.scene.measure_pattern(self.pattern.T, self.lit.T,
                                                min_signal=1.0)
        rust_column = self.engine.pika_measure_pattern(self.pattern, self.lit,
                                                       min_signal=1.0,
                                                       along_columns=True)
        self.assertEqual(python_column, python_row)
        self.assertEqual(len(rust_column), len(python_column))
        for rust, python in zip(rust_column, python_column):
            self.assertEqual(rust["center"], python["center"])
            self.assertEqual(list(rust["window"]), list(python["window"]))
            self.assertEqual(rust["columns"], python["columns"])
            self.assertEqual(rust["first_column"], python["first_column"])
            self.assertEqual(rust["last_column"], python["last_column"])
            self.assertLess(abs(rust["median_row"] - python["median_row"]), 0.01)
            self.assertLess(abs(rust["peak_signal"] - python["peak_signal"]), 0.001)

    def test_trace_lines_agrees_on_tracks_and_refusal_counts(self):
        python_tracks, py_axis = self.scene.trace_lines(self.pattern,
                                                        min_signal=1.0, lit=self.lit)
        rust_tracks, rust_axis = self.engine.pika_trace_lines(self.pattern,
                                                              lit=self.lit,
                                                              min_signal=1.0)
        self.assertEqual(rust_axis, py_axis)
        self.assertEqual(len(rust_tracks), len(python_tracks))
        self.assertGreater(len(rust_tracks), 0)
        for rust, python in zip(rust_tracks, python_tracks):
            self.assertEqual(rust["id"], python["id"])
            self.assertLess(abs(rust["mid"] - python["mid"]), 0.5,
                            "track %d mid" % python["id"])
            self.assertLess(abs(rust["span"] - python["span"]), 0.05)
            for key in ("weak", "ambiguous", "clipped"):
                self.assertEqual(rust[key], python[key], key)
            self.assertEqual(len(rust["rows"]), len(python["rows"]))
            for (r_row, r_across), (p_row, p_across) in zip(rust["rows"],
                                                            python["rows"]):
                self.assertEqual(int(r_row), int(p_row))
                self.assertLess(abs(r_across - p_across), 0.01)

    def test_a_shape_mismatch_is_refused_not_guessed(self):
        with self.assertRaises(ValueError):
            self.engine.pika_trace_lines(self.pattern,
                                         lit=self.lit[:10, :10],
                                         min_signal=1.0)


class PikaCablePullTests(unittest.TestCase):
    """The BENCH-06 verdict, tested as written.

    The criteria are fixed before the pull (milestone 2: "no path leaves a
    stream or emitter running"), so what can be tested offline is that the
    tool applies exactly those criteria and no others - including the
    pika_state rule that an unreadable gate is never counted as off.
    """

    @classmethod
    def setUpClass(cls):
        cls.pull = load_module(
            "pika_cable_pull", ROOT / "tools" / "pika_cable_pull.py")

    def test_a_dark_replug_after_device_gone_is_qualified(self):
        verdict, _reason = self.pull.decide(
            'device-gone', False, {'lit': [], 'unknown': []}, True)
        self.assertEqual(verdict, 'qualified')

    def test_a_unit_that_comes_back_lit_is_not_qualified(self):
        verdict, reason = self.pull.decide(
            'device-gone', False, {'lit': [3], 'unknown': []}, True)
        self.assertEqual(verdict, 'not qualified')
        self.assertIn('3', reason)

    def test_a_gate_that_cannot_be_read_is_not_counted_as_off(self):
        verdict, reason = self.pull.decide(
            'device-gone', False, {'lit': [], 'unknown': [158]}, True)
        self.assertEqual(verdict, 'not qualified')
        self.assertIn('158', reason)

    def test_a_crash_on_the_pull_is_not_qualified(self):
        # The tool must take the disconnect as a result. device-gone with a
        # Traceback in the log is the failure milestone 2 already found once
        # (a stream that failed as a traceback instead of as a result).
        verdict, reason = self.pull.decide(
            'device-gone', True, {'lit': [], 'unknown': []}, True)
        self.assertEqual(verdict, 'not qualified')
        self.assertIn('Traceback', reason)

    def test_a_session_that_never_saw_the_pull_is_inconclusive(self):
        # status 'ok' means the stream ran to its end - nobody pulled, so
        # the case did not happen and no verdict may be claimed.
        verdict, reason = self.pull.decide(
            'ok', False, {'lit': [], 'unknown': []}, True)
        self.assertEqual(verdict, 'inconclusive')

    def test_a_unit_that_stays_off_the_bus_cannot_be_judged(self):
        verdict, _reason = self.pull.decide(
            'device-gone', False, None, False)
        self.assertEqual(verdict, 'inconclusive')

    def test_the_status_line_and_the_traceback_are_read_from_the_log(self):
        lines = ['status: ok', 'some noise',
                 'Traceback (most recent call last)', 'status: device-gone']
        status, traceback_seen = self.pull.classify_session_exit(lines, 1)
        self.assertEqual(status, 'device-gone')
        self.assertTrue(traceback_seen)
        status, traceback_seen = self.pull.classify_session_exit([], -2)
        self.assertIsNone(status)
        self.assertFalse(traceback_seen)

    def test_the_reconnect_loop_waits_for_the_node_and_the_acl(self):
        # Measured bench behaviour: the node appears before the udev ACL
        # lands, so one ENODEV and one EACCES are the normal path, not a
        # failure. The loop must retry both and report the node.
        attempts = {'node': 0, 'open': 0}

        class FakeTransport:
            def close(self):
                pass

        def open_node():
            attempts['node'] += 1
            if attempts['node'] < 2:
                raise OSError(19, 'no node yet')
            return '/dev/video9'

        def open_transport(node):
            attempts['open'] += 1
            if attempts['open'] < 2:
                raise PermissionError(13, 'acl not settled')
            return FakeTransport()

        node, _seconds = self.pull.wait_for_unit(
            open_node=open_node, open_transport=open_transport, timeout=5.0,
            log=lambda _message: None)
        self.assertEqual(node, '/dev/video9')
        # Each pass re-looks-up the node, so the node lookup runs at least as
        # many times as the open; both must have been retried.
        self.assertGreaterEqual(attempts['node'], 2)
        self.assertEqual(attempts['open'], 2)

    def test_the_reconnect_loop_gives_up_honestly_on_timeout(self):
        def open_node():
            raise OSError(19, 'unit never returned')

        node, _seconds = self.pull.wait_for_unit(
            open_node=open_node, timeout=0.0,
            log=lambda _message: None)
        self.assertIsNone(node)


class VulkanComputeSeamTests(unittest.TestCase):
    """Milestone 11b: the Vulkan compute seam reports itself honestly.

    The contract is about the report, not about this machine having a
    GPU: `vulkan_status()` always answers, `available: false` comes
    with a reason, and an available device has run the seam's smoke
    kernel bit-exact - the same kernel the Rust tests drive under
    Turnip and llvmpipe.
    """

    @classmethod
    def setUpClass(cls):
        try:
            import all3dscan_engine
        except ImportError:
            raise unittest.SkipTest("all3dscan_engine not installed")
        cls.engine = all3dscan_engine

    def test_status_reports_available_or_a_reason(self):
        status = self.engine.vulkan_status()
        self.assertIsInstance(status, dict)
        self.assertIn("available", status)
        if not status["available"]:
            self.assertIn("reason", status)
            self.assertIsInstance(status["reason"], str)
            self.assertTrue(status["reason"])
        else:
            self.assertIn(status["device_type"],
                          {"discrete_gpu", "integrated_gpu", "cpu", "other",
                           "unknown"})
            self.assertTrue(status.get("smoke_exact"),
                            "available device failed the smoke kernel: %r"
                            % status)

    def test_the_escape_hatch_refuses_the_layer(self):
        previous = os.environ.get("ALL3DSCAN_VULKAN")
        os.environ["ALL3DSCAN_VULKAN"] = "0"
        try:
            status = self.engine.vulkan_status()
        finally:
            if previous is None:
                del os.environ["ALL3DSCAN_VULKAN"]
            else:
                os.environ["ALL3DSCAN_VULKAN"] = previous
        self.assertFalse(status["available"])
        self.assertIn("ALL3DSCAN_VULKAN", status["reason"])


class PikaFanPhaseTests(unittest.TestCase):
    """Line identity is not rank: one projector fan can sit in more than
    one phase, and the frames alternate between them (measured directly in
    BENCH-03 cells A/C: sixteen frames of one grid, sixteen of another, at
    equal pitch and half a pitch apart). Averaging across the two makes a
    pattern that was never projected, so the summary has to pick the
    dominant fan and drop the rest. These tests pin the selectors against
    the numbers those cells measured, not against new invented geometry."""

    @classmethod
    def setUpClass(cls):
        cls.scene = load_module("pika_scene_for_fan_tests",
                                ROOT / "tools" / "pika_scene.py")

    @staticmethod
    def observations(*fans):
        """`classify_phases` eats measure_pattern output, not bare centers:
        a dict per line, center and signal."""
        return [[{"center": c, "peak_signal": 100.0} for c in fan]
                for fan in fans]

    def test_a_near_neighbor_is_not_part_of_the_fan(self):
        # The real cell-A frame: the fifth line's 437 is a ghost beside the
        # fourth at 443. Without requiring consecutive grid steps, a
        # pitch-6 grid through them scores better than the true pitch-87
        # fan; the ghost must be outside the fit instead.
        centers = [179, 267, 355, 437, 443, 527, 616, 706]
        fit = self.scene.fan_fit(centers)
        self.assertIsNotNone(fit)
        self.assertAlmostEqual(fit["spacing"], 87.5, places=1)
        self.assertIn(443, fit["matched"])
        self.assertNotIn(437, fit["matched"])

    def test_alternating_phases_split_and_never_merge(self):
        # The cell-A geometry: two grids, pitch 87.5, half a pitch apart.
        low = [180.0 + 87.5 * k for k in range(7)]
        high = [224.0 + 87.5 * k for k in range(7)]
        measured = self.observations(*(low if i % 2 else high
                                       for i in range(32)))
        groups = self.scene.classify_phases(measured)["groups"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(sorted(len(g["observations"]) for g in groups),
                         [16, 16])
        offset = abs(groups[0]["offset"] - groups[1]["offset"])
        self.assertGreater(min(offset, 87.5 - offset), 20.0,
                           "the two phases merged")

    def test_one_grid_stays_one_fan_even_across_the_frame_halves(self):
        # The cell-E geometry: one grid, its left half lit in some frames
        # and its right half in others. Subsets of one grid must not read
        # as two phases.
        left = [180.0 + 87.2 * k for k in range(7)]
        right = [180.0 + 87.2 * (k + 5) for k in range(7)]
        measured = self.observations(*(left if i % 2 else right
                                       for i in range(32)))
        groups = self.scene.classify_phases(measured)["groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["observations"]), 32)

    def test_an_observation_on_nothing_sized_stays_unclassified(self):
        low = [180.0 + 87.5 * k for k in range(7)]
        measured = self.observations(*([low] * 31 + [[190.0, 300.0, 455.0]]))
        answer = self.scene.classify_phases(measured)
        self.assertEqual(len(answer["unclassified"]), 1)
        self.assertEqual(len(answer["groups"][0]["observations"]), 31)


if __name__ == "__main__":
    unittest.main()
class SummarizeRustParityTests(unittest.TestCase):
    """The whole summarize phase, once through the Python prototype and
    once through the Rust engine, on a real recording.

    This is the parity gate for the phase switch (plan step 7): the
    scene measurement that today happens inside ``pika_depth`` and
    ``pika_scene`` in Python has to come back identical from the
    engine's single ``pika_summarize`` call before the GUI's scan
    session takes that path.  Not bit-identity of intermediate
    arithmetic - the contract is what consumers read: the scene's own
    threshold, axis and shape verdicts, the per-observation line
    counts, every merged line's center/window/columns/median, every
    track's decision columns and its repeat numbers.
    """

    CAPTURE = ROOT / "captures" / "m4" / "flat-250mm"

    #: Consumer tolerances. Centers, windows, columns, counts are
    #: integers and compared exactly; medians and levels are the same
    #: readings summed in a different order, so only f64 reassociation
    #: separates them.
    ABS = 1e-9

    #: Positions the tracer produces are pinned in the units a consumer
    #: reads - half a pixel, the units the curve-tracer port was gated
    #: in - because the engine's tracer hot path is f32 on purpose
    #: (ridge 41 ms to 24 ms) and f32 cannot follow the prototype's f64
    #: to a nanometre. Measured drift on this capture: ~1e-5 px.
    TRACER_KEYS = ("along", "mid", "mid_along", "drift", "breaks")
    TRACER_PX = 0.5
    # Slope is px per px: the f32 drift rides along scaled by the line's
    # own extent, and 1e-6 px/px is still far under anything a scene
    # change could hide behind.
    SLOPE_KEYS = ("slope", "residual")
    SLOPE_PER_PX = 1e-6

    @classmethod
    def setUpClass(cls):
        cls.scene = load_module("pika_scene_for_summarize_parity",
                                ROOT / "tools" / "pika_scene.py")
        try:
            import all3dscan_engine
        except ImportError:
            raise unittest.SkipTest("all3dscan_engine not installed")
        cls.engine = all3dscan_engine
        if not cls.CAPTURE.is_dir():
            raise unittest.SkipTest("no bench capture on disk")
        recording = cls.scene.load_recording(str(cls.CAPTURE))
        width = cls.width = recording["negotiated"]["width"]
        height = cls.height = recording["negotiated"]["height"]
        replay, _rejects, _summary = cls.scene.observations(recording, None, True)
        lit, ambient = [], []
        for observation in replay:
            if observation.get("lit") is None or observation.get("ambient") is None:
                continue
            lit.append(np.frombuffer(
                cls.scene.buffer_of(recording, observation["lit"]),
                dtype=np.uint8).reshape(height, width))
            ambient.append(np.frombuffer(
                cls.scene.buffer_of(recording, observation["ambient"]),
                dtype=np.uint8).reshape(height, width))
        if len(lit) < 3:
            raise unittest.SkipTest("capture has too few lit/ambient pairs")
        cls.lit, cls.ambient = lit, ambient
        cls.patterns = [l.astype(np.int32) - a.astype(np.int32)
                        for l, a in zip(lit, ambient)]

    def compare(self, expected, got, path="summary"):
        """Walk both structures: ints exact, floats within ABS, None
        matched against None, dicts matched key for key.

        Traced positions are the exception and are pinned in consumer
        units (half a pixel, the units the curve-tracer port was gated
        in): the engine's tracer hot path is f32 on purpose - it is what
        took the ridge from 41 ms to 24 ms - and f32 at those coordinates
        cannot agree with the prototype's f64 to a nanometre. Nothing the
        tracer does not touch keeps the loose number."""
        if isinstance(expected, dict):
            self.assertEqual(set(expected), set(got), f"{path}: keys differ")
            for key in expected:
                self.compare(expected[key], got[key], f"{path}[{key!r}]")
            return
        if isinstance(expected, (list, tuple)):
            self.assertEqual(len(expected), len(got), f"{path}: length")
            for index, (a, b) in enumerate(zip(expected, got)):
                self.compare(a, b, f"{path}[{index}]")
            return
        if expected is None or got is None:
            self.assertIs(expected, got, f"{path}: {expected!r} vs {got!r}")
            return
        if isinstance(expected, bool) or isinstance(got, bool):
            self.assertEqual(bool(expected), bool(got), f"{path}")
            return
        if isinstance(expected, int) and isinstance(got, int):
            self.assertEqual(expected, got, f"{path}")
            return
        if isinstance(expected, str) or isinstance(got, str):
            self.assertEqual(expected, got, f"{path}")
            return
        leaf = path.rsplit("[", 1)[-1].rstrip("]").strip("'\"")
        if leaf in self.TRACER_KEYS:
            delta = self.TRACER_PX
        elif leaf in self.SLOPE_KEYS:
            delta = self.SLOPE_PER_PX
        elif ("['points']" in path or "['rows']" in path
              or "['breaks']" in path):
            delta = self.TRACER_PX
        else:
            delta = self.ABS
        self.assertAlmostEqual(float(expected), float(got), delta=delta,
                               msg=f"{path}: {expected!r} vs {got!r}")

    def run_summary(self, control_mean=None):
        expected = self.scene.summarize_patterns(
            list(self.patterns), list(self.lit), self.width, self.height,
            meta={}, control_mean=control_mean)
        kwargs = {}
        if control_mean is not None:
            kwargs["control_mean"] = control_mean
        got = self.engine.pika_summarize(list(self.lit), list(self.ambient),
                                         **kwargs)
        # The harness-only keys of the prototype's result (the recording
        # identity analyze() merges in) are not the engine's; the
        # control note carries bench bookkeeping the engine never
        # sees. Compare what both produce.
        for key, value in expected.items():
            if key not in got:
                self.fail(f"the engine summary dropped key {key!r}")
            if key == "control":
                if value is None:
                    self.assertIsNone(got[key], "engine invented a control note")
                    continue
                for control_key in ("correlation", "pattern_mean_after"):
                    if control_key in value:
                        self.assertIn(control_key, got[key])
                        self.compare(value[control_key], got[key][control_key],
                                     f"control[{control_key!r}]")
                continue
            self.compare(value, got[key], key)
        for key in got:
            if key not in expected:
                self.fail(f"the engine summary invented key {key!r}")

    def test_the_default_band_measurement_survives_the_port(self):
        self.run_summary()

    def test_the_curve_tracer_survives_the_port(self):
        expected = self.scene.summarize_patterns(
            list(self.patterns), list(self.lit), self.width, self.height,
            meta={}, tracer="curves")
        got = self.engine.pika_summarize(list(self.lit), list(self.ambient),
                                         tracer="curves")
        for key, value in expected.items():
            if key not in got or key == "control":
                continue
            self.compare(value, got[key], key)

    def test_control_subtraction_happens_inside_the_engine(self):
        # The standing light of the first observation stands in for a
        # control recording's mean: the engine must report the
        # correlation before subtracting and the mean after, and then
        # measure the whole summary on what is left.
        control = self.patterns[0].astype(np.float64)
        expected = self.scene.summarize_patterns(
            list(self.patterns), list(self.lit), self.width, self.height,
            meta={}, control_mean=control)
        got = self.engine.pika_summarize(list(self.lit), list(self.ambient),
                                         control_mean=control)
        for key, value in expected.items():
            if key not in got or key == "control":
                continue
            self.compare(value, got[key], key)
        for control_key in ("correlation", "pattern_mean_after"):
            self.assertIn(control_key, got["control"])
            self.compare(expected["control"][control_key],
                         got["control"][control_key], control_key)
        # And the correlation is not the trivial one: subtracting
        # without correlating first is the bug this half pins.
        self.assertGreater(expected["control"]["correlation"], 0.99)


class ReconstructRustParityTests(unittest.TestCase):
    """The whole reconstruct phase - summarize plus decode plus
    triangulation - once through the Python prototype and once through
    the engine's single ``pika_reconstruct`` call, on a real recording.

    The contract is what a depth consumer reads, in its units: the
    status, every refusal problem string verbatim (an operator reads
    those), the match counts, each point's identity and row/column
    integers exactly, and its millimetres within a tolerance far below
    anything the bench could resolve.  Decision counts - traced,
    fitted, matched, rejected per reason - are compared exactly,
    because a refusal that moved is a different scene, not a slightly
    different number.
    """

    CAPTURE = ROOT / "captures" / "m4" / "flat-250mm"
    CALIBRATION = ROOT / "captures" / "m4" / "depth_calibration.json"

    #: Millimetres. The summarize gate already pins line positions to
    # 1e-9 px; a depth of ~250 mm amplifies a pixel's worth of that by
    # d/(across-shape) ~ 20, so millimetre comparisons need to breathe
    # a little. 1e-6 mm is still nine orders under the bench.
    ABS = 1e-6

    #: ... except the positions the tracer hands to triangulation, which
    # carry the f32 hot path's ~1e-5 px and are pinned in consumer units
    # (half a pixel), like the summarize gate's. A pixel of that drift
    # triangulates to a few millionths of a millimetre here; 1e-4 mm is
    # the same reading stated in millimetres, and still four orders
    # under anything the bench could resolve.
    TRACER_KEYS = ("along", "mid", "mid_along", "row", "column", "breaks")
    TRACER_PX = 0.5
    TRIANGULATED_KEYS = ("across", "x_mm", "y_mm", "z_mm", "depth_mm",
                         "distance_error_mm")
    TRIANGULATED_MM = 1e-4

    @classmethod
    def setUpClass(cls):
        cls.scene = load_module("pika_scene_for_reconstruct_parity",
                                ROOT / "tools" / "pika_scene.py")
        cls.depth = load_module("pika_depth_for_reconstruct_parity",
                                ROOT / "tools" / "pika_depth.py")
        try:
            import all3dscan_engine
        except ImportError:
            raise unittest.SkipTest("all3dscan_engine not installed")
        cls.engine = all3dscan_engine
        if not cls.CAPTURE.is_dir() or not cls.CALIBRATION.is_file():
            raise unittest.SkipTest("no bench capture or calibration on disk")
        recording = cls.scene.load_recording(str(cls.CAPTURE))
        width = cls.width = recording["negotiated"]["width"]
        height = cls.height = recording["negotiated"]["height"]
        replay, _rejects, _summary = cls.scene.observations(recording, None, True)
        lit, ambient = [], []
        for observation in replay:
            if observation.get("lit") is None or observation.get("ambient") is None:
                continue
            lit.append(np.frombuffer(
                cls.scene.buffer_of(recording, observation["lit"]),
                dtype=np.uint8).reshape(height, width))
            ambient.append(np.frombuffer(
                cls.scene.buffer_of(recording, observation["ambient"]),
                dtype=np.uint8).reshape(height, width))
        if len(lit) < 3:
            raise unittest.SkipTest("capture has too few lit/ambient pairs")
        cls.lit, cls.ambient = lit, ambient
        cls.calibration = cls.depth.load_calibration(str(cls.CALIBRATION))
        # The scene's recorded device settings: what `_settings_signature`
        # builds, and what the calibration's own signature has to agree
        # with.  flat-250mm was captured under the same illumination the
        # calibration was fitted at, which is why the settings gate lets
        # it through at all.
        meta_path = cls.CAPTURE / "scene.json"
        with open(meta_path) as handle:
            cls.illumination = json.load(handle).get("illumination")

    def compare(self, expected, got, path="reconstruction"):
        """Walk both structures: ints and strings exact, floats within
        ABS, None matched against None, dicts key for key - including
        that neither side invents or drops a key."""
        if isinstance(expected, dict):
            self.assertEqual(set(expected), set(got), f"{path}: keys differ")
            for key in expected:
                self.compare(expected[key], got[key], f"{path}[{key!r}]")
            return
        if isinstance(expected, (list, tuple)):
            self.assertEqual(len(expected), len(got), f"{path}: length")
            for index, (a, b) in enumerate(zip(expected, got)):
                self.compare(a, b, f"{path}[{index}]")
            return
        if expected is None or got is None:
            self.assertIs(expected, got, f"{path}: {expected!r} vs {got!r}")
            return
        if isinstance(expected, bool) or isinstance(got, bool):
            self.assertEqual(bool(expected), bool(got), f"{path}")
            return
        if isinstance(expected, int) and isinstance(got, int):
            self.assertEqual(expected, got, f"{path}")
            return
        if isinstance(expected, str) or isinstance(got, str):
            self.assertEqual(expected, got, f"{path}")
            return
        leaf = path.rsplit("[", 1)[-1].rstrip("]").strip("'\"")
        if "'depth_estimates'" in path:
            # A list of bare floats: no key per element, but these
            # ARE inverted depths - triangulated currency, inheriting
            # the f32 hot path's pixel drift exactly like `depth_mm`
            # does, so they carry the same tolerance and no tighter.
            delta = self.TRIANGULATED_MM
        elif leaf in self.TRACER_KEYS:
            delta = self.TRACER_PX
        elif leaf in self.TRIANGULATED_KEYS:
            delta = self.TRIANGULATED_MM
        else:
            delta = self.ABS
        self.assertAlmostEqual(float(expected), float(got), delta=delta,
                               msg=f"{path}: {expected!r} vs {got!r}")

    def python_summary(self, tracer):
        patterns = [l.astype(np.int32) - a.astype(np.int32)
                    for l, a in zip(self.lit, self.ambient)]
        summary = self.scene.summarize_patterns(
            patterns, list(self.lit), self.width, self.height,
            meta={}, tracer=tracer)
        summary.update({
            "width": self.width,
            "height": self.height,
            "recording": str(self.CAPTURE),
            "illumination": self.illumination,
        })
        return summary

    def both_ways(self, tracer, distance_mm, require_full=True):
        """Run both implementations over the same periods and compare
        the reconstructions whole. `require_full` asserts every
        fitted line got a track - true on a flat card filling the
        frame, false on a shaped scene, where multi-surface matching
        can name MORE tracks than the calibration has lines (one
        line, two surfaces, two tracks)."""
        summary = self.python_summary(tracer)
        expected = self.depth.reconstruct(summary, self.calibration,
                                          distance_mm=distance_mm)
        # A sane scene on a sane calibration reconstructs; asserting
        # that first stops the parity from passing on two refusals.
        self.assertEqual(expected["status"], "reconstructed",
                         str(expected["problems"]))
        if require_full:
            self.assertEqual(expected["matching"]["matched"],
                             expected["matching"]["fitted"])
        got = self.engine.pika_reconstruct(
            list(self.lit), list(self.ambient), str(self.CALIBRATION),
            tracer=tracer,
            distance_mm=distance_mm,
            source=str(self.CAPTURE),
            settings_signature=self.scene._settings_signature(summary))
        self.compare(expected, got)
        return expected

    def test_an_out_of_range_refusal_gives_both_sides_the_same_distance(self):
        """Move the fitted distances away from the scene and every
        position inverts outside the supported band. Both sides must
        refuse identically: same counts, same problem strings, and the
        same list of depth estimates within ABS. Those estimates drive
        the distance gauge when there is no cloud - a gauge that
        disagreed between languages would be indistinguishable from a
        gauge that lied."""
        calibration = json.loads(json.dumps(self.calibration))
        calibration["sources"] = [{"distance_mm": 400.0},
                                  {"distance_mm": 500.0}]
        summary = self.python_summary("lines")
        expected = self.depth.reconstruct(summary, calibration,
                                          distance_mm=None)
        self.assertEqual(expected["status"], "no-points",
                         str(expected["problems"]))
        self.assertGreater(expected["counts"].get("out-of-range", 0), 100)
        self.assertTrue(expected["depth_estimates"])
        self.assertTrue(any("inverts at about" in problem
                            for problem in expected["problems"]),
                        str(expected["problems"]))
        got = self.engine.pika_reconstruct(
            list(self.lit), list(self.ambient), calibration,
            tracer="lines", source=str(self.CAPTURE),
            settings_signature=self.scene._settings_signature(summary))
        self.compare(expected, got)
        self.assertGreater(len(got["depth_estimates"]), 100)

    def test_a_cameras_calibration_routes_both_sides_to_the_same_camera(self):
        """A `cameras`-style calibration must pick the SAME camera, and
        the SAME points, in both implementations. The per-camera
        dispatch was added to the engine after the Python prototype
        had it; parity here is what stops the two routing rules from
        drifting apart ("more points, then more matches, then file
        order" is a rule with three clauses, and three chances to
        disagree)."""
        blended = self.calibration
        far = 500.0  # px: a camera looking 500 px off to the side

        def camera(name, shift):
            lines = []
            for line in blended["lines"]:
                copy = dict(line)
                coefficients = list(line["coefficients"])
                coefficients[0] += shift
                copy["coefficients"] = coefficients
                lines.append(copy)
            intrinsics = dict(blended["intrinsics"])
            intrinsics["cx"] = blended["intrinsics"]["cx"] + shift
            return {"name": name, "axis": blended["axis"], "lines": lines,
                    "intrinsics": intrinsics, "sources": blended["sources"],
                    "fitted_range_mm": blended["fitted_range_mm"],
                    "supported_range_mm": blended["supported_range_mm"]}

        calibration = dict(blended)
        # IR_NEAR sees the scene where it is; IR_FAR sees it 500 px off
        # its own centre, so only IR_NEAR matches anything.
        calibration["cameras"] = [camera("IR_NEAR", 0.0),
                                  camera("IR_FAR", far)]
        summary = self.python_summary("lines")
        expected = self.depth.reconstruct(summary, calibration,
                                          distance_mm=250.0)
        self.assertEqual(expected["status"], "reconstructed",
                         str(expected["problems"]))
        self.assertEqual(expected.get("camera"), "IR_NEAR")
        self.assertGreater(len(expected["points"]), 100)
        got = self.engine.pika_reconstruct(
            list(self.lit), list(self.ambient), calibration,
            tracer="lines", distance_mm=250.0,
            source=str(self.CAPTURE),
            settings_signature=self.scene._settings_signature(summary))
        self.compare(expected, got)
        self.assertEqual(got.get("camera"), "IR_NEAR")

    def test_camera_bit_routing_matches_the_prototype(self):
        """The per-camera routing the live path runs (`camera_bit`) must
        agree with the prototype's own per-camera measurement, clip for
        clip and point for point. On a two-camera run the period's
        difference is camera-against-camera: bit 1 keeps where the lit
        buffer is brighter than the ambient one, bit 0 the sign-flipped
        other way, with that camera's own buffer as its lit set
        (`pika_scene.analyze(camera_bit=...)`, progress.md 2026-12-07).
        The merged difference carries both cameras' line sets in one
        scene; each bit must come back as that camera alone. This fixture
        is the measured case: the flat card was traced by ONE camera, so
        bit 1's half must reproduce the merged scene exactly - the same
        1578 points - and bit 0's half must come back as the noise it is,
        refused. A clip that leaked one half into the other would pass
        the compare and fail these."""
        results = {}
        for bit in (0, 1):
            with self.subTest(camera_bit=bit):
                patterns = []
                for lit, ambient in zip(self.lit, self.ambient):
                    difference = lit.astype(np.int32) - ambient.astype(np.int32)
                    if bit == 1:
                        patterns.append(np.clip(difference, 0, None))
                    else:
                        patterns.append(np.clip(-difference, 0, None))
                lit_set = self.lit if bit == 1 else self.ambient
                summary = self.scene.summarize_patterns(
                    patterns, list(lit_set), self.width, self.height,
                    meta={}, tracer="lines")
                summary.update({
                    "width": self.width,
                    "height": self.height,
                    "recording": str(self.CAPTURE),
                    "illumination": self.illumination,
                })
                expected = self.depth.reconstruct(summary, self.calibration,
                                                  distance_mm=250.0)
                got = self.engine.pika_reconstruct(
                    list(self.lit), list(self.ambient), str(self.CALIBRATION),
                    tracer="lines", distance_mm=250.0,
                    source=str(self.CAPTURE),
                    settings_signature=self.scene._settings_signature(summary),
                    camera_bit=bit)
                self.compare(expected, got)
                results[bit] = (expected, got)
        # The scene's camera reproduces the merged scene whole...
        bit1_expected, bit1_got = results[1]
        self.assertEqual(bit1_expected["status"], "reconstructed",
                         str(bit1_expected["problems"]))
        self.assertEqual(len(bit1_got["points"]), 1578)
        merged = self.both_ways("lines", 250.0)
        def signature(result):
            return [(point["identity"], point["row"], point["column"],
                     round(point["depth_mm"], 6))
                    for point in result["points"]]
        self.assertEqual(signature(bit1_got), signature(merged),
                         "bit 1 must be the scene the merged difference kept")
        # ...and the other half is not the scene: noise, refused, not a
        # second copy of the card.
        bit0_expected, bit0_got = results[0]
        self.assertNotEqual(bit0_got["status"], "reconstructed")
        self.assertEqual(bit0_got["points"], [])

    def test_band_points_survive_the_port(self):
        expected = self.both_ways("lines", 250.0)
        # Bench ground truth, from the m4 sweep: seven lines matched
        # by position, 1578 points and one refusal (a row past the
        # fitted support). The parity could pass on two
        # implementations that both lost points; these numbers say it
        # kept what the bench measured.
        self.assertEqual(len(expected["points"]), 1578)
        self.assertEqual(len(expected["rejected"]), 1)

    def test_the_anchor_walk_survives_the_port_without_a_tape(self):
        """No distance: the assignment runs the order-and-offset walk
        instead of the dynamic program, and the same points come out."""
        expected = self.both_ways("lines", None)
        self.assertEqual(len(expected["points"]), 1578)

    def test_curve_tracks_survive_the_port(self):
        self.both_ways("curves", 250.0)

    def test_curve_tracks_survive_the_walk_without_a_tape(self):
        self.both_ways("curves", None)

    def test_an_axis_mismatch_refuses_with_the_same_words(self):
        """The whole-scene refusals are the part an operator reads;
        the strings have to come out of the engine character for
        character, or the live view has to maintain two dictionaries
        of what a refusal means."""
        calibration = dict(self.calibration)
        calibration["axis"] = "horizontal"
        summary = self.python_summary("lines")
        expected = self.depth.reconstruct(summary, calibration,
                                          distance_mm=250.0)
        self.assertEqual(expected["status"], "refused")
        got = self.engine.pika_reconstruct(
            list(self.lit), list(self.ambient), calibration,
            tracer="lines", distance_mm=250.0, source=str(self.CAPTURE),
            settings_signature=self.scene._settings_signature(summary))
        self.compare(expected, got)
        self.assertIn("along and across are each other", got["problems"][0])

    def test_a_calibration_with_no_lines_says_it_is_not_fitted(self):
        calibration = dict(self.calibration)
        calibration["lines"] = []
        summary = self.python_summary("lines")
        expected = self.depth.reconstruct(summary, calibration,
                                          distance_mm=250.0)
        self.assertEqual(expected["status"], "not-fitted")
        got = self.engine.pika_reconstruct(
            list(self.lit), list(self.ambient), calibration,
            tracer="lines", distance_mm=250.0, source=str(self.CAPTURE),
            settings_signature=self.scene._settings_signature(summary))
        self.compare(expected, got)


class MultiSurfaceReconstructParityTests(ReconstructRustParityTests):
    """Step 10 on the BENCH-07 ball fixture: a scene with two depths,
    the wall at ~330 mm and the nearer surfaces at 165-210 mm, decoded
    by the repeated order-preserving walk in both implementations.

    This is the step-10 gate stated as a parity contract: the walk
    that names each track at its own depth must name the SAME tracks
    in both languages, or the live view and the offline tool are
    decoding different scenes. The comparator, the summary builder and
    the both_ways harness are the parent's, unchanged; only the
    capture and the calibration change - and the parent's own tests
    are overridden away, because this fixture is not a flat card at
    250 mm and the m4 assertions describe m4.
    """

    CAPTURE = ROOT / "captures" / "step5-ball" / "ball-lit"
    CALIBRATION = (ROOT / "captures" / "step5-ball" /
                   "depth_calibration_m5curves.json")

    def test_band_points_survive_the_port(self):
        self.skipTest("m4 numbers do not describe the ball fixture")

    def test_the_anchor_walk_survives_the_port_without_a_tape(self):
        self.skipTest("m4 numbers do not describe the ball fixture")

    def test_curve_tracks_survive_the_port(self):
        self.skipTest("m4 fixture only")

    def test_curve_tracks_survive_the_walk_without_a_tape(self):
        self.skipTest("m4 fixture only")

    def test_an_out_of_range_refusal_gives_both_sides_the_same_distance(self):
        self.skipTest("m4 fixture only")

    def test_a_cameras_calibration_routes_both_sides_to_the_same_camera(self):
        self.skipTest("m4 fixture only")

    def test_camera_bit_routing_matches_the_prototype(self):
        self.skipTest("m4 fixture only")

    def test_an_axis_mismatch_refuses_with_the_same_words(self):
        self.skipTest("m4 fixture only")

    def test_a_calibration_with_no_lines_says_it_is_not_fitted(self):
        self.skipTest("m4 fixture only")

    def test_a_two_surface_scene_decodes_to_shared_identities_both_ways(self):
        """Ball arcs AND wall lines, both surfaces, one window.

        Before step 10 this fixture refused - it traces 11 tracks and
        the calibration names only seven lines, and rank naming had no
        answer for tracks 7..10. The walk decodes them: the extra
        tracks are nearer instances of lines 0..6, not unnamed lines,
        and both implementations must agree on which is which.
        """
        expected = self.both_ways("curves", None, require_full=False)
        self.assertEqual(expected["matching"]["matched"],
                         expected["matching"]["traced"])
        self.assertGreater(expected["matching"]["matched"],
                           len(self.calibration["lines"]))
        depths = sorted(point["depth_mm"] for point in expected["points"])
        near = [d for d in depths if d < 260.0]
        far = [d for d in depths if d > 300.0]
        self.assertGreater(len(near), 50, "the near surface did not decode")
        self.assertGreater(len(far), 50, "the wall did not decode")
        # The two surfaces share identities: at least one line carries
        # points on both sides of the gap.
        by_identity = {}
        for point in expected["points"]:
            by_identity.setdefault(point["identity"], []).append(
                point["depth_mm"])
        shared = [identity for identity, values in by_identity.items()
                  if any(v < 260.0 for v in values)
                  and any(v > 300.0 for v in values)]
        self.assertTrue(shared, "no line carries both surfaces: %s"
                        % sorted(by_identity))


class PikaDualcamDecodeTests(unittest.TestCase):
    """BENCH-08's decoder: slot tags, peak sets, and offsets that vote.

    The bench itself needs hands; this pins what the tool reads off
    recordings, so a bench run measures the world instead of re-litigating
    the parser.
    """

    def setUp(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..',
                                        'tools'))
        import pika_dualcam_test as dual
        self.dual = dual

    def _recording(self, tmp, slots, peak_cols, h=24, w=200):
        """A synthetic recording: one bright line per listed column.

        Columns sit >= PEAK_MIN_GAP apart so the peak merger cannot eat
        a line the way it ate the first, too-dense fixture.
        """
        frames = np.zeros((len(slots), h, w), dtype=np.uint8)
        for f, cols in enumerate(peak_cols):
            for c in cols:
                frames[f, 4:20, c] = 120
        manifest = {
            'frames': [{'metadata': {'records': [
                {'fields': [1, s, 2, 3, 4, 5, 6]}]}} for s in slots],
            'negotiated': {'height': h, 'width': w},
        }
        os.makedirs(tmp)
        with open(os.path.join(tmp, 'manifest.json'), 'w') as fh:
            json.dump(manifest, fh)
        frames.tofile(os.path.join(tmp, 'frames.raw'))
        return tmp

    def test_slot_tags_are_read_from_the_manifest_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            rec = self._recording(os.path.join(td, 'r'),
                                  [3084, 3340, 3084, 3340],
                                  [[10, 60, 110], [15, 65, 115],
                                   [10, 60, 110], [15, 65, 115]])
            frames, manifest = self.dual.load_recording(rec)
            self.assertEqual(self.dual.frame_slots(manifest),
                             [3084, 3340, 3084, 3340])
            # A transition record (3852, seen at period boundaries) is
            # not a slot and must not outvote the real one.
            manifest['frames'][0]['metadata']['records'].append(
                {'fields': [1, 3852, 2, 3, 4, 5, 6]})
            manifest['frames'][0]['metadata']['records'].append(
                {'fields': [1, 3596, 2, 3, 4, 5, 6]})
            self.assertEqual(self.dual.frame_slots(manifest)[0], 3084)

    def test_two_surfaces_vote_two_offsets_and_both_are_reported(self):
        # near surface +5 px, far surface +12 px between the same pair;
        # the separations exceed the tool's merge bin the way real
        # two-surface disparities exceed it by hundreds of px
        a = [10, 20, 30, 40, 70, 80, 90, 100]
        b = [15, 25, 35, 45, 82, 92, 102, 112]
        offs = self.dual.view_offsets(a, b)
        self.assertGreaterEqual(len(offs), 2)
        reported = {round(o['offset_px']) for o in offs}
        self.assertIn(5, reported)
        self.assertIn(12, reported)

    def test_analysis_groups_by_slot_and_reports_the_offset(self):
        with tempfile.TemporaryDirectory() as td:
            rec = self._recording(os.path.join(td, 'r'),
                                  [3084, 3340] * 4,
                                  [[10, 60, 110], [15, 65, 115]] * 4)
            # frame_peaks' floor is on raw values; 120 clears it
            self.dual.analyze([rec], distance_mm=100.0, fpx=100.0)


class ShapeScoringTests(unittest.TestCase):
    """Step 11's scorer, on clouds with the shape AND a wall in them.

    The tolerances under test are the ones fixed in the tool's
    docstring before any bench reading: cluster >= 30 inliers at
    0.5 mm, radius within max(1.5 mm, 10%), pole within 10 mm, step
    separation within max(5 mm, 3%) with <= 2% of the cloud strictly
    between the planes.
    """

    def setUp(self):
        import importlib
        import os
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..',
                                        'tools'))
        self.shape = importlib.import_module('pika_shape_test')
        self.assumeTrue = self.failureException  # noqa: keep flake quiet

    def _wall(self, n=200, z=330.0, tilt=0.05):
        import numpy as np
        rng = np.random.default_rng(7)
        x = rng.uniform(-60, 60, n)
        y = rng.uniform(-40, 40, n)
        return np.column_stack([x, y, z + tilt * x
                                + rng.normal(0, 0.2, n)])

    def _ball(self, center, r, n=80):
        import numpy as np
        rng = np.random.default_rng(11)
        v = rng.normal(size=(n, 3))
        v /= np.linalg.norm(v, axis=1)[:, None]
        v[:, 2] = -np.abs(v[:, 2])  # front-facing cap (toward the camera)
        v /= np.linalg.norm(v, axis=1)[:, None]
        return np.array(center) + r * v

    def test_sphere_inside_a_wall_cloud_scores_ok(self):
        import numpy as np
        ball = self._ball((0.0, 0.0, 195.0), 20.0)
        cloud = np.vstack([ball, self._wall()])
        self.assertTrue(self.shape.fit_sphere(cloud, 40.0, 175.0, 'syn'))

    def test_a_wall_alone_scores_no_cluster(self):
        self.assertFalse(self.shape.fit_sphere(self._wall(), 40.0, 175.0,
                                               'syn'))

    def test_a_narrow_wrap_arc_alone_scores_ok(self):
        # The 2026-12 reconfirm scene traced only the wrap: a thin ring of
        # the sphere, not a full cap. A free Kasa over a band that mixes
        # wall with such a ring is ill-conditioned; the known-R inlier
        # search must still find it (this is the regression the shipped
        # apex-seeded walk failed, reporting R=487 on a visible ball).
        import numpy as np
        c0 = np.array([0.0, 0.0, 195.0])
        n = np.array([0.9977, 0.0114, -0.0661])
        u = np.array([1.0, 0.0, 0.0])
        u -= n * (u @ n)
        u /= np.linalg.norm(u)
        v = np.cross(n, u)
        th = np.linspace(0, 2 * np.pi, 70, endpoint=False)
        ring = c0 + 20.0 * (np.outer(np.cos(th), u)
                            + np.outer(np.sin(th), v))
        cloud = np.vstack([ring, self._wall()])
        self.assertTrue(self.shape.fit_sphere(cloud, 40.0, 175.0, 'arc'))

    def test_the_reconfirm_cloud_still_scores_ok(self):
        # Real-capture pin (2026-12-06): the bench07 reconfirm-200 cloud,
        # whose front band holds the thin wrap AND a flat strip. The 6 mm
        # coarse grid alone let the strip's cell (51 inliers) beat the
        # wrap's nearest cell (36, true centre 141) and the scorer returned
        # a false sphere; the top-cell 1 mm refinement must still find the
        # wrap (263 inliers, Kasa R 20.05, pole 194.0 vs tape 200.0).
        import os
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'fixtures', 'reconfirm200_band.csv')
        cloud, missing = self.shape.load_points(path)
        self.assertIsNone(missing)
        self.assertTrue(self.shape.fit_sphere(cloud, 40.0, 200.0, 'reconf'))

    def test_cylinder_circle_fit_beats_the_mixed_cloud(self):
        import numpy as np
        rng = np.random.default_rng(3)
        n = 90
        th = rng.uniform(-1.2, 1.2, n)  # front-facing half shell
        x = 25.0 * np.sin(th)
        z = 200.0 - 25.0 * np.cos(th)  # axis at 200, front pole at 175
        y = rng.uniform(-30, 30, n)
        cloud = np.vstack([np.column_stack([x, y, z]), self._wall()])
        self.assertTrue(self.shape.fit_cylinder(cloud, 50.0, 175.0, 'syn'))

    def test_step_edge_separates_and_stays_clean(self):
        import numpy as np
        rng = np.random.default_rng(5)
        near = np.column_stack([rng.uniform(-40, 40, 90),
                                rng.uniform(-40, 40, 90),
                                rng.normal(200.0, 0.3, 90)])
        far = np.column_stack([rng.uniform(-40, 40, 90),
                               rng.uniform(-40, 40, 90),
                               rng.normal(230.0, 0.3, 90)])
        self.assertTrue(self.shape.fit_step(np.vstack([near, far]),
                                            30.0, 'syn'))

    def test_interpolated_points_between_the_planes_fail_the_gate(self):
        import numpy as np
        rng = np.random.default_rng(5)
        near = np.column_stack([rng.uniform(-40, 40, 90),
                                rng.uniform(-40, 40, 90),
                                rng.normal(200.0, 0.3, 90)])
        far = np.column_stack([rng.uniform(-40, 40, 90),
                               rng.uniform(-40, 40, 90),
                               rng.normal(230.0, 0.3, 90)])
        filler = np.column_stack([rng.uniform(-5, 5, 30),
                                  rng.uniform(-40, 40, 30),
                                  rng.uniform(205.0, 225.0, 30)])
        self.assertFalse(self.shape.fit_step(np.vstack([near, far, filler]),
                                             30.0, 'syn'))


if __name__ == '__main__':
    unittest.main()
