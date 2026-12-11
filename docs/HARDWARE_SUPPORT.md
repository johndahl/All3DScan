# Hardware support

## Every scanner, in the sense that can be promised

There are two halves to working with a scanner, and they are not equally
open.

**Taking a scan from it live** needs that model's USB protocol, which no
vendor documents and which has to be recovered with the hardware in hand.
That is per-device work; the matrix below says honestly how far it has got
for each one, and detection is not scanning.

**Everything after the scan** — cleaning, fusing, meshing, fitting planes and
cylinders, STEP, and saving — needs no protocol at all. Every scanner on the
market writes a point cloud or a mesh, so All3DScan reads

| | |
| --- | --- |
| `.ply` | text and binary, either byte order |
| `.obj` | mesh or cloud |
| `.stl` | text and binary |
| `.pcd` | text and binary (not `binary_compressed`) |
| `.asc` `.xyz` `.pts` `.txt` `.p3` | plain columns, layout worked out from the numbers |

and writes all of those back. **File → Open scan** brings any of them in as a
model with the whole toolchain behind it, so a scanner All3DScan cannot yet
drive is still a scanner it can work with today. Normals are worked out for a
file that carries none, since fitting needs them; a file written in metres is
noticed and offered in millimetres.

**Mesh** works on an opened file too, by a different route. A scan taken here
is melted out of its own depth views, which is better where they exist: the
views record where the scanner looked and saw nothing, so a hole stays a
hole. A file carries no such record, so one smooth surface is fitted through
its points instead (`third_party/PoissonRecon`, wrapped by
`mesh_cpp/CloudSurface`). That fit closes over everything, including places
the scan never reached, so the least-supported tenth of it is cut away
again — measured on a real POP 4 scan, that brings the surface back from
297 x 233 x 214 mm to 276 x 156 x 129, against points spanning
270 x 152 x 131.

## What the app says about a scanner it finds

Every scanner in `resources/devices.json` that is on the USB bus appears in
the scanner list, whether or not it can be driven. One that cannot says so
in plain words and points at File → Open scan, rather than being left out as
though the app had not noticed it.

A model joins the drivable list in `gui_python/scanners.py` only once
scanning has actually been tested on it.

## Live capture

Support levels are evidence-based:

- **Candidate**: family identified; protocol work has not started.
- **Detected**: Linux enumerates the device and All3DScan can match it.
- **Capture**: raw depth/RGB streams can be acquired.
- **Scanning**: projector/control, calibration, metric depth, tracking, and
  reconstruction work end-to-end.
- **Verified**: scanning is repeatedly tested on the named model/firmware.

## Current matrix

