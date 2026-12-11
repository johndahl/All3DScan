"""The side panels and the viewport of the main window."""

import math
import os
from dataclasses import dataclass, field
from enum import Enum

import numpy as np
from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

import rea_engine as rea
from presets import ACCURACY, OBJECT_TYPES, TRACKING, Preset, find_preset, load_presets
from viewport3d import SCAN_BLUE, SCAN_GREEN, PointCloudView
from widgets import ArPreview, DistanceGauge, VideoPreview


def section_title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


# A bench diagnostic, not a feature: the left panel was reported flickering
# in fullscreen once the Pika is connected, and the offscreen platform cannot
# reproduce a compositor. ALL3DSCAN_MESSAGES=0 stops the message labels being
# written while the feeds keep going, which is how the culprit gets named on
# the machine that shows it. See the progress ledger.
_MESSAGES_UPDATES = os.environ.get("ALL3DSCAN_MESSAGES", "1") != "0"


def hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("hint")
    label.setWordWrap(True)
    return label


def hint_box(text: str, lines: int) -> tuple[QScrollArea, QLabel]:
    """A hint inside a fixed-height box: the message's length must never move
    the panel.

    A word-wrapped QLabel's size hint grows with its text, and in a form that
    re-sizes the whole column on every message - reported on the bench as the
    left panel's text box resizing over and over while messages arrive. The
    box is the size it is; a message longer than the box scrolls inside it
    instead of stretching the panel, and a shorter one leaves the box empty
    rather than collapsing it."""
    label = hint(text)
    box = QScrollArea()
    box.setWidget(label)
    box.setWidgetResizable(True)
    box.setFrameShape(QFrame.Shape.NoFrame)
    box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    box.setFixedHeight(lines * label.fontMetrics().lineSpacing() + 8)
    return box, label


def toggle(text: str, checked: bool = False) -> QPushButton:
    button = QPushButton(text)
    button.setCheckable(True)
    button.setChecked(checked)
    return button


def slider(minimum: int, maximum: int, value: int, describe) -> tuple[QSlider, QHBoxLayout]:
    """A horizontal slider with a readout that describe() fills in."""
    control = QSlider(Qt.Orientation.Horizontal)
    control.setRange(minimum, maximum)
    readout = QLabel()
    readout.setMinimumWidth(48)
    control.valueChanged.connect(lambda v: readout.setText(describe(v)))
    control.setValue(value)
    readout.setText(describe(value))
    row = QHBoxLayout()
    row.addWidget(control)
    row.addWidget(readout)
    return control, row


class ScanState(Enum):
    IDLE = "Ready"
    SCANNING = "Scanning"
    PAUSED = "Paused"


#: The Pika's infrared exposure, as the unit reports it: 10..3000 in steps of
#: 10, held at 1000 until something asks otherwise. This is not the POP 4's
#: depth exposure, which is a different quantity on a different scanner, so it
#: gets its own control rather than sharing that slider's range.
#: (engine_rust/src/pika.rs: PROP_EXPOSURE, EXPOSURE_DEFAULT.)
PIKA_EXPOSURE_MIN = 10
PIKA_EXPOSURE_MAX = 3000
PIKA_EXPOSURE_DEFAULT = 1000

#: The device list's permanent entries, which `show_other_scanners` leaves
#: alone. Everything else it lists came off the USB bus and goes away with it
#: — "pika" among them, since the Pika is offered for infrared preview rather
#: than scanned with, and is only worth offering while it is plugged in.
OWN_DEVICES = ("pop4", "mock")


def pika_illumination_note(state: dict) -> str:
    """One line on what the unit's emitters are doing, as it answered: which
    gates are lit, what the exposure settled at, and what it refused.

    A gate that refused is the difference between a lit projector and a preset
    that did nothing, so it is said first and named: the property numbers are
    what the hardware issues ask for."""
    parts: list[str] = []
    gates = list(state.get("lit_gates", ()))
    if gates:
        parts.append("lit: gate " + ", ".join(str(gate) for gate in gates))
    elif state.get("read_back"):
        parts.append("nothing is lit")
    exposure = state.get("exposure")
    if exposure is not None:
        parts.append(f"IR exposure {exposure}")
    refused = list(state.get("refusals", ()))
    if refused:
        parts.append("refused: " + ", ".join(
            f"{gate} ({reason})" for gate, reason in refused))
    held = list(state.get("unrestored", ()))
    if held:
        parts.append("left off target: " + ", ".join(
            f"{property_}={value}, wanted {wanted}"
            for property_, value, wanted in held))
    return "; ".join(parts).capitalize() if parts else "The projector has not been read back yet."


def pika_alternation_note(state: dict) -> str:
    """Whether the two buffers of a frame period differ at all, which is what
    makes the difference image mean anything.

    The Pika sends two buffers per period. When they come back at the same level
    the period says nothing beyond itself and the difference is sensor noise —
    showing it as a pattern would be a lie. What is said is that they differ, how
    far apart they were stamped, and whether the driver's own numbering says
    anything is missing between them.

    The last of those matters because timestamps alone cannot see a buffer
    dropped between two that arrived close together, and a period made that way
    is not one period.

    Which of the two buffers is which is only claimed when the device itself has
    said so: it numbers each buffer and reports the exposure it used for it, and
    a period is labelled only when both of its buffers were matched to their own
    records. Otherwise the note says the identity is not known, because a guess
    read out as a fact is how a decoder ends up subtracting the wrong half."""
    if not state.get("captured"):
        return ""
    gap = state.get("gap_us", 0) / 1000.0
    if state.get("levels_differ"):
        note = (f"The two buffers of each period arrive {gap:.1f} ms apart at "
                f"different levels: the difference image is something the "
                f"scanner did.")
    else:
        note = (f"The two buffers of each period come back at the same level "
                f"({gap:.1f} ms apart), so the difference image is noise. A "
                f"scene too flat or too far to catch the light looks the same "
                f"from here.")
    missing = int(state.get("missing_buffers", 0) or 0)
    if missing:
        note += (f" {missing} buffer{'s' if missing != 1 else ''} the driver's "
                 f"own numbering says are missing between them, so these two "
                 f"are not neighbours in the stream.")
    gaps = int(state.get("sequence_gaps", 0) or 0)
    if gaps:
        note += f" {gaps} buffer{'s' if gaps != 1 else ''} missing from the stream since opening."
    errored = int(state.get("errored_buffers", 0) or 0)
    if errored:
        note += f" {errored} refused as damaged since opening."
    dropped = int(state.get("dropped_buffers", 0) or 0)
    if dropped:
        note += f" {dropped} could not be paired since opening."
    threshold = int(state.get("pair_threshold_us", 0) or 0)
    if threshold:
        note += f" Pairing splits buffers more than {threshold / 1000.0:.1f} ms apart."
    if state.get("slots_validated"):
        first, second = state.get("slots") or (0, 0)
        naming = ("camera tag" if state.get("camera_tags") else "exposure")
        note += (f" The device says which is which: the first buffer is "
                 f"{naming} {first}, the second {naming} {second}.")
        shown = state.get("displayed_slots")
        if shown and tuple(shown) != (first, second):
            # The panes are not in the order that sentence describes, and a
            # reader comparing the two needs to be told which one the panes
            # follow. They follow the device's numbers, which is the part that
            # does not wander; the order above is the part that does.
            note += (f" The panes follow those numbers rather than the order "
                     f"they arrived in: the top one holds {naming} {shown[0]} "
                     f"and the bottom {naming} {shown[1]}.")
    elif state.get("levels_differ"):
        # The feed is being read as a pattern, so the order of the two halves
        # matters, and saying so is the honest half of the note.
        reason = str(state.get("metadata_error") or "").strip()
        note += (" Which of the two is which the device has not said"
                 + (f" ({reason})" if reason else "") + ".")
    return note


