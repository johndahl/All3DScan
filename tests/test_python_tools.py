import importlib.util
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


if __name__ == "__main__":
    unittest.main()