| Vendor | Model/family | USB identity | Level | Notes |
| --- | --- | --- | --- | --- |
| Revopoint | POP4 | `2207:110c` | Scanning (in development, infrared mode) | The only scanner that can take a scan live, and still being developed. Infrared mode runs end to end: projector, lights and exposure; the scanner's own factory calibration; tracking; live mesh; meshing. Still to come: blue-laser mode projects but cannot scan yet (it needs a line-laser decoder); marker tracking is not built yet; depth and tracking are unreliable on dark or plain objects. Revo "AI" features are host-side (see `docs/protocol/RE_NOTES.md`, 2026-10-31). |
| Revopoint | POP/POP2/POP3/MINI/RANGE | vendor `2207` | Candidate | Not working yet. Vendor-wide detection is enabled, but no other Revopoint model has been tested, so this does not prove protocol compatibility. |
| Creality | CR-Scan Otter | `2bc5:06da` | Detected | Public Linux descriptor evidence confirms three UVC functions plus HID. Capture/control protocol is not implemented. |
| Creality | Pika | `2bc5:0c0b` | Capture (offline tools only) | An Orbbec-built module: two UVC capture functions plus metadata pairs, and a HID interface. Its control channel has been read and driven from Linux by `tools/probe_pika_protocol.py` — a framed vendor packet over a UVC extension unit (magic `MG`/`BR`, property ids, payload-only half-word sizing), and the structured-light projector is measurably lit by writing illumination gates. Frames now come off the bus: `tools/pika_capture.py` streams whole 1280x960 infrared frames (GREY, at 30/60/120 fps) and complete colour JPEGs, each with the device's own metadata records, and `--lit` drives the projector while streaming. The colour camera is now in the app itself (2026-12-09): `engine.PikaColorSensor` opens the RG node's MJPG stream — the node's enumerated YUYV mode does not stream, measured — best-effort beside the depth node, the window shows it in a "Colour camera (Pika)" pane rate-limited to 10 Hz, and the live-reconstruction debug log writes the frame verbatim as `color.jpg` beside a recorded period, so a reader can see what the scanner was looking at. A unit whose colour node is held elsewhere keeps its infrared preview untouched. That showed the infrared camera delivering **two exposures per frame period — one pattern-lit, one ambient** — which is the structure a depth decoder has to be built around. **The app still cannot scan with it**: no depth decoder, and it is deliberately kept out of `DRIVABLE` in `gui_python/scanners.py`. `tools/pika_calibration.py` now reads the factory calibration back, read-only (INIT/READ/FINISH, opcodes 29/30/31, with opcode 3 as fallback, and no write opcode anywhere in its requests): the depth calibration comes back whole at 28 bytes (baseline −67.9075 mm, focalPix 1497.5122 px, dispOffset 250.0, z0 0) and the work-mode list whole at 156 bytes ("Laser Lines Scan", "Speckle Scan", "Factory Calibration"), while the camera parameter declares 152 bytes. It first answered only the first 54 of those, and that was our reader rather than the device: the property does honour the paging offset, but the reply was being taken off the 64-byte control (selector 2), which cannot carry more than 54 bytes of data. Taken off a control wide enough for the whole structure, all 152 bytes come back in one READ, byte for byte what the vendor app's own traffic carried. So the intrinsics (depth fx = fy = 1497.5122 px, cx 518.157, cy 487.488 at 1280×960; rgb fx 1485.054, fy 1485.620, cx 639.394, cy 479.353), the depth distortion (all zeros), the rgb distortion and the DE→RGB rotation and translation (orthonormal to 2.6e-8, translation −19.3226, 0.1099, −1.6649 mm) are all known. Findings and their limits are in `docs/protocol/RE_NOTES.md` (2026-11-20, 2026-11-21, 2026-11-22). **Offline reconstruction, which is not scanning:** the recorded frames have since been taken apart offline — `tools/pika_session.py` runs a controlled laser session and records it, `tools/pika_state.py` audits the illumination state off the recording rather than off what was requested, `tools/pika_replay.py` reads it back, `tools/pika_scene.py` traces the laser lines, and `tools/pika_depth.py` fits line position against measured distance and reconstructs a distance the fit never saw: on the bench, 4.52 mm worst per line on a target held out at 250 mm against a 10 mm tolerance fixed before the sweep, 100% of points inside it. That is a measurement of a fit, not a feature — the lateral scale has never been measured, so XYZ is provisional where the depth is right, and the window only opens such a recording as a labelled preview (`gui_python/README.md`). |
| Creality | Ferret/Ferret Pro/Raptor | vendor `2bc5` | Candidate | Vendor-wide detection is enabled; model VID/PIDs and protocol behavior require hardware captures. |
| Einstar / Shining3D | Einstar Rockit | `2207:2001` observed, `2207:001f` in vendor software | Candidate | Two contributors have reported it ([issue #2](https://github.com/BR1ZB3AR/All3DScan/issues/2), [issue #3](https://github.com/BR1ZB3AR/All3DScan/issues/3)). A live unit enumerated as `2207:2001` (macOS, pyusb), as a USB 3.2 composite: CDC-NCM networking, a vendor bulk pair and a HID command channel. EXStar Hub 1.1.3-10 filters on `2207:001f`. Both ids are in `devices.json`, so a Rockit is named rather than mistaken for a Revopoint (`2207` is Rockchip's vendor id, which both use). Nothing in either report is verified here — no Rockit has been attached — and none of its commands are wired up. It shares no transport with the POP4's UVC path. |
| Einstar / Shining3D | Other Einstar models | unknown | Candidate | No ids known. |

## Reporting another model

Use the hardware-support issue template and provide:

- exact model and firmware version;
- `lsusb` and `lsusb -v -d VID:PID` output;
- V4L2 device/format output;
- operating system and kernel version;
- whether RGB, infrared/depth, HID, or network interfaces appear;
- sanitized USB/network captures if available.

Never publish device credentials, serial numbers, proprietary binaries, or
vendor SDK files.