def debounced(control: QSlider, emit, ms: int = 250) -> QTimer:
    """Calls emit(value) once a slider settles: on release after a drag, and
    a moment after a change by keyboard or by the program. Stopping the
    timer it returns drops a change still waiting."""
    timer = QTimer(control)
    timer.setSingleShot(True)
    timer.setInterval(ms)
    timer.timeout.connect(lambda: emit(control.value()))
    control.valueChanged.connect(lambda _value: control.isSliderDown() or timer.start())
    control.sliderReleased.connect(timer.start)
    return timer


class CameraPanel(QWidget):
    """Left, while scanning: the camera parameters over the live feeds."""

    light_toggled = pyqtSignal(str, bool)  # "projector" or "fill light", on
    light_level_changed = pyqtSignal(str, int)  # the light, 0..255
    exposure_changed = pyqtSignal(int)  # microseconds
    auto_exposure_requested = pyqtSignal()
    ar_toggled = pyqtSignal(bool)  # draw the scan over the colour camera
    pika_preset_changed = pyqtSignal(str)  # an illumination preset to drive
    pika_dark_requested = pyqtSignal()  # put the emitters out
    pika_exposure_changed = pyqtSignal(int)  # the infrared exposure, 10..3000
    pika_calibration_requested = pyqtSignal()  # choose a depth calibration to reconstruct with
    pika_live_toggled = pyqtSignal(bool)  # reconstruct the arriving periods into a cloud
    pika_live_stereo_toggled = pyqtSignal(bool)  # ...as line-stereo across the two cameras instead

    def __init__(self) -> None:
        super().__init__()
        # The range the POP 4 backend accepts (src/protocol/RevopointPop4Protocol.cpp).
        self.exposure, exposure_row = slider(500, 6000, 3000, lambda us: f"{us / 1000:.1f} ms")
        self.exposure.setSingleStep(100)
        self.exposure.setPageStep(500)
        self.auto_exposure = QPushButton("Auto")
        self.auto_exposure.setToolTip(
            "Try a few exposures and keep the one that sees the most of the object.\n"
            "Takes about ten seconds, during which the scanner is busy.")
        self.auto_exposure.clicked.connect(self.auto_exposure_requested)
        exposure_row.insertWidget(0, self.auto_exposure)
        self._syncing = False  # while showing the scanner's settings, send nothing
        self._pika = False  # neither scanner's controls are up until one is chosen
        self._settling = [debounced(
            self.exposure, lambda us: self._syncing or self.exposure_changed.emit(us))]
        self.exposure_box = QWidget()
        form = QFormLayout(self.exposure_box)
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow("Depth exposure", exposure_row)

        # The POP 4's own lights, as the legacy Scanner Controls panel drives
        # them (docs/protocol/RE_NOTES.md, 2026-10-14). Its alignment light is
        # left out, as there: unlike these, it was never confirmed on the
        # scanner. The blue laser is a scan mode, on the right.
        self.lights = QWidget()
        form = QFormLayout(self.lights)
        form.setContentsMargins(0, 0, 0, 0)
        self.projector_button = toggle("Pattern projector", checked=True)
        self.projector_button.setToolTip(
            "The infrared projector that patterns the depth camera's view. Depth comes from\n"
            "a second speckle emitter that stays on, so switching this does not change it.")
        self.fill_light_button = toggle("Flash light")
        self.fill_light_button.setToolTip(
            "The scanner's white lights, for the colour camera.\n"
            "They flash while a scan runs rather than staying on.")
        self.fill_light_level, fill_row = slider(0, 255, 255, str)
        form.addRow(self.projector_button)
        form.addRow(self.fill_light_button)
        form.addRow("Flash level", fill_row)
        self.projector_button.toggled.connect(
            lambda on: self._syncing or self.light_toggled.emit("projector", on))
        self.fill_light_button.toggled.connect(
            lambda on: self._syncing or self.light_toggled.emit("fill light", on))
        self._settling.append(debounced(
            self.fill_light_level,
            lambda level: self.light_level_changed.emit("fill light", level)))
        self.pop4_hint = hint("Exposure and lights need a connected POP 4.")

        # The Pika's projector, as the engine drives it. Its exposure is a
        # different quantity from the POP 4's: the infrared integration time
        # the unit itself reports, 10..3000 in steps of 10, held at 1000 until
        # something asks otherwise (engine_rust/src/pika.rs, PROP_EXPOSURE).
        self.pika_box = QWidget()
        form = QFormLayout(self.pika_box)
        form.setContentsMargins(0, 0, 0, 0)
        self.pika_preset = QComboBox()
        self.pika_preset.setToolTip(
            "Which emitters to drive, and how.\n"
            "\"speckle-lit\" is the combination measured on the bench to give the "
            "alternation in level the depth camera's two buffers per period "
            "show; a unit may refuse "
            "one of the gates it asks for, and says so below.")
        self.pika_preset.activated.connect(
            lambda _index: self._syncing or self._ask_pika_preset())
        self.pika_dark = QPushButton("Put the light out")
        self.pika_dark.setToolTip("Gates to 0, then the modifiers and the exposure back "
                                  "to what this session found them at.")
        self.pika_dark.clicked.connect(self.pika_dark_requested)
        self.pika_difference = QPushButton("Show the difference")
        self.pika_difference.setCheckable(True)
        self.pika_difference.setToolTip(
            "The second feed is the newest frame period's second buffer minus "
            "its first, in the order the driver gave them up. What the two "
            "buffers are has not been measured, so the sign is part of the "
            "answer. It is only worth looking at when the two buffers really "
            "differ, which the line below says.")
        self.pika_exposure, pika_exposure_row = slider(
            PIKA_EXPOSURE_MIN, PIKA_EXPOSURE_MAX, PIKA_EXPOSURE_DEFAULT, str)
        self.pika_exposure.setSingleStep(10)
        self.pika_exposure.setPageStep(100)
        self._settling.append(debounced(
            self.pika_exposure,
            lambda value: self._syncing or self.pika_exposure_changed.emit(value)))
        self.pika_status_box, self.pika_status = hint_box(
            "The projector has not been read back yet.", 3)
        self.pika_alternation_box, self.pika_alternation = hint_box("", 3)
        # Live 3D: reconstruct the arriving frame periods through a calibration,
        # the same tracing and calibration the offline preview runs. It is
        # experimental and provisional — the lateral scale is unverified — so it
        # is offered only while a Pika is open and a calibration is chosen.
        self.pika_calibration = QPushButton("Load calibration…")
        self.pika_calibration.setToolTip(
            "Choose the depth_calibration.json to reconstruct live frames with.\n"
            "One kept beside the captures is offered automatically when a Pika opens.")
        self.pika_calibration.clicked.connect(self.pika_calibration_requested)
        self.pika_tape = QLineEdit()
        self.pika_tape.setPlaceholderText("blank = no tape reading")
        self.pika_tape.setClearButtonEnabled(True)
        self.pika_tape.setToolTip(
            "The operator's tape: distance from the scanner to the nearest point "
            "of the target, typed as read.\n"
            "It separates a wrapped ball from its own alias and measures the "
            "per-point error of the live cloud; it is never derived from the "
            "reconstruction (BENCH-02). Blank leaves the live walk on residual "
            "alone.")
        self.pika_live = QPushButton("Reconstruct live 3D")
        self.pika_live.setCheckable(True)
        self.pika_live.setEnabled(False)
        self.pika_live.setToolTip(
            "Reconstruct the frame periods as they arrive, through the calibration, into a "
            "3D cloud.\nExperimental: the metric scale is unverified, and only periods whose "
            "lit and ambient halves are known are used.\nTurning it off keeps the last cloud "
            "as an ordinary model.")
        self.pika_live.toggled.connect(self.pika_live_toggled)
        self.pika_live_stereo = QPushButton("Live line-stereo")
        self.pika_live_stereo.setCheckable(True)
        self.pika_live_stereo.setEnabled(False)
        self.pika_live_stereo.setToolTip(
            "Reconstruct the live stream as line-stereo instead: the two IR cameras' "
            "exposure-slot views are averaged and matched across the rig baseline, "
            "with no fan calibration.\nExperimental: the metric scale is unverified, "
            "and only periods the device labelled with two different exposure slots "
            "are used.\nTakes effect on the next reconstruction; the fan path is "
            "untouched while it is off.")
        self.pika_live_stereo.toggled.connect(self.pika_live_stereo_toggled)
        self.pika_floor_spin = QSpinBox()
        self.pika_floor_spin.setRange(0, 255)
        self.pika_floor_spin.setSingleStep(5)
        self.pika_floor_spin.setSpecialValueText("Auto")
        self.pika_floor_spin.setValue(0)
        self.pika_floor_spin.setToolTip(
            "The ridge-strength floor handed to the line matcher, in grey "
            "levels.\n0 = Auto: the scene picks its own floor from a small "
            "ladder around its 99th percentile and the matcher's own "
            "coverage decides - measured 2026-12-09, a constant floor is "
            "wrong on every scene tested (the dark-box bench wants 30, "
            "brighter scenes ~50).\nSet a number to pin one: 60 suits "
            "bright, well-reflecting scenes; weak-return scenes (painted "
            "metal, dark targets) need it lower - measured 2026-12-08, "
            "floor 40 rebuilt a refused box scene at its own depth. Below "
            "~15 noise tracks collapse coverage.")
        self.pika_dedup_spin = QSpinBox()
        self.pika_dedup_spin.setRange(0, 40)
        self.pika_dedup_spin.setSingleStep(1)
        self.pika_dedup_spin.setValue(10)
        self.pika_dedup_spin.setToolTip(
            "Two traced lines closer than this, in pixels, count as one fan "
            "line traced twice, and the matcher keeps the longer trace. A "
            "DOE line split into nearby ridges can otherwise match the wrong "
            "neighbour and flip the scan between depth layers; raising this "
            "merges more aggressively. 0 disables merging.")
        self.pika_live_status_box, self.pika_live_status = hint_box("", 4)
        form.addRow("Projector", self.pika_preset)
        form.addRow(self.pika_dark)
        form.addRow(self.pika_difference)
        form.addRow("IR exposure", pika_exposure_row)
        form.addRow(self.pika_status_box)
        form.addRow(self.pika_alternation_box)
        form.addRow(self.pika_calibration)
        form.addRow("Tape (mm)", self.pika_tape)
        form.addRow(self.pika_live)
        form.addRow(self.pika_live_stereo)
        form.addRow("Stereo floor", self.pika_floor_spin)
        form.addRow("Track dedup (px)", self.pika_dedup_spin)
        form.addRow(self.pika_live_status_box)

        self.depth_view = VideoPreview("Depth camera")
        self.rgb_view = ArPreview("RGB camera")
        # The Pika's own colour camera - the node the vendor calls "RG" - which
        # the two depth panes do not show: what the scanner sees in colour,
        # beside the infrared buffers it reconstructs from. Hidden until the
        # Pika's colour node actually delivers a frame, so a unit whose RG node
        # is held elsewhere has no empty pane to miss.
        self.pika_color_view = VideoPreview("Colour camera (Pika)")
        # Drawing the scan over the colour view: it lands on the object it
        # was measured from, so where the two disagree the scan is wrong.
        self.ar_button = QPushButton("Show the scan on the camera")
        self.ar_button.setCheckable(True)
        self.ar_button.setObjectName("arToggle")
        self.ar_button.setToolTip(
            "Draws the scan's points over the colour camera, through the scanner's own "
            "calibration. Where the overlay sits off the object, the scan is off too.")
        self.ar_button.toggled.connect(self.rgb_view.set_showing)
        self.ar_button.toggled.connect(self.ar_toggled)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(section_title("Camera parameters"))
        layout.addWidget(self.exposure_box)
        layout.addWidget(self.lights)
        layout.addWidget(self.pop4_hint)
        layout.addWidget(self.pika_box)
        layout.addWidget(self.depth_view, 1)
        layout.addWidget(self.rgb_view, 1)
        layout.addWidget(self.pika_color_view, 1)
        layout.addWidget(self.ar_button)
        self.pika_color_view.hide()
        self.set_pop4(False)

    def set_pop4(self, pop4: bool) -> None:
        # The mock sensor has no exposure or lights; the POP 4 has both.
        self._pop4 = pop4
        self.exposure_box.setEnabled(pop4)
        self.lights.setEnabled(pop4)
        # The overlay needs the scanner's own calibration, which comes with
        # the scanner.
        self.ar_button.setEnabled(pop4)
        if not pop4:
            self.ar_button.setChecked(False)
        self._show_scanner_controls()

    def set_pika(self, pika: bool, presets: tuple = ()) -> None:
        """Offers the Pika's projector controls, in place of the POP 4's.

        None of these is a scan setting. The Pika has no laser decoder yet, so
        what driving its emitters changes is what the infrared camera sees;
        there is nothing here that makes a scan possible."""
        self._pika = pika
        # Stereo needs no calibration, so its toggle rides with the device
        # being open, not with a calibration being loaded.
        self.pika_live_stereo.setEnabled(pika)
        self.pika_floor_spin.setEnabled(pika)
        self.pika_dedup_spin.setEnabled(pika)
        if presets:
            self._refill_pika_presets(presets)
        self._show_scanner_controls()

    def _refill_pika_presets(self, presets) -> None:
        """Lists the presets the engine offers, keeping the chosen one."""
        listed = [self.pika_preset.itemData(i)
                  for i in range(self.pika_preset.count())]
        if listed == list(presets):
            return
        chosen = self.pika_preset.currentData()
        was = self._syncing
        self._syncing = True
        self.pika_preset.clear()
        for name in presets:
            self.pika_preset.addItem(name, name)
        self.pika_preset.setCurrentIndex(max(self.pika_preset.findData(chosen), 0))
        self._syncing = was

    def _show_scanner_controls(self) -> None:
        """One scanner's controls at a time: the POP 4's lights and exposure,
        or the Pika's projector. The hint is for a scanner with neither."""
        self.pop4_hint.setVisible(not self._pop4 and not self._pika)
        self.pika_box.setVisible(self._pika)

    def _ask_pika_preset(self) -> None:
        self.pika_preset_changed.emit(self.pika_preset.currentData() or "off")

    def show_pika(self, state: dict) -> None:
        """Shows what the unit's illumination is now: the preset it is at, the
        exposure it took, what is lit, and what it refused. Sends nothing."""
        was = self._syncing
        self._syncing = True
        self._refill_pika_presets(state.get("presets", ()))
        index = self.pika_preset.findData(state.get("preset", "off"))
        if index >= 0:
            self.pika_preset.setCurrentIndex(index)
        # None means nothing has been asked of the unit, which is not the same
        # as an exposure of 0: leave whatever the slider is at in that case.
        exposure = state.get("exposure")
        if exposure is not None:
            self.pika_exposure.setValue(int(exposure))
        for timer in self._settling:
            timer.stop()
        self.pika_status.setText(pika_illumination_note(state))
        self.pika_alternation.setText(pika_alternation_note(state))
        self._syncing = was

    def show_pika_alternation(self, state: dict) -> None:
        """Says whether the newest frame period's two halves really sit at
        different levels, which is what makes the pattern feed a pattern rather
        than the sensor's own noise. Sends nothing to the scanner.

        The text is only set when it changed: a label repainted with the words
        already on it is a repaint the compositor has to recomposite for
        nothing, and this line is written ten times a second."""
        if not _MESSAGES_UPDATES:
            return
        note = pika_alternation_note(state)
        if self.pika_alternation.text() != note:
            self.pika_alternation.setText(note)

    def clear_pika(self) -> None:
        """The Pika is not in use: its readouts go back to waiting. The preset
        list stays, being the engine's rather than the unit's. Live 3D goes off
        with it — there is no stream to reconstruct — without the toggle's
        signal firing, so the app keeps the last cloud itself if it wants to."""
        self.pika_status.setText("The projector has not been read back yet.")
        self.pika_alternation.setText("")
        was = self.pika_live.blockSignals(True)
        self.pika_live.setChecked(False)
        self.pika_live.blockSignals(was)
        self.pika_live.setEnabled(False)
        self.pika_live_status.setText("")
        # The stereo toggle goes down with it, signal-blocked like the fan
        # one: the app resets its own flag in _clear_pika.
        was = self.pika_live_stereo.blockSignals(True)
        self.pika_live_stereo.setChecked(False)
        self.pika_live_stereo.blockSignals(was)
        self.pika_live_stereo.setEnabled(False)
        self.pika_floor_spin.setEnabled(False)
        self.pika_dedup_spin.setEnabled(False)

    def set_pika_calibration(self, path: str | None, status: str = "") -> None:
        """Shows which calibration live 3D would reconstruct with, and lets the
        toggle be used once there is one. Sends nothing to the scanner."""
        if path:
            name = path.rsplit("/", 1)[-1]
            self.pika_calibration.setText("Change calibration…")
            self.pika_live.setEnabled(self._pika)
            if not self.pika_live_status.text():
                self.pika_live_status.setText(
                    f"Calibration {name}" + (f" ({status})" if status else ""))
        else:
            self.pika_calibration.setText("Load calibration…")
            self.pika_live.setEnabled(False)
            was = self.pika_live.blockSignals(True)
            self.pika_live.setChecked(False)
            self.pika_live.blockSignals(was)
            self.pika_live_status.setText("No calibration loaded — live 3D is off.")

    def pika_tape_mm(self):
        """The tape reading in the field right now, or None when it is blank
        or not a reading a tape could have said. Read at emit time, so an edit
        between two live jobs is the one the next job runs with.

        The one rule for what counts as a reading lives in
        `pika_scene.tape_reading_from`, shared with every other typed tape
        input; the import is lazy and a window without the offline tools
        treats the field as blank rather than crashing at startup."""
        try:
            from pika_scene import tape_reading_from
        except ImportError:
            return None
        return tape_reading_from(self.pika_tape.text())

    def pika_stereo_floor(self) -> float:
        """The signal floor the stereo knob holds right now, in grey levels;
        0 means Auto (the scene picks its own, see pika_floor). Read at emit
        time, like the tape: an edit between two live jobs is the one the
        next job runs with, and the log says which floor each ran with."""
        return float(self.pika_floor_spin.value())

    def pika_track_dedup(self) -> float:
        """The trace-dedup distance the knob holds right now, in pixels.
        Read at emit time, like the floor: an edit between two live jobs is
        the one the next job runs with."""
        return float(self.pika_dedup_spin.value())

    def show_pika_live(self, text: str) -> None:
        """Says how the live reconstruction is going: how many periods it has,
        how many points came back, or why nothing did. Sends nothing.

        The text is only set when it changed, for the same reason as the
        alternation line above: the left panel should repaint when the message
        changes, not when the same message is said again."""
        if not _MESSAGES_UPDATES:
            return
        if self.pika_live_status.text() != text:
            self.pika_live_status.setText(text)

    def show_pika_feeds(self, left, right) -> None:
        """The two buffers of what the depth camera is sending, in the order
        they are being shown, which the app decides: on this unit the two
        buffers are the two 3D cameras of a stereo pair, and the app puts the
        left window's camera in the top pane and the right window's below;
        for a stream it cannot label that way, it is the darker one when the
        run says which is which, and either the brighter one or brighter minus
        darker."""
        self.depth_view.show_image(left)
        self.rgb_view.show_image(right)

    def show_pika_color(self, image) -> None:
        """The Pika's colour camera's newest frame. The pane shows on the first
        frame: a Pika whose colour node never came up has no pane to miss, and
        one that did says so by having a picture in it."""
        self.pika_color_view.show()
        self.pika_color_view.show_image(image)

    def hide_pika_color(self) -> None:
        """The Pika is not in use: its colour pane goes away with the rest of
        its readouts."""
        self.pika_color_view.hide()
        self.pika_color_view.clear()

    def set_pika_feed_titles(self, difference: bool, ordering: str = "",
                             slots: tuple[int, int] | None = None) -> None:
        """Names the two feeds for what they hold, which is not what they hold
        for the POP 4.

        They are not called lit and unlit: which of the two is which has not
        been measured, and a title that says so is a claim the window cannot
        support.

        Four things the window may actually know, in the order it prefers to
        say them:

        "cameras" — this period's two exposure slots differ, which is the
        Pika's two IR cameras rather than a lit and an unlit half of one: the
        lower slot is the left camera (the BENCH-08 cover test darkened every
        bit0 buffer over the left lens), so it takes the top pane and the upper
        slot's camera sits below. The slot number is printed because the mapping
        of the two bits onto the manual's IR_L and IR_R stores is not yet a
        recorded fact.

        "level" — the run has pooled enough of the device's own level readings
        onto its own exposure numbers to say which of them carries the light.
        Darker and brighter are then facts about the buffers on screen, and
        naming them keeps the panes from trading places when the projector
        alternates between periods.

        "slot" — the device labelled this period with the exposure it used for
        each buffer but the light has not settled onto one of them. The panes
        still follow those numbers, so they do not trade places, and they are
        named by them: the device's own words, and no claim about the scene.

        "" — nothing says which is which, so the panes are in arrival order and
        are called buffer 1 and buffer 2, which is all the window can support.
        """
        if ordering == "cameras" and slots is not None:
            left, right = slots
            self.depth_view.set_title(f"Left camera (tag {left})")
            self.rgb_view.set_title(
                "Right camera minus left camera" if difference
                else f"Right camera (tag {right})")
        elif ordering == "level":
            self.depth_view.set_title("Depth camera (darker buffer)")
            self.rgb_view.set_title("Brighter minus darker" if difference
                                    else "Depth camera (brighter buffer)")
        elif ordering == "slot" and slots is not None:
            left, right = slots
            self.depth_view.set_title(f"Depth camera (exposure {left})")
            self.rgb_view.set_title(
                f"Exposure {right} minus exposure {left}" if difference
                else f"Depth camera (exposure {right})")
        else:
            self.depth_view.set_title("Depth camera (buffer 1)")
            self.rgb_view.set_title("Buffer 2 minus buffer 1" if difference
                                    else "Depth camera (buffer 2)")

    def set_pop4_feed_titles(self) -> None:
        self.depth_view.set_title("Depth camera")
        self.rgb_view.set_title("RGB camera")

    def show_controls(self, lights: dict[str, tuple[bool, int]], exposure_us: int) -> None:
        """Shows the scanner's own settings, without sending them back to it."""
        self._syncing = True
        self.projector_button.setChecked(lights["projector"][0])
        self.fill_light_button.setChecked(lights["fill light"][0])
        self.fill_light_level.setValue(lights["fill light"][1])
        self.show_exposure(exposure_us)
        self._syncing = False

    def show_exposure(self, exposure_us: int) -> None:
        """Shows an exposure the scanner already has, without sending it back."""
        was = self._syncing
        self._syncing = True
        self.exposure.setValue(exposure_us)
        for timer in self._settling:
            timer.stop()
        self._syncing = was

    def clear_feeds(self) -> None:
        self.depth_view.clear()
        self.rgb_view.clear()
        self.pika_color_view.hide()
        self.pika_color_view.clear()


