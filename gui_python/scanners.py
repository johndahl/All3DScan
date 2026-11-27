"""Which 3D scanners are plugged in, and what this app can do with each.

Driving a scanner live needs that model's USB protocol, which no vendor
publishes and which has to be recovered with the hardware in hand. Reading
what a scanner exported needs nothing of the sort. So a scanner this cannot
drive is still worth finding and naming: the window can say what it is, say
plainly that it cannot scan from it yet, and point at File -> Open scan,
which works for every scanner there is.

The USB ids come from resources/devices.json, the same list the Qt app
matches against, so a model added there is found here too.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from common import HERE

DEVICES_JSON = HERE.parent / "resources" / "devices.json"
SYSFS_USB = Path("/sys/bus/usb/devices")

#: The scanners this app can take a scan from, by USB id. Everything else
#: that is recognised is named and explained, not offered as a scanner.
#: A model only joins this list once scanning has been tested on it.
DRIVABLE = {
    ("2207", "110c"): "Revopoint POP 4",
}

#: Scanners this app can open and watch but cannot take a scan from, by USB
#: id, as (name, the key the device list uses for them). The Pika's depth
#: camera streams infrared images through the engine now; nothing turns its
#: laser lines into millimetres yet, so picking one shows the images and says
#: that is all there is. It is listed here rather than under its USB id so
#: that choosing it reaches the same code path "pop4" and "mock" do.
PREVIEWABLE = {
    ("2bc5", "0c0b"): ("Creality Pika", "pika"),
}


@dataclass(frozen=True)
class Scanner:
    """One scanner found on the bus."""

    vendor_id: str
    product_id: str
    vendor: str
    label: str
    model: str = ""

    @property
    def key(self) -> str:
        return f"{self.vendor_id}:{self.product_id}"

    @property
    def drivable(self) -> bool:
        return (self.vendor_id, self.product_id) in DRIVABLE

    @property
    def previewable(self) -> bool:
        """Whether the app can open this scanner's camera and watch it."""
        return (self.vendor_id, self.product_id) in PREVIEWABLE

    @property
    def item_key(self) -> str:
        """What the device list stores against this scanner's entry: its own
        key for a scanner that can only be named, the preview key for one
        whose camera the app can open."""
        if self.previewable:
            return PREVIEWABLE[(self.vendor_id, self.product_id)][1]
        return self.key

    @property
    def name(self) -> str:
        """What to call it in the scanner list."""
        if self.drivable:
            return f"{DRIVABLE[(self.vendor_id, self.product_id)]} (USB)"
        if self.previewable:
            # Says what picking it does, rather than only what it is: the
            # camera comes up, the scan does not.
            return f"{PREVIEWABLE[(self.vendor_id, self.product_id)][0]} (infrared preview)"
        # Name the model when devices.json knows it: "Creality Pika" reads far
        # better than "Creality 0c0b", and the id is still in why_not() for
        # anyone filing a hardware support issue.
        if self.model:
            return f"{self.model} — cannot scan yet"
        return f"{self.vendor} {self.product_id} — cannot scan yet"

    def why_not(self) -> str:
        """What can be done with a scanner this cannot drive."""
        who = f"{self.model} ({self.key})" if self.model else f"{self.vendor} {self.key}"
        if self.previewable:
            return (
                f"{who} is plugged in, and its infrared camera is openable: pick it "
                f"from this list to see the images its depth camera sends and drive "
                f"its projector.\n\n"
                f"What does not work yet: nothing turns those images into "
                f"millimetres, so there is no scan to take. The laser lines the "
                f"camera's own depth comes from are not decoded here.\n\n"
                f"What does work today: capture it with tools/pika_capture.py and "
                f"reconstruct a recorded capture with File → Open Pika capture, or "
                f"scan with the vendor's own software, export the result, and open "
                f"it here with File → Open scan."
            )
        return (
            f"{who} is plugged in, and All3DScan recognises it, but "
            f"nobody has worked out how to take a scan from this model on Linux yet — "
            f"that needs its USB protocol reverse-engineered with the scanner in hand.\n\n"
            f"What does work today: scan with the vendor's own software, export the "
            f"result, and open it here with File → Open scan. Cleaning, meshing, "
            f"fitting planes and cylinders and exporting STEP all work on it.\n\n"
            f"If you would like to help get this model scanning natively, the hardware "
            f"support issue template asks for the captures it would take."
        )


def known_devices(path: Path | None = None) -> list[dict]:
    """The scanner ids the project knows, from resources/devices.json.

    A broken or missing file leaves the app working with no list rather than
    failing to start: it only costs the naming of other scanners.
    """
    try:
        listed = json.loads((path or DEVICES_JSON).read_text())["devices"]
    except (OSError, ValueError, KeyError):
        return []
    return [entry for entry in listed if entry.get("enabled", True)]


def usb_devices(sysfs: Path | None = None) -> list[tuple[str, str]]:
    """Every USB device's (vendor id, product id), lower case, from sysfs."""
    found = []
    try:
        entries = sorted((sysfs or SYSFS_USB).iterdir())
    except OSError:
        return found
    for device in entries:
        try:
            vendor = (device / "idVendor").read_text().strip().lower()
            product = (device / "idProduct").read_text().strip().lower()
        except OSError:
            continue  # a hub, an interface, or one that went away as we looked
        if vendor and product:
            found.append((vendor, product))
    return found


def plugged_in(sysfs: Path | None = None, devices: Path | None = None) -> list[Scanner]:
    """The scanners on the bus, the ones this can drive first.

    A device matches an entry when the vendor agrees and either the product
    agrees or the entry covers the whole vendor, which is how devices.json
    says "any model from these people". An entry naming the exact product
    beats a vendor-wide one wherever the two sit in the file: vendor 2207 is
    Rockchip's, and both Revopoint and Einstar scanners use it.
    """
    known = known_devices(devices)
    found: dict[tuple[str, str], Scanner] = {}
    for vendor_id, product_id in set(usb_devices(sysfs)):
        exact = whole_vendor = None
        for entry in known:
            if str(entry.get("vendorId", "")).lower() != vendor_id:
                continue
            product = str(entry.get("productId", "*")).lower()
            if product == product_id:
                exact = exact or entry
            elif product in ("*", ""):
                whole_vendor = whole_vendor or entry
        entry = exact or whole_vendor
        if entry is not None:
            found[(vendor_id, product_id)] = Scanner(vendor_id, product_id,
                                                     entry.get("vendor", "Unknown"),
                                                     entry.get("label", ""),
                                                     entry.get("model", ""))
    return sorted(found.values(), key=lambda s: (not s.drivable, s.vendor, s.product_id))
