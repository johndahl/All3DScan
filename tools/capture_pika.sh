#!/bin/bash
# Capture USB traffic from the Creality Pika for protocol reverse-engineering.
# Run this while using CrealityScan on another machine (Windows/Mac) to
# understand the control sequences.
#
# Usage: sudo ./tools/capture_pika.sh <output_dir>
# Requires: sudo (for usbmon access)

set -e
OUTDIR="${1:-/tmp/pika_capture}"
mkdir -p "$OUTDIR"

echo "=== Creality Pika USB Capture ==="
echo "Device: 2bc5:0c0b"
echo "Output: $OUTDIR"
echo ""

# Save USB descriptors
lsusb -v -d 2bc5:0c0b > "$OUTDIR/descriptors.txt" 2>&1
echo "Saved USB descriptors -> $OUTDIR/descriptors.txt"

# Save V4L2 format info. The node numbers move every time the scanner
# re-enumerates, so find them from sysfs rather than assuming video2..video5.
PIKA_NODES=()
for d in /sys/class/video4linux/video*; do
    [ -f "$d/device/uevent" ] || continue
    grep -q 'PRODUCT=2bc5/c0b/' "$d/device/uevent" 2>/dev/null || continue
    PIKA_NODES+=("/dev/$(basename "$d")")
done

if [ ${#PIKA_NODES[@]} -eq 0 ]; then
    echo "No Creality Pika (2bc5:0c0b) video node found in /sys/class/video4linux."
    echo "Is it plugged in? Continuing with descriptors only."
fi

for dev in "${PIKA_NODES[@]}"; do
    sys="/sys/class/video4linux/$(basename "$dev")"
    iface=$(readlink -f "$sys/device" 2>/dev/null | sed 's/.*://')
    echo "  $dev  interface=$iface  index=$(cat "$sys/index" 2>/dev/null)  (0=capture, 1=metadata)"
    v4l2-ctl -d "$dev" --list-formats-ext >> "$OUTDIR/v4l2_formats.txt" 2>&1
    v4l2-ctl -d "$dev" --all >> "$OUTDIR/v4l2_all.txt" 2>&1
done
echo "Saved V4L2 info -> $OUTDIR/v4l2_formats.txt"

# Save HID info
for h in /sys/class/hidraw/hidraw*; do
    if grep -q "2BC5" "$h/device/uevent" 2>/dev/null; then
        echo "HID device: $h"
        cat "$h/device/uevent" > "$OUTDIR/hid_uevent.txt"
    fi
done

# Capture raw USB traffic (needs root for usbmon)
echo ""
echo "Starting USB capture (Ctrl+C to stop)..."
echo "While this runs, use CrealityScan on another machine to scan something."
echo ""

# Find the usbmon device for bus 002 (where the Pika is)
USBMON="/dev/usbmon2"
if [ -e "$USBMON" ]; then
    timeout 60 cat "$USBMON" > "$OUTDIR/usbmon.txt" 2>&1 || true
    echo "Saved USB traffic -> $OUTDIR/usbmon.txt"
else
    echo "usbmon not available. Load with: sudo modprobe usbmon"
    echo "Then re-run this script."
fi

# Read the UVC extension unit controls
echo ""
echo "The vendor control channel is a UVC Extension Unit on interface 0."
echo "It does NOT carry the Revopoint POP 4's plain selectors: the Pika is an"
echo "Orbbec module, and the XU payload is a framed Orbbec packet (magic 'MG'"
echo "on request, 'BR' on reply) wrapping a property id and value. See"
echo "tools/probe_pika_protocol.py, which speaks it, and"
echo "docs/protocol/RE_NOTES.md for what has been measured."
if [ ${#PIKA_NODES[@]} -gt 0 ]; then
    echo "Exposed controls on ${PIKA_NODES[0]}:"
    v4l2-ctl -d "${PIKA_NODES[0]}" --list-ctrls 2>&1 | tee "$OUTDIR/uvc_controls.txt"
fi

echo ""
echo "=== Capture complete. Files in: $OUTDIR ==="