@dataclass(eq=False)
class ScanModel:
    """A completed scan: its properties, its point cloud (none if no frame
    came) and the primitives fitted to that cloud."""

    name: str
    properties: dict[str, str]
    points: np.ndarray | None = None
    colors: np.ndarray | None = None
    normals: np.ndarray | None = None
    # The surface built from the scan's depth views, once it has been.
    surface: tuple | None = None
    # The depth camera's fx, fy, cx, cy, which the surface is built with.
    intrinsics: tuple = ()
    # The cloud as it was before isolation, so it can be put back. None
    # while the model is whole.
    whole: tuple | None = None
    # The cloud as it was before it was thinned, so simplifying can be put
    # back the same way. None while the model is at full density.
    unthinned: tuple | None = None
    # A recorded Pika capture's own pictures, in the order ModelPanel shows
    # its feeds: the difference image, then the traced lines over it. Either
    # may be None when the capture's frames could not be read. Empty for a
    # scan taken here, which has live feeds instead.
    preview: tuple = ()
    # What the viewport says over this model while it is on screen. Empty for
    # a scan taken here, whose numbers the app measured itself; a preview of
    # someone else's reconstruction carries the warning that goes with it.
    warning: str = ""
    # What the viewport says when this model has no cloud to show. A scan that
    # captured no frames and a recording whose reconstruction came to nothing
    # both leave the 3D view empty, and they are different failures; choosing a
    # model again goes by the same route that opened it, so the wording has to
    # live with the model rather than with whoever added it.
    empty_note: str = "no frames captured"
    session: rea.ReaSession | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.session is None and self.points is not None:
            self.session = rea.ReaSession(self.points, self.normals)


