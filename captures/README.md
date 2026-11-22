# Captures

Raw USB sessions from the bench, kept here so the analysis in
[`docs/protocol/RE_NOTES.md`](../docs/protocol/RE_NOTES.md) stays reproducible.

**These files are not in git.** `.gitignore` line 6 is `*.pcapng`, which matches
anywhere in the tree, so a capture dropped here is ignored by default and cannot
be committed by accident. They are also large. If the machine goes away, the
captures go with it — the small fixtures under `tests/fixtures/pika/` exist so
that the specific claims in the notes can still be tested without them.

The same rule covers the recordings this repo's own tools write here.
`pika_capture.py --out` and `pika_session.py --out` produce a directory of
`frames.raw` plus `manifest.json`, which is not a `.pcapng` and so was not
covered by that line; `captures/*/` is what keeps them out. Only this README is
in git.

## Recordings of the unit, not of the bus

`m2-acceptance/` holds what milestone 2's bench run left behind — `frames.raw`
of the infrared function plus a manifest naming the negotiated format, the
function's interface and role, and the exposure the run ran at. These are read
back by `tools/pika_replay.py`, which is the point of them: the milestone 2
session tool's output has to be workable offline by milestone 3's decoder.

```sh
python3 tools/pika_replay.py captures/m2-acceptance/warm-1
```

About 29 MB each. What the run said, and what the replay made of it, is written
up under "Milestone 2 acceptance" in `progress.md`, which is the durable record;
these directories are the evidence behind it and are expected to be regenerated
rather than kept.

## What is here

| File | Bytes | SHA-256 |
| --- | --- | --- |
| `pika-laser-startup.pcapng` | 1,046,560,840 | `046cd519746803ad0787b71af297564ceb4ed0757271cadb73eb95355ee4f279` |
| `pika-speckle-startup.pcapng` | 882,550,008 | `16dda01d1e3de9c32c0d484ea35be4698eb23b9a0094fa8aa63b41f269c58a36` |

Both are 120 s sessions of the same unit — Creality Pika `2bc5:0c0b`, bus 2
device 9 — captured 2026-11-21 with `usbmon` and Wireshark, the method recorded
in `docs/protocol/RE_NOTES.md`. One session is the vendor app selecting
"Laser Lines Scan", the other selecting "Speckle Scan"; the difference between
them is what most of the laser-mode findings rest on.

Check them with `sha256sum captures/*.pcapng` before trusting any analysis run
against them.

## Reading them

```sh
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --summary
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --descriptors
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --protocol
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --timeline
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --streams
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --compare captures/pika-speckle-startup.pcapng
```

## Cutting a fixture out of them

`tools/re_probe/pika_fixture_extract.py` carves a small, still-valid pcapng out
of one of these captures — whole control URBs, selected by time window or by the
HP opcode and property they carry — and writes a manifest of what the result is
evidence for. Those fixtures are small enough to commit and are what
`tests/test_python_tools.py` reads, so the notes' claims survive the loss of this
directory.

```sh
python3 tools/re_probe/pika_fixture_extract.py captures/pika-laser-startup.pcapng --set
```
