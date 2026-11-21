import importlib.util
import ctypes
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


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
    def test_ping_and_quit(self):
        worker = subprocess.Popen(
            [sys.executable, str(ROOT / "tools" / "pipeline" / "mesh_worker.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert worker.stdin is not None
        assert worker.stdout is not None
        worker.stdin.write('{"cmd":"ping"}\n{"cmd":"quit"}\n')
        worker.stdin.flush()
        ping = json.loads(worker.stdout.readline())
        quit_reply = json.loads(worker.stdout.readline())
        self.assertTrue(ping["ok"])
        self.assertTrue(ping["pong"])
        self.assertTrue(quit_reply["quit"])
        self.assertEqual(worker.wait(timeout=5), 0)

    def test_capabilities_advertises_tsdf(self):
        worker = subprocess.Popen(
            [sys.executable, str(ROOT / "tools" / "pipeline" / "mesh_worker.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert worker.stdin is not None
        assert worker.stdout is not None
        worker.stdin.write('{"cmd":"capabilities"}\n{"cmd":"quit"}\n')
        worker.stdin.flush()
        caps = json.loads(worker.stdout.readline())
        worker.wait(timeout=5)
        self.assertTrue(caps["ok"])
        self.assertIn("tsdf", caps["commands"])

    def test_tsdf_missing_manifest_reports_error(self):
        worker = subprocess.Popen(
            [sys.executable, str(ROOT / "tools" / "pipeline" / "mesh_worker.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert worker.stdin is not None
        assert worker.stdout is not None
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

            worker = subprocess.Popen(
                [sys.executable, str(ROOT / "tools" / "pipeline" / "mesh_worker.py")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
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

            def transceive(self, request, retries=3):
                opcode = struct.unpack('<H', request[4:6])[0]
                if opcode == 5:                       # heartbeat
                    return {'error': 0, 'payload': b''}
                prop = struct.unpack('<I', request[8:12])[0]
                if opcode == 1:                       # GET_PROPERTY
                    cur = {2026: 1000, 192: 6, 3: 1}.get(prop, 0)
                    return {'error': 0, 'payload': struct.pack('<5i', cur, 6, 0, 0, 1)}
                self.writes.append((prop, struct.unpack('<i', request[12:16])[0]))
                return {'error': 0, 'payload': b''}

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


if __name__ == "__main__":
    unittest.main()
