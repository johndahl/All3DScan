# calibrations/

Calibrations this repo ships with, as opposed to the ones
`tools/pika_calibration.py` regenerates off the device (those land in the
gitignored `calibration/` directory and are machine-local).

## pika_per_camera_bench10.json

The Pika's validated per-camera line calibration: one rigid line fan per IR
camera (`cameras: IR_L, IR_R`, line-0 … line-6 each), fitted from the
`captures/bench10-walk` flat-target captures at 150/200/300/350 mm and
scored against held-out 250 mm captures. `status: validated`
(accept_fraction 0.9, max_error_mm 10.0), supported range 110–390 mm.

This is the calibration the live window defaults to
(`PikaScanWindow._discover_live_calibration`), because it is the most
validated fit in the repo: the older `captures/m4/depth_calibration.json`
is a single-view flat-target fit that is not tracked in git and was fitted
before the two-camera fan model. A calibration chosen by hand or by an
earlier connect always wins; this is only the fallback.

Keep it committed: it is the ground truth the live reconstruction and the
`pika_calibration_replay` Rust pins are checked against.