def swatch(colour: str, size: int = 12) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(colour))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(0, 0, size, size, 3, 3)
    painter.end()
    return QIcon(pixmap)


def tint(session: rea.ReaSession, selected=None) -> np.ndarray:
    """An (N, 4) RGBA tint for a cloud: each primitive's points in its
    colour, and when one is selected, the others darker. (Fainter would mix
    in the scan blue, which turns amber grey.)"""
    highlight = np.zeros((len(session.points), 4), np.uint8)
    for primitive in session.primitives:
        shade = 1.0 if selected is None or primitive is selected else 0.5
        highlight[primitive.claimed] = (*(round(c * shade) for c in rea.rgb(primitive.color)),
                                        255)
    return highlight


class ModelPanel(QWidget):
    """Left, after a scan: the models, the selected one's properties and the
    primitives fitted to it."""

    FIELDS = ("Model name", "Scanner", "Rendering state", "Rendering frames", "Points",
              "Scan settings")

    model_changed = pyqtSignal(object)  # ScanModel or None
    primitive_changed = pyqtSignal(object)  # rea.Plane, rea.Cylinder or None
    remove_requested = pyqtSignal(object)  # the primitive to remove

    def __init__(self) -> None:
        super().__init__()
        self.models = QListWidget()
        self.models.setObjectName("models")
        self._values = {field: QLabel("—") for field in self.FIELDS}
        properties = QFormLayout()
        for field, value in self._values.items():
            value.setWordWrap(True)
            properties.addRow(field, value)

        self.primitives = QListWidget()
        self.primitives.setObjectName("primitives")
        self.primitive_details = QLabel()
        self.primitive_details.setObjectName("details")
        self.primitive_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setRange(0.1, 10.0)
        self.tolerance.setSingleStep(0.1)
        self.tolerance.setDecimals(1)
        self.tolerance.setSuffix(" mm")
        self.tolerance.setValue(rea.DEFAULT_TOLERANCE_MM)
        self.tolerance.setToolTip("How far a point may be from a fitted surface and still count")
        self.remove_button = QPushButton("Remove")
        self.remove_button.setToolTip("Remove the primitive and free its points (Delete)")
        self.remove_button.clicked.connect(self._remove)
        delete = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.primitives)
        delete.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete.activated.connect(self._remove)
        fit_row = QHBoxLayout()
        fit_row.addWidget(QLabel("Tolerance"))
        fit_row.addWidget(self.tolerance)
        fit_row.addStretch()
        fit_row.addWidget(self.remove_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(section_title("Models"))
        layout.addWidget(self.models, 1)
        layout.addWidget(section_title("Properties"))
        layout.addLayout(properties)
        # A recorded Pika capture comes with pictures of its own: what the
        # projector put on the target, and where the tracer says its lines
        # are. Nothing else has them, so they take no room until they do.
        self.preview_difference = VideoPreview("Difference (lit − ambient)")
        self.preview_difference.setToolTip(
            "The projector's contribution alone: the same scene with the pattern "
            "on, minus the same scene with it off.")
        self.preview_lines = VideoPreview("Traced lines over it")
        self.preview_lines.setToolTip(
            "Where the offline tracer says each laser line is, numbered by the "
            "identity the reconstruction was fitted on.")
        for feed in (self.preview_difference, self.preview_lines):
            feed.image.setMinimumHeight(84)
            layout.addWidget(feed)
            feed.hide()
        layout.addWidget(section_title("Fitted primitives"))
        layout.addWidget(self.primitives, 1)
        layout.addWidget(self.primitive_details)
        layout.addLayout(fit_row)
        self._busy = False  # while a fit runs
        self.models.currentItemChanged.connect(self._show)
        self.primitives.currentItemChanged.connect(self._show_primitive)
        self._show(None)

    def add_model(self, model: ScanModel) -> None:
        item = QListWidgetItem(model.name)
        item.setData(Qt.ItemDataRole.UserRole, model)
        self.models.addItem(item)
        self.models.setCurrentItem(item)

    def current_model(self) -> ScanModel | None:
        item = self.models.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def current_primitive(self):
        item = self.primitives.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def tolerance_mm(self) -> float:
        return self.tolerance.value()

    def value(self, field: str) -> str:
        return self._values[field].text()

    def refresh_primitives(self, select=None) -> None:
        """Lists the current model's primitives again, selecting `select`."""
        model = self.current_model()
        self.primitives.blockSignals(True)
        self.primitives.clear()
        for primitive in model.session.primitives if model and model.session else []:
            item = QListWidgetItem(swatch(primitive.color),
                                   f"{primitive.name}  ·  {primitive.summary()}")
            item.setData(Qt.ItemDataRole.UserRole, primitive)
            self.primitives.addItem(item)
            if primitive is select:
                self.primitives.setCurrentItem(item)
        self.primitives.blockSignals(False)
        self._show_primitive(self.primitives.currentItem())

    def set_busy(self, busy: bool) -> None:
        """While a fit runs, the primitives stay as they are."""
        self._busy = busy
        self.remove_button.setEnabled(not busy and self.current_primitive() is not None)

    def _show(self, item: QListWidgetItem | None, _previous=None) -> None:
        model = item.data(Qt.ItemDataRole.UserRole) if item else None
        properties = model.properties if model else {}
        for field, value in self._values.items():
            value.setText(properties.get(field, "—"))
        self._show_preview(model)
        self.refresh_primitives()
        self.model_changed.emit(model)

    def _show_preview(self, model: ScanModel | None) -> None:
        """The pictures a recorded capture came with, if it came with any.

        They belong to the model, not to the panel: choosing another model
        takes them down again, so a scan taken here never looks like a
        reconstruction of someone else's frames.
        """
        images = model.preview if model is not None else ()
        feeds = (self.preview_difference, self.preview_lines)
        for feed, pixels in zip(feeds, images):
            if pixels is None or not len(pixels):
                feed.clear()
                feed.hide()
            else:
                feed.show_image(pixels)
                feed.show()
        for feed in feeds[len(images):]:
            feed.clear()
            feed.hide()

    def _show_primitive(self, item: QListWidgetItem | None, _previous=None) -> None:
        primitive = item.data(Qt.ItemDataRole.UserRole) if item else None
        if primitive is None:
            model = self.current_model()
            fittable = model is not None and model.session is not None
            self.primitive_details.setText(
                "Fit a plane or a cylinder from the REA tools above." if fittable else "")
        else:
            rows = "".join(f"<tr><td style='color:#8b8e94; padding-right:10px'>{key}</td>"
                           f"<td>{value}</td></tr>" for key, value in primitive.describe())
            self.primitive_details.setText(f"<table>{rows}</table>")
        self.remove_button.setEnabled(primitive is not None and not self._busy)
        self.primitive_changed.emit(primitive)

    def _remove(self) -> None:
        primitive = self.current_primitive()
        if primitive is not None and not self._busy:
            self.remove_requested.emit(primitive)


class ScanPanel(QWidget):
    """Right: the scanner, New scan / Pause / Complete and the scan settings."""

    state_changed = pyqtSignal(object)  # ScanState
    completed = pyqtSignal()
    cancelled = pyqtSignal()
    preset_changed = pyqtSignal(object)  # Preset
    device_changed = pyqtSignal(str)  # the chosen scanner: "pop4", "mock" or its USB id
    mode_changed = pyqtSignal(str)  # "infrared", "blue laser" or "speckle", as picked
    MODES = {"infrared": "Infrared", "blue laser": "Blue laser (visible)",
             "speckle": "Infrared speckle"}

    def __init__(self, mock: bool = False) -> None:
        """mock offers the stand-in depth camera beside the scanner. It is a
        development fixture: a scan of it is a scan of nothing, so the app
        people run does not list it."""
        super().__init__()
        self.connection = QLabel("Connected")
        self.connection.setObjectName("connection")
        # Red while nothing is there to scan with, so the heading beside the
        # scanner list never claims a connection the app does not have.
        self.connection_ok = True
        self.device = QComboBox()
        if mock:
            self.device.addItem("Mock depth sensor", "mock")
        self.device.addItem("Revopoint POP 4 (USB)", "pop4")
        self.set_pop4_present(False)

        self.new_scan_button = self._scan_button("New scan", "list-add")
        self.pause_button = self._scan_button("Pause", "media-playback-pause")
        self.complete_button = self._scan_button("Complete", "dialog-ok-apply")
        self.complete_button.setObjectName("complete")
        self.new_scan_button.clicked.connect(self.new_scan)
        self.pause_button.clicked.connect(self.toggle_pause)
        self.complete_button.clicked.connect(self.complete)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        for button in (self.new_scan_button, self.pause_button, self.complete_button):
            buttons.addWidget(button)

        self.mode = QComboBox()
        for key, name in self.MODES.items():
            self.mode.addItem(name, key)
        self.mode.activated.connect(lambda _index: self.mode_changed.emit(self.mode.currentData()))
        # Measured on a POP 4: docs/protocol/RE_NOTES.md, 2026-10-14 and 2026-10-16.
        self.mode.setToolTip(
            "Leaving blue laser or speckle mode restarts the scanner (about 45 s).\n"
            "The blue laser is visible, but it gives too little depth to scan with yet."
        )
        self.accuracy = QComboBox()
        for key, name in ACCURACY.items():
            self.accuracy.addItem(name, key)
        self.tracking = QComboBox()
        self.object_type = QComboBox()
        settings = QFormLayout()
        settings.addRow("Scan mode", self.mode)
        settings.addRow("Accuracy", self.accuracy)
        settings.addRow("Tracking", self.tracking)
        settings.addRow("Object type", self.object_type)
        self.scale_label = QLabel()
        self.scale_label.setObjectName("scale")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(self.connection)
        header.addWidget(self.device, 1)
        layout.addLayout(header)
        layout.addLayout(buttons)
        layout.addWidget(section_title("Scan settings"))
        layout.addLayout(settings)
        layout.addWidget(section_title("Scanning distance"))
        layout.addWidget(self.scale_label)
        layout.addWidget(section_title("Instructions"))
        layout.addWidget(hint(
            "Point the scanner at the object and keep the marker on the distance gauge in "
            "Excellent. Move slowly around the object; press Complete when it is covered."
        ))
        layout.addStretch()

        self.accuracy.currentIndexChanged.connect(self._refill_tracking)
        self.tracking.currentIndexChanged.connect(self._refill_object_types)
        self.object_type.currentIndexChanged.connect(self._choose_preset)
        self.device.currentIndexChanged.connect(self._on_device)
        self.state = ScanState.IDLE
        self._ready = True
        self._refill_tracking()
        self._set_state(ScanState.IDLE)

    @staticmethod
    def _scan_button(text: str, icon: str) -> QToolButton:
        button = QToolButton()
        button.setObjectName("scanAction")
        button.setText(text)
        button.setIcon(QIcon.fromTheme(icon))
        button.setIconSize(QSize(22, 22))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return button

    @property
    def pop4(self) -> bool:
        return self.device.currentData() == "pop4"

    @property
    def pika(self) -> bool:
        """The Pika, which this app can look through but cannot scan with."""
        return self.device.currentData() == "pika"

    @property
    def device_key(self) -> str:
        return self.device.currentData() or ""

    def show_other_scanners(self, found) -> None:
        """Lists the scanners that are plugged in but cannot be scanned from.

        Leaving them out would look like the app had not noticed them. They
        are named instead, and picking one says what can be done with it: the
        Pika's entry leads to its infrared preview, so it is listed under the
        key the app routes that by rather than under its own."""
        wanted = {scanner.item_key: scanner.name for scanner in found
                  if not scanner.drivable}
        listed = {self.device.itemData(i) for i in range(self.device.count())}
        # The list is being kept in step with the bus, not chosen by anyone:
        # an entry dropping out must not read as a request to connect to
        # whatever is left. The app hears about a scanner going away from the
        # scanner itself.
        self.device.blockSignals(True)
        for key, name in wanted.items():
            if key not in listed:
                self.device.addItem(name, key)
        for at in reversed(range(self.device.count())):
            key = self.device.itemData(at)
            if key not in OWN_DEVICES and key not in wanted:
                if at == self.device.currentIndex():
                    self.device.setCurrentIndex(max(self.device.findData("pop4"), 0))
                self.device.removeItem(at)
        self.device.blockSignals(False)

    def set_connection(self, text: str, ok: bool = True) -> None:
        """What the heading beside the scanner list says: Connected,
        Connecting… or Disconnected."""
        self.connection.setText(text)
        self.connection_ok = ok
        self.connection.setStyleSheet("" if ok else "color: #e5484d;")

    def set_pop4_present(self, present: bool) -> None:
        """Lets the POP 4 be picked only while one is plugged in — unless it
        is the only scanner listed, when there is nothing to fall back to and
        the connection heading says what is going on instead."""
        item = self.device.model().item(self.device.findData("pop4"))
        item.setEnabled(present or self.device.count() == 1)
        item.setToolTip("" if present else "Plug in a POP 4 to scan with it")

    def set_ready(self, ready: bool) -> None:
        """Whether a scan may start: not while a scanner connects or switches mode."""
        self._ready = ready
        self._set_state(self.state)

    def show_scanning_distance(self, near: float, far: float) -> None:
        """What the scanner is really searching, which Auto narrows onto the
        object. The preset's own range is shown again when it changes."""
        self.scale_label.setText(f"{near:.0f} – {far:.0f} mm")

    def set_mode(self, mode: str) -> None:
        """Shows the scanner's scan mode, without asking for it again."""
        self.mode.setCurrentIndex(max(self.mode.findData(mode), 0))

    def set_tracking(self, tracking: str) -> None:
        index = self.tracking.findData(tracking)
        if index >= 0:
            self.tracking.setCurrentIndex(index)

    # Scan control: New scan, Pause / Resume, Complete, and Esc to cancel.

    def new_scan(self) -> None:
        if self.state is ScanState.IDLE and self._ready:
            self._set_state(ScanState.SCANNING)

    def toggle_pause(self) -> None:
        if self.state is ScanState.SCANNING:
            self._set_state(ScanState.PAUSED)
        elif self.state is ScanState.PAUSED:
            self._set_state(ScanState.SCANNING)

    def toggle(self) -> None:
        """What Space does: start a scan, or pause and resume it."""
        if self.state is ScanState.IDLE:
            self.new_scan()
        else:
            self.toggle_pause()

    def complete(self) -> None:
        if self.state is not ScanState.IDLE:
            self._set_state(ScanState.IDLE)
            self.completed.emit()

    def cancel(self) -> None:
        if self.state is not ScanState.IDLE:
            self._set_state(ScanState.IDLE)
            self.cancelled.emit()

    def _set_state(self, state: ScanState) -> None:
        self.state = state
        idle = state is ScanState.IDLE
        paused = state is ScanState.PAUSED
        # The Pika has no laser decoder yet, so there is no scan to take with
        # it. Its preview is the whole of what it does here, and offering the
        # button anyway would be the app promising a reconstruction it cannot
        # make.
        self.new_scan_button.setEnabled(idle and self._ready and not self.pika)
        self.pause_button.setEnabled(not idle)
        self.pause_button.setText("Resume" if paused else "Pause")
        self.pause_button.setIcon(
            QIcon.fromTheme("media-playback-start" if paused else "media-playback-pause"))
        self.complete_button.setEnabled(not idle)
        self._update_settings_enabled()
        self.state_changed.emit(state)

    def _update_settings_enabled(self) -> None:
        # Settings are fixed for the length of a scan.
        idle = self.state is ScanState.IDLE
        # The scanner list stays usable with nothing connected: it is where
        # the app says which scanners it can see.
        self.device.setEnabled(idle)
        for combo in (self.accuracy, self.tracking, self.object_type):
            combo.setEnabled(idle and self._ready)
        self.mode.setEnabled(idle and self._ready and self.pop4)

    # The presets only allow some combinations, so each choice narrows the next.

    def _refill(self, combo: QComboBox, keys, names: dict[str, str]) -> None:
        current = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        for key in keys:
            combo.addItem(names[key], key)
        combo.setCurrentIndex(max(combo.findData(current), 0))
        combo.blockSignals(False)

    def _refill_tracking(self) -> None:
        accuracy = self.accuracy.currentData()
        keys = dict.fromkeys(p.tracking for p in load_presets() if p.accuracy == accuracy)
        self._refill(self.tracking, keys, TRACKING)
        self._refill_object_types()

    def _refill_object_types(self) -> None:
        accuracy, tracking = self.accuracy.currentData(), self.tracking.currentData()
        keys = dict.fromkeys(p.object_type for p in load_presets()
                             if (p.accuracy, p.tracking) == (accuracy, tracking))
        self._refill(self.object_type, keys, OBJECT_TYPES)
        self._choose_preset()

    def _choose_preset(self) -> None:
        self.preset: Preset = find_preset(self.accuracy.currentData(),
                                          self.tracking.currentData(),
                                          self.object_type.currentData())
        lo, hi = self.preset.scale_mm
        self.scale_label.setText(f"{lo} – {hi} mm")
        self.preset_changed.emit(self.preset)

    def _on_device(self) -> None:
        self._update_settings_enabled()
        self.device_changed.emit(self.device_key)


class Viewport(QFrame):
    """The centre: the 3D view, with Revo Scan-style overlays on top of it."""

    VIEW_HINTS = "Rotate: drag\nMove: Shift + drag\nZoom: wheel\nFrame the cloud: double-click"
    SCAN_HINTS = "Start / pause scan: Space\nCancel: Esc\nFullscreen: Shift+M\n\n" + VIEW_HINTS
    MODEL_HINTS = "New scan: Space\nFullscreen: Shift+M\n\n" + VIEW_HINTS
    # More points than this are thinned for display, so that uploading a huge
    # frame never holds up the GUI thread.
    MAX_SHOWN_POINTS = 600_000

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("viewport")
        self.view3d = PointCloudView()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.view3d)

        self.hint = QLabel(self.SCAN_HINTS)
        self.hint.setObjectName("viewportHint")

        self.color_button = toggle("Color")
        self.no_color_button = toggle("No color", checked=True)
        colours = QButtonGroup(self)
        switch = QWidget()
        row = QHBoxLayout(switch)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        for button in (self.color_button, self.no_color_button):
            button.setObjectName("segment")
            colours.addButton(button)
            row.addWidget(button)
        self.color_button.toggled.connect(self.view3d.set_color_mode)

        self.gauge = DistanceGauge()
        self.rendering = {name: QRadioButton(name) for name in ("Raw", "Fused", "Meshed",
                                                                 "Textured")}
        rendering = QWidget()
        column = QVBoxLayout(rendering)
        column.addWidget(section_title("Rendering"))
        for name, button in self.rendering.items():
            column.addWidget(button)
            if name != "Raw":
                button.setEnabled(False)
                button.setToolTip("Comes with point-cloud processing")
        self.rendering["Raw"].setChecked(True)
        column.addStretch()
        self.side = QStackedWidget()
        self.side.addWidget(self.gauge)
        self.side.addWidget(rendering)

        self.message = QLabel("The live point cloud appears here")
        self.message.setObjectName("viewportMessage")
        self.toast = QLabel()
        self.toast.setObjectName("toast")
        self.toast.hide()
        # Stays up while the scanner is getting almost no depth, unlike the
        # toast, which is for things that have just happened.
        self.warning = QLabel()
        self.warning.setObjectName("warning")
        self.warning.setWordWrap(True)
        self.warning.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.warning.hide()
        self.frames = QLabel("Rendering frames: 0")
        self.frames.setObjectName("viewportHint")

        # The overlays are children of the 3D view, which draws them over the scene.
        grid = QGridLayout(self.view3d)
        grid.setContentsMargins(16, 12, 12, 12)
        top_left = Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        top_right = Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight
        grid.addWidget(self.hint, 0, 0, top_left)
        grid.addWidget(switch, 0, 1, top_right)
        grid.addWidget(self.side, 0, 2, 3, 1, Qt.AlignmentFlag.AlignRight)
        grid.addWidget(self.message, 1, 0, 1, 2, Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(self.warning, 1, 0, 1, 2,
                       Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)
        grid.addWidget(self.toast, 2, 0, 1, 2,
                       Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)
        grid.addWidget(self.frames, 2, 1,
                       Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)
        grid.setRowStretch(1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast.hide)
        self._step = 1  # the display thinning of the shown cloud
        self.view3d.failed.connect(self._on_3d_failed)

    def use_graphics(self, settings) -> None:
        """Passes the graphics settings down to the 3D view."""
        self.view3d.use_graphics(settings)

    def describe_gpu(self) -> str:
        """What is drawing the 3D view."""
        return self.view3d.describe_gpu()

    def set_stage(self, scanning: bool) -> None:
        """Scanning shows the distance gauge and draws the cloud green; a
        finished model shows the rendering choice and goes blue."""
        self.hint.setText(self.SCAN_HINTS if scanning else self.MODEL_HINTS)
        self.side.setCurrentIndex(0 if scanning else 1)
        self.view3d.set_base_color(SCAN_GREEN if scanning else SCAN_BLUE)

    def set_frame_count(self, count: int) -> None:
        self.frames.setText(f"Rendering frames: {count}")

    def show_surface(self, vertices, normals, indices, frame: bool = False) -> None:
        """Draws a surface in place of the cloud it was built from."""
        self.view3d.set_surface(vertices, normals, indices, frame=frame)
        if self.view3d.error is None:
            self.message.hide()

    def show_cloud(self, points, colors, normals, highlight=None, frame: bool = False) -> None:
        """Draws a cloud (sensor axes, millimetres) with a colour and a normal
        per point, and optionally an (N, 4) RGBA tint per point."""
        self._step = max(math.ceil(len(points) / self.MAX_SHOWN_POINTS), 1)
        shown = slice(None, None, self._step)
        self.view3d.set_surface(None, None, ())  # a cloud replaces any surface
        self.view3d.set_cloud(points[shown], colors[shown], normals[shown],
                              None if highlight is None else highlight[shown], frame=frame)
        if self.view3d.error is None:
            self.message.hide()

    def set_highlight(self, highlight) -> None:
        """Tints the shown cloud afresh; highlight has a row per point of the
        cloud given to show_cloud()."""
        self.view3d.set_highlight(highlight[::self._step])

    def clear_cloud(self, message: str) -> None:
        self.view3d.clear()
        if self.view3d.error is None:
            self.message.setText(message)
        self.message.show()

    def _on_3d_failed(self, reason: str) -> None:
        self.message.setText(f"3D view unavailable\n{reason}")
        self.message.setWordWrap(True)
        self.message.show()

    def show_warning(self, text: str) -> None:
        """Puts a warning up, or takes it down when text is empty."""
        self.warning.setText(text)
        self.warning.setVisible(bool(text))

    def show_toast(self, text: str, ms: int = 2500) -> None:
        self.toast.setText(text)
        self.toast.show()
        self._toast_timer.start(ms)
