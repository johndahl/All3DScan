"""Tests of the Revo Scan-style main window (app.py), drawn offscreen.

Run from the repository root after `maturin develop`:

    .venv/bin/python -m unittest discover -s gui_python/tests
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

# Offscreen unless the caller picks a platform, so no windows open on the desktop.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtCore import QSettings, QTimer
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication

GUI_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(GUI_DIR))

from common import apply_dark_theme, configure_opengl  # noqa: E402

if QApplication.instance() is None:
    configure_opengl()  # before the QApplication, which reads it

import all3dscan_engine as engine  # noqa: E402
import app  # noqa: E402
import rea_engine as rea  # noqa: E402
import scanners  # noqa: E402
import common  # noqa: E402
import theme  # noqa: E402
import viewport3d  # noqa: E402
import widgets  # noqa: E402
from panels import ScanState  # noqa: E402
from presets import load_presets  # noqa: E402
from widgets import DistanceGauge, center_distance_mm, zone_for  # noqa: E402

# The offline Pika tools, and the capture this window can preview. Imported
# here rather than in the tests that use them so the path work happens once.
import pika_preview  # noqa: E402
import pika_fixture  # noqa: E402

qt_app = QApplication.instance() or QApplication([])
apply_dark_theme(qt_app)


def setUpModule():
    """Keep the suite off the user's live settings.

    Theme and custom colours are remembered in QSettings, and every read
    funnels through `common._settings`. A user who once chose Light in the
    window would otherwise leak into the suite two ways: `ThemeTests`'
    cleanups faithfully restore the remembered theme - Light - leaving the
    app light for every later module (measured 2026-12-09:
    test_viewport3d's dark-gradient assertions failed after test_app ran,
    and passed alone), and tests would write over the user's own choices.
    Redirect the funnel to a temp INI for the module's duration.
    """
    global _SETTINGS_TMP, _REAL_SETTINGS
    _SETTINGS_TMP = tempfile.TemporaryDirectory()
    _REAL_SETTINGS = common._settings
    common._settings = lambda: QSettings(
        os.path.join(_SETTINGS_TMP.name, "test-settings.ini"),
        QSettings.Format.IniFormat)
    # Whatever the user's live settings said, the module starts dark, the
    # state the rules are written in and the cleanups restore.
    apply_dark_theme(qt_app)


def tearDownModule():
    common._settings = _REAL_SETTINGS
    _SETTINGS_TMP.cleanup()


def wait_until(condition, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for the window")
        QTest.qWait(5)


def items(combo) -> list[str]:
    return [combo.itemText(i) for i in range(combo.count())]


class FakePop4:
    """Stands in for engine.Pop4Sensor, so no test touches a real scanner:
    the mock sensor's frames, and the POP 4's controls, each call recorded."""

    serial = "TEST0001"
    backend = "Revopoint POP4 (fake)"
    last_error = "V4L2 frame timeout"

    def __init__(self, missing: int = 0) -> None:
        self._mock = engine.MockDepthSensor(160, 120, seed=1)
        self.missing = missing  # captures still to come back empty
        self.refuse: set[str] = set()  # controls that raise
        self.calls: list[tuple] = []
        self.lights = {"projector": [True, 180], "fill light": [False, 255]}
        self.scan_mode = "infrared"
        self.exposure_us = 3000
        self.closed = False
        self.connected = True  # False once the scanner has unplugged
        self.frames_taken = 0
        self.exposure_writes: list[int] = []  # frames_taken at each set_exposure
        self.intrinsics = self._mock.intrinsics

    # How many points the scene shows at a given exposure; a flat scene by
    # default, so only the auto-exposure tests care.
    points_for_exposure = None
    # Where the scene stands, when a test wants it at one distance rather
    # than spread over the whole working distance.
    depth_band = None

    def capture_frame(self, voxel_mm=None, timeout_ms=2000):
        if not self.connected:
            self.last_error = "the scanner disconnected (poll revents=0x18)"
            return None
        if self.missing:
            self.missing -= 1
            return None
        self.frames_taken += 1
        frame = self._mock.capture_frame(voxel_mm)
        if self.depth_band is not None:
            frame = AtDistance(frame, *self.depth_band)
        if self.points_for_exposure is not None:
            frame = Thinned(frame, self.points_for_exposure(self.exposure_us))
        return frame

    def unplug(self) -> None:
        """What a POP 4 leaving the USB bus looks like to the app."""
        self.connected = False

    def light_on(self, light):
        return self.lights[light][0]

    def light_level(self, light):
        return self.lights[light][1]

    def __getattr__(self, name):
        # set_light, set_light_level, set_exposure, set_scan_mode, set_depth_range
        if not name.startswith("set_"):
            raise AttributeError(name)

        def control(*args):
            self.calls.append((name, args))
            if name == "set_exposure":
                # How many frames had been taken by the time of this write.
                # Recorded here, on the thread that does the writing, so a
                # test need not sample it from the GUI thread and race.
                self.exposure_writes.append(self.frames_taken)
            if name in self.refuse:
                raise OSError(f"{name} was refused")
            if name == "set_light":
                self.lights[args[0]][0] = args[1]
            elif name == "set_exposure":
                self.exposure_us = args[0]
            elif name == "set_scan_mode":
                if args[0] == "infrared":
                    time.sleep(0.3)  # a reboot, much shortened
                self.scan_mode = args[0]

        return control

    def close(self):
        self.closed = True


class Thinned:
    """A frame cut down to a given number of points, standing in for a scene
    the scanner sees more or less of as the exposure changes."""

    def __init__(self, like, points: int) -> None:
        keep = max(min(points, len(like.points)), 0)
        self.points, self.colors = like.points[:keep], like.colors[:keep]
        self.normals, self.depth_mm = like.normals[:keep], like.depth_mm
        self.ir, self.rgb, self.index = like.ir, like.rgb, like.index


class AtDistance:
    """A frame whose scene stands between two distances, standing in for an
    object at one distance rather than a scene filling the working range."""

    def __init__(self, like, near: float, far: float) -> None:
        points = np.asarray(like.points).copy()
        if len(points):
            low, high = points[:, 2].min(), points[:, 2].max()
            span = max(high - low, 1e-6)
            points[:, 2] = near + (points[:, 2] - low) / span * (far - near)
        self.points = points
        self.colors, self.normals = like.colors, like.normals
        self.depth_mm, self.ir, self.rgb, self.index = (
            like.depth_mm, like.ir, like.rgb, like.index)


class BlankFrame:
    """A frame the scanner found no depth in: the images still arrive, with
    nothing in them, as they do when the object is out of range."""

    def __init__(self, like) -> None:
        self.depth_mm = np.zeros_like(like.depth_mm)
        self.ir, self.rgb, self.index = like.ir, like.rgb, like.index
        self.points = np.zeros((0, 3), np.float32)
        self.colors = np.zeros((0, 3), np.uint8)
        self.normals = np.zeros((0, 3), np.float32)


class WindowTestCase(unittest.TestCase):
    def open_window(self, sensor=None, pop4=None, present=True) -> app.MainWindow:
        """A window whose POP 4, when picked, is `pop4` (a FakePop4 by
        default): never the real scanner. self.present stands in for the USB
        bus, so a test can take the scanner off it.

        The window gets the stand-in depth camera, as `--mock` gives it, so a
        test can drive the whole window without a scanner. The app people run
        has none of it: ShippedTests below covers that."""
        self.pop4 = pop4 if pop4 is not None else FakePop4()
        self.present = present
        if sensor is None:
            sensor = engine.MockDepthSensor(160, 120, seed=0)

        def open_pop4():
            if isinstance(self.pop4, BaseException):
                raise self.pop4
            return self.pop4

        # open_pika_color is a no-op here: these tests never have a real Pika,
        # and a debug-log session's colour grab must never reach the engine's
        # real opener (which would open the RG node on a bench unit). The tests
        # that do exercise the colour path inject their own fake.
        window = app.MainWindow(sensor, open_pop4=open_pop4,
                                pop4_present=lambda: self.present,
                                open_pika_color=lambda: None)
        self.addCleanup(window.close)
        window.resize(1440, 900)
        window.show()
        QTest.qWait(20)
        return window

    def connect_pop4(self, window: app.MainWindow) -> None:
        window.scan_panel.device.setCurrentIndex(
            window.scan_panel.device.findData("pop4"))
        wait_until(lambda: window._pop4 and window.scan_panel.new_scan_button.isEnabled())

    def connect_pop4_badly(self, window: app.MainWindow) -> None:
        """Picks the POP 4 without waiting for it, for a scanner that will
        not open."""
        window.scan_panel.device.setCurrentIndex(
            window.scan_panel.device.findData("pop4"))

    def scan(self, window, frames: int = 4) -> None:
        """Runs a scan until it has taken `frames` frames."""
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= frames)

    def calls(self, name: str) -> list[tuple]:
        return [args for called, args in self.pop4.calls if called == name]


class LayoutTests(WindowTestCase):
    def test_viewport_sits_between_the_two_side_panels(self):
        window = self.open_window()
        self.assertIs(window.splitter.widget(1), window.viewport)
        left, middle, right = window.splitter.sizes()
        self.assertGreater(middle, 2 * max(left, right))

    def test_ribbon_groups(self):
        window = self.open_window()
        groups = {caption: [b.text() for b in group.buttons]
                  for caption, group in window.ribbon_groups.items()}
        self.assertEqual(groups, {
            "Scan": ["Feature scan", "Marker scan"],
            "Point cloud edit": ["Fusion", "Isolation", "Overlap", "Smooth", "Simplify"],
            "Mesh edit": ["Mesh", "Live mesh", "Fill holes", "Smooth", "Simplify"],
            "REA": ["Fit plane", "Fit cylinder", "Export STEP"],
            "Output": ["Export", "Fullscreen"],
        })

    def test_editing_tools_wait_for_a_model(self):
        window = self.open_window()
        waiting = [action for group in ("Point cloud edit", "Mesh edit", "REA", "Output")
                   for action in window.ribbon_groups[group].buttons
                   # Fusion and Live mesh are settings for the scan to come,
                   # and Fullscreen is about the window: none waits for a
                   # model.
                   if action.text() not in ("Fusion", "Live mesh", "Fullscreen")]
        still_dead = [a.text() for a in waiting if a.isEnabled()]
        self.assertFalse(still_dead, f"{still_dead} offered themselves with no model")

    def test_pop4_lights_and_modes_follow_the_selected_device(self):
        window = self.open_window()
        camera, scan = window.camera_panel, window.scan_panel
        self.assertEqual([b.text() for b in (camera.projector_button, camera.fill_light_button)],
                         ["Pattern projector", "Flash light"])
        self.assertEqual(items(scan.mode), ["Infrared", "Blue laser (visible)", "Infrared speckle"])
        pop4_only = (camera.lights, camera.exposure_box, scan.mode)
        self.assertFalse(any(w.isEnabled() for w in pop4_only))  # the mock has none of them
        self.connect_pop4(window)
        self.assertTrue(all(w.isEnabled() for w in pop4_only))


class MenuTests(WindowTestCase):
    """The menu bar above the ribbon."""

    def menus(self, window) -> dict[str, list[str]]:
        bar = window.menuBar()
        found = {}
        for action in bar.actions():
            menu = action.menu()
            found[action.text()] = ([a.text() for a in menu.actions()] if menu else None)
        return found

    def test_the_menu_bar_holds_file_edit_theme_help_settings_and_about(self):
        window = self.open_window()
        menus = self.menus(window)
        self.assertEqual(list(menus),
                         ["&File", "&Edit", "&Theme", "&Settings…", "&Help", "&About"])
        self.assertEqual(menus["&Theme"], ["Dark", "Light", "Custom…"])
        # Each does one thing, so neither opens a submenu.
        self.assertIsNone(menus["&About"])
        self.assertIsNone(menus["&Settings…"])
        self.assertIn("&Quit", menus["&File"])
        self.assertIn("Export STEP", menus["&File"])
        self.assertIn("Fusion", menus["&Edit"])
        self.assertIn("Fit plane", menus["&Edit"])
        self.assertIn("&Shortcuts…", menus["&Help"])
        # Exporting belongs to File; Edit does not repeat it.
        self.assertNotIn("Export STEP", menus["&Edit"])

    def test_the_menu_offers_the_ribbon_s_own_actions(self):
        # The same QAction in both places, so they cannot disagree about
        # what is available.
        window = self.open_window()
        menus = {a.text(): a.menu() for a in window.menuBar().actions()}
        edit = {a.text(): a for a in menus["&Edit"].actions()}
        self.assertIs(edit["Fit plane"], window.fit_plane_action)
        self.assertIs(edit["Fusion"], window.fusion_action)
        self.assertFalse(edit["Fit plane"].isEnabled())  # no model yet

    def test_the_scan_items_follow_the_scan(self):
        window = self.open_window()
        window._update_menus()
        self.assertTrue(window.new_scan_item.isEnabled())
        self.assertFalse(window.complete_item.isEnabled())
        window.scan_panel.new_scan()
        window._update_menus()
        self.assertFalse(window.new_scan_item.isEnabled())
        self.assertTrue(window.complete_item.isEnabled())
        self.assertTrue(window.cancel_item.isEnabled())

    def test_new_scan_from_the_menu_starts_one(self):
        window = self.open_window()
        window.new_scan_item.trigger()
        self.assertIs(window.scan_panel.state, ScanState.SCANNING)
        window.complete_item.trigger()
        self.assertIs(window.scan_panel.state, ScanState.IDLE)

    def test_quit_and_shortcuts_carry_their_keys(self):
        window = self.open_window()
        keys = {a.text(): a.shortcut().toString()
                for top in window.menuBar().actions() if top.menu()
                for a in top.menu().actions()}
        self.assertEqual(keys["&Quit"], "Ctrl+Q")
        self.assertEqual(keys["&Shortcuts…"], "F1")

    def test_the_dialogs_open_and_say_something(self):
        window = self.open_window()
        shown = []
        with mock.patch.object(app.QMessageBox, "information",
                               side_effect=lambda *a: shown.append(a[2])), \
             mock.patch.object(app.QMessageBox, "about",
                               side_effect=lambda *a: shown.append(a[2])):
            window._show_shortcuts()
            window._show_tips()
            window._show_about()
        self.assertIn("Space", shown[0])
        self.assertIn("250–500 mm", shown[1])  # the preset's band
        self.assertIn("All3DScan", shown[2])
        self.assertIn("mock depth camera", shown[2])


class ThemeTests(WindowTestCase):
    """Switching the window's colours."""

    def setUp(self):
        # Chosen themes are remembered, so put back whatever was set.
        was = common.current_theme()
        self.addCleanup(common.remember_theme, was)
        self.addCleanup(common.apply_theme, qt_app, common.theme_named(was))
        self.addCleanup(common.remember_custom_colours, common.custom_colours())

    def test_one_set_of_rules_recoloured_for_each_theme(self):
        dark, light = theme.DARK.stylesheet(), theme.LIGHT.stylesheet()
        self.assertNotEqual(dark, light)
        # Same rules, so the same number of lines and declarations.
        self.assertEqual(dark.count("{"), light.count("{"))
        self.assertEqual(len(dark.splitlines()), len(light.splitlines()))
        # No dark surface is left behind in the light sheet.
        for colour in (theme.WINDOW, theme.PANEL, theme.BASE, theme.TEXT, theme.EDGE):
            self.assertIn(theme.DARK.of(colour), dark)
            self.assertNotIn(theme.DARK.of(colour), light)
            self.assertIn(theme.LIGHT.of(colour), light)

    def test_a_theme_recolours_the_window_the_gauge_and_the_viewport(self):
        window = self.open_window()
        window.set_theme("Light")
        self.assertIn(theme.LIGHT.of(theme.WINDOW), qt_app.styleSheet())
        self.assertEqual(qt_app.palette().color(QPalette.ColorRole.Window).name(),
                         theme.LIGHT.of(theme.WINDOW))
        self.assertEqual(viewport3d.BACKGROUND_TOP, theme.LIGHT.rgb(theme.VIEWPORT_TOP))
        self.assertEqual(widgets._theme, theme.LIGHT)

        window.set_theme("Dark")
        self.assertIn(theme.DARK.of(theme.WINDOW), qt_app.styleSheet())
        self.assertEqual(viewport3d.BACKGROUND_TOP, theme.DARK.rgb(theme.VIEWPORT_TOP))

    def test_the_chosen_theme_is_ticked_and_remembered(self):
        window = self.open_window()
        window.set_theme("Light")
        ticked = [a.text() for a in window.theme_actions.actions() if a.isChecked()]
        self.assertEqual(ticked, ["Light"])
        self.assertEqual(common.current_theme(), "Light")
        # A window opened afterwards starts in it.
        later = self.open_window()
        self.assertEqual([a.text() for a in later.theme_actions.actions() if a.isChecked()],
                         ["Light"])

    def test_an_unknown_theme_is_ignored(self):
        window = self.open_window()
        window.set_theme("Light")
        window.set_theme("Chartreuse")
        self.assertEqual(common.current_theme(), "Light")

    def test_a_custom_theme_is_built_from_three_colours(self):
        made = theme.custom(surface="#1b2430", text="#e8eef6", accent="#2f9e68")
        self.assertEqual(made.of(theme.WINDOW), "#1b2430")
        self.assertEqual(made.of(theme.TEXT), "#e8eef6")
        self.assertEqual(made.of(theme.ACCENT), "#2f9e68")
        # The rest follow: panels sit a little off the surface, hints a
        # little back from the text, and the accent keeps its own shades.
        for name in (theme.PANEL, theme.BASE, theme.EDGE, theme.DIM, theme.ACCENT_HOVER):
            self.assertNotEqual(made.of(name), theme.DARK.of(name), name)
        self.assertNotIn(theme.DARK.of(theme.WINDOW), made.stylesheet())

    def test_the_default_colours_give_back_the_dark_theme(self):
        made = theme.custom(**theme.CUSTOM_DEFAULTS)
        for name in (theme.WINDOW, theme.PANEL, theme.TEXT, theme.ACCENT):
            self.assertEqual(QColor(made.of(name)).name(), QColor(theme.DARK.of(name)).name())

    def test_light_and_dark_surfaces_both_keep_their_hints_readable(self):
        # The offsets come from whichever theme matches the surface, so a
        # hint stays between the text and the surface either way.
        for surface, text in (("#1b2430", "#e8eef6"), ("#f6f1e8", "#241f18")):
            made = theme.custom(surface=surface, text=text, accent="#b4652a")
            lightness = [QColor(made.of(name)).lightnessF()
                         for name in (theme.TEXT, theme.DIM, theme.WINDOW)]
            self.assertEqual(sorted(lightness, reverse=surface == "#1b2430"), lightness,
                             f"{surface}: text {lightness[0]:.2f} dim {lightness[1]:.2f} "
                             f"surface {lightness[2]:.2f}")

    def test_choosing_custom_colours_shows_them_and_remembers(self):
        window = self.open_window()
        colours = {"surface": "#101820", "text": "#eef2f6", "accent": "#1f8a4c"}
        with mock.patch.object(app.CustomThemeDialog, "exec", return_value=1):
            dialog = app.CustomThemeDialog(colours)
            with mock.patch.object(app, "CustomThemeDialog", return_value=dialog):
                window.choose_custom_theme()
        self.assertEqual(common.current_theme(), theme.CUSTOM)
        self.assertEqual(common.custom_colours(), colours)
        self.assertIn("#101820", qt_app.styleSheet())
        ticked = [a.data() for a in window.theme_actions.actions() if a.isChecked()]
        self.assertEqual(ticked, [theme.CUSTOM])

    def test_cancelling_puts_the_old_theme_back(self):
        window = self.open_window()
        window.set_theme("Light")
        with mock.patch.object(app.CustomThemeDialog, "exec", return_value=0):
            dialog = app.CustomThemeDialog({"surface": "#101820", "text": "#eef2f6",
                                            "accent": "#1f8a4c"})
            with mock.patch.object(app, "CustomThemeDialog", return_value=dialog):
                window.choose_custom_theme()
        self.assertEqual(common.current_theme(), "Light")
        self.assertIn(theme.LIGHT.of(theme.WINDOW), qt_app.styleSheet())
        self.assertNotIn("#101820", qt_app.styleSheet())

    def test_the_dialog_previews_each_change(self):
        window = self.open_window()
        dialog = app.CustomThemeDialog(dict(theme.CUSTOM_DEFAULTS), window)
        dialog.changed.connect(lambda colours: window._wear_theme(theme.custom(**colours)))
        dialog.set_colour("accent", "#1f8a4c")
        self.assertIn("#1f8a4c", qt_app.styleSheet())  # on screen before OK
        dialog.reset()
        self.assertEqual(dialog.colours, dict(theme.CUSTOM_DEFAULTS))
        self.assertIn(theme.ACCENT, qt_app.styleSheet())

    def test_the_distance_bands_keep_their_meaning_in_every_theme(self):
        # Red for too near, green for good: those say something, so a theme
        # must not repaint them.
        for name in theme.THEMES:
            chosen = theme.THEMES[name]
            self.assertEqual(chosen.of(theme.ZONE_TOO_NEAR), theme.ZONE_TOO_NEAR)
            self.assertEqual(chosen.of(theme.ZONE_GOOD), theme.ZONE_GOOD)


class PresetTests(WindowTestCase):
    def test_presets_come_from_the_vendor_file(self):
        presets = load_presets()
        self.assertEqual(len(presets), 12)
        self.assertEqual({p.band_edges_mm for p in presets},
                         {(290, 350, 400, 460), (290, 400, 500, 600)})

    def test_settings_offer_only_combinations_the_presets_have(self):
        scan = self.open_window().scan_panel
        self.assertEqual(items(scan.tracking), ["Feature", "Marker", "Global marker", "Texture"])
        self.assertEqual(items(scan.object_type), ["General", "Dark", "Face"])
        scan.set_tracking("marker")
        self.assertEqual(items(scan.object_type), ["General"])
        scan.accuracy.setCurrentIndex(1)  # High speed
        self.assertEqual(items(scan.tracking), ["Feature", "Texture"])
        self.assertEqual(items(scan.object_type), ["Body", "Large object"])

    def test_gauge_exposure_and_ribbon_follow_the_preset(self):
        window = self.open_window()
        scan = window.scan_panel
        scan.accuracy.setCurrentIndex(1)  # High speed
        self.assertEqual(window.viewport.gauge.band_edges_mm, (290, 400, 500, 600))
        self.assertEqual(window.viewport.gauge.scale_mm, (250, 700))
        self.assertEqual(scan.scale_label.text(), "250 – 700 mm")
        self.assertEqual(window.camera_panel.exposure.value(), scan.preset.exposure_us)
        self.assertFalse(window.marker_scan.isEnabled())  # no marker presets at high speed
        scan.accuracy.setCurrentIndex(0)
        window.marker_scan.trigger()
        self.assertEqual(scan.tracking.currentData(), "marker")


class DistanceGaugeTests(unittest.TestCase):
    def test_band_edges(self):
        edges = (290, 350, 400, 460)
        for mm, zone in [(289.9, "too-near"), (290, "excellent"), (350, "good"),
                         (400, "far"), (460, "too-far"), (None, "idle")]:
            self.assertEqual(zone_for(mm, edges), zone, mm)

    def test_distance_is_the_median_of_the_middle(self):
        depth = np.full((100, 100), 600, np.uint16)
        depth[30:70, 30:70] = 330
        depth[50, 50] = 0  # a dropped pixel does not count
        self.assertEqual(center_distance_mm(depth), 330)
        self.assertIsNone(center_distance_mm(np.zeros((10, 10), np.uint16)))

    def test_gauge_takes_a_depth_image_and_draws_it(self):
        gauge = DistanceGauge()
        gauge.resize(170, 400)
        gauge.set_depths(np.full((48, 64), 320, np.uint16))
        self.assertEqual((gauge.distance_mm, gauge.zone), (320.0, "excellent"))
        self.assertFalse(gauge.grab().isNull())  # paints without raising
        gauge.set_depths(None)
        self.assertEqual(gauge.zone, "idle")


class ScanControlTests(WindowTestCase):
    def test_new_scan_pause_resume_complete(self):
        scan = self.open_window().scan_panel

        def buttons():
            return (scan.new_scan_button.isEnabled(), scan.pause_button.text(),
                    scan.pause_button.isEnabled(), scan.complete_button.isEnabled())

        self.assertEqual(buttons(), (True, "Pause", False, False))
        scan.new_scan_button.click()
        self.assertEqual(buttons(), (False, "Pause", True, True))
        scan.pause_button.click()
        self.assertEqual(buttons(), (False, "Resume", True, True))
        scan.pause_button.click()
        self.assertIs(scan.state, ScanState.SCANNING)
        scan.complete_button.click()
        self.assertEqual(buttons(), (True, "Pause", False, False))

    def test_space_starts_and_pauses_and_esc_cancels(self):
        window = self.open_window()
        scan = window.scan_panel
        window.space_shortcut.activated.emit()
        self.assertIs(scan.state, ScanState.SCANNING)
        window.space_shortcut.activated.emit()
        self.assertIs(scan.state, ScanState.PAUSED)
        window.escape_shortcut.activated.emit()
        self.assertIs(scan.state, ScanState.IDLE)
        self.assertEqual(window.model_panel.models.count(), 0)  # a cancelled scan is dropped

    def test_status_bar_shows_connection_and_scan_state(self):
        window = self.open_window()
        self.assertIn("Mock depth sensor connected", window._connection.text())
        self.assertEqual(window.scan_state.text(), "Ready")
        window.scan_panel.new_scan()
        self.assertEqual(window.scan_state.text(), "Scanning")
        self.assertEqual(window.statusBar().currentMessage(), "")  # nothing drawn over them

    def test_settings_are_fixed_while_scanning(self):
        scan = self.open_window().scan_panel
        scan.new_scan()
        self.assertFalse(scan.accuracy.isEnabled() or scan.device.isEnabled())
        scan.complete()
        self.assertTrue(scan.accuracy.isEnabled() and scan.device.isEnabled())


class StreamingTests(WindowTestCase):
    def test_a_scan_streams_into_the_feeds_and_the_gauge(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 3)
        self.assertFalse(window.camera_panel.depth_view.image.pixmap().isNull())
        self.assertFalse(window.camera_panel.rgb_view.image.pixmap().isNull())
        self.assertIsNotNone(window.viewport.gauge.distance_mm)
        self.assertRegex(window.viewport.frames.text(), r"^Rendering frames: \d+$")
        self.assertGreater(window.viewport.view3d.point_count, 0)
        self.assertTrue(window.viewport.message.isHidden())

    def test_the_3d_view_draws_the_live_cloud(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        cloud, tinted = app.cloud_pixels(window)
        self.assertGreater(cloud, 20_000)  # most of the view: the wall, ball and pipe
        self.assertEqual(tinted, 0)

    def test_a_3d_view_that_cannot_start_says_so(self):
        window = self.open_window()
        window.viewport.view3d._fail("no OpenGL driver")
        self.assertIn("3D view unavailable", window.viewport.message.text())
        self.assertFalse(window.viewport.message.isHidden())

    def test_the_color_switch_reaches_the_3d_view(self):
        window = self.open_window()
        self.assertFalse(window.viewport.view3d.use_color)
        window.viewport.color_button.click()
        self.assertTrue(window.viewport.view3d.use_color)
        window.viewport.no_color_button.click()
        self.assertFalse(window.viewport.view3d.use_color)

    def test_cancelling_clears_the_3d_view(self):
        window = self.open_window(engine.MockDepthSensor(64, 48, seed=1))
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        window.scan_panel.cancel()
        self.assertEqual(window.viewport.view3d.point_count, 0)
        self.assertFalse(window.viewport.message.isHidden())

    def test_pausing_stops_the_stream(self):
        window = self.open_window(engine.MockDepthSensor(64, 48, seed=1))
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        window.scan_panel.toggle_pause()
        QTest.qWait(100)  # let a frame already on its way arrive
        frames = window.frames
        QTest.qWait(250)
        self.assertEqual(window.frames, frames)

    def test_completing_lists_the_model_with_its_properties(self):
        window = self.open_window(engine.MockDepthSensor(64, 48, seed=1))
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        window.scan_panel.complete()
        models = window.model_panel
        self.assertEqual(models.models.count(), 1)
        self.assertIs(window.left.currentWidget(), models)
        self.assertEqual(models.value("Model name"), "Scan 01")
        self.assertEqual(models.value("Scan settings"), "High accuracy · Feature tracking · General")
        self.assertEqual(models.value("Rendering frames"), str(window.frames))
        self.assertTrue(window.camera_panel.depth_view.image.pixmap().isNull())  # feeds cleared
        self.assertGreater(window.viewport.view3d.point_count, 0)  # the model stays in view

    def test_the_window_keeps_responding_while_it_scans(self):
        sensor = engine.MockDepthSensor(2048, 1536, seed=3)
        start = time.perf_counter()
        sensor.capture_frame()
        capture_s = time.perf_counter() - start
        if capture_s < 0.02:
            self.skipTest(f"a capture took {capture_s:.3f}s, too quick to tell a stall apart")
        window = self.open_window(sensor)
        beat = {"last": time.perf_counter(), "longest": 0.0}

        def tick():
            now = time.perf_counter()
            beat["longest"] = max(beat["longest"], now - beat["last"])
            beat["last"] = now

        timer = QTimer()
        timer.timeout.connect(tick)
        timer.start(2)
        beat["last"] = time.perf_counter()
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 4, timeout_s=30)
        window.scan_panel.toggle_pause()
        timer.stop()
        self.assertLess(
            beat["longest"], capture_s / 2,
            f"the GUI thread stalled {beat['longest']:.3f}s; a capture takes {capture_s:.3f}s",
        )


class Pop4Tests(WindowTestCase):
    """Picking the POP 4 and driving it from the window, with a FakePop4."""

    def test_it_can_be_picked_only_while_plugged_in(self):
        window = self.open_window(present=False)
        device = window.scan_panel.device
        item = device.model().item(device.findData("pop4"))
        self.assertFalse(item.isEnabled())
        self.present = True
        window._check_pop4_present()
        self.assertTrue(item.isEnabled())

    def test_picking_it_connects_and_sets_it_up_from_the_preset(self):
        window = self.open_window()
        scan = window.scan_panel
        scan.device.setCurrentIndex(scan.device.findData("pop4"))
        self.assertFalse(scan.new_scan_button.isEnabled())  # not until it is connected
        self.assertIn("Connecting to the POP 4", window._connection.text())
        wait_until(lambda: window._pop4 and scan.new_scan_button.isEnabled())
        self.assertIn("Revopoint POP 4 TEST0001 connected", window._connection.text())
        wait_until(lambda: self.calls("set_depth_range") and self.calls("set_exposure"))
        self.assertEqual(self.calls("set_depth_range")[-1], (250.0, 500.0))  # the preset's range
        self.assertEqual(self.calls("set_exposure")[-1], (scan.preset.exposure_us,))
        self.assertTrue(window.camera_panel.projector_button.isChecked())  # as the scanner has it

    def test_lights_and_exposure_reach_the_scanner(self):
        window = self.open_window()
        self.connect_pop4(window)
        camera = window.camera_panel
        camera.projector_button.click()
        camera.fill_light_button.click()
        camera.fill_light_level.setValue(100)
        camera.exposure.setValue(4000)
        wait_until(lambda: self.calls("set_light_level") and (4000,) in self.calls("set_exposure"))
        self.assertEqual(self.calls("set_light"),
                         [("projector", False), ("fill light", True)])
        self.assertEqual(self.calls("set_light_level"), [("fill light", 100)])

    def test_auto_exposure_keeps_the_setting_that_sees_most(self):
        window = self.open_window()
        self.connect_pop4(window)
        # The fake sees more of the object the longer the exposure, up to a
        # peak part way through the range, as a real scene does.
        best = 3500
        self.pop4.points_for_exposure = lambda us: 9000 - abs(us - best) // 2
        window.camera_panel.auto_exposure.click()
        self.assertTrue(window._tuning)
        self.assertFalse(window.camera_panel.exposure_box.isEnabled())  # busy
        wait_until(lambda: not window._tuning, timeout_s=60)

        self.assertEqual(self.pop4.exposure_us, best)
        self.assertEqual(window.camera_panel.exposure.value(), best)
        self.assertTrue(window.camera_panel.exposure_box.isEnabled())
        self.assertIn("3.5 ms", window.viewport.toast.text())
        # Every exposure in the sweep was tried, in order, and the best one
        # put back at the end. Earlier calls are the preset's, sent on connect.
        sweep = list(app.ScanWorker.EXPOSURES)
        tried = [args[0] for name, args in self.pop4.calls if name == "set_exposure"]
        self.assertEqual(tried[-len(sweep) - 1 : -1], sweep)
        self.assertEqual(tried[-1], best)

    def test_auto_narrows_the_working_distance_onto_the_object(self):
        # Measured on a real POP 4: the decoder searches the range it is
        # given, and a narrower search finds more of the surface. So the Auto
        # pass also finds the band the object fills and keeps it.
        window = self.open_window()
        self.connect_pop4(window)
        wide = tuple(map(float, window.scan_panel.preset.scale_mm))
        wait_until(lambda: ("set_depth_range", wide) in self.pop4.calls)
        # An object standing at one distance, which is what narrowing is for.
        self.pop4.depth_band = (300.0, 340.0)
        window.camera_panel.auto_exposure.click()
        wait_until(lambda: not window._tuning, timeout_s=60)

        narrowed = [args for name, args in self.pop4.calls if name == "set_depth_range"][-1]
        near, far = narrowed
        self.assertGreaterEqual(near, wide[0])
        self.assertLessEqual(far, wide[1])
        self.assertLess(far - near, wide[1] - wide[0], "the range was not narrowed")
        self.assertGreaterEqual(far - near, app.ScanWorker.RANGE_LEAST_MM / 2)
        # It has to hold the object: the points the scanner is sending now.
        depths = np.asarray(self.pop4.capture_frame().points)[:, 2]
        kept = float(((depths >= near) & (depths <= far)).mean())
        self.assertGreater(kept, 0.9, f"only {kept:.0%} of the points are still in range")
        self.assertIn("mm, where the object is", window.viewport.toast.text())
        # The panel has to say what the scanner is really searching.
        self.assertEqual(window.scan_panel.scale_label.text(), f"{near:.0f} – {far:.0f} mm")
        window.scan_panel.accuracy.setCurrentIndex(1)  # a new preset, a new range
        self.assertNotEqual(window.scan_panel.scale_label.text(),
                            f"{near:.0f} – {far:.0f} mm")

    def test_auto_leaves_the_working_distance_alone_when_it_sees_nothing(self):
        window = self.open_window()
        self.connect_pop4(window)
        wide = tuple(map(float, window.scan_panel.preset.scale_mm))
        wait_until(lambda: ("set_depth_range", wide) in self.pop4.calls)
        before = len([1 for name, _ in self.pop4.calls if name == "set_depth_range"])
        self.pop4.points_for_exposure = lambda us: 0  # no points to judge by
        window.camera_panel.auto_exposure.click()
        wait_until(lambda: not window._tuning, timeout_s=60)
        after = len([1 for name, _ in self.pop4.calls if name == "set_depth_range"])
        self.assertEqual(after, before, "the range was changed with nothing to go on")

    def test_exposure_writes_are_spaced_out(self):
        # Two writes in a row stop a real POP 4 sending frames at all, so
        # frames must pass between them. Measured from what the scanner saw
        # at each write, which the fake records as it happens: sampling the
        # count from this thread instead would race with the live preview,
        # which takes frames of its own between the two writes.
        window = self.open_window()
        self.connect_pop4(window)
        wait_until(lambda: ("set_exposure", (3000,)) in self.pop4.calls)
        window.camera_panel.exposure.setValue(4200)
        wait_until(lambda: ("set_exposure", (4200,)) in self.pop4.calls, timeout_s=30)
        writes = self.pop4.exposure_writes
        gaps = [after - before for before, after in zip(writes, writes[1:])]
        self.assertTrue(gaps, "there was only one exposure write to measure")
        self.assertGreaterEqual(min(gaps), app.ScanWorker.EXPOSURE_GAP_FRAMES,
                                f"frames between exposure writes: {gaps}")

    def test_auto_exposure_reports_a_scanner_that_refuses_everything(self):
        window = self.open_window()
        self.connect_pop4(window)
        self.pop4.refuse.add("set_exposure")
        window.camera_panel.auto_exposure.click()
        wait_until(lambda: not window._tuning, timeout_s=60)
        self.assertIn("Auto exposure failed", window.viewport.toast.text())
        self.assertTrue(window.camera_panel.exposure_box.isEnabled())

    def test_auto_exposure_rides_out_a_setting_the_scanner_refuses(self):
        # The scanner refuses a settings write for a while after connecting
        # resets it. One refusal must not lose the whole sweep.
        window = self.open_window()
        self.connect_pop4(window)
        first = app.ScanWorker.EXPOSURES[0]
        best = app.ScanWorker.EXPOSURES[-1]
        self.pop4.points_for_exposure = lambda us: 2000 + us // 10
        original = self.pop4.set_exposure if hasattr(self.pop4, "_set") else None
        refused = {"once": True}

        def flaky(us):
            if us == first and refused["once"]:
                refused["once"] = False
                raise OSError("POP4 not found while applying CS7 settings")
            self.pop4.exposure_us = us
            self.pop4.calls.append(("set_exposure", (us,)))

        self.pop4.set_exposure = flaky
        window.camera_panel.auto_exposure.click()
        wait_until(lambda: not window._tuning, timeout_s=60)
        self.assertEqual(self.pop4.exposure_us, best)  # the rest still decided it
        self.assertIn(f"{best / 1000:.1f} ms", window.viewport.toast.text())

    def test_the_white_lights_flash_while_a_scan_runs(self):
        window = self.open_window()
        self.connect_pop4(window)
        camera = window.camera_panel
        self.assertEqual(camera.fill_light_button.text(), "Flash light")

        # Armed while idle, the lights simply come on, so you can see them.
        camera.fill_light_button.click()
        self.assertFalse(window._flash.isActive())
        wait_until(lambda: self.pop4.lights["fill light"][0])

        before = len(self.pop4.calls)
        window.scan_panel.new_scan()
        self.assertTrue(window._flash.isActive())
        wait_until(lambda: len([a for n, a in self.pop4.calls[before:]
                                if n == "set_light" and a[0] == "fill light"]) >= 4,
                   timeout_s=30)
        flashes = [a[1] for n, a in self.pop4.calls[before:]
                   if n == "set_light" and a[0] == "fill light"]
        # On, off, on, off: not left sitting in one state.
        self.assertEqual(flashes[:4], [True, False, True, False])

    def test_the_lights_go_out_when_the_scan_stops(self):
        window = self.open_window()
        self.connect_pop4(window)
        window.camera_panel.fill_light_button.click()
        window.scan_panel.new_scan()
        wait_until(lambda: window._flash_on, timeout_s=30)  # catch them lit
        window.scan_panel.complete()
        self.assertFalse(window._flash.isActive())
        wait_until(lambda: not self.pop4.lights["fill light"][0])
        self.assertFalse(window._flash_on)

    def test_the_projector_still_switches_steadily(self):
        # Only the white lights flash; the projector is a plain switch.
        window = self.open_window()
        self.connect_pop4(window)
        window.camera_panel.projector_button.click()
        wait_until(lambda: ("set_light", ("projector", False)) in self.pop4.calls)
        self.assertFalse(window._flash.isActive())

    def test_a_refused_control_says_so(self):
        window = self.open_window()
        self.connect_pop4(window)
        self.pop4.refuse.add("set_light")
        window.camera_panel.fill_light_button.click()
        wait_until(lambda: "refused" in window.viewport.toast.text())
        self.assertIn("The POP 4 refused set light: OSError: set_light was refused",
                      window.viewport.toast.text())

    def test_a_scan_streams_from_it_through_a_missed_frame_or_two(self):
        window = self.open_window(pop4=FakePop4(missing=2))
        self.connect_pop4(window)
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 3)
        self.assertIs(window.scan_panel.state, ScanState.SCANNING)
        self.assertGreater(window.viewport.view3d.point_count, 0)

    def test_almost_no_depth_is_reported_with_what_to_check(self):
        window = self.open_window()
        self.connect_pop4(window)
        # A scanner seeing nothing: no pixel comes back with a distance.
        full = self.pop4._mock.capture_frame()
        blank = BlankFrame(full)
        self.pop4.capture_frame = lambda voxel_mm=None, timeout_ms=2000: blank
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= app.MainWindow.LOW_COVERAGE_FRAMES)
        self.assertEqual(window._coverage.text(), "Coverage: 0.0%")
        warning = window.viewport.warning
        self.assertFalse(warning.isHidden())
        self.assertIn("Only 0 points a frame", warning.text())
        self.assertIn("250–500 mm away", warning.text())  # the preset's distance band
        self.assertIn("too dark", warning.text())

    def test_a_scanner_seeing_the_object_says_nothing(self):
        window = self.open_window()
        self.connect_pop4(window)
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames > app.MainWindow.LOW_COVERAGE_FRAMES)
        self.assertRegex(window._coverage.text(), r"^Coverage: 9\d\.\d%$")  # the mock's ~98%
        self.assertTrue(window.viewport.warning.isHidden())

    def test_a_small_object_filling_little_of_the_frame_is_not_a_complaint(self):
        # Measured on a real POP 4: a 60 mm ring at 360 mm covered 4.7% of the
        # depth camera and scanned perfectly well. Judging by coverage alone
        # would have called that a failure.
        window = self.open_window()
        self.connect_pop4(window)
        small = self.pop4._mock.capture_frame()
        keep = np.zeros(small.depth_mm.shape, bool)
        keep[:24, :40] = True  # a corner of the view, about 5% of it
        small.depth_mm[~keep] = 0
        self.pop4.capture_frame = lambda voxel_mm=None, timeout_ms=2000: small
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames > app.MainWindow.LOW_COVERAGE_FRAMES + 2)
        self.assertRegex(window._coverage.text(), r"^Coverage: [1-9]\.\d%$")
        self.assertTrue(window.viewport.warning.isHidden())

    def test_a_scanner_that_sends_nothing_stops_the_scan(self):
        window = self.open_window(pop4=FakePop4(missing=100))
        self.connect_pop4(window)
        window.scan_panel.new_scan()
        wait_until(lambda: window.scan_panel.state is ScanState.IDLE)
        self.assertIn("no frames from the POP 4 (V4L2 frame timeout)",
                      window.viewport.toast.text())

    def test_blue_laser_and_back_to_infrared(self):
        window = self.open_window()
        self.connect_pop4(window)
        scan = window.scan_panel
        scan.mode.setCurrentIndex(1)
        scan.mode.activated.emit(1)
        wait_until(lambda: "Scan mode: Blue laser" in window.viewport.toast.text())
        self.assertEqual(self.calls("set_scan_mode"), [("blue laser",)])

        scan.mode.setCurrentIndex(0)
        scan.mode.activated.emit(0)
        self.assertIn("Restarting the scanner into infrared (about 45 s)",
                      window.viewport.toast.text())
        self.assertFalse(scan.new_scan_button.isEnabled())  # not while it reboots
        wait_until(lambda: scan.new_scan_button.isEnabled())
        self.assertEqual(self.pop4.scan_mode, "infrared")
        self.assertEqual(scan.mode.currentData(), "infrared")

    def test_a_scanner_that_unplugs_mid_scan_says_so(self):
        window = self.open_window()
        self.connect_pop4(window)
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        self.pop4.unplug()
        wait_until(lambda: not window._pop4)
        # The status must not keep claiming a scanner that has gone.
        self.assertIn("disconnected", window._connection.text())
        self.assertNotIn("POP 4 TEST0001 connected", window._connection.text())
        # The heading beside the scanner list must not claim one either.
        self.assertEqual(window.scan_panel.connection.text(), "Disconnected")
        self.assertFalse(window.scan_panel.connection_ok)
        self.assertIs(window.scan_panel.state, ScanState.IDLE)
        self.assertFalse(window.camera_panel.lights.isEnabled())
        self.assertIn("The POP 4 disconnected", window.viewport.warning.text())
        self.assertTrue(self.pop4.closed)

    def test_it_reconnects_once_the_scanner_comes_back(self):
        window = self.open_window()
        self.connect_pop4(window)
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        self.pop4.unplug()
        wait_until(lambda: not window._pop4)
        # The scanner returns, as it does after every session.
        self.pop4 = FakePop4()
        wait_until(lambda: window._pop4, timeout_s=30)
        self.assertIn("Revopoint POP 4 TEST0001 connected", window._connection.text())
        self.assertEqual(window.scan_panel.connection.text(), "Connected")
        self.assertTrue(window.scan_panel.connection_ok)
        self.assertTrue(window.viewport.warning.isHidden())
        self.assertTrue(window.camera_panel.lights.isEnabled())
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)

    def test_it_gives_up_after_enough_failed_reconnects(self):
        window = self.open_window()
        self.connect_pop4(window)
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        self.pop4.unplug()
        wait_until(lambda: not window._pop4)
        self.pop4 = OSError("POP 4: no 640x2560 capture node")  # never opens again
        wait_until(lambda: window.scan_panel.device.currentIndex() == 0, timeout_s=60)
        wait_until(lambda: "Mock depth sensor connected" in window._connection.text())
        self.assertEqual(window.scan_panel.connection.text(), "Connected")
        self.assertTrue(window.viewport.warning.isHidden())

    def test_unplugging_between_scans_is_noticed_too(self):
        window = self.open_window()
        self.connect_pop4(window)
        self.present = False  # off the USB bus, with nothing capturing
        wait_until(lambda: not window._pop4, timeout_s=60)
        self.assertIn("disconnected", window._connection.text())
        self.assertIn("no longer on the USB bus", window.viewport.warning.text())

    def test_a_scanner_re_enumerating_is_not_called_gone(self):
        # Connecting resets the scanner, so it leaves the bus and comes back
        # about twelve seconds later. One empty look must not tear the
        # session down, or every connection would end in a false alarm.
        window = self.open_window()
        self.connect_pop4(window)
        self.present = False
        for _ in range(app.MainWindow.ABSENT_LOOKS - 1):
            window._check_pop4_present()
        self.assertTrue(window._pop4, "gone after a few empty looks")
        self.present = True
        window._check_pop4_present()
        self.assertEqual(window._absent_ticks, 0)  # back before it counted
        self.assertTrue(window._pop4)
        self.assertIn("TEST0001 connected", window._connection.text())

    def test_a_scanner_that_will_not_open_leaves_the_mock_in_use(self):
        window = self.open_window(pop4=OSError("POP 4: no 640x2560 capture node"))
        self.connect_pop4_badly(window)
        wait_until(lambda: not window.scan_panel.pop4
                   and window.scan_panel.new_scan_button.isEnabled())
        self.assertIn("Could not open the POP 4: OSError: POP 4: no 640x2560 capture node",
                      window.viewport.toast.text())
        self.assertIn("Mock depth sensor connected", window._connection.text())
        self.assertFalse(window.camera_panel.lights.isEnabled())

    def test_going_back_to_the_mock_or_closing_lets_it_go(self):
        window = self.open_window()
        self.connect_pop4(window)
        window.scan_panel.device.setCurrentIndex(
            window.scan_panel.device.findData("mock"))
        wait_until(lambda: self.pop4.closed and not window._pop4)
        second = FakePop4()
        self.pop4 = second
        self.connect_pop4(window)
        window.close()
        self.assertTrue(second.closed)


class LivePreviewTests(WindowTestCase):
    """The cameras between scans. A scanner is aimed before it is used, so
    the previews have to be live as soon as it connects — not only once a
    scan has been started."""

    def showing(self, window):
        depth = window.camera_panel.depth_view.image.pixmap()
        colour = window.camera_panel.rgb_view.image.pixmap()
        return (depth is not None and not depth.isNull(),
                colour is not None and not colour.isNull())

    def test_the_cameras_come_up_with_the_scanner_before_any_scan(self):
        window = self.open_window()
        self.assertEqual(self.showing(window), (False, False), "nothing is connected yet")
        self.connect_pop4(window)
        wait_until(lambda: all(self.showing(window)), timeout_s=30)
        self.assertIs(window.scan_panel.state, ScanState.IDLE, "no scan should be running")

    def test_what_the_previews_show_is_not_counted_as_a_scan(self):
        window = self.open_window()
        self.connect_pop4(window)
        wait_until(lambda: all(self.showing(window)), timeout_s=30)
        taken = self.pop4.frames_taken
        wait_until(lambda: self.pop4.frames_taken > taken + 2, timeout_s=30)
        self.assertEqual(window.frames, 0, "preview frames were counted as scan frames")
        self.assertIsNone(window.last_frame, "a preview frame was kept as the scan's")
        self.assertEqual(window.model_panel.models.count(), 0)

    def test_the_distance_gauge_is_live_for_aiming(self):
        window = self.open_window()
        self.connect_pop4(window)
        wait_until(lambda: any(window.viewport.gauge._histogram), timeout_s=30)

    def test_the_previews_go_back_to_no_signal_when_the_scanner_goes(self):
        window = self.open_window()
        self.connect_pop4(window)
        wait_until(lambda: all(self.showing(window)), timeout_s=30)
        self.pop4.unplug()
        self.present = False
        wait_until(lambda: not window._pop4, timeout_s=30)
        self.assertEqual(self.showing(window), (False, False),
                         "a frozen last frame looks like the scanner is still looking")

    def test_the_exposure_sweep_gets_the_scanner_to_itself(self):
        # Two things asking for frames at once is what stopped the stream
        # dead before; the sweep must not be competing with the preview.
        window = self.open_window()
        self.connect_pop4(window)
        wait_until(lambda: all(self.showing(window)), timeout_s=30)
        window.camera_panel.auto_exposure.click()
        self.assertTrue(window._tuning)
        self.assertFalse(window._previewing(), "the preview kept running during the sweep")
        wait_until(lambda: not window._tuning, timeout_s=60)
        self.assertTrue(window._previewing(), "the preview did not come back after the sweep")

    def test_the_previews_carry_on_after_a_scan_ends(self):
        window = self.open_window()
        self.connect_pop4(window)
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 3, timeout_s=30)
        window.scan_panel.complete()
        wait_until(lambda: window._previewing(), timeout_s=30)
        taken = self.pop4.frames_taken
        wait_until(lambda: self.pop4.frames_taken > taken + 2, timeout_s=30)

    def test_nothing_is_asked_for_with_no_scanner(self):
        window = self.open_window(present=False)
        self.assertFalse(window._previewing())
        taken = self.pop4.frames_taken
        QTest.qWait(300)
        self.assertEqual(self.pop4.frames_taken, taken, "frames were asked for with no scanner")


class IsolationTests(WindowTestCase):
    """Keeping the object and dropping the room around it."""

    def model_of(self, window, points, colors=None, normals=None):
        """Puts a cloud in front of the window as a model."""
        if colors is None:
            colors = np.full((len(points), 3), 200, np.uint8)
        if normals is None:
            normals = engine.estimate_normals(points)
        model = app.ScanModel("Test", {"Model name": "Test", "Points": f"{len(points):,}"},
                              points, colors, normals)
        window.model_panel.add_model(model)
        return model

    def object_on_a_desk(self):
        """A ball in front of a large flat surface, with a loose scrap."""
        points = []
        for x in range(-30, 31):
            for y in range(-30, 31):
                points.append([x * 4.0, y * 4.0, 400.0])
        desk = len(points)
        for i in range(34):
            for j in range(34):
                theta = np.pi * (i + 0.5) / 34
                phi = 2 * np.pi * j / 34
                n = np.array([np.sin(theta) * np.cos(phi), np.sin(theta) * np.sin(phi),
                              np.cos(theta)])
                points.append(list(np.array([0.0, 0.0, 360.0]) + n * 30.0))
        ball = len(points) - desk
        for i in range(8):
            for j in range(8):
                points.append([240.0 + i, 90.0 + j, 330.0])
        return np.asarray(points, np.float32), desk, ball

    def test_it_keeps_the_object_and_drops_the_desk(self):
        window = self.open_window()
        points, desk, ball = self.object_on_a_desk()
        model = self.model_of(window, points)
        window.isolate_action.trigger()
        self.assertLess(len(model.points), desk, "the desk was kept")
        self.assertGreater(len(model.points), ball * 0.8,
                           "most of the object should have survived")
        self.assertIn("isolated", model.properties["Points"])

    def test_it_undoes(self):
        window = self.open_window()
        points, _, _ = self.object_on_a_desk()
        model = self.model_of(window, points)
        window.isolate_action.trigger()
        self.assertIsNotNone(model.whole)
        self.assertEqual(window.isolate_action.text(), "Undo isolation")
        window.isolate_action.trigger()
        self.assertIsNone(model.whole)
        np.testing.assert_array_equal(model.points, points)
        self.assertEqual(window.isolate_action.text(), "Isolation")

    def test_a_scan_of_something_flat_is_left_alone_and_says_so(self):
        window = self.open_window()
        flat = np.asarray([[x * 3.0, y * 3.0, 350.0] for x in range(-40, 41)
                           for y in range(-40, 41)], np.float32)
        model = self.model_of(window, flat)
        window.isolate_action.trigger()
        self.assertEqual(len(model.points), len(flat), "it ate a scan of a flat object")
        self.assertIsNone(model.whole)
        self.assertIn("Nothing to isolate", window.viewport.toast.text())

    def test_the_fits_and_the_mesh_are_dropped_when_the_cloud_changes(self):
        # A plane fitted to the old points does not describe the new ones.
        window = self.open_window()
        points, _, _ = self.object_on_a_desk()
        model = self.model_of(window, points)
        window.fit("plane")
        wait_until(lambda: not window._fitting, timeout_s=60)
        self.assertTrue(model.session.primitives, "nothing was fitted to fit")
        model.surface = (points, points, np.zeros((1, 3), np.uint32))
        window.isolate_action.trigger()
        self.assertFalse(model.session.primitives, "a stale fit survived isolation")
        self.assertIsNone(model.surface, "a stale surface survived isolation")

    def test_it_waits_for_a_model_like_the_other_tools(self):
        window = self.open_window()
        self.assertFalse(window.isolate_action.isEnabled())


class SimplifyTests(WindowTestCase):
    """Thinning a cloud to one point per cube — the point cloud tab's
    Simplify. It runs on its own thread, and what it takes out is kept."""

    def model_of(self, window, points, name: str = "Test") -> app.ScanModel:
        """Puts a cloud in front of the window as a model."""
        colors = np.full((len(points), 3), 200, np.uint8)
        normals = engine.estimate_normals(points)
        model = app.ScanModel(name, {"Model name": name, "Points": f"{len(points):,}"},
                              points, colors, normals)
        window.model_panel.add_model(model)
        return model

    @staticmethod
    def grid(step: float, side: int = 100) -> np.ndarray:
        """A flat square of points `step` millimetres apart."""
        line = np.arange(side, dtype=np.float32) * step
        x, y = np.meshgrid(line, line)
        return np.stack([x.ravel(), y.ravel(), np.zeros(side * side)], axis=1)

    def asked(self, edge: float, ok: bool = True):
        """Stands in for the cube-size dialog: it answers `edge` millimetres,
        or cancels."""
        return mock.patch.object(app.QInputDialog, "getDouble", return_value=(edge, ok))

    def held_thinning(self, started: threading.Event, release: threading.Event,
                      calls: list):
        """The engine's thinning, held up until `release` is set, with every
        call recorded so a test can count them."""
        real = engine.simplify_cloud

        def thinning(points, colors, normals, voxel_mm):
            calls.append(voxel_mm)
            started.set()
            release.wait(10)
            return real(points, colors, normals, voxel_mm)

        return thinning

    def test_it_keeps_one_point_per_cube_and_undoes(self):
        window = self.open_window()
        points = self.grid(0.5)  # a 50 mm square of 10,000 points
        model = self.model_of(window, points)
        with self.asked(2.0):
            window.simplify_action.trigger()
            wait_until(lambda: not window._simplifying)
        self.assertEqual(len(model.points), 625, "not one point per 2 mm cube")
        self.assertIsNotNone(model.unthinned)
        self.assertIn("625 of 10,000", model.properties["Points"])
        self.assertEqual(window.simplify_action.text(), "Undo simplify")
        self.assertIn("Kept 625 of 10,000", window.viewport.toast.text())
        # A colour and a normal came back with every point that survived.
        self.assertEqual(model.colors.shape, (625, 3))
        self.assertEqual(model.normals.shape, (625, 3))

        window.simplify_action.trigger()
        self.assertIsNone(model.unthinned)
        np.testing.assert_array_equal(model.points, points)
        self.assertEqual(window.simplify_action.text(), "Simplify")

    def test_it_refuses_a_second_thinning_while_one_runs(self):
        window = self.open_window()
        model = self.model_of(window, self.grid(0.5))
        started, release, calls = threading.Event(), threading.Event(), []
        self.addCleanup(release.set)
        thinning = self.held_thinning(started, release, calls)
        with self.asked(2.0), mock.patch.object(app.engine, "simplify_cloud", thinning):
            window.simplify_action.trigger()
            wait_until(lambda: started.is_set())
            self.assertTrue(window._simplifying)
            for tool in (window.simplify_action, window.fit_plane_action,
                         window.fit_cylinder_action, window.isolate_action):
                self.assertFalse(tool.isEnabled(), f"{tool.text()} was left live")
            # A disabled button cannot be pressed, so the guard is asked
            # directly: a second thinning must not reach the worker.
            window.simplify_model()
            self.assertIn("Still thinning", window.viewport.toast.text())
            self.assertEqual(calls, [2.0], "a second thinning was asked for")
            release.set()
            wait_until(lambda: not window._simplifying)
        self.assertEqual(calls, [2.0])
        self.assertEqual(len(model.points), 625)
        self.assertTrue(window.simplify_action.isEnabled())

    def test_a_failure_leaves_the_cloud_as_it_was(self):
        window = self.open_window()
        points = self.grid(0.5)
        model = self.model_of(window, points)

        def failing(_points, _colors, _normals, _voxel_mm):
            raise ValueError("the cubes are too small")

        with self.asked(2.0), mock.patch.object(app.engine, "simplify_cloud", failing):
            window.simplify_action.trigger()
            wait_until(lambda: not window._simplifying)
        self.assertEqual(len(model.points), len(points))
        self.assertIsNone(model.unthinned)
        self.assertIn("Simplify failed: ValueError: the cubes are too small",
                      window.viewport.toast.text())
        self.assertTrue(window.simplify_action.isEnabled())

    def test_a_cancelled_dialog_changes_nothing(self):
        window = self.open_window()
        points = self.grid(0.5)
        model = self.model_of(window, points)
        with self.asked(2.0, ok=False):
            window.simplify_action.trigger()
        QTest.qWait(50)
        self.assertEqual(len(model.points), len(points))
        self.assertIsNone(model.unthinned)
        self.assertFalse(window._simplifying)

    def test_a_cloud_already_one_to_a_cube_says_so(self):
        window = self.open_window()
        points = self.grid(5.0)  # 5 mm apart: cubes of 2 mm take nothing out
        model = self.model_of(window, points)
        with self.asked(2.0):
            window.simplify_action.trigger()
            wait_until(lambda: not window._simplifying)
        self.assertEqual(len(model.points), len(points))
        self.assertIsNone(model.unthinned)
        self.assertIn("Nothing to take out", window.viewport.toast.text())

    def test_the_dialog_offers_a_cube_from_the_clouds_own_spacing(self):
        window = self.open_window()
        points = self.grid(0.5)
        self.model_of(window, points)
        offered = {}

        def record(_parent, _title, _text, value, _low, _high, _decimals):
            offered["value"] = value
            return (value, False)  # cancel: the offer is what is being checked

        with mock.patch.object(app.QInputDialog, "getDouble", side_effect=record):
            window.simplify_action.trigger()
        spacing = engine.typical_spacing(points)
        self.assertAlmostEqual(offered["value"],
                               spacing * app.MainWindow.SIMPLIFY_SPACING_MULTIPLE, places=6)

    def test_the_fits_and_the_mesh_are_dropped_when_the_cloud_thins(self):
        # A plane fitted to the old points does not describe the new ones.
        window = self.open_window(engine.MockDepthSensor(320, 240, seed=1))
        window.fusion_action.setChecked(False)
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        window.scan_panel.complete()
        model = window.model_panel.current_model()
        before = len(model.points)
        window.fit("plane")
        wait_until(lambda: not window._fitting)
        self.assertTrue(model.session.primitives, "nothing was fitted to fit")
        model.surface = (model.points, model.points, np.zeros((1, 3), np.uint32))
        with self.asked(2.0):
            window.simplify_action.trigger()
            wait_until(lambda: not window._simplifying)
        self.assertLess(len(model.points), before, "nothing was taken out")
        self.assertFalse(model.session.primitives, "a stale fit survived the thinning")
        self.assertIsNone(model.surface, "a stale surface survived the thinning")

    def test_undoing_a_thinning_undoes_an_isolation_measured_against_it(self):
        window = self.open_window()
        points = self.grid(0.5)
        model = self.model_of(window, points)
        with self.asked(2.0):
            window.simplify_action.trigger()
            wait_until(lambda: not window._simplifying)
        # What isolation leaves behind, picked out of the thinned cloud: the
        # full cloud it was taken from no longer exists to go back to.
        model.whole = (model.points, model.colors, model.normals)
        window.simplify_action.trigger()
        self.assertIsNone(model.unthinned)
        self.assertIsNone(model.whole, "an isolation of points that are gone")
        np.testing.assert_array_equal(model.points, points)
        self.assertIn("Put back 10,000 points", window.viewport.toast.text())

    def test_a_thinning_that_comes_back_under_another_model_says_so(self):
        window = self.open_window()
        first = self.model_of(window, self.grid(0.5), name="First")
        self.model_of(window, self.grid(5.0), name="Second")
        started, release, calls = threading.Event(), threading.Event(), []
        self.addCleanup(release.set)
        thinning = self.held_thinning(started, release, calls)
        with self.asked(2.0), mock.patch.object(app.engine, "simplify_cloud", thinning):
            window.model_panel.models.setCurrentItem(window.model_panel.models.item(0))
            window.simplify_action.trigger()
            wait_until(lambda: started.is_set())
            # Another model is on screen by the time the first one comes back.
            window.model_panel.models.setCurrentItem(window.model_panel.models.item(1))
            release.set()
            wait_until(lambda: not window._simplifying)
        self.assertEqual(len(first.points), 625)
        self.assertIn("First: thinned to 625 points", window.viewport.toast.text())

    def test_the_button_waits_for_a_model_like_the_other_tools(self):
        window = self.open_window()
        self.assertFalse(window.simplify_action.isEnabled())


class InterchangeTests(WindowTestCase):
    """Scans from other tools and other scanners: opening them, and saving
    one where another tool can open it."""

    def scratch(self) -> Path:
        directory = Path(tempfile.mkdtemp(prefix="all3dscan-files-"))
        self.addCleanup(shutil.rmtree, directory, True)
        return directory

    def a_model(self, window) -> object:
        """A completed scan to save, from the stand-in camera."""
        self.scan(window, frames=3)
        window.scan_panel.complete()
        model = window.model_panel.current_model()
        self.assertIsNotNone(model.points, "the scan produced no cloud to save")
        return model

    def test_a_scan_can_be_saved_and_opened_again(self):
        window = self.open_window()
        model = self.a_model(window)
        for fmt in ("ply", "ply-text", "obj", "pcd", "asc"):
            written = window.save_scan(self.scratch() / "saved", format=fmt)
            self.assertTrue(written.exists(), f"{fmt} wrote nothing")
            opened = window.open_scan(written)
            self.assertIsNotNone(opened, f"{fmt} would not open again")
            self.assertEqual(len(opened.points), len(model.points), f"{fmt} changed the count")
            np.testing.assert_allclose(opened.points, model.points, atol=1e-3,
                                       err_msg=f"{fmt} moved the points")

    def test_an_opened_scan_gets_the_whole_toolchain(self):
        # The point of reading other scanners' files: everything the app does
        # after capture has to work on what comes in.
        window = self.open_window()
        model = self.a_model(window)
        written = window.save_scan(self.scratch() / "elsewhere.ply", format="ply")
        opened = window.open_scan(written)
        self.assertIs(window.model_panel.current_model(), opened)
        self.assertIsNotNone(opened.session, "an opened scan must be fittable")
        for action in window.rea_actions:
            if action is not window.export_step_action:
                self.assertTrue(action.isEnabled(), f"{action.text()} is dead on an opened scan")
        # It really fits, not just offers to.
        window.fit("plane")
        wait_until(lambda: not window._fitting, timeout_s=60)
        self.assertTrue(opened.session.primitives, "nothing could be fitted to the opened scan")
        self.assertTrue(window.export_step_action.isEnabled())
        # Meshing works on it too, by fitting a surface through the points
        # rather than melting depth views it does not have.
        self.assertTrue(window.mesh_action.isEnabled())
        self.assertIn("Fits one surface through the points", window.mesh_action.toolTip())
        window.mesh_action.trigger()
        wait_until(lambda: not window._meshing, timeout_s=180)
        self.assertIsNotNone(opened.surface, "no surface was fitted to the opened cloud")
        vertices, normals, triangles = opened.surface
        self.assertGreater(len(triangles), 100)
        self.assertEqual(normals.shape, vertices.shape)
        self.assertLess(triangles.max(), len(vertices))

    def test_a_file_with_no_normals_gets_normals_worked_out(self):
        # Plain columns of numbers carry no normals, and fitting needs them.
        window = self.open_window()
        model = self.a_model(window)
        written = window.save_scan(self.scratch() / "bare.asc", format="asc")
        # Rewrite it with the positions only, as a bare .xyz file would be.
        points = np.asarray(model.points)
        bare = written.with_suffix(".xyz")
        np.savetxt(bare, points, fmt="%.6f")
        opened = window.open_scan(bare)
        self.assertIsNotNone(opened)
        judged = np.linalg.norm(opened.normals, axis=1) > 0.5
        self.assertGreater(judged.mean(), 0.5,
                           "most points should have had a normal worked out")

    def test_a_mesh_saves_as_its_surface_and_a_cloud_as_its_points(self):
        window = self.open_window()
        self.a_model(window)
        window.mesh_action.trigger()
        wait_until(lambda: not window._meshing, timeout_s=120)
        model = window.model_panel.current_model()
        self.assertIsNotNone(model.surface, "no surface was built to save")
        directory = self.scratch()
        # STL holds triangles only, so it must get the surface.
        stl = window.save_scan(directory / "m.stl", format="stl")
        back = engine.read_scan(str(stl))
        self.assertIsNotNone(back["triangles"], "the STL has no triangles in it")
        self.assertEqual(len(back["triangles"]), len(model.surface[2]))
        # PCD holds no triangles, so it must get the cloud instead.
        pcd = window.save_scan(directory / "m.pcd", format="pcd")
        back = engine.read_scan(str(pcd))
        self.assertIsNone(back["triangles"])
        self.assertEqual(len(back["points"]), len(model.points))

    def test_a_cloud_will_not_pretend_to_be_an_stl(self):
        window = self.open_window()
        self.a_model(window)  # no mesh built
        with mock.patch.object(app.QMessageBox, "warning") as warned:
            self.assertIsNone(window.save_scan(self.scratch() / "c.stl", format="stl"))
        self.assertIn("mesh it first", warned.call_args[0][2])

    def test_a_file_that_is_not_a_scan_is_reported_not_swallowed(self):
        window = self.open_window()
        junk = self.scratch() / "notes.pdf"
        junk.write_bytes(b"%PDF-1.7 not a scan")
        with mock.patch.object(app.QMessageBox, "warning") as warned:
            self.assertIsNone(window.open_scan(junk))
        self.assertIn("not a scan format", warned.call_args[0][2])
        self.assertEqual(window.model_panel.models.count(), 0)

    def test_a_file_written_in_metres_is_offered_in_millimetres(self):
        window = self.open_window()
        model = self.a_model(window)
        tiny = self.scratch() / "metres.ply"
        engine.write_scan(str(tiny), np.asarray(model.points) / 1000.0, format="ply")
        for answer, factor in ((app.QMessageBox.StandardButton.Yes, 1.0),
                               (app.QMessageBox.StandardButton.No, 0.001)):
            with mock.patch.object(app.QMessageBox, "question", return_value=answer):
                opened = window.open_scan(tiny)
            np.testing.assert_allclose(opened.points,
                                       np.asarray(model.points) * factor, atol=1e-2,
                                       err_msg=f"answering {answer} scaled wrongly")

    def test_the_export_button_wakes_up_once_there_is_something_to_save(self):
        window = self.open_window()
        self.assertFalse(window.export_action.isEnabled(), "nothing to save yet")
        self.a_model(window)
        self.assertTrue(window.export_action.isEnabled(), "a scan should be saveable")
        with mock.patch.object(app.QFileDialog, "getSaveFileName",
                               return_value=(str(self.scratch() / "b.ply"), "")) as dialog:
            window.export_action.trigger()
        self.assertTrue(dialog.called, "the Export button did not offer to save")

    def test_saving_needs_a_model_and_says_so_rather_than_failing(self):
        window = self.open_window()
        self.assertIsNone(window.save_scan(self.scratch() / "nothing.ply", format="ply"))
        self.assertIn("no model to save", window.viewport.toast.text())


class ScannerListTests(unittest.TestCase):
    """Finding scanners on the USB bus and saying what can be done with
    each, against a stand-in /sys tree so no hardware is needed."""

    DEVICES = {"devices": [
        {"vendor": "Revopoint", "vendorId": "2207", "productId": "110c", "label": "POP4"},
        {"vendor": "Revopoint", "vendorId": "2207", "productId": "*", "label": "any Revopoint"},
        {"vendor": "Creality", "vendorId": "2bc5", "productId": "06da",
         "model": "Creality CR-Scan Otter", "label": "CR-Scan Otter"},
        {"vendor": "Einstar", "vendorId": "2231", "productId": "*", "enabled": False,
         "label": "unconfirmed"},
    ]}

    def bus(self, *ids) -> Path:
        """A stand-in /sys/bus/usb/devices holding these VID:PIDs."""
        root = Path(tempfile.mkdtemp(prefix="all3dscan-sysfs-"))
        self.addCleanup(shutil.rmtree, root, True)
        for at, (vendor, product) in enumerate(ids):
            device = root / f"1-{at}"
            device.mkdir()
            (device / "idVendor").write_text(f"{vendor}\n")
            (device / "idProduct").write_text(f"{product}\n")
        (root / "1-hub").mkdir()  # a hub has no idVendor at all
        return root

    def listing(self) -> Path:
        path = Path(tempfile.mkdtemp(prefix="all3dscan-devices-"))
        self.addCleanup(shutil.rmtree, path, True)
        listed = path / "devices.json"
        listed.write_text(json.dumps(self.DEVICES))
        return listed

    def found(self, *ids):
        return scanners.plugged_in(sysfs=self.bus(*ids), devices=self.listing())

    def test_a_scanner_it_can_drive_is_named_as_one(self):
        found = self.found(("2207", "110c"))
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].drivable)
        self.assertEqual(found[0].name, "Revopoint POP 4 (USB)")

    def test_a_scanner_it_cannot_drive_is_still_found_and_explained(self):
        found = self.found(("2bc5", "06da"))
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0].drivable)
        self.assertEqual(found[0].vendor, "Creality")
        why = found[0].why_not()
        self.assertIn("File → Open scan", why, "it has to say what does work")
        self.assertIn("2bc5:06da", why)

    def test_a_scanner_it_cannot_drive_is_named_by_model_when_known(self):
        # "Creality 06da" is what the id alone gives, which reads like a
        # failure. The list knows the model, so say it — and keep the id in
        # the explanation, since that is what a hardware issue needs.
        found = self.found(("2bc5", "06da"))
        self.assertEqual(found[0].name, "Creality CR-Scan Otter — cannot scan yet")
        self.assertIn("Creality CR-Scan Otter", found[0].why_not())
        self.assertIn("2bc5:06da", found[0].why_not())

    def test_a_model_the_list_does_not_name_is_not_invented(self):
        # The vendor-wide 2bc5 line covers models nobody has confirmed which
        # one is on the bus. Better the bare id than a confident wrong name.
        # (0c0b would not show this: that one is the Pika, which the app knows
        # it can open a camera on.)
        listing = {"devices": [
            {"vendor": "Creality", "vendorId": "2bc5", "productId": "*",
             "label": "perhaps a Ferret, perhaps a Raptor"},
        ]}
        path = self.listing()
        path.write_text(json.dumps(listing))
        found = scanners.plugged_in(sysfs=self.bus(("2bc5", "0712")), devices=path)
        self.assertEqual(found[0].name, "Creality 0712 — cannot scan yet")
        self.assertIn("2bc5:0712", found[0].why_not())

    def test_the_ones_it_can_drive_come_first(self):
        found = self.found(("2bc5", "06da"), ("2207", "110c"))
        self.assertEqual([s.drivable for s in found], [True, False])

    def test_an_exact_entry_beats_a_whole_vendor_one(self):
        # 2207:110c matches both the POP4 line and the vendor-wide line.
        found = self.found(("2207", "110c"))
        self.assertEqual(found[0].label, "POP4")

    def test_an_exact_entry_wins_wherever_it_sits_in_the_list(self):
        # 2207 is Rockchip's vendor id, and both Revopoint and Einstar use
        # it (issue #3: a live Einstar Rockit is 2207:2001). Listed after a
        # vendor-wide 2207 line, the Rockit's own line must still win, or
        # the Rockit is called a Revopoint.
        listing = {"devices": [
            {"vendor": "Revopoint", "vendorId": "2207", "productId": "*", "label": "any 2207"},
            {"vendor": "Einstar", "vendorId": "2207", "productId": "2001", "label": "Rockit"},
        ]}
        path = self.listing()
        path.write_text(json.dumps(listing))
        found = scanners.plugged_in(sysfs=self.bus(("2207", "2001"), ("2207", "9999")),
                                    devices=path)
        named = {s.product_id: (s.vendor, s.label) for s in found}
        self.assertEqual(named["2001"], ("Einstar", "Rockit"))
        self.assertEqual(named["9999"], ("Revopoint", "any 2207"))

    def test_the_shipped_list_names_an_einstar_rockit_as_one(self):
        # The real resources/devices.json, against both ids issue #3 gives:
        # 2001 seen on a live unit, 001f the one Einstar's software looks for.
        found = scanners.plugged_in(sysfs=self.bus(("2207", "2001"), ("2207", "001f"),
                                                   ("2207", "110c")))
        named = {s.product_id: s for s in found}
        for product in ("2001", "001f"):
            self.assertEqual(named[product].vendor, "Einstar", product)
            self.assertFalse(named[product].drivable, product)
        self.assertEqual(named["110c"].name, "Revopoint POP 4 (USB)")

    def test_a_vendor_wide_entry_still_names_an_unknown_model(self):
        found = self.found(("2207", "9999"))
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0].drivable)
        self.assertEqual(found[0].label, "any Revopoint")

    def test_an_entry_turned_off_is_not_matched(self):
        self.assertEqual(self.found(("2231", "0001")), [])

    def test_things_that_are_not_scanners_are_ignored(self):
        self.assertEqual(self.found(("1d6b", "0002"), ("046d", "c52b")), [])

    def test_a_missing_or_broken_device_list_does_not_stop_the_app(self):
        missing = Path(tempfile.mkdtemp(prefix="all3dscan-none-")) / "gone.json"
        self.addCleanup(shutil.rmtree, missing.parent, True)
        self.assertEqual(scanners.known_devices(missing), [])
        broken = missing.with_name("broken.json")
        broken.write_text("{not json at all")
        self.assertEqual(scanners.known_devices(broken), [])

    def test_a_sysfs_that_cannot_be_read_gives_nothing_rather_than_raising(self):
        self.assertEqual(scanners.usb_devices(Path("/no/such/place")), [])


class ScannerListInTheWindowTests(WindowTestCase):
    """What the window does with a scanner it cannot drive."""

    def other(self, vendor="Creality", vendor_id="2bc5", product_id="06da"):
        return scanners.Scanner(vendor_id, product_id, vendor, "CR-Scan Otter")

    def test_a_scanner_it_cannot_drive_is_listed_not_hidden(self):
        window = self.open_window()
        with mock.patch.object(scanners, "plugged_in", return_value=[self.other()]):
            window._look_for_scanners()
        self.assertIn("Creality 06da — cannot scan yet", items(window.scan_panel.device))

    def test_picking_it_says_what_does_work_instead_of_failing(self):
        window = self.open_window()
        with mock.patch.object(scanners, "plugged_in", return_value=[self.other()]):
            window._look_for_scanners()
        device = window.scan_panel.device
        device.setCurrentIndex(device.findData("2bc5:06da"))
        QTest.qWait(20)
        self.assertIn("no Linux protocol yet", window._connection.text())
        self.assertEqual(window.scan_panel.connection.text(), "Cannot scan")
        self.assertIn("File → Open scan", window.viewport.warning.text())
        self.assertFalse(window.scan_panel.new_scan_button.isEnabled())

    def test_one_that_goes_away_is_taken_off_the_list(self):
        window = self.open_window()
        with mock.patch.object(scanners, "plugged_in", return_value=[self.other()]):
            window._look_for_scanners()
        device = window.scan_panel.device
        device.setCurrentIndex(device.findData("2bc5:06da"))
        with mock.patch.object(scanners, "plugged_in", return_value=[]):
            window._look_for_scanners()
        self.assertEqual(device.findData("2bc5:06da"), -1, "it should be gone from the list")
        self.assertNotEqual(window.scan_panel.device_key, "2bc5:06da",
                            "the selection should move off a scanner that unplugged")

    def test_the_scanner_list_stays_usable_with_nothing_connected(self):
        # It is where the app says which scanners it can see, so it must not
        # grey out just because none of them can be scanned from.
        window = self.open_window(present=False)
        self.assertTrue(window.scan_panel.device.isEnabled())


class CloudSurfaceTests(WindowTestCase):
    """Fitting a surface through a cloud that has no depth views behind it."""

    def ball(self, radius=25.0, across=48):
        points, normals = [], []
        for i in range(across):
            for j in range(across):
                theta = np.pi * (i + 0.5) / across
                phi = 2 * np.pi * j / across
                n = np.array([np.sin(theta) * np.cos(phi), np.sin(theta) * np.sin(phi),
                              np.cos(theta)])
                points.append(n * radius)
                normals.append(n)
        return (np.asarray(points, np.float32), np.asarray(normals, np.float32))

    def test_a_ball_of_points_comes_back_the_right_size(self):
        points, normals = self.ball(25.0)
        built = engine.cloud_surface(points, normals, detail=8, trim=0.0)
        vertices = built["vertices"]
        across = vertices.max(0) - vertices.min(0)
        np.testing.assert_allclose(across, 50.0, atol=1.5,
                                   err_msg=f"a 25 mm ball came back {across}")
        self.assertGreater(len(built["triangles"]), 1000)

    def test_trimming_cuts_the_surface_it_invented_over_a_hole(self):
        # Half a ball: the fit closes over the missing half, and trimming is
        # what takes that invented part off again.
        points, normals = self.ball(25.0)
        front = points[:, 2] > 0
        whole = engine.cloud_surface(points[front], normals[front], detail=8, trim=0.0)
        cut = engine.cloud_surface(points[front], normals[front], detail=8, trim=0.25)
        self.assertEqual(whole["trimmed_triangles"], 0)
        self.assertGreater(cut["trimmed_triangles"], 0)
        self.assertLess(len(cut["triangles"]), len(whole["triangles"]))
        self.assertGreater(len(cut["triangles"]), 200, "trimming ate the surface")

    def test_it_refuses_a_cloud_too_small_to_be_a_surface(self):
        points, normals = self.ball(10.0, across=4)
        with self.assertRaises(ValueError) as refused:
            engine.cloud_surface(points, normals)
        self.assertIn("too few", str(refused.exception))

    def test_it_refuses_normals_that_do_not_match_the_points(self):
        points, normals = self.ball(25.0, across=12)
        with self.assertRaises(ValueError):
            engine.cloud_surface(points, normals[:10])

    def test_a_failure_is_reported_and_does_not_wedge_the_button(self):
        window = self.open_window()
        model = app.ScanModel("Tiny", {"Model name": "Tiny", "Points": "4"},
                              np.zeros((4, 3), np.float32),
                              np.zeros((4, 3), np.uint8),
                              np.zeros((4, 3), np.float32))
        window.model_panel.add_model(model)
        window.mesh_action.trigger()
        wait_until(lambda: not window._meshing, timeout_s=60)
        self.assertIsNone(model.surface)
        self.assertTrue(window.mesh_action.isEnabled(), "the button stayed stuck")


class SettingsTests(WindowTestCase):
    """The Settings window: what the 3D view is drawn with."""

    def dialog(self, window, settings=None):
        from settings_dialog import SettingsDialog
        import graphics as g
        chosen = SettingsDialog(settings or g.Graphics(), window, gpu="Test GPU")
        self.addCleanup(chosen.deleteLater)
        return chosen

    def test_it_sits_in_the_menu_bar_before_help(self):
        # Settings is reached while scanning; Help is read once.
        window = self.open_window()
        names = [a.text() for a in window.menuBar().actions()]
        self.assertEqual(names[-3:], ["&Settings…", "&Help", "&About"])

    def test_a_preset_sets_the_choices_below_it(self):
        import graphics as g
        window = self.open_window()
        chosen = self.dialog(window)
        chosen.presets.choose("Performance")
        self.assertEqual(chosen.settings().antialiasing, 0)
        self.assertFalse(chosen.settings().eye_dome)
        chosen.presets.choose("Quality")
        self.assertEqual(chosen.settings().antialiasing, 8)
        self.assertTrue(chosen.settings().eye_dome)
        self.assertEqual(g.matching_preset(chosen.settings()), "Quality")

    def test_changing_a_choice_by_hand_makes_it_custom(self):
        window = self.open_window()
        chosen = self.dialog(window)
        chosen.presets.choose("Quality")
        chosen.eye_dome.setChecked(False)
        self.assertEqual(chosen.presets.chosen_key(), "Custom")

    def test_apply_hands_back_the_settings_without_closing(self):
        window = self.open_window()
        chosen = self.dialog(window)
        got = []
        chosen.applied.connect(got.append)
        chosen.presets.choose("Performance")
        chosen.apply_button.click()
        self.assertEqual(len(got), 1)
        self.assertFalse(got[0].eye_dome)
        # Apply does not close it: a change can be seen against the scan
        # behind and then thought better of.
        self.assertEqual(chosen.result(), 0)
        # Having applied, there is nothing further to apply.
        self.assertFalse(chosen.apply_button.isEnabled())
        # OK is what closes it, handing the settings back once more.
        chosen.buttons.accepted.emit()
        self.assertEqual(len(got), 2)
        self.assertEqual(chosen.result(), int(app.QDialog.DialogCode.Accepted))

    def test_cancel_hands_back_nothing(self):
        window = self.open_window()
        chosen = self.dialog(window)
        got = []
        chosen.applied.connect(got.append)
        chosen.presets.choose("Performance")
        chosen.reject()
        self.assertEqual(got, [])

    def test_the_settings_reach_the_3d_view(self):
        import graphics as g
        window = self.open_window()
        window._use_graphics(g.Graphics(eye_dome=False, splat_mm=5.0,
                                        eye_dome_strength=20.0))
        view = window.viewport.view3d
        self.assertFalse(view.renderer.halo.wanted)
        self.assertAlmostEqual(view.splat_mm, 5.0)
        self.assertAlmostEqual(view.renderer.halo.strength, 20.0)

    def test_what_needs_a_restart_says_so(self):
        import graphics as g
        window = self.open_window()
        chosen = self.dialog(window, g.Graphics(antialiasing=4, window_system="automatic"))
        self.assertNotIn("Applies after a restart", chosen.restart_note.text())
        chosen.antialiasing.setCurrentIndex(chosen.antialiasing.findData(8))
        self.assertIn("smoothing", chosen.restart_note.text())
        chosen.window_system.choose("x11")
        self.assertIn("the window system", chosen.restart_note.text())

    def test_settings_out_of_range_are_brought_back_rather_than_breaking_it(self):
        import graphics as g
        silly = g.Graphics(antialiasing=999, eye_dome_strength=-40.0, splat_mm=0.0,
                           point_budget=1, window_system="plan9").tidy()
        self.assertIn(silly.antialiasing, g.ANTIALIASING)
        self.assertGreaterEqual(silly.eye_dome_strength, 0.0)
        self.assertGreater(silly.splat_mm, 0.0)
        self.assertGreaterEqual(silly.point_budget, 50_000)
        self.assertEqual(silly.window_system, "automatic")

    def test_the_window_system_choice_becomes_a_platform_name(self):
        import graphics as g
        self.assertIsNone(g.platform_override(g.Graphics(window_system="automatic")))
        self.assertEqual(g.platform_override(g.Graphics(window_system="x11")), "xcb")
        self.assertEqual(g.platform_override(g.Graphics(window_system="wayland")), "wayland")


class ColourOverlayTests(WindowTestCase):
    """Drawing the scan over the colour camera, through the scanner's own
    calibration, so it lands on the object it was measured from."""

    #: This POP 4's own numbers, read off it on 2026-10-30.
    CALIBRATION = {
        "fx": 1557.55, "fy": 1557.55, "cx": 633.89, "cy": 518.03,
        "distortion": [0.12374, -0.60751, -0.0003, -0.00024, 1.091],
        "rotation": [0.99517, -0.00260, -0.09809, 0.00234, 0.99999, -0.00274,
                     0.09810, 0.00249, 0.99517],
        "translation": [-24.033, 0.027, -2.404], "width": 1280, "height": 1024,
    }

    def test_a_point_ahead_lands_on_the_colour_image(self):
        points = np.array([[0.0, 0.0, 400.0], [30.0, 20.0, 380.0]], np.float32)
        pixels, landed = engine.project_to_color(points, self.CALIBRATION)
        self.assertEqual(pixels.shape, (2, 2))
        self.assertTrue(landed.all(), pixels)
        for u, v in pixels:
            self.assertTrue(0 <= u < 1280 and 0 <= v < 1024, (u, v))

    def test_a_point_behind_the_camera_is_marked_as_nowhere(self):
        points = np.array([[0.0, 0.0, -300.0]], np.float32)
        pixels, landed = engine.project_to_color(points, self.CALIBRATION)
        self.assertFalse(landed[0])
        self.assertTrue(np.isnan(pixels[0]).all())

    def test_right_in_the_scan_is_right_in_the_picture(self):
        points = np.array([[-40.0, 0.0, 400.0], [0.0, 0.0, 400.0],
                           [40.0, 0.0, 400.0]], np.float32)
        pixels, _ = engine.project_to_color(points, self.CALIBRATION)
        self.assertLess(pixels[0, 0], pixels[1, 0])
        self.assertLess(pixels[1, 0], pixels[2, 0])

    def test_a_calibration_missing_a_number_is_refused(self):
        short = dict(self.CALIBRATION)
        del short["cx"]
        with self.assertRaises(ValueError) as refused:
            engine.project_to_color(np.zeros((1, 3), np.float32), short)
        self.assertIn("cx", str(refused.exception))
        wrong = dict(self.CALIBRATION, rotation=[1.0, 0.0, 0.0])
        with self.assertRaises(ValueError):
            engine.project_to_color(np.zeros((1, 3), np.float32), wrong)

    def test_the_toggle_waits_for_a_scanner(self):
        window = self.open_window()
        self.assertFalse(window.camera_panel.ar_button.isEnabled())
        self.connect_pop4(window)
        self.assertTrue(window.camera_panel.ar_button.isEnabled())

    def test_turning_it_on_draws_the_scan_over_the_camera(self):
        window = self.open_window()
        self.connect_pop4(window)
        window._color_calibration = self.CALIBRATION
        preview = window.camera_panel.rgb_view
        self.assertIsNone(preview.overlay_points(), "nothing should be drawn yet")
        window.camera_panel.ar_button.setChecked(True)
        self.scan(window, frames=3)
        wait_until(lambda: preview.overlay_points() is not None, timeout_s=30)
        drawn = preview.overlay_points()
        self.assertGreater(len(drawn), 50)
        # Everything drawn is on the picture; the rest was dropped.
        self.assertTrue(((drawn[:, 0] >= 0) & (drawn[:, 0] < 1280)).all())
        self.assertTrue(((drawn[:, 1] >= 0) & (drawn[:, 1] < 1024)).all())
        window.scan_panel.cancel()

    def test_with_no_calibration_it_draws_nothing_rather_than_guessing(self):
        window = self.open_window()
        self.connect_pop4(window)
        window._color_calibration = None
        window.camera_panel.ar_button.setChecked(True)
        self.scan(window, frames=3)
        QTest.qWait(200)
        self.assertIsNone(window.camera_panel.rgb_view.overlay_points())
        window.scan_panel.cancel()

    def test_losing_the_scanner_takes_the_toggle_with_it(self):
        window = self.open_window()
        self.connect_pop4(window)
        window.camera_panel.ar_button.setChecked(True)
        window.camera_panel.set_pop4(False)
        self.assertFalse(window.camera_panel.ar_button.isChecked())
        self.assertFalse(window.camera_panel.ar_button.isEnabled())


class MarkerSheetTests(WindowTestCase):
    """Handing out the printable marker sheet."""

    def test_it_is_offered_under_help(self):
        window = self.open_window()
        help_menu = next(m for m in window.menuBar().actions() if m.text() == "&Help")
        names = [a.text() for a in help_menu.menu().actions() if a.text()]
        self.assertIn("Printable &marker sheet…", names)

    def test_the_sheet_ships_with_the_app(self):
        from common import MARKER_SHEETS
        sheet = MARKER_SHEETS / app.MainWindow.MARKER_SHEET
        self.assertTrue(sheet.is_file(), f"{sheet} is missing")
        # A PDF, and not an empty one.
        self.assertEqual(sheet.read_bytes()[:5], b"%PDF-")
        self.assertGreater(sheet.stat().st_size, 2_000)

    def test_it_is_the_scattered_sheet_not_the_grid(self):
        # A grid of markers repeats itself, so it is kept only to compare
        # against. Handing it out would be handing out the broken one.
        self.assertIn("scattered", app.MainWindow.MARKER_SHEET)

    def test_saving_it_writes_a_pdf_where_asked(self):
        window = self.open_window()
        into = Path(tempfile.mkdtemp(prefix="all3dscan-markers-"))
        self.addCleanup(shutil.rmtree, into, True)
        with mock.patch.object(app.QMessageBox, "question",
                               return_value=app.QMessageBox.StandardButton.Close):
            written = window.save_marker_sheet(into / "sheet.pdf")
        self.assertIsNotNone(written)
        self.assertTrue(written.is_file())
        self.assertEqual(written.read_bytes()[:5], b"%PDF-")

    def test_choosing_to_open_it_hands_it_to_the_system(self):
        window = self.open_window()
        into = Path(tempfile.mkdtemp(prefix="all3dscan-markers-"))
        self.addCleanup(shutil.rmtree, into, True)
        with mock.patch.object(app.QMessageBox, "question",
                               return_value=app.QMessageBox.StandardButton.Open), \
             mock.patch.object(app.QDesktopServices, "openUrl") as opened:
            window.save_marker_sheet(into / "sheet.pdf")
        self.assertTrue(opened.called)

    def test_a_missing_sheet_is_reported_rather_than_written_empty(self):
        window = self.open_window()
        into = Path(tempfile.mkdtemp(prefix="all3dscan-markers-"))
        self.addCleanup(shutil.rmtree, into, True)
        with mock.patch.object(app.MainWindow, "MARKER_SHEET", "not_there.pdf"), \
             mock.patch.object(app.QMessageBox, "warning") as warned:
            self.assertIsNone(window.save_marker_sheet(into / "sheet.pdf"))
        self.assertTrue(warned.called)
        self.assertFalse((into / "sheet.pdf").exists())


class LiveMeshTests(WindowTestCase):
    """Melting a rough surface while the scan is still running."""

    def test_it_is_off_until_asked_for(self):
        window = self.open_window()
        self.assertFalse(window.live_mesh_action.isChecked())
        self.assertTrue(window.live_mesh_action.isEnabled(),
                        "it is a setting for the scan to come, not a model tool")

    def test_it_waits_for_enough_views_to_be_worth_the_frames(self):
        window = self.open_window()
        window.live_mesh_action.setChecked(True)
        self.scan(window, frames=2)
        # Two frames cannot have built up the views it needs.
        self.assertFalse(window._meshing)
        window.scan_panel.cancel()

    def test_it_does_not_ask_again_while_one_is_being_built(self):
        window = self.open_window()
        window.live_mesh_action.setChecked(True)
        window._meshing = True
        asked = []
        window.surface_requested.connect(lambda *a: asked.append(a))
        window._offer_live_mesh()
        self.assertEqual(asked, [], "it asked for a second surface mid-build")

    def test_it_leaves_a_gap_between_surfaces(self):
        window = self.open_window()
        window.live_mesh_action.setChecked(True)
        window._last_live_mesh = time.perf_counter()  # one just went
        asked = []
        window.surface_requested.connect(lambda *a: asked.append(a))
        window._offer_live_mesh()
        self.assertEqual(asked, [], "it asked again with no gap")

    def a_surface(self):
        vertices = np.array([[0, 0, 300], [10, 0, 300], [0, 10, 300]], np.float32)
        return (vertices, vertices, np.array([[0, 1, 2]], np.uint32))

    def test_a_live_surface_is_shown_but_not_kept(self):
        # It is a look at progress, not a result: it must not be hung on a
        # model, or the finished surface would be the rough one.
        window = self.open_window()
        model = app.ScanModel("Scan", {"Model name": "Scan"},
                              np.zeros((4, 3), np.float32),
                              np.zeros((4, 3), np.uint8),
                              np.zeros((4, 3), np.float32))
        window.model_panel.add_model(model)
        window.live_mesh_action.setChecked(True)
        self.scan(window, frames=1)
        window._on_surface_ready(self.a_surface(), None)   # a live one
        self.assertIsNone(model.surface, "a live surface was kept as the scan's")
        self.assertEqual(window.viewport.view3d.triangle_count, 1)
        window.scan_panel.cancel()

    def test_one_that_arrives_after_the_scan_is_not_laid_over_the_model(self):
        # A live surface asked for mid-scan can come back after Complete.
        # Drawing it then would stand the rough surface in for the real one.
        window = self.open_window()
        window.live_mesh_action.setChecked(True)
        self.scan(window, frames=1)
        window.scan_panel.complete()
        QTest.qWait(100)
        window._on_surface_ready(self.a_surface(), None)
        self.assertEqual(window.viewport.view3d.triangle_count, 0,
                         "a stale live surface was drawn over the finished scan")

    def test_turning_it_off_puts_the_cloud_back(self):
        window = self.open_window()
        window.live_mesh_action.setChecked(True)
        self.scan(window, frames=1)
        window._on_surface_ready(self.a_surface(), None)
        self.assertEqual(window.viewport.view3d.triangle_count, 1)
        window.live_mesh_action.setChecked(False)
        self.assertEqual(window.viewport.view3d.triangle_count, 0,
                         "the rough surface stayed after it stopped being updated")
        window.scan_panel.cancel()

    def test_pressing_mesh_while_one_is_melting_says_so(self):
        window = self.open_window()
        model = app.ScanModel("Scan", {"Model name": "Scan"},
                              np.zeros((4, 3), np.float32),
                              np.zeros((4, 3), np.uint8),
                              np.zeros((4, 3), np.float32))
        window.model_panel.add_model(model)
        window._meshing = True
        window.build_surface()
        self.assertIn("Still melting", window.viewport.toast.text())


class ShippedTests(unittest.TestCase):
    """The window as the launcher starts it: the POP 4 and nothing else.

    A scan of the stand-in camera is a scan of nothing, so it is not offered
    unless the app is started with --mock.

    What is on the USB bus of the machine running these is not part of the app
    under test, so each test says what is on that bus instead of asking the
    kernel: otherwise a scanner sitting on the bench decides whether the POP 4
    is the only scanner listed, and the answer changes between runs."""

    def open_window(self, present=True, on_bus=()) -> app.MainWindow:
        self.pop4 = FakePop4()
        self.present = present
        looking = mock.patch.object(scanners, "plugged_in",
                                    lambda *args, **kwargs: list(on_bus))
        looking.start()
        self.addCleanup(looking.stop)
        window = app.MainWindow(open_pop4=lambda: self.pop4,
                                pop4_present=lambda: self.present)
        self.addCleanup(window.close)
        window.show()
        QTest.qWait(20)
        return window

    def pika(self) -> scanners.Scanner:
        """The bench unit as `plugged_in` reports it: recognised, not drivable."""
        return scanners.Scanner("2bc5", "0c0b", "Creality",
                                "Creality Pika (Orbbec module, lsusb 2bc5:0c0b)",
                                "Creality Pika")

    def test_the_pop4_is_the_only_scanner_listed(self):
        window = self.open_window()
        self.assertEqual(items(window.scan_panel.device), ["Revopoint POP 4 (USB)"])
        self.assertTrue(window.scan_panel.pop4)

    def test_a_pika_on_the_bus_is_listed_for_preview_without_taking_the_scan(self):
        # The unit is on the bus while these run. Its camera can be opened and
        # watched, so it is offered — but named for what picking it does, and
        # without taking the selection away from the one scanner a scan can
        # actually be taken with.
        window = self.open_window(on_bus=[self.pika()])
        listed = items(window.scan_panel.device)
        self.assertIn("Revopoint POP 4 (USB)", listed)
        self.assertIn("Creality Pika (infrared preview)", listed)
        self.assertTrue(window.scan_panel.pop4,
                        "a scanner this cannot scan with took the selection")
        self.assertFalse(self.pika().drivable)
        self.assertTrue(self.pika().previewable)
        self.assertEqual(self.pika().item_key, "pika")

    def test_with_no_scanner_it_says_so_and_will_not_scan(self):
        window = self.open_window(present=False)
        self.assertIn("No scanner", window._connection.text())
        self.assertEqual(window.scan_panel.connection.text(), "No scanner")
        self.assertFalse(window.scan_panel.connection_ok)
        self.assertFalse(window.scan_panel.new_scan_button.isEnabled())

    def test_it_opens_a_scanner_that_is_on_the_bus_without_being_asked(self):
        window = self.open_window()
        for _ in range(2):  # the second look, which is what opens it
            window._check_pop4_present()
        wait_until(lambda: window._pop4 and window.scan_panel.new_scan_button.isEnabled())
        self.assertIn("Revopoint POP 4 TEST0001 connected", window._connection.text())

    def test_a_replug_reconnects_however_often_it_has_failed_before(self):
        window = self.open_window(present=False)
        window._reconnects = window.MAX_RECONNECTS  # every try used up
        for _ in range(window.ABSENT_LOOKS + 1):
            window._check_pop4_present()
        self.assertEqual(window._reconnects, 0)  # off the bus, so a fresh set
        self.present = True
        for _ in range(2):
            window._check_pop4_present()
        wait_until(lambda: window._pop4)

    def test_a_scanner_that_will_not_open_leaves_the_window_waiting(self):
        self.pop4 = FakePop4()
        window = self.open_window()
        self.pop4 = OSError("POP 4: no 640x2560 capture node")
        for _ in range(2):
            window._check_pop4_present()
        wait_until(lambda: "disconnected" in window._connection.text())
        self.assertFalse(window.scan_panel.new_scan_button.isEnabled())


class FakePika:
    """Stands in for engine.PikaSensor, so no test touches a real scanner: the
    two buffers of a frame period in the order the driver gave them up, and the
    projector's gates, each call recorded.

    It answers the way the unit does — capture() gives the period's first buffer
    and the second one is read off the sensor afterwards — because that is what
    the app has to get right about the engine's API."""

    backend = "Creality Pika (fake)"
    width = height = 8
    fps = 10
    last_error = ""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.closed = False
        self.connected = True
        self.frame_index = 0
        self.gap_us = 3100
        self.levels_alternate = True
        # The bench unit alternates which buffer of a period is brighter from
        # one period to the next. Tests that want that behaviour turn it on;
        # tests that only need one stable pair leave it off.
        self.alternate = False
        self.dropped_buffers = 0
        self.errored_buffers = 0
        self.sequence_gaps = 0
        self.missing_buffers = 0
        # What the driver stamped the newest buffer with. Nothing here is
        # damaged, and the app does not read it; it is on the fake because it is
        # on the sensor.
        self.last_buffer_flags = 0
        self.pair_threshold_us = 60_000
        # What the device itself calls each buffer of the newest period. Nothing
        # by default: the fake answers the way a unit that reports no metadata
        # does, which is the case the app has to be honest about rather than
        # paper over.
        self.exposure_slots = None
        self.exposure_slots_validated = False
        self.metadata_error = ""
        self.metadata_window_us = 0
        self.gates: list[tuple[int, int]] = []  # what the unit holds
        self.refused: list[tuple[int, str]] = []
        self.left_off: list[tuple[int, int, int]] = []
        self._first = np.zeros((self.height, self.width), np.uint8)
        self._second = np.zeros((self.height, self.width), np.uint8)
        self._difference = np.zeros((self.height, self.width), np.int16)

    def capture(self, timeout_ms: int = 1000):
        if not self.connected:
            self.last_error = "the depth node went away"
            return None
        self.calls.append(("capture", timeout_ms))
        self.frame_index += 1
        if self.alternate and self.frame_index % 2 == 0:
            self._first = np.full((self.height, self.width), 200, np.uint8)
            self._second = np.full((self.height, self.width), 20, np.uint8)
            self._difference = np.full((self.height, self.width), -180, np.int16)
        else:
            self._first = np.full((self.height, self.width), 20, np.uint8)
            self._second = np.full((self.height, self.width), 200, np.uint8)
            self._difference = np.full((self.height, self.width), 180, np.int16)
        return self._first

    def second(self):
        return self._second

    def difference(self):
        return self._difference

    def probe_illumination(self):
        """What the last program left behind, which is what the app asks the
        unit for the moment it has it."""
        self.calls.append(("probe",))
        return list(self.gates)

    def illuminate(self, preset: str) -> None:
        self.calls.append(("illuminate", preset))
        self.gates = [(1, 0 if preset == "off" else 1)]

    def dark(self) -> None:
        self.calls.append(("dark",))
        self.gates = [(prop, 0) for prop, _ in self.gates]

    def set_exposure(self, value: int) -> None:
        self.calls.append(("set_exposure", value))

    @property
    def lit(self) -> bool:
        return any(value for _, value in self.gates)

    @property
    def lit_gates(self) -> list[int]:
        return [prop for prop, value in self.gates if value]

    @property
    def illumination(self) -> list[tuple[int, int]]:
        return list(self.gates)

    @property
    def illumination_refusals(self) -> list[tuple[int, str]]:
        return list(self.refused)

    @property
    def unrestored_illumination(self) -> list[tuple[int, int, int]]:
        return list(self.left_off)

    def close(self) -> None:
        self.dark()
        self.closed = True
        self.connected = False


class FakePikaColor:
    """Stands in for engine.PikaColorSensor, so no test touches a real
    scanner: the colour node's JPEG frames, exactly as the unit delivers
    them - bytes, not pixels, because that is what the engine hands over
    (measured 2026-12-09: the RG node enumerates YUYV but only MJPG
    streams). The fixture is a genuine JPEG, so the window's decode path
    runs for real here too."""

    width = 8
    height = 6
    fps = 10
    backend = "fake"
    last_error = ""

    def __init__(self, corrupt_first: int = 0) -> None:
        import io

        from PIL import Image

        self.closed = False
        self.connected = True
        self.captures = 0
        self.corrupt_first = corrupt_first
        buffer = io.BytesIO()
        Image.fromarray(np.zeros((self.height, self.width, 3), np.uint8),
                        ).save(buffer, format="JPEG")
        self.jpeg = buffer.getvalue()

    def capture(self, timeout_ms: int = 1000):
        self.captures += 1
        if not self.connected:
            self.last_error = "the colour node went away"
            return None
        if self.captures <= self.corrupt_first:
            # The frame that arrives while the depth stream is running is
            # sometimes corrupt; the engine reports it as "not a JPEG" and
            # returns None (measured 2026-12-09).
            self.last_error = ("the colour node sent 158488 bytes that are "
                               "not a JPEG")
            return None
        return self.jpeg

    def close(self) -> None:
        self.closed = True
        self.connected = False


class PikaPreviewTests(unittest.TestCase):
    """The Pika picked from the scanner list: opened, watched, never scanned
    with.

    Nothing decodes the Pika's laser lines into millimetres, so the whole of
    what this app may do with one is look through its depth camera and drive
    its projector. These tests are what keep that from turning into a scan by
    accident: the two feeds, the illumination read-back, and the scan controls
    staying out of reach while a Pika is what is open."""

    def pika_on_bus(self) -> scanners.Scanner:
        """The bench unit as `plugged_in` reports it: previewable, not drivable."""
        return scanners.Scanner("2bc5", "0c0b", "Creality",
                                "Creality Pika (Orbbec module, lsusb 2bc5:0c0b)",
                                "Creality Pika")

    def open_window(self, autostart_pika=False) -> app.MainWindow:
        self.pika_sensor = FakePika()
        self.pika_color = FakePikaColor()
        looking = mock.patch.object(scanners, "plugged_in",
                                    lambda *args, **kwargs: [self.pika_on_bus()])
        looking.start()
        self.addCleanup(looking.stop)
        window = app.MainWindow(engine.MockDepthSensor(160, 120, seed=1),
                                open_pop4=lambda: FakePop4(),
                                pop4_present=lambda: False,
                                open_pika=lambda: self.pika_sensor,
                                open_pika_color=lambda: self.pika_color,
                                autostart_pika=autostart_pika)
        self.addCleanup(window.close)
        window.show()
        QTest.qWait(20)
        return window

    def pick_pika(self, window: app.MainWindow) -> None:
        at = window.scan_panel.device.findData("pika")
        self.assertGreaterEqual(at, 0, "the Pika was not offered in the scanner list")
        window.scan_panel.device.setCurrentIndex(at)
        wait_until(lambda: window._pika)

    def test_picking_the_pika_opens_its_camera_without_offering_a_scan(self):
        window = self.open_window()
        self.pick_pika(window)
        self.assertIn(("probe",), self.pika_sensor.calls,
                      "opened but never read back: what it left lit is unknown")
        self.assertIn("preview only", window._connection.text().lower())
        self.assertTrue(window.camera_panel.pika_box.isVisible())
        self.assertFalse(window.camera_panel.exposure_box.isEnabled(),
                         "the POP 4's exposure was offered over the Pika")
        self.assertFalse(window.scan_panel.new_scan_button.isEnabled(),
                         "a scan was offered with a scanner that cannot be scanned with")

    def start_live_session(self, window: app.MainWindow) -> None:
        """Starts a live debug-log session with the log redirected to a temp
        folder, so the toggle's new_session() does not litter the repo's
        debug_logs/. Stereo is on because it needs no calibration to start."""
        import pika_debug_log
        log_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, log_dir, True)
        window._debug_log = pika_debug_log.LiveDebugLog(root=log_dir)
        window._live_stereo = True
        window._live_calibration = None
        window._on_pika_live_toggled(True)

    def test_the_colour_camera_gives_the_log_one_frame_not_a_stream(self):
        """The Pika's colour camera is not streamed: a continuous capture was
        measured (2026-12-09) to make the *projected* laser lines flicker, so
        the window grabs exactly one frame when a debug-log session starts,
        keeps it for the session's entries, and lets the node go. Looking
        through the Pika alone grabs nothing, and the infrared preview carries
        on untouched throughout."""
        window = self.open_window()
        self.pick_pika(window)
        # Nothing is grabbed while merely looking through the Pika: the node is
        # only opened for a log session's one frame, and there is no live pane.
        self.assertIsNone(window._pika_color_jpeg)
        self.assertFalse(self.pika_color.closed,
                         "the colour node was opened before any session asked")
        self.assertFalse(window.camera_panel.pika_color_view.isVisible())
        self.start_live_session(window)
        wait_until(lambda: window._pika_color_jpeg is not None)
        self.assertEqual(self.pika_color.jpeg, window._pika_color_jpeg)
        self.assertEqual(self.pika_color.captures, 1,
                         "more than one frame was grabbed for the session")
        self.assertTrue(self.pika_color.closed,
                         "the colour node was left open after the one frame")
        self.assertTrue(window._live_recon_active, "the session did not start")

    def test_closing_the_window_lets_the_depth_camera_go_and_joins_the_grab(
            self):
        """The colour node is already gone by the time the window closes (it
        was let go after the session's one frame), and closing the window joins
        the grab thread and releases the depth camera without complaint."""
        window = self.open_window()
        self.pick_pika(window)
        self.start_live_session(window)
        wait_until(lambda: window._pika_color_jpeg is not None)
        window.close()
        QTest.qWait(50)
        self.assertTrue(self.pika_color.closed)
        self.assertTrue(self.pika_sensor.closed)

    def test_a_colour_camera_that_refuses_to_open_is_said_and_ignored(self):
        """Best-effort means best-effort: a colour node that will not open -
        held by another program, or absent - costs the session's context frame
        and nothing else. The session and the infrared preview carry on as if
        nothing had happened, which is the whole reason the colour camera is
        grabbed beside the depth one and never in its place."""
        self.pika_sensor = FakePika()
        window = app.MainWindow(engine.MockDepthSensor(160, 120, seed=1),
                                open_pop4=lambda: FakePop4(),
                                pop4_present=lambda: False,
                                open_pika=lambda: self.pika_sensor,
                                open_pika_color=self._no_colour_camera)
        self.addCleanup(window.close)
        window.show()
        QTest.qWait(20)
        at = window.scan_panel.device.findData("pika")
        self.assertGreaterEqual(at, 0)
        window.scan_panel.device.setCurrentIndex(at)
        wait_until(lambda: window._pika)
        wait_until(lambda: window._pika_shot is not None)  # infrared carried on
        self.start_live_session(window)
        if window._color_grab_thread is not None:
            window._color_grab_thread.join(timeout=2.0)
        self.assertIsNone(window._pika_color_jpeg)
        self.assertTrue(window._live_recon_active,
                        "the refusal stopped the session")

    @staticmethod
    def _no_colour_camera():
        raise OSError("the colour node is held by another program")

    def test_the_grab_retries_past_a_corrupt_colour_frame(self):
        """With the depth stream running, some RG frames arrive corrupt and
        the engine reports them as "not a JPEG" (measured 2026-12-09: about
        one frame in six while depth streams). A single capture would miss
        the session's frame often enough to matter, so the grab retries until
        a clean one lands - here the first two captures are corrupt and the
        third is clean."""
        window = self.open_window()
        self.pika_color = FakePikaColor(corrupt_first=2)
        self.pick_pika(window)
        self.start_live_session(window)
        wait_until(lambda: window._pika_color_jpeg is not None)
        self.assertEqual(self.pika_color.captures, 3,
                         "the grab did not retry past the corrupt frames")
        self.assertEqual(self.pika_color.jpeg, window._pika_color_jpeg)
        self.assertTrue(self.pika_color.closed,
                        "the node was left open after the retry")

    def test_the_colour_switch_off_never_calls_the_opener(self):
        """The flicker A/B's two spellings of "off" are pinned here: with
        ALL3DSCAN_PIKA_COLOR=0, or ALL3DSCAN_PIKA_COLOR_FPS=0, a session's grab
        must never reach the colour node's opener. A zero rate once slipped
        through to the C++ open - which swapped a non-positive request for the
        node's 15 fps default - and streamed at full rate, so "off" has to mean
        the node is never touched at all."""
        for env in ({"ALL3DSCAN_PIKA_COLOR": "0"},
                    {"ALL3DSCAN_PIKA_COLOR_FPS": "0"}):
            with self.subTest(env=env):
                calls = []

                def opener():
                    calls.append(True)
                    return FakePikaColor()

                self.pika_sensor = FakePika()
                window = app.MainWindow(engine.MockDepthSensor(160, 120, seed=1),
                                        open_pop4=lambda: FakePop4(),
                                        pop4_present=lambda: False,
                                        open_pika=lambda: self.pika_sensor,
                                        open_pika_color=opener)
                self.addCleanup(window.close)
                window.show()
                QTest.qWait(20)
                import pika_debug_log
                log_dir = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, log_dir, True)
                window._debug_log = pika_debug_log.LiveDebugLog(root=log_dir)
                window._pika = True  # the session's gate, without opening a Pika
                window._live_stereo = True
                window._live_calibration = None
                with mock.patch.dict(os.environ, env):
                    window._on_pika_live_toggled(True)
                self.assertEqual(calls, [],
                                 "the colour opener was reached with colour off")
                self.assertIsNone(window._color_grab_thread,
                                  "a grab thread was started with colour off")
                self.assertIsNone(window._pika_color_jpeg)

    def test_pika_autostart_goes_straight_into_live_line_stereo(self):
        """`--pika`'s behaviour without anyone touching the panel: the window
        connects to the Pika by itself and starts a live line-stereo session
        on the Auto floor under the line-mode-0 pattern, as soon as the unit
        is open."""
        window = self.open_window(autostart_pika=True)
        # The open and the settings ride on queued worker slots, so wait for
        # the window to say it has run the startup sequence once.
        wait_until(lambda: window._pika_autostarted)
        self.assertTrue(window._pika, "autostart never connected to the Pika")
        self.assertEqual(window.camera_panel.pika_floor_spin.value(),
                         window.AUTOSTART_PIKA_FLOOR,
                         "the stereo floor was not set for the session")
        self.assertTrue(window.camera_panel.pika_live_stereo.isChecked(),
                        "line-stereo was not selected")
        self.assertTrue(window.camera_panel.pika_live.isChecked(),
                        "live reconstruction was not started")
        self.assertTrue(window._live_recon_active)
        # The line-mode-0 pattern was actually asked of the unit.
        wait_until(lambda: ("illuminate", "line-mode-0") in self.pika_sensor.calls)

    def test_a_period_lands_in_both_feeds_and_the_button_switches_them(self):
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)
        self.assertEqual(window.camera_panel.depth_view.caption.text(),
                         "Depth camera (darker buffer)")
        self.assertEqual(window.camera_panel.rgb_view.caption.text(),
                         "Depth camera (brighter buffer)")
        left, right, ordered = window._pika_display_images()
        self.assertTrue(ordered)
        self.assertEqual(int(left.mean()), 20)
        self.assertEqual(int(right.mean()), 200)
        window.camera_panel.pika_difference.click()
        self.assertEqual(window.camera_panel.rgb_view.caption.text(),
                         "Brighter minus darker")
        self.assertTrue(window._pika_shot.difference.any())
        # Switching feeds asks the scanner for nothing: both halves of the
        # period were already here.
        self.assertEqual([call for call in self.pika_sensor.calls
                          if call[0] != "capture"], [("probe",)])

    def test_pika_feeds_stay_ordered_when_the_buffers_alternate(self):
        """The preview's job is to keep the same kind of buffer in the same pane.

        The engine still hands over arrival order, and the fake unit alternates
        which buffer is brighter exactly like the bench scanner does. The window
        has to absorb that for the viewer without pretending the pair was not
        reversed underneath."""
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)

        self.pika_sensor.alternate = True
        self.pika_sensor.frame_index = 1  # next capture is the reversed one
        for _ in range(2):
            first = self.pika_sensor.capture()
            shot = app.PikaPreview(
                first=first,
                second=self.pika_sensor.second(),
                difference=self.pika_sensor.difference(),
                gap_us=self.pika_sensor.gap_us,
                levels_differ=True,
                dropped=0,
            )
            window._on_pika_frame(shot)

        left, right, ordered = window._pika_display_images()
        self.assertTrue(ordered)
        self.assertEqual(int(left.mean()), 20)
        self.assertEqual(int(right.mean()), 200)
        self.assertEqual(window.camera_panel.depth_view.caption.text(),
                         "Depth camera (darker buffer)")
        self.assertEqual(window.camera_panel.rgb_view.caption.text(),
                         "Depth camera (brighter buffer)")

    def _pika_shot(self, first: int, second: int, difference: int | None = None):
        return app.PikaPreview(
            first=np.full((8, 8), first, np.uint8),
            second=np.full((8, 8), second, np.uint8),
            difference=np.full((8, 8),
                               second - first if difference is None else difference,
                               np.int16),
            gap_us=3100,
            levels_differ=True,
            dropped=0,
        )

    def test_a_noisy_period_does_not_move_the_pika_panes(self):
        """A hand can make one period's difference look reversed.

        The scanner's alternation is the thing that should decide which pane is
        darker and which is brighter. One bad-looking period must not be allowed
        to retune that phase, or the preview starts trading places again while
        the user is holding something still in front of the unit."""
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)

        # Establish the alternation: normal, reversed, normal.
        for first, second in ((20, 200), (200, 20), (20, 200)):
            window._on_pika_frame(self._pika_shot(first, second))
        self.assertTrue(window._pika_alternates)
        self.assertEqual(window._pika_orientation, 1)

        # The next period should be reversed. Its buffers still are, but its
        # difference has enough bright motion artifacts that a plain mean would
        # call it normal. The preview must keep the established phase.
        noisy = np.full((8, 8), -180, np.int16)
        noisy.flat[:24] = 30_000
        window._on_pika_frame(app.PikaPreview(
            first=np.full((8, 8), 200, np.uint8),
            second=np.full((8, 8), 20, np.uint8),
            difference=noisy,
            gap_us=3100,
            levels_differ=True,
            dropped=0,
        ))

        left, right, ordered = window._pika_display_images()
        self.assertTrue(ordered)
        self.assertEqual(int(left.mean()), 20)
        self.assertEqual(int(right.mean()), 200)
        self.assertEqual(window.camera_panel.depth_view.caption.text(),
                         "Depth camera (darker buffer)")
        self.assertEqual(window.camera_panel.rgb_view.caption.text(),
                         "Depth camera (brighter buffer)")

    def test_a_change_to_the_light_or_exposure_starts_the_ordering_afresh(self):
        """A new light program can change which buffer is brighter.

        The phase learned under the old one must not be carried across that
        boundary: doing so would keep the panes still while the stream had
        genuinely changed underneath them."""
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)

        for first, second in ((20, 200), (200, 20), (20, 200)):
            window._on_pika_frame(self._pika_shot(first, second))
        self.assertTrue(window._pika_alternates)
        self.assertIsNotNone(window._pika_orientation)

        # Stop the preview's own frames from relearning while the command lands.
        window._worker.pika_frame_ready.disconnect(window._on_pika_frame)
        window.camera_panel.pika_exposure_changed.emit(1500)
        wait_until(lambda: ("set_exposure", 1500) in self.pika_sensor.calls)
        wait_until(lambda: (window._pika_orientation is None
                            and not window._pika_alternates
                            and window._pika_contradictions == 0))

    def test_the_note_says_which_buffer_is_which_only_when_the_device_said_so(self):
        """The device numbers its buffers and reports the exposure each one used.

        When the engine has matched both buffers of the newest period to their
        own records, the window can say which is which. When it has not, the
        window must not guess: the difference feed looks the same either way, and
        a reader who takes the wrong half for the lit one subtracts the pattern
        the wrong way round and never finds out why the result is nonsense.
        """
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)
        # The preview's own frames would overwrite the note between the setting
        # of the fake's answer and the reading of it.
        window._worker.pika_frame_ready.disconnect(window._on_pika_frame)

        def shot(slots, validated, error):
            return app.PikaPreview(
                first=np.full((8, 8), 20, np.uint8),
                second=np.full((8, 8), 200, np.uint8),
                difference=np.full((8, 8), 180, np.int16),
                gap_us=3100, levels_differ=True, dropped=0,
                slots=slots, slots_validated=validated, metadata_error=error)

        window._on_pika_frame(shot(
            None, False, "no metadata has come from the unit yet"))
        note = window.camera_panel.pika_alternation.text()
        self.assertIn("has not said", note)
        self.assertIn("no metadata has come from the unit yet", note)

        window._on_pika_frame(shot((0, 1), True, ""))
        note = window.camera_panel.pika_alternation.text()
        self.assertIn("the first buffer is exposure 0", note)
        self.assertIn("the second exposure 1", note)
        self.assertNotIn("has not said", note)

    def test_the_projector_controls_reach_the_unit_and_its_answer_comes_back(self):
        window = self.open_window()
        self.pick_pika(window)
        window.camera_panel.pika_preset_changed.emit("speckle-lit")
        wait_until(lambda: ("illuminate", "speckle-lit") in self.pika_sensor.calls)
        self.assertTrue(self.pika_sensor.lit)
        wait_until(lambda: "lit: gate 1" in
                   window.camera_panel.pika_status.text().lower())
        window.camera_panel.pika_exposure_changed.emit(1500)
        wait_until(lambda: ("set_exposure", 1500) in self.pika_sensor.calls)
        # The unit gives no exposure back, so what the slider shows is what the
        # app asked for — and it only gets there once the read-back has come
        # back over to the GUI thread.
        wait_until(lambda: window.camera_panel.pika_exposure.value() == 1500)
        window.camera_panel.pika_dark_requested.emit()
        wait_until(lambda: ("dark",) in self.pika_sensor.calls)
        self.assertFalse(self.pika_sensor.lit)
        wait_until(lambda: window.camera_panel.pika_preset.currentData() == "off")

    def test_choosing_another_scanner_closes_the_pika_and_its_light(self):
        window = self.open_window()
        self.pick_pika(window)
        window.camera_panel.pika_preset_changed.emit("speckle-lit")
        wait_until(lambda: ("illuminate", "speckle-lit") in self.pika_sensor.calls)
        window.scan_panel.device.setCurrentIndex(
            window.scan_panel.device.findData("mock"))
        # The gate goes dark inside close(), before the worker has said anything
        # to this thread — so wait for the window to have heard as well, or the
        # panel checks below race the signal that updates them.
        wait_until(lambda: self.pika_sensor.closed and not window._pika)
        self.assertFalse(self.pika_sensor.lit, "the projector was left shining")
        self.assertFalse(window.camera_panel.pika_box.isVisible())
        self.assertEqual(window.camera_panel.rgb_view.caption.text(), "RGB camera")

    def test_a_pika_that_leaves_the_bus_says_so_and_stops_the_preview(self):
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)
        self.pika_sensor.connected = False  # what an unplug looks like here
        wait_until(lambda: not window._pika)
        self.assertIn("Pika disconnected", window._connection.text())
        self.assertTrue(self.pika_sensor.closed,
                        "its gates were left for the next program")
        self.assertFalse(window.camera_panel.pika_box.isVisible())
        self.assertFalse(window.scan_panel.new_scan_button.isEnabled())

    def _labelled_shot(self, first: int, second: int, slots: tuple[int, int],
                       levels_differ: bool = True):
        """A period the device labelled with the exposure it used for each of
        its two buffers.

        `slots[0]` names the buffer that arrived first, which is the part that
        wanders; the number itself names the same buffer every period, which is
        the part the preview has to hold on to."""
        return app.PikaPreview(
            first=np.full((8, 8), first, np.uint8),
            second=np.full((8, 8), second, np.uint8),
            difference=np.full((8, 8), second - first, np.int16),
            gap_us=3100,
            levels_differ=levels_differ,
            dropped=0,
            slots=slots,
            slots_validated=True,
        )

    def test_the_device_slots_hold_the_panes_while_arrival_order_wanders(self):
        """The two different exposure slots are the two cameras, and the lower
        one holds the top pane.

        Measured over 210 periods on the bench unit, the exposure that arrives
        first changes 108 times: the stream hands the two halves over in no
        settled order at all. But a period whose two slots differ is the Pika's
        two IR cameras, not a lit and an unlit half of one camera, so which
        half is brighter is not the question - two viewpoints of the same scene
        have no darker half, and their level difference is noise that moved 108
        times in those 210 periods. The lower slot is the left camera (the
        BENCH-08 cover test darkened every bit0 buffer over the left lens) and
        takes the top pane every period, however the pair arrived; the swap is
        carried into the difference so it always reads the right camera minus
        the left one."""
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)
        # The preview's own frames come unlabelled from the fake; this run is
        # the labelled one, and the two must not be allowed to interleave.
        window._worker.pika_frame_ready.disconnect(window._on_pika_frame)
        window.camera_panel.pika_difference.click()

        # Slot 1 is the dimmer half of every period here, in both arrival
        # orders: enough agreeing periods for the level pooling to have a
        # majority to say with, if the ordering consulted levels. It must not.
        for slots in ((0, 1), (1, 0), (0, 1), (1, 0), (0, 1), (1, 0)):
            first, second = (200, 20) if slots == (0, 1) else (20, 200)
            window._on_pika_frame(self._labelled_shot(first, second, slots))
        # The pooling still records which slot is the dimmer one; a stereo pair
        # is simply not ordered by it.
        self.assertEqual(window._pika_dimmer_slot(), 1)

        for slots in ((0, 1), (1, 0), (0, 1), (1, 0)):
            first, second = (200, 20) if slots == (0, 1) else (20, 200)
            window._on_pika_frame(self._labelled_shot(first, second, slots))
            self.assertEqual(window._pika_displayed_slots(), (0, 1),
                             "a different exposure moved into the left pane")
            left, difference, ordering = window._pika_display_images()
            self.assertEqual(ordering, "cameras")
            self.assertEqual(int(left.mean()), 200,
                             "a level majority moved a camera out of its pane")
            # Never the arrival difference: the swap is carried into it, so the
            # right camera is subtracted from the left the same way round every
            # period. The right camera is the dimmer one here, so it reads low.
            self.assertLess(int(difference.mean()), 0)
        self.assertEqual(window.camera_panel.depth_view.caption.text(),
                         "Left camera (tag 0)")
        self.assertEqual(window.camera_panel.rgb_view.caption.text(),
                         "Right camera minus left camera")
        # The note describes the arrival order and the panes do not follow it,
        # so the note has to say which of the two the reader is looking at.
        self.assertIn("The panes follow those numbers",
                      window.camera_panel.pika_alternation.text())

    def test_buffers_at_the_same_level_are_still_told_apart_by_their_slots(self):
        """A flat scene says nothing about which half carries the light.

        The levels are then no use for ordering, and the preview could give up
        and show arrival order — which would trade the panes places every other
        period. It does not have to: the two different slots are the two IR
        cameras, so the panes follow the camera and are named by it, and no
        level reading is needed to do it. That claims the device's own words
        and nothing about the scene, which is what a reader needs when the
        difference feed is only noise."""
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)
        window._worker.pika_frame_ready.disconnect(window._on_pika_frame)

        for slots in ((0, 1), (1, 0), (0, 1), (1, 0)):
            window._on_pika_frame(
                self._labelled_shot(50, 50, slots, levels_differ=False))
            self.assertIsNone(window._pika_dimmer_slot(),
                              "a flat scene was read as a level difference")
            self.assertEqual(window._pika_displayed_slots(), (0, 1),
                             "the panes traded places on arrival order")
            left, right, ordering = window._pika_display_images()
            self.assertEqual(ordering, "cameras")
            self.assertEqual(window.camera_panel.depth_view.caption.text(),
                             "Left camera (tag 0)")
            self.assertEqual(window.camera_panel.rgb_view.caption.text(),
                             "Right camera (tag 1)")
        self.assertNotIn("darker",
                         window.camera_panel.depth_view.caption.text())

    def test_camera_tags_put_the_left_window_camera_on_top(self):
        """A period whose tags are the two window cameras is ordered by camera,
        not by level.

        The BENCH-08 cover runs tied tag 3084 to the left window's lens and
        3340 to the right's (seen from behind the scanner): the two buffers of
        a period are the two 3D cameras of a stereo pair. The top pane is the
        left window's camera every period, whichever half arrived first - and
        whichever is brighter, because "the darker half" is not even the
        question when the halves are two viewpoints. Here the left camera is
        made the brighter one on purpose: a level rule would put the right
        camera on top, and it does not."""
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)
        window._worker.pika_frame_ready.disconnect(window._on_pika_frame)

        for slots in ((3084, 3340), (3340, 3084)) * 3:
            # Tag 3084 is the brighter half of every period, in both arrival
            # orders: enough agreeing periods for the level pooling to have
            # a majority to say with, if the ordering consulted levels.
            first, second = (200, 20) if slots == (3084, 3340) else (20, 200)
            window._on_pika_frame(self._labelled_shot(first, second, slots))
            self.assertEqual(window._pika_displayed_slots(), (3084, 3340),
                             "the camera panes traded places on arrival order")
            left, _, ordering = window._pika_display_images()
            self.assertEqual(ordering, "cameras")
            self.assertEqual(int(left.mean()), 200,
                             "a level majority moved a camera out of its pane")
        self.assertEqual(window.camera_panel.depth_view.caption.text(),
                         "Left camera (tag 3084)")
        self.assertEqual(window.camera_panel.rgb_view.caption.text(),
                         "Right camera (tag 3340)")
        self.assertIn("camera tag 3084",
                      window.camera_panel.pika_alternation.text())

        # The difference feed keeps the camera order too, and says so.
        window.camera_panel.pika_difference.click()
        window._on_pika_frame(self._labelled_shot(20, 200, (3340, 3084)))
        self.assertEqual(window.camera_panel.depth_view.caption.text(),
                         "Left camera (tag 3084)")
        self.assertEqual(window.camera_panel.rgb_view.caption.text(),
                         "Right camera minus left camera")

    def test_the_labels_stopping_mid_run_does_not_move_the_panes(self):
        """A period the device did not label is the old problem, not a new one.

        The metadata node goes quiet and the window is back to reading the order
        off the levels, which it can still do and does the way it always did.
        What it must not do is keep naming the halves by exposure numbers it no
        longer has."""
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)
        window._worker.pika_frame_ready.disconnect(window._on_pika_frame)

        for slots in ((0, 1), (1, 0), (0, 1), (1, 0), (0, 1), (1, 0)):
            first, second = (200, 20) if slots == (0, 1) else (20, 200)
            window._on_pika_frame(self._labelled_shot(first, second, slots))
        self.assertEqual(window._pika_dimmer_slot(), 1)

        # The same two halves, arriving with no label and looking reversed.
        window._on_pika_frame(self._pika_shot(200, 20))
        left, right, ordering = window._pika_display_images()
        self.assertEqual(ordering, "level")
        self.assertEqual(int(left.mean()), 20)
        self.assertEqual(int(right.mean()), 200)
        self.assertIsNone(window._pika_displayed_slots())
        self.assertEqual(window.camera_panel.depth_view.caption.text(),
                         "Depth camera (darker buffer)")
        self.assertIn("has not said",
                      window.camera_panel.pika_alternation.text())

    def test_a_new_light_program_relearns_which_slot_carries_the_light(self):
        """The device's numbers survive a preset; what the levels meant by them
        does not.

        A new light program can put the light on the other half of the period,
        and the pooling that decided the first one must not be carried across
        that boundary: doing so would keep the panes still while the stream had
        genuinely changed underneath them."""
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)
        window._worker.pika_frame_ready.disconnect(window._on_pika_frame)

        for slots in ((0, 1), (1, 0), (0, 1), (1, 0), (0, 1), (1, 0)):
            first, second = (200, 20) if slots == (0, 1) else (20, 200)
            window._on_pika_frame(self._labelled_shot(first, second, slots))
        self.assertEqual(window._pika_dimmer_slot(), 1)

        # What an illumination control ends up doing to the window: the same
        # path, with a preset that has changed coming back over the thread.
        window._show_pika(dict(window._pika_state, preset="speckle-lit"))
        self.assertIsNone(window._pika_dimmer_slot())
        self.assertEqual(len(window._pika_slot_votes), 0)

    def test_the_light_moving_to_the_other_slot_is_followed(self):
        """The level pooling follows the stream; the camera panes do not.

        The pooling is a window, not a tally kept since the unit was opened:
        once the light is genuinely on the other half of the period, the periods
        that say so push the older ones out and the recorded dimmer slot follows
        them. One disagreeing period still moves nothing. But a period whose two
        slots differ is the two cameras of a stereo pair, and its panes stay on
        the camera whatever the levels say - the pooling is only consulted for a
        period that stamped the same slot on both halves.
        """
        window = self.open_window()
        self.pick_pika(window)
        wait_until(lambda: window._pika_shot is not None)
        window._worker.pika_frame_ready.disconnect(window._on_pika_frame)

        def feed(dimmer_on_slot_one: bool, count: int) -> None:
            for index in range(count):
                slots = (0, 1) if index % 2 == 0 else (1, 0)
                first, second = (200, 20) if slots == (0, 1) else (20, 200)
                if not dimmer_on_slot_one:
                    first, second = second, first
                window._on_pika_frame(self._labelled_shot(first, second, slots))

        feed(True, app.MainWindow.PIKA_SLOT_VOTE_WINDOW)
        self.assertEqual(window._pika_dimmer_slot(), 1)
        self.assertEqual(window._pika_displayed_slots(), (0, 1),
                         "the level vote moved a stereo pair's panes")

        # A hand in front of the unit: one period the other way round.
        feed(False, 1)
        self.assertEqual(window._pika_dimmer_slot(), 1)

        # A sustained run the other way is the stream, and the recorded dimmer
        # slot follows it - but the panes never left the left camera.
        feed(False, app.MainWindow.PIKA_SLOT_VOTE_WINDOW)
        self.assertEqual(window._pika_dimmer_slot(), 0)
        self.assertEqual(window._pika_displayed_slots(), (0, 1))
        self.assertEqual(window._pika_display_images()[2], "cameras")


class PikaStreamTests(unittest.TestCase):
    """The Pika stream is consumed at the rate the sensor delivers it.

    Before the stream thread existed the window asked for one period every
    1/PREVIEW_FPS and let the driver drop the rest, so the reconstruction
    worked from a window spread over seconds of history. Now the worker
    thread reads every paired period; what is throttled is only what gets
    *shown*, because a human does not see more than ~20 Hz of scanner."""

    class FastPika(FakePika):
        """A unit that delivers a period every 4 ms — 250 Hz, faster than any
        real setting, so the throttle is measurable in a short test."""
        fps = 250

        def capture(self, timeout_ms: int = 1000):
            time.sleep(0.004)
            return super().capture(timeout_ms)

    def open_window(self):
        sensor = self.FastPika()
        looking = mock.patch.object(scanners, "plugged_in",
                                    lambda *a, **k: [scanners.Scanner(
                                        "2bc5", "0c0b", "Creality",
                                        "Creality Pika (Orbbec module, lsusb 2bc5:0c0b)",
                                        "Creality Pika")])
        looking.start()
        self.addCleanup(looking.stop)
        window = app.MainWindow(engine.MockDepthSensor(160, 120, seed=1),
                                open_pop4=lambda: FakePop4(),
                                pop4_present=lambda: False,
                                open_pika=lambda: sensor,
                                # No colour camera for this test: it is about
                                # the depth stream's rate, and the opener that
                                # says "none" keeps a real node out of it.
                                open_pika_color=lambda: None)
        self.addCleanup(window.close)
        window.show()
        QTest.qWait(20)
        at = window.scan_panel.device.findData("pika")
        self.assertGreaterEqual(at, 0)
        window.scan_panel.device.setCurrentIndex(at)
        wait_until(lambda: window._pika)
        return window, sensor

    def test_every_period_reaches_the_window_while_the_feeds_stay_throttled(self):
        window, _sensor = self.open_window()
        periods = []
        window._worker.pika_frame_ready.connect(periods.append)
        shown = []
        real_show = window._show_pika_feeds
        window._show_pika_feeds = lambda: (shown.append(1), real_show())[0]
        started = time.monotonic()
        wait_until(lambda: len(periods) >= 40, timeout_s=10)
        elapsed = time.monotonic() - started
        # 4 ms per period is 250 Hz; anything above 50 Hz proves the stream is
        # consumed at its own rate and not at the 10 Hz preview rate, with room
        # for a loaded machine to schedule the stream thread slowly.
        self.assertGreater(len(periods) / elapsed, 50.0,
                           "the stream was consumed slower than the sensor delivers")
        # ...while the feeds are shown at the preview rate, not the stream rate.
        self.assertLessEqual(len(shown), elapsed / window.PREVIEW_FPS + 3,
                             "the feeds were shown at the stream rate")
        self.assertGreaterEqual(len(shown), 1)

    def test_a_request_is_refused_while_the_stream_runs_and_works_after(self):
        window, _sensor = self.open_window()
        failed = []
        window._worker.failed.connect(failed.append)
        periods = []
        window._worker.pika_frame_ready.connect(periods.append)
        wait_until(lambda: len(periods) >= 10, timeout_s=10)
        window._worker.capture()  # the request-driven path, mid-stream
        self.assertTrue(failed, "a second reader of the sensor was allowed")
        window._worker.stop_pika_stream()
        # The loop finishes the period it is in (4 ms here) and leaves: a join
        # is the deterministic form of "the thread went away".
        window._worker._pika_stream_thread.join(2.0)
        self.assertFalse(window._worker._pika_stream_thread.is_alive(),
                         "the stream thread outlived the stop request")
        failed.clear()
        window._worker.capture()
        QTest.qWait(50)
        self.assertFalse(failed, "the request path stayed refused after the stream stopped")
        self.assertGreater(len(periods), 10)


class RateBarTests(WindowTestCase):
    """The bar's numbers are rates over a window of arrivals, not between two
    of them: a bunched delivery — queued signals landing after a GUI stall as
    dozens of events a microsecond apart — used to put a phantom rate like
    1e6 on the bar, carried there by the smoothing for seconds."""

    def test_a_bunched_delivery_does_not_put_a_phantom_rate_on_the_bar(self):
        window = self.open_window()
        clock = [0.0]
        with mock.patch.object(app.time, "perf_counter", lambda: clock[0]):
            for _ in range(25):
                clock[0] += 1e-5  # a burst: "arrivals" 100 kHz apart in name only
                window._note_arrival()
            clock[0] += 5.0      # ...then five quiet seconds
            window._note_arrival()
        text = window._fps.text()
        self.assertLess(float(text.split()[1]), 100.0,
                        f"the bar carried a phantom rate: {text}")

    def test_a_stopped_scanner_reads_zero_and_a_live_one_reads_its_rate(self):
        window = self.open_window()
        clock = [100.0]
        with mock.patch.object(app.time, "perf_counter", lambda: clock[0]):
            for _ in range(21):  # 20 arrivals a second apart, 20 s of stream
                clock[0] += 1.0
                window._note_arrival()
        self.assertEqual(window._fps.text(), "FPS: 1")


class PikaGaugeFeedTests(unittest.TestCase):
    """The distance gauge over a line-scan Pika.

    A line scan has no depth image, so the gauge is fed from two other
    places: the calibration's own ranges for the bands, and the
    reconstructed points for the histogram and the marker. Neither is a
    measurement of the scanner's usable range - the bands are the
    calibration's claim about itself, and the note on the gauge has to
    say that while the scanner's real range (BENCH-02) is unmeasured."""

    CALIBRATION = {"fitted_range_mm": [200.0, 300.0],
                   "supported_range_mm": [180.0, 320.0],
                   "intrinsics": {"width": 1280, "height": 960}}

    def test_the_calibration_bands_the_gauge(self):
        bands = pika_preview.gauge_bands(self.CALIBRATION)
        self.assertIsNotNone(bands)
        edges, scale, note = bands
        self.assertEqual(edges, (200, 300, 320, 320))
        self.assertEqual(scale, (140, 360))
        self.assertIn("unmeasured", note)
        for broken in (None, {}, {"fitted_range_mm": [300.0, 200.0]},
                       {"fitted_range_mm": [200.0, 300.0]}):
            self.assertIsNone(pika_preview.gauge_bands(broken))

    def test_distances_come_off_the_reconstructed_points(self):
        points = [{"depth_mm": 250.0, "row": 100, "column": 100},
                  {"depth_mm": 240.0, "row": 480, "column": 600},
                  {"depth_mm": 260.0, "row": 500, "column": 640},
                  {"depth_mm": 900.0, "row": 900, "column": 1200}]
        preview = {"result": {"points": points}, "calibration": self.CALIBRATION}
        depths, centre = pika_preview.distance_sample(preview)
        self.assertEqual(list(depths), [250.0, 240.0, 260.0, 900.0])
        self.assertEqual(centre, 250.0, "the marker is the median of the "
                         "middle fifth of the frame, not of all points")
        self.assertIsNone(pika_preview.distance_sample({"result": {"points": []}}))

    def test_the_gauge_takes_points_and_gives_back_a_zone(self):
        gauge = DistanceGauge()
        gauge.resize(170, 400)
        edges, scale, _note = pika_preview.gauge_bands(self.CALIBRATION)
        gauge.set_bands(edges, scale)
        gauge.set_distances(np.array([210.0, 240.0, 260.0]))
        self.assertEqual(gauge.distance_mm, 240.0)  # no centre: the median
        gauge.set_distances(np.array([210.0, 240.0]), 195.0)
        self.assertEqual((gauge.distance_mm, gauge.zone), (195.0, "too-near"))
        gauge.set_distances(None)
        self.assertEqual(gauge.zone, "idle")
        self.assertFalse(gauge.grab().isNull())


class VideoPreviewImageTests(unittest.TestCase):
    """Numeric feeds must reach Qt as bytes it can interpret."""

    def test_signed_difference_is_normalized_to_uint8(self):
        visual = widgets._visualize_pixels(np.array([[-3, 0], [0, 3]], np.int16))
        self.assertEqual(visual.dtype, np.uint8)
        self.assertEqual(visual.shape, (2, 2))
        # Zero stays mid-gray; the two signed extremes land at opposite ends.
        self.assertEqual(visual[0, 1], 127)
        self.assertLess(visual[0, 0], visual[0, 1])
        self.assertGreater(visual[1, 1], visual[0, 1])

    def test_a_signed_feed_keeps_its_full_shape(self):
        visual = widgets._visualize_pixels(np.zeros((960, 1280), np.int16))
        self.assertEqual(visual.shape, (960, 1280))
        self.assertTrue((visual == 128).all())


class FusionTests(WindowTestCase):
    """Building one model out of a scan's frames."""

    def test_a_scan_fuses_its_frames_into_one_model(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        self.assertTrue(window.fusion_action.isChecked())  # on by default
        self.scan(window)
        wait_until(lambda: window._tracked >= 2, timeout_s=30)
        self.assertRegex(window._tracking.text(), r"^Tracking: [1-9]\d*/\d+$")
        # The model holds more than any one frame does.
        self.assertGreater(len(window._fused[0]), len(window.last_frame.points))
        self.assertEqual(window.viewport.view3d.point_count, len(window._fused[0]))

        window.scan_panel.complete()
        model = window.model_panel.current_model()
        self.assertEqual(len(model.points), len(window._fused[0]))
        self.assertRegex(model.properties["Points"], r"^[\d,]+ fused from \d+ frames$")
        # Real normals come through the fusion, which the cylinder fit needs.
        self.assertEqual(model.normals.shape, model.points.shape)
        lengths = np.linalg.norm(model.normals, axis=1)
        np.testing.assert_allclose(lengths, 1.0, atol=1e-3)

    def test_completing_takes_the_stray_points_out(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        self.scan(window)
        wait_until(lambda: window._tracked >= 2, timeout_s=30)
        fused = len(window._fused[0])
        # A handful of specks hanging in mid-air, as a bad depth match leaves.
        strays = np.array([[300.0 + 40 * i, -250.0, 250.0 + 30 * i] for i in range(9)],
                          np.float32)
        window._fused = (np.vstack([window._fused[0], strays]),
                         np.vstack([window._fused[1],
                                    np.zeros((len(strays), 3), np.uint8)]),
                         np.vstack([window._fused[2],
                                    np.tile([0.0, 0.0, -1.0], (len(strays), 1)).astype(
                                        np.float32)]))
        window.scan_panel.complete()
        model = window.model_panel.current_model()
        # Every speck is gone, and the surface is all but untouched: an
        # outlier filter also trims points at the cloud's edges, which have
        # fewer neighbours by nature.
        for speck in strays:
            nearest = np.linalg.norm(model.points - speck, axis=1).min()
            self.assertGreater(nearest, 20.0, f"a speck survived at {speck}")
        self.assertGreater(len(model.points), fused * 0.99)
        self.assertLessEqual(len(model.points), fused)
        self.assertEqual(len(model.colors), len(model.points))
        self.assertEqual(len(model.normals), len(model.points))
        self.assertIn("stray points", window.viewport.toast.text())
        self.assertRegex(model.properties["Points"], r"^[\d,]+ fused from \d+ frames$")

    def test_a_cloud_that_is_all_speckle_is_kept_as_it_is(self):
        # Rather than hand back an empty model, which would lose the scan.
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        self.scan(window)
        wait_until(lambda: window._tracked >= 1, timeout_s=30)
        scattered = np.array([[200.0 * i, 150.0 * i, 300.0 + 50 * i] for i in range(20)],
                             np.float32)
        window._fused = (scattered, np.zeros((20, 3), np.uint8),
                         np.tile([0.0, 0.0, -1.0], (20, 1)).astype(np.float32))
        window.scan_panel.complete()
        self.assertEqual(len(window.model_panel.current_model().points), 20)

    def test_a_scan_builds_a_surface_from_its_depth_views(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        self.scan(window, frames=10)
        wait_until(lambda: window._tracked >= 3, timeout_s=60)
        window.scan_panel.complete()
        model = window.model_panel.current_model()
        self.assertTrue(model.intrinsics, "the scan must remember its camera")
        self.assertTrue(window.mesh_action.isEnabled())

        window.mesh_action.trigger()
        self.assertTrue(window._meshing)
        self.assertFalse(window.mesh_action.isEnabled())  # busy
        wait_until(lambda: not window._meshing, timeout_s=120)

        self.assertIsNotNone(model.surface, "no surface was built")
        vertices, normals, indices = model.surface
        self.assertGreater(len(indices), 100)
        self.assertEqual(normals.shape, vertices.shape)
        self.assertLess(indices.max(), len(vertices))
        np.testing.assert_allclose(np.linalg.norm(normals, axis=1), 1.0, atol=1e-3)
        # The surface stands in the viewport in place of its points.
        self.assertEqual(window.viewport.view3d.triangle_count, len(indices))
        self.assertTrue(window.mesh_action.isEnabled())

    def test_showing_a_cloud_puts_away_the_surface(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        view = window.viewport.view3d
        vertices = np.array([[0, 0, 400], [20, 0, 400], [0, 20, 400]], np.float32)
        normals = np.tile([0.0, 0.0, -1.0], (3, 1)).astype(np.float32)
        view.set_surface(vertices, normals, np.array([[0, 1, 2]], np.uint32))
        self.assertEqual(view.triangle_count, 1)
        self.scan(window, frames=2)
        self.assertEqual(view.triangle_count, 0, "a cloud should replace a surface")

    def test_a_surface_with_a_broken_triangle_is_refused(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        view = window.viewport.view3d
        vertices = np.zeros((3, 3), np.float32)
        normals = np.zeros((3, 3), np.float32)
        with self.assertRaises(ValueError):
            view.set_surface(vertices, normals, np.array([[0, 1, 7]], np.uint32))
        with self.assertRaises(ValueError):
            view.set_surface(vertices, np.zeros((2, 3), np.float32),
                             np.array([[0, 1, 2]], np.uint32))

    def test_the_points_shown_are_the_models_while_fusing(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        self.scan(window)
        wait_until(lambda: window._tracked >= 2, timeout_s=30)
        # Frames keep arriving between fusions; the count must not flick back
        # to one frame's worth.
        frames = window.frames
        wait_until(lambda: window.frames > frames + 2)
        shown = int(window._points.text().removeprefix("Points: ").replace(",", ""))
        self.assertEqual(shown, len(window._fused[0]))

    def test_a_frame_that_will_not_align_does_not_stall_the_fusion(self):
        # The worker must report back even when a frame cannot be placed:
        # the window waits on that before offering another, so staying quiet
        # would stop the fusion for the rest of the scan.
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        self.scan(window)
        wait_until(lambda: window._tracked >= 1, timeout_s=30)

        spy = QSignalSpy(window._fusion_worker.model_ready)
        window._fusion_worker.model_ready.emit(None, None, {"merged": False})
        self.assertFalse(window._fusing)  # free to take the next frame
        offered = window._offered
        wait_until(lambda: window._offered > offered)
        wait_until(lambda: window._tracked >= 2, timeout_s=30)
        self.assertGreaterEqual(len(spy), 1)

    def test_the_cloud_is_green_while_scanning_and_blue_once_complete(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        view = window.viewport.view3d
        self.scan(window)
        self.assertEqual(view.base_color, viewport3d.SCAN_GREEN)
        window.scan_panel.complete()
        self.assertEqual(view.base_color, viewport3d.SCAN_BLUE)

    def test_with_fusion_off_the_model_is_the_last_frame(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        window.fusion_action.setChecked(False)
        self.scan(window)
        self.assertIsNone(window._fused)
        self.assertEqual(window._tracking.text(), "Tracking: —")
        self.assertEqual(window.viewport.view3d.point_count, len(window.last_frame.points))
        window.scan_panel.complete()
        model = window.model_panel.current_model()
        np.testing.assert_array_equal(model.points, window.last_frame.points)
        self.assertRegex(model.properties["Points"], r"in the last frame$")

    def test_each_scan_starts_its_model_afresh(self):
        window = self.open_window(engine.MockDepthSensor(160, 120, seed=1))
        self.scan(window)
        wait_until(lambda: window._tracked >= 2, timeout_s=30)
        window.scan_panel.complete()
        first = len(window.model_panel.current_model().points)

        window.scan_panel.new_scan()
        self.assertIsNone(window._fused)  # not carried over from the last scan
        self.assertEqual((window._tracked, window._offered), (0, 0))
        wait_until(lambda: window._tracked >= 2, timeout_s=30)
        window.scan_panel.complete()
        second = len(window.model_panel.current_model().points)
        self.assertLess(abs(second - first), first)  # the same scene, not twice it

    def test_fusion_runs_off_the_gui_thread(self):
        window = self.open_window(engine.MockDepthSensor(640, 480, seed=1))
        self.assertIs(window._fusion_worker.thread(), window._fusion_thread)
        beat = {"last": time.perf_counter(), "longest": 0.0}

        def tick():
            now = time.perf_counter()
            beat["longest"] = max(beat["longest"], now - beat["last"])
            beat["last"] = now

        timer = QTimer()
        timer.timeout.connect(tick)
        timer.start(2)
        beat["last"] = time.perf_counter()
        window.scan_panel.new_scan()
        wait_until(lambda: window._tracked >= 2, timeout_s=60)
        window.scan_panel.toggle_pause()
        timer.stop()
        # Fusing a 640x480 frame takes well over 100 ms; the window must not
        # stop for it.
        self.assertLess(beat["longest"], 0.1, f"the GUI thread stalled {beat['longest']:.3f}s")


class ReaToolTests(WindowTestCase):
    """The REA tools in the window, on the mock sensor's wall and pipe."""

    def scanned_window(self, width: int = 320, height: int = 240) -> app.MainWindow:
        window = self.open_window(engine.MockDepthSensor(width, height, seed=1))
        # Fusion off: these are about the fits, and whether a fusion had
        # finished by the time a two-frame scan completes is a race, which
        # would make the model — and so every measurement here — vary.
        window.fusion_action.setChecked(False)
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        window.scan_panel.complete()
        return window

    def fit(self, window: app.MainWindow, kind: str):
        model = window.model_panel.current_model()
        count = len(model.session.primitives)
        window.fit(kind)
        self.assertTrue(window._fitting)
        wait_until(lambda: not window._fitting)
        added = model.session.primitives[count:]
        return added[0] if added else None

    def test_the_tools_wait_for_a_completed_scan(self):
        window = self.open_window(engine.MockDepthSensor(64, 48, seed=1))
        tools = (window.fit_plane_action, window.fit_cylinder_action, window.export_step_action)
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 1)
        self.assertFalse(any(tool.isEnabled() for tool in tools))
        window.scan_panel.complete()
        self.assertEqual([tool.isEnabled() for tool in tools], [True, True, False])

    def test_fitting_lists_the_primitive_and_tints_its_points(self):
        window = self.scanned_window()
        wall = self.fit(window, "plane")
        np.testing.assert_allclose(wall.normal, [0, 0, -1], atol=1e-2)
        panel = window.model_panel
        self.assertEqual(panel.primitives.count(), 1)
        self.assertTrue(panel.primitives.item(0).text().startswith("Plane 1  ·  "))
        self.assertIs(panel.current_primitive(), wall)
        self.assertIn("Normal", panel.primitive_details.text())
        self.assertTrue(window.export_step_action.isEnabled())
        self.assertIn("Plane 1", window.viewport.toast.text())
        _, tinted = app.cloud_pixels(window)
        self.assertGreater(tinted, 20_000)  # the wall, in amber

        pipe = self.fit(window, "cylinder")
        self.assertAlmostEqual(pipe.radius_mm, 40.0, delta=1.0)
        self.assertEqual(panel.primitives.count(), 2)

    def test_the_window_keeps_responding_while_it_fits(self):
        window = self.scanned_window(640, 480)
        session = window.model_panel.current_model().session
        start = time.perf_counter()
        rea.fit_plane(session.points, session.normals)
        fit_s = time.perf_counter() - start
        if fit_s < 0.03:
            self.skipTest(f"a fit took {fit_s:.3f}s, too quick to tell a stall apart")
        beat = {"last": time.perf_counter(), "longest": 0.0}

        def tick():
            now = time.perf_counter()
            beat["longest"] = max(beat["longest"], now - beat["last"])
            beat["last"] = now

        timer = QTimer()
        timer.timeout.connect(tick)
        timer.start(2)
        beat["last"] = time.perf_counter()
        self.fit(window, "plane")
        timer.stop()
        self.assertIs(window._rea_worker.thread(), window._rea_thread)
        self.assertLess(beat["longest"], fit_s / 2,
                        f"the GUI thread stalled {beat['longest']:.3f}s; a fit takes {fit_s:.3f}s")

    def test_when_nothing_is_left_to_fit_it_says_so(self):
        window = self.scanned_window()
        self.fit(window, "plane")
        self.fit(window, "cylinder")
        self.assertIsNone(self.fit(window, "plane"))
        self.assertIn("No plane found", window.viewport.toast.text())
        self.assertTrue(window.fit_plane_action.isEnabled())

    def test_removing_a_primitive_frees_its_points(self):
        window = self.scanned_window()
        session = window.model_panel.current_model().session
        self.fit(window, "plane")
        window.model_panel.remove_button.click()
        self.assertEqual(window.model_panel.primitives.count(), 0)
        self.assertEqual(len(session.unclaimed()), len(session.points))
        self.assertFalse(window.export_step_action.isEnabled())
        self.assertEqual(app.cloud_pixels(window)[1], 0)  # no tint left

    def test_export_step_writes_the_fitted_primitives(self):
        window = self.scanned_window()
        pipe, wall = self.fit(window, "cylinder"), self.fit(window, "plane")
        with tempfile.TemporaryDirectory() as folder:
            written = window.export_step(Path(folder) / "part.step")
            bodies = rea.read_step(written)
        self.assertEqual([(name, colour) for name, _, colour in bodies],
                         [(pipe.name, pipe.color), (wall.name, wall.color)])
        self.assertIn("Exported 2 primitives to part.step", window.viewport.toast.text())

    def test_export_asks_where_and_adds_the_extension(self):
        window = self.scanned_window()
        self.fit(window, "plane")
        with tempfile.TemporaryDirectory() as folder:
            answer = (str(Path(folder) / "part"), "STEP files (*.step *.stp)")
            with mock.patch.object(app.QFileDialog, "getSaveFileName", return_value=answer) as ask:
                written = window.export_step()
            self.assertEqual(written, Path(folder) / "part.step")
            self.assertTrue(written.exists())
            self.assertTrue(ask.call_args.args[2].endswith("Scan 01.step"))  # the suggested name
        with mock.patch.object(app.QFileDialog, "getSaveFileName", return_value=("", "")):
            self.assertIsNone(window.export_step())  # cancelled

    def test_each_model_keeps_its_own_cloud_and_fits(self):
        window = self.scanned_window()
        first = window.model_panel.current_model()
        self.fit(window, "plane")
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 5)
        window.scan_panel.complete()
        second = window.model_panel.current_model()
        self.assertIsNot(first, second)
        self.assertEqual(window.model_panel.primitives.count(), 0)

        window.model_panel.models.setCurrentRow(0)
        self.assertIs(window.model_panel.current_model(), first)
        self.assertEqual(window.viewport.view3d.point_count, len(first.points))
        np.testing.assert_array_equal(window.viewport.view3d._cloud[0], first.points)
        self.assertEqual(window.model_panel.primitives.count(), 1)
        self.assertGreater(app.cloud_pixels(window)[1], 0)
        window.model_panel.models.setCurrentRow(1)
        np.testing.assert_array_equal(window.viewport.view3d._cloud[0], second.points)

    def test_cancelling_a_new_scan_goes_back_to_the_models(self):
        window = self.scanned_window()
        model = window.model_panel.current_model()
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 1)
        window.scan_panel.cancel()
        self.assertIs(window.left.currentWidget(), window.model_panel)
        np.testing.assert_array_equal(window.viewport.view3d._cloud[0], model.points)
        self.assertTrue(window.fit_plane_action.isEnabled())


class SmokeTestModeTests(unittest.TestCase):
    def test_scans_fits_exports_and_exits_cleanly(self):
        # Also guards the exit path: a still-running QThread aborts the process.
        result = subprocess.run([sys.executable, str(GUI_DIR / "app.py"), "--smoke-test"],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("previews filled", result.stdout)
        self.assertRegex(result.stdout,
                         r"3D view showing [1-9][\d,]* points \([1-9][\d,]* pixels of cloud")
        self.assertIn("model listed: True", result.stdout)
        self.assertRegex(result.stdout, r"fitted Plane 1: \d+ × \d+ mm; Cylinder 1: ⌀ 79\.\d mm")
        self.assertIn("STEP bodies read back: ['Cylinder 1', 'Plane 1']", result.stdout)


class PikaCapturePreviewTests(WindowTestCase):
    """Opening a capture recorded by the offline Pika tools.

    The window is showing another tool's answer here, not one it measured, so
    most of what these tests check is honesty: the warning that goes with an
    unverified scale belongs to that model and comes down when another model
    is looked at, and the capture's own pictures do not follow the selection
    onto a scan taken here.
    """

    def session(self) -> Path:
        """A session directory, deep enough that no stray calibration reaches it.

        `find_calibration` climbs, and a `depth_calibration.json` left in /tmp
        by an earlier sweep is three levels above anything `mkdtemp` makes.
        """
        root = Path(tempfile.mkdtemp(prefix="all3dscan-capture-"))
        self.addCleanup(shutil.rmtree, root, True)
        return root / "sessions" / "m1"

    def test_a_capture_comes_in_as_a_model_with_a_cloud(self):
        window = self.open_window()
        placement = pika_fixture.write_capture(self.session())
        model = window.open_pika_capture(placement)
        self.assertIsNotNone(model)
        self.assertIs(window.model_panel.current_model(), model)
        self.assertIs(window.left.currentWidget(), window.model_panel)
        # One point per traced row of each line, at the tape distance the
        # placement was standing at.
        self.assertEqual(len(model.points),
                         len(pika_fixture.ROWS) * len(pika_fixture.BASE))
        np.testing.assert_allclose(model.points[:, 2], 250.0, atol=1e-6)
        self.assertIn("preview", window.viewport.toast.text())

    def test_the_warning_stays_with_the_model_it_was_measured_for(self):
        window = self.open_window()
        model = window.open_pika_capture(pika_fixture.write_capture(self.session()))
        self.assertIn("unverified", window.viewport.warning.text())
        self.assertIn("unverified", model.warning)
        # A scan taken here has numbers the app measured itself, so it carries
        # no such warning, and looking at it takes the preview's down.
        self.scan(window, frames=3)
        window.scan_panel.complete()
        taken = window.model_panel.current_model()
        self.assertIsNot(taken, model)
        self.assertEqual(window.viewport.warning.text(), "")
        window.model_panel.models.setCurrentRow(0)  # back to the capture
        self.assertIs(window.model_panel.current_model(), model)
        self.assertIn("unverified", window.viewport.warning.text())

    def test_a_model_change_leaves_a_warning_the_scanner_raised_alone(self):
        # The preview's note and a scanner's "I cannot drive this device" share
        # one label, so taking the note down has to mean taking down the note.
        window = self.open_window()
        model = window.open_pika_capture(pika_fixture.write_capture(self.session()))
        self.assertIn("unverified", window.viewport.warning.text())
        window.viewport.show_warning("Creality Pika — cannot scan yet")
        plain = app.ScanModel("Plain", {"Model name": "Plain"},
                              np.zeros((4, 3), np.float32),
                              np.zeros((4, 3), np.uint8),
                              np.zeros((4, 3), np.float32))
        window.model_panel.add_model(plain)
        self.assertIs(window.model_panel.current_model(), plain)
        self.assertIn("cannot scan yet", window.viewport.warning.text(),
                      "choosing another model erased what the scanner reported")
        window.model_panel.models.setCurrentRow(0)  # back to the capture
        self.assertIs(window.model_panel.current_model(), model)
        self.assertIn("unverified", window.viewport.warning.text())

    def test_the_capture_pictures_are_the_capture_s_and_no_one_elses(self):
        window = self.open_window()
        model = window.open_pika_capture(pika_fixture.write_capture(self.session()))
        feeds = (window.model_panel.preview_difference, window.model_panel.preview_lines)
        for feed in feeds:
            self.assertFalse(feed.isHidden(), "the capture's own pictures are not shown")
        self.scan(window, frames=3)
        window.scan_panel.complete()
        for feed in feeds:
            self.assertTrue(feed.isHidden(),
                            "a scan taken here is wearing a recording's frames")
        window.model_panel.models.setCurrentRow(0)  # back to the capture
        self.assertIs(window.model_panel.current_model(), model)
        for feed in feeds:
            self.assertFalse(feed.isHidden(), "the pictures did not come back with the capture")

    def test_a_capture_without_its_calibration_is_said_not_guessed(self):
        window = self.open_window()
        placement = pika_fixture.write_capture(self.session(), calibration=False)
        model = window.open_pika_capture(placement)
        self.assertIsNotNone(model, "the capture should still be listed")
        self.assertIsNone(model.points)
        self.assertIn("Nothing reconstructed", model.warning)
        self.assertIn(pika_preview.CALIBRATION_NAME, model.warning)
        self.assertIn("nothing reconstructed", window.viewport.message.text())
        self.assertIn("no depth_calibration.json", window.viewport.warning.text())
        self.assertIn("no-preview", window.viewport.toast.text())

    def test_a_directory_that_is_not_a_capture_is_said_not_guessed(self):
        window = self.open_window()
        directory = self.session()
        directory.mkdir(parents=True)
        (directory / "notes.txt").write_text("not a capture")
        model = window.open_pika_capture(directory)
        self.assertIsNotNone(model)
        self.assertIsNone(model.points)
        self.assertIn("not-a-capture", window.viewport.toast.text())
        self.assertIn("not a directory written by pika_capture.py",
                      window.viewport.warning.text())

    def test_a_capture_that_reconstructed_nothing_says_which_failure_it_is(self):
        # A scan that captured no frames and a capture whose reconstruction
        # came to nothing both leave the 3D view empty. Choosing a model again
        # goes by the same route that opened it, so the capture must not end up
        # wearing the scan's message about frames it actually recorded.
        window = self.open_window()
        placement = pika_fixture.write_capture(self.session(), calibration=False)
        model = window.open_pika_capture(placement)
        self.assertIn("nothing reconstructed", window.viewport.message.text())
        empty = app.ScanModel("Empty", {"Model name": "Empty"})
        window.model_panel.add_model(empty)
        self.assertIn("no frames captured", window.viewport.message.text())
        window.model_panel.models.setCurrentRow(0)  # back to the capture
        self.assertIs(window.model_panel.current_model(), model)
        self.assertIn("nothing reconstructed", window.viewport.message.text())
        self.assertNotIn("no frames captured", window.viewport.message.text(),
                        "re-selecting the capture called it an empty scan")

    def test_the_menu_item_waits_for_no_scan_to_be_running(self):
        # The File menu refreshes its items as it opens, so this asks what it
        # would show rather than what the action happens to be doing.
        window = self.open_window()
        window._update_menus()
        self.assertTrue(window.open_capture_item.isEnabled())
        window.scan_panel.new_scan()
        wait_until(lambda: window.frames >= 2)
        window._update_menus()
        self.assertFalse(window.open_capture_item.isEnabled(),
                         "opening a capture mid-scan would steal the viewport")
        window.scan_panel.complete()
        wait_until(lambda: window.scan_panel.state is ScanState.IDLE)
        window._update_menus()
        self.assertTrue(window.open_capture_item.isEnabled())


class PikaLiveReconstructionTests(WindowTestCase):
    """The live reconstruction's result presentation.

    The worker hands back a dict that either carries a cloud or carries no
    cloud and a reason. The window has to keep the warning, the point count
    and the geometry on screen describing the same result. An empty answer
    must not leave the previous cloud up under a "nothing reconstructed"
    warning, and a cloud that comes back after an empty one must not leave
    that warning up over it. That contradiction — points counted in the status
    bar while the viewport says nothing was built — is what these pin down."""

    def arm(self, window: app.MainWindow) -> int:
        """Puts the window in the state a running live reconstruction is in and
        returns the token the next result must carry to be accepted."""
        window._live_recon_active = True
        window._live_token += 1
        window._live_framed = False
        window._live_cloud = None
        return window._live_token

    def cloud(self, n: int = 40):
        points = np.array([[x * 2.0, 0.0, 250.0] for x in range(n)], np.float32)
        colors = np.full((n, 3), 200, np.uint8)
        normals = np.tile([0.0, 0.0, -1.0], (n, 1)).astype(np.float32)
        return (points, colors, normals, None)

    def shot(self, slots=None, validated=False, difference=None):
        """One period as the window's live feeder sees it: two buffers, the
        device's tags for them when it gave any, and the difference the
        level reading consults when it did not."""
        if difference is None:
            difference = np.zeros((8, 16), np.int16)
        return app.PikaPreview(
            first=np.zeros((8, 16), np.uint8),
            second=np.full((8, 16), 25, np.uint8),
            difference=difference, gap_us=0, levels_differ=False, dropped=0,
            slots=slots, slots_validated=validated)

    def test_tagged_periods_route_the_job_per_camera(self):
        """A batch the device labelled every period of is routed per camera:
        the job carries both camera bits, so the worker runs the phase once
        per bit instead of once on the merged difference. The merged
        difference is what a strafing scanner's parallax splits into tracks
        no single calibration line fits; the bits keep each camera's lines
        on their own."""
        window = self.open_window()
        window._live_recon_active = True
        window._live_calibration = "some/cal.json"
        window._last_live_recon = 0.0
        sent = []
        window.live_reconstruct_requested.connect(
            lambda *args: sent.append(args))
        for _ in range(window.LIVE_RECON_MIN_PERIODS):
            window._offer_live_reconstruct(self.shot(slots=(0, 1),
                                                     validated=True))
        self.assertEqual(len(sent), 1)
        _token, periods, _cal, _illum, _distance, camera_bits = sent[0]
        self.assertEqual(camera_bits, [0, 1])
        self.assertEqual(len(periods), window.LIVE_RECON_MIN_PERIODS)

    def test_level_ordered_periods_run_the_merged_difference(self):
        """A batch with any period the device did not label is not routed:
        that period's buffers' camera identities are a guess, and routing a
        guess is worse than not routing. The job runs on the merged
        difference as before - camera_bits None."""
        window = self.open_window()
        window._live_recon_active = True
        window._live_calibration = "some/cal.json"
        window._last_live_recon = 0.0
        sent = []
        window.live_reconstruct_requested.connect(
            lambda *args: sent.append(args))
        difference = np.zeros((8, 16), np.int16)
        difference[0, ::50] = 25  # a bright tail: the second buffer is lit
        for index in range(window.LIVE_RECON_MIN_PERIODS):
            shot = (self.shot(slots=(0, 1), validated=True)
                    if index < window.LIVE_RECON_MIN_PERIODS - 1
                    else self.shot(difference=difference))
            window._offer_live_reconstruct(shot)
        self.assertEqual(len(sent), 1)
        self.assertIsNone(sent[0][5])

    def test_discovery_offers_the_validated_per_camera_calibration(self):
        """With nothing chosen, the live window falls back to the repo's
        validated per-camera fit (`calibrations/pika_per_camera_bench10.json`) -
        the most relevant calibration - rather than the older single-view
        calibration kept beside the captures. A calibration chosen by hand or
        by an earlier connect still wins over it."""
        window = self.open_window()
        self.assertTrue(app._DEFAULT_LIVE_CALIBRATION.is_file(),
                        "the default calibration must be committed in the repo")
        self.assertIsNone(window._live_calibration)
        window._discover_live_calibration()
        self.assertEqual(window._live_calibration,
                         app._DEFAULT_LIVE_CALIBRATION)
        # A calibration already chosen is kept, not replaced by the default.
        window._live_calibration = Path("hand/picked.json")
        with mock.patch.object(type(window), "_show_live_calibration"):
            window._discover_live_calibration()
        self.assertEqual(window._live_calibration, Path("hand/picked.json"))

    def test_the_worker_keeps_the_camera_that_saw_the_scene(self):
        """The worker's per-camera orchestration, whole: the phase runs
        once per bit and the reconstruction with points is kept. The
        fixture's difference is positive-only, so bit 0's half is empty
        and bit 1's carries the target; the emitted preview must be bit
        1's, and must say which bit it ran on - the log line and the
        window both read that off the preview."""
        root = Path(tempfile.mkdtemp(prefix="all3dscan-livecam-"))
        self.addCleanup(shutil.rmtree, root, True)
        placement = pika_fixture.write_capture(root)
        calibration = str(pika_preview.find_calibration(placement))
        ambient = np.full((pika_fixture.HEIGHT, pika_fixture.WIDTH),
                          pika_fixture.BACKGROUND + pika_fixture.SPILL,
                          np.uint8)
        lit = pika_fixture.frame(250.0, lit=True)
        worker = app.LiveReconstructWorker()
        got = []
        worker.reconstructed.connect(
            lambda token, preview, seconds: got.append(preview))
        worker.reconstruct(1, [(ambient, lit), (ambient, lit)], calibration,
                           pika_fixture.ILLUMINATION, 250.0, [0, 1])
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["camera_bit"], 1)
        self.assertIsNotNone(got[0]["cloud"])
        self.assertEqual(got[0]["status"], "preview")

    def test_a_warned_result_leaves_a_log_line_and_replayable_frames(self):
        """The standing debug log: the frames behind a warned live result
        must survive the run in a form the offline tools replay unchanged.
        The log is redirected at a temp folder - the test must not litter
        the repo's debug_logs/."""
        import pika_debug_log
        window = self.open_window()
        log_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, log_dir, True)
        window._debug_log = pika_debug_log.LiveDebugLog(root=log_dir)
        periods = [(np.full((6, 8), 10, np.uint8),
                    np.full((6, 8), 60, np.uint8))] * 3
        window._live_sent = (periods, [(3340, 3084)] * 3, "some/cal.json",
                             200.0, 40.0, 10.0, "line-mode-0")
        token = self.arm(window)
        window._on_live_reconstructed(
            token, {"cloud": None, "status": "refused",
                    "problems": ["no calibration applies to this scene"],
                    "warning": "Nothing reconstructed: no calibration applies",
                    "result": {"points": [], "counts": {},
                               "matching": {"traced": 7, "fitted": 7,
                                            "matched": 0}}}, 0.2)
        session = window._debug_log.session_dir
        self.assertIsNotNone(session, window._debug_log.last_error)
        line = json.loads((session / "log.jsonl").read_text().strip())
        self.assertEqual(line["problems"], ["no calibration applies to this scene"])
        self.assertEqual(line["traced"], 7)
        # The log says whether the job ran tape-anchored: the reading the
        # field held when the job was sent, as read.
        self.assertEqual(line["tape_mm"], 200.0)
        # And which signal floor the stereo job ran with, as read.
        self.assertEqual(line["stereo_floor"], 40.0)
        # The dedup radius and the light preset ride along too.
        self.assertEqual(line["stereo_dedup"], 10.0)
        self.assertEqual(line["illumination"], "line-mode-0")
        recordings = sorted(session.glob("frames-*"))
        self.assertEqual(len(recordings), 1)
        # And the frames replay with the unchanged offline tools.
        sys.path.insert(0, str(Path(app.__file__).resolve().parents[1]
                               / "tools"))
        import pika_replay
        loaded = pika_replay.load_recording(str(recordings[0]))
        found, rejects, _summary = pika_replay.observations(loaded)
        self.assertEqual(rejects, [])
        self.assertEqual(len(found), 3)

    def test_the_bar_says_the_clouds_cadence_not_the_frames(self):
        """The feed's FPS and the cloud's cadence are different numbers and
        the bar carries both: the first result only starts the clock, the
        second says a rate, and leaving live 3D takes the rate back to a dash."""
        window = self.open_window()
        window._live_sent = None  # nothing to log; this test is about the bar
        token = self.arm(window)
        result = {"cloud": self.cloud(), "status": "preview",
                  "warning": "", "result": {"points": [{}] * 40,
                                            "counts": {},
                                            "matching": {"traced": 7,
                                                         "fitted": 7,
                                                         "matched": 7}}}
        window._on_live_reconstructed(token, result, 0.2)
        self.assertEqual(window._live_fps.text(), "3D: —")
        time.sleep(0.05)
        window._on_live_reconstructed(token, result, 0.2)
        self.assertRegex(window._live_fps.text(), r"^3D: \d+\.\d/s$")
        window._clear_live_view()
        self.assertEqual(window._live_fps.text(), "3D: —")

    def test_a_clean_result_logs_no_frames(self):
        import pika_debug_log
        window = self.open_window()
        log_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, log_dir, True)
        window._debug_log = pika_debug_log.LiveDebugLog(root=log_dir)
        periods = [(np.full((6, 8), 10, np.uint8),
                    np.full((6, 8), 60, np.uint8))]
        window._live_sent = (periods, None, "some/cal.json", None, None,
                             None, None)
        token = self.arm(window)
        window._on_live_reconstructed(
            token, {"cloud": self.cloud(), "status": "preview",
                    "warning": "Experimental Pika preview - metric scale "
                               "unverified.",
                    "result": {"points": [{}] * 40, "counts": {},
                               "matching": {"traced": 7, "fitted": 7,
                                            "matched": 7}}}, 0.2)
        session = window._debug_log.session_dir
        self.assertEqual(list(session.glob("frames-*")), [])
        line = json.loads((session / "log.jsonl").read_text().strip())
        self.assertIsNone(line["tape_mm"])
        self.assertEqual(len((session / "log.jsonl").read_text().splitlines()),
                         1)

    def test_a_refusal_that_measured_a_distance_still_moves_the_gauge(self):
        """A scene that inverts wholly outside the calibrated range has
        no points but does have a distance. The gauge takes the
        estimate - out of band, in the band's own colour - because a
        blank gauge while the wall sits 20 mm under the calibration's
        floor is a gauge that lies by silence. A refusal that inverted
        nothing stays blank: an unmeasured estimate is not a
        distance."""
        window = self.open_window()
        token = self.arm(window)
        gauge = window.viewport.gauge
        window._on_live_reconstructed(
            token, {"cloud": None,
                    "warning": "no traced position came back inside the "
                               "calibration's supported range",
                    "result": {"counts": {"out-of-range": 3},
                               "depth_estimates": [158.0, 160.0, 162.0]}},
            0.1)
        self.assertIsNotNone(gauge.distance_mm)
        self.assertAlmostEqual(gauge.distance_mm, 160.0, places=3)
        window._on_live_reconstructed(
            token, {"cloud": None, "warning": "no laser line was traced",
                    "result": {"counts": {}, "depth_estimates": []}}, 0.1)
        self.assertIsNone(gauge.distance_mm)

    def test_a_cloud_takes_down_the_warning_an_empty_result_left_up(self):
        window = self.open_window()
        token = self.arm(window)
        # First an empty answer: nothing came back, and it says so.
        window._on_live_reconstructed(
            token, {"cloud": None,
                    "warning": "Nothing reconstructed: no reason given"}, 0.1)
        self.assertIn("Nothing reconstructed", window.viewport.warning.text())
        self.assertEqual(window.viewport.view3d.point_count, 0)
        self.assertEqual(window._points.text(), "Points: 0")
        # Then a real one on the same stream: the points and the warning have
        # to agree, not leave the old "nothing reconstructed" over new points.
        window._on_live_reconstructed(
            token, {"cloud": self.cloud(), "summary": {"observations": 6},
                    "warning": pika_preview.PREVIEW_WARNING}, 0.2)
        self.assertGreater(window.viewport.view3d.point_count, 0)
        self.assertEqual(window._points.text(), "Points: 40")
        self.assertNotIn("Nothing reconstructed", window.viewport.warning.text(),
                         "a cloud came back but the viewport still said nothing was built")
        self.assertIn("unverified", window.viewport.warning.text(),
                      "the live cloud carries the preview's scale caveat")

    def test_an_empty_result_takes_the_previous_cloud_down(self):
        window = self.open_window()
        token = self.arm(window)
        window._on_live_reconstructed(
            token, {"cloud": self.cloud(), "summary": {"observations": 6},
                    "warning": pika_preview.PREVIEW_WARNING}, 0.2)
        self.assertGreater(window.viewport.view3d.point_count, 0)
        self.assertEqual(window._points.text(), "Points: 40")
        # The next answer is empty: a cloud from the earlier result must not
        # stay on screen under a warning that says nothing was reconstructed.
        window._on_live_reconstructed(
            token, {"cloud": None,
                    "warning": "Nothing reconstructed: no reason given"}, 0.1)
        self.assertEqual(window.viewport.view3d.point_count, 0,
                         "a cloud from an earlier result stayed under a "
                         "\"nothing reconstructed\" warning")
        self.assertIsNone(window._live_cloud)
        self.assertEqual(window._points.text(), "Points: 0")
        self.assertIn("Nothing reconstructed", window.viewport.warning.text())

    def test_a_result_for_a_stopped_stream_is_dropped(self):
        window = self.open_window()
        token = self.arm(window)
        window._live_recon_active = False  # the user switched live off
        window._on_live_reconstructed(
            token, {"cloud": self.cloud(), "summary": {"observations": 6},
                    "warning": pika_preview.PREVIEW_WARNING}, 0.2)
        self.assertIsNone(window._live_cloud,
                          "a late result for a stopped stream was shown")

    def test_a_thin_cloud_says_most_positions_were_out_of_range(self):
        # A couple of lines survive while most of the scene inverts outside the
        # calibrated range. Counting only the survivors would let a thin sliver
        # read as the whole wall; the status has to say what was left out.
        window = self.open_window()
        token = self.arm(window)
        window._on_live_reconstructed(
            token, {"cloud": self.cloud(8), "summary": {"observations": 6},
                    "warning": pika_preview.PREVIEW_WARNING,
                    "result": {"counts": {"out-of-range": 1400}}}, 0.2)
        status = window.camera_panel.pika_live_status.text()
        self.assertIn("outside the calibrated range", status)
        self.assertIn("1,400", status)
        # A complete reconstruction says nothing about range.
        window._on_live_reconstructed(
            token, {"cloud": self.cloud(40), "summary": {"observations": 6},
                    "warning": pika_preview.PREVIEW_WARNING,
                    "result": {"counts": {}}}, 0.2)
        self.assertNotIn("calibrated range",
                         window.camera_panel.pika_live_status.text())

    def test_a_cloud_feeds_the_distance_gauge(self):
        # The same result that puts a cloud on screen also puts its distances
        # on the gauge - marker, histogram, and the calibration's bands so
        # the gauge stops wearing the POP 4 preset's zones over a Pika.
        window = self.open_window()
        token = self.arm(window)
        gauge = window.viewport.gauge
        window._on_live_reconstructed(
            token, {"cloud": self.cloud(), "summary": {"observations": 6},
                    "warning": pika_preview.PREVIEW_WARNING,
                    "gauge_bands": ((200, 300, 320, 320), (140, 360),
                                    "provisional bands"),
                    "gauge_distances": np.array([210.0, 240.0, 260.0]),
                    "gauge_centre_mm": 235.0}, 0.2)
        self.assertEqual(gauge.band_edges_mm, (200, 300, 320, 320))
        self.assertEqual(gauge.distance_mm, 235.0)
        self.assertEqual(gauge.zone, "excellent")
        # An empty result takes the marker down with the cloud: a gauge
        # reading a distance for a cloud that is no longer there describes
        # a scene the viewport says was never built.
        window._on_live_reconstructed(
            token, {"cloud": None,
                    "warning": "Nothing reconstructed: no reason given"}, 0.1)
        self.assertIsNone(gauge.distance_mm)
        self.assertEqual(gauge.zone, "idle")


class PikaLiveStereoTests(WindowTestCase):
    """The live line-stereo dispatch: what the window sends when the stereo
    toggle is on, and what it refuses.

    Stereo averages each exposure slot into one camera's view, so the rule
    is the slot's: a period the device did not label with two different
    exposure slots has no camera identity to average and is refused, not
    guessed (the 2026-12-07 burst: tag-blended views column-lag 0 px,
    slot-ordered 217 px). The job itself needs no fan calibration - the
    rig is embedded in the engine - and rides the window's existing answer
    path, so a stereo result presents like any other cloud."""

    def shot(self, slots=None, validated=False, difference=None):
        if difference is None:
            difference = np.zeros((8, 16), np.int16)
        return app.PikaPreview(
            first=np.zeros((8, 16), np.uint8),
            second=np.full((8, 16), 25, np.uint8),
            difference=difference, gap_us=0, levels_differ=False, dropped=0,
            slots=slots, slots_validated=validated)

    def test_stereo_mode_routes_the_job_to_the_stereo_signal(self):
        window = self.open_window()
        window._live_recon_active = True
        window._live_calibration = "some/cal.json"
        window._live_stereo = True
        window._last_live_recon = 0.0
        sent, fan = [], []
        window.live_stereo_requested.connect(lambda *a: sent.append(a))
        window.live_reconstruct_requested.connect(lambda *a: fan.append(a))
        for _ in range(window.LIVE_RECON_MIN_PERIODS):
            window._offer_live_reconstruct(self.shot(slots=(0, 1),
                                                     validated=True))
        self.assertEqual(len(sent), 1)
        self.assertEqual(fan, [])
        _token, periods, floor, _dedup = sent[0]
        self.assertEqual(len(periods), window.LIVE_RECON_MIN_PERIODS)
        # The knob's default is 0 = Auto: the scene picks the floor, and
        # None is what reaches the worker (pika_floor resolves it there).
        self.assertIsNone(floor)

    def test_the_stereo_floor_knob_reaches_the_job(self):
        """The knob is per scene: an edit between two jobs is the one the
        next job runs with, and the sent tuple carries it for the log."""
        window = self.open_window()
        window._live_recon_active = True
        window._live_calibration = None
        window._live_stereo = True
        window._last_live_recon = 0.0
        window.camera_panel.pika_floor_spin.setValue(25)
        # The light the job runs under, as the unit last reported it.
        window._pika_state = {"preset": "line-mode-2"}
        sent = []
        window.live_stereo_requested.connect(lambda *a: sent.append(a))
        for _ in range(window.LIVE_RECON_MIN_PERIODS):
            window._offer_live_reconstruct(self.shot(slots=(0, 1),
                                                     validated=True))
        self.assertEqual(len(sent), 1)
        _token, periods, floor, _dedup = sent[0]
        self.assertEqual(floor, 25.0)
        # The sent tuple carries all three for the log: the floor at [4],
        # the dedup radius at [5], and the light preset at [6].
        self.assertEqual(window._live_sent[4], 25.0)
        self.assertEqual(window._live_sent[5],
                         window.camera_panel.pika_track_dedup())
        self.assertEqual(window._live_sent[6], "line-mode-2")

    def test_the_stereo_floor_knob_at_zero_sends_auto(self):
        """0 on the knob is Auto: None is what reaches the worker, and the
        sent tuple carries None, never a 0 that would trace everything."""
        window = self.open_window()
        window._live_recon_active = True
        window._live_calibration = None
        window._live_stereo = True
        window._last_live_recon = 0.0
        window.camera_panel.pika_floor_spin.setValue(0)
        sent = []
        window.live_stereo_requested.connect(lambda *a: sent.append(a))
        for _ in range(window.LIVE_RECON_MIN_PERIODS):
            window._offer_live_reconstruct(self.shot(slots=(0, 1),
                                                     validated=True))
        self.assertEqual(len(sent), 1)
        _token, periods, floor, _dedup = sent[0]
        self.assertIsNone(floor)
        self.assertIsNone(window._live_sent[4])

    def test_the_track_dedup_knob_reaches_the_job(self):
        """The dedup knob is read at emit time, like the floor: an edit
        between two jobs is the one the next job runs with."""
        window = self.open_window()
        window._live_recon_active = True
        window._live_calibration = None
        window._live_stereo = True
        window._last_live_recon = 0.0
        window.camera_panel.pika_dedup_spin.setValue(15)
        sent = []
        window.live_stereo_requested.connect(lambda *a: sent.append(a))
        for _ in range(window.LIVE_RECON_MIN_PERIODS):
            window._offer_live_reconstruct(self.shot(slots=(0, 1),
                                                     validated=True))
        self.assertEqual(len(sent), 1)
        _token, periods, floor, dedup = sent[0]
        self.assertEqual(dedup, 15.0)
        # The floor knob is untouched, so it still carries its default
        # (Auto).
        self.assertIsNone(floor)

    def test_stereo_mode_needs_no_calibration(self):
        window = self.open_window()
        window._live_recon_active = True
        window._live_calibration = None
        window._live_stereo = True
        window._last_live_recon = 0.0
        sent = []
        window.live_stereo_requested.connect(lambda *a: sent.append(a))
        for _ in range(window.LIVE_RECON_MIN_PERIODS):
            window._offer_live_reconstruct(self.shot(slots=(1, 0),
                                                     validated=True))
        self.assertEqual(len(sent), 1)

    def test_stereo_mode_refuses_a_period_it_cannot_slot_order(self):
        window = self.open_window()
        window._live_recon_active = True
        window._live_calibration = "some/cal.json"
        window._live_stereo = True
        window._last_live_recon = 0.0
        sent, fan = [], []
        window.live_stereo_requested.connect(lambda *a: sent.append(a))
        window.live_reconstruct_requested.connect(lambda *a: fan.append(a))
        difference = np.zeros((8, 16), np.int16)
        difference[0, ::50] = 25  # level-ordered: no slot identity at all
        with mock.patch.object(window._debug_log, "log_note"):
            for _ in range(window.LIVE_RECON_MIN_PERIODS + 2):
                window._offer_live_reconstruct(self.shot(difference=difference))
        self.assertEqual(sent, [])
        self.assertEqual(fan, [])
        self.assertEqual(len(window._live_periods), 0)

    def test_the_worker_runs_the_stereo_preview_and_answers_on_the_same_signals(self):
        worker = app.LiveReconstructWorker()
        got = []
        worker.reconstructed.connect(
            lambda token, preview, seconds: got.append((token, preview)))
        answer = {"status": "preview", "cloud": None}
        with mock.patch("pika_preview.preview_for_stereo_periods",
                        return_value=answer) as fake:
            worker.reconstruct_stereo(
                7, [(np.zeros((4, 4), np.uint8),) * 2], 25.0)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], 7)
        self.assertIs(got[0][1], answer)
        fake.assert_called_once()
        self.assertEqual(fake.call_args.kwargs["min_signal"], 25.0)

    def test_the_worker_forwards_track_dedup_to_the_preview(self):
        worker = app.LiveReconstructWorker()
        answer = {"status": "preview", "cloud": None}
        with mock.patch("pika_preview.preview_for_stereo_periods",
                        return_value=answer) as fake:
            worker.reconstruct_stereo(
                7, [(np.zeros((4, 4), np.uint8),) * 2], 25.0, 15.0)
        self.assertEqual(fake.call_args.kwargs["track_dedup_px"], 15.0)

    def test_toggling_stereo_sets_the_mode_flag(self):
        window = self.open_window()
        window._on_live_stereo_toggled(True)
        self.assertTrue(window._live_stereo)
        window._on_live_stereo_toggled(False)
        self.assertFalse(window._live_stereo)

    def test_a_stereo_result_presents_like_any_other(self):
        window = self.open_window()
        window._live_recon_active = True
        window._live_token += 1
        window._live_framed = False
        token = window._live_token
        n = 30
        points = np.array([[x * 2.0, 0.0, 200.0] for x in range(n)],
                          dtype=np.float32)
        preview = {
            "status": "preview",
            "cloud": (points, np.full((n, 3), 200, np.uint8),
                      np.tile([0.0, 0.0, -1.0], (n, 1)).astype(np.float32),
                      None),
            "summary": {"observations": 12},
            "warning": "Live line-stereo: median depth 200 mm, 90% matched.",
            "result": {"points": [], "coverage": 0.9},
            "gauge_distances": np.full(n, 200.0),
            "gauge_centre_mm": None,
            "gauge_bands": None,
        }
        window._on_live_reconstructed(token, preview, 0.1)
        self.assertEqual(window._points.text(), f"Points: {n:,}")

    def test_the_panel_button_rides_with_the_device_not_the_calibration(self):
        from panels import CameraPanel
        panel = CameraPanel()
        self.assertFalse(panel.pika_live_stereo.isEnabled())
        panel.set_pika(True)
        self.assertTrue(panel.pika_live_stereo.isEnabled())
        seen = []
        panel.pika_live_stereo_toggled.connect(seen.append)
        panel.pika_live_stereo.setChecked(True)
        self.assertEqual(seen, [True])
        panel.clear_pika()
        self.assertFalse(panel.pika_live_stereo.isChecked())
        self.assertFalse(panel.pika_live_stereo.isEnabled())
        # The reset was signal-blocked, like the fan button's.
        self.assertEqual(seen, [True])

    def test_the_worker_passes_a_temporal_gate_and_reuses_it(self):
        """The gate is the worker's and spans the session's jobs: the same
        object is handed to every stereo job, so one line's depth history
        carries from job to job rather than restarting each time."""
        worker = app.LiveReconstructWorker()
        answer = {"status": "preview", "cloud": None}
        gates = []

        def record(*a, **k):
            gates.append(k.get("temporal_gate"))
            return answer

        with mock.patch("pika_preview.preview_for_stereo_periods") as fake:
            fake.side_effect = record
            worker.reconstruct_stereo(1, [(np.zeros((4, 4), np.uint8),) * 2], 25.0)
            worker.reconstruct_stereo(2, [(np.zeros((4, 4), np.uint8),) * 2], 25.0)
        self.assertEqual(len(gates), 2)
        self.assertIsNotNone(gates[0])
        self.assertIs(gates[0], gates[1])          # one gate across the jobs
        self.assertIs(gates[0], worker._temporal_gate)

    def test_reset_temporal_clears_the_gate(self):
        worker = app.LiveReconstructWorker()
        # Before the first job there is no gate; resetting is a no-op, not a crash.
        worker.reset_temporal()
        self.assertIsNone(worker._temporal_gate)
        answer = {"status": "preview", "cloud": None}
        with mock.patch("pika_preview.preview_for_stereo_periods",
                        return_value=answer):
            worker.reconstruct_stereo(1, [(np.zeros((4, 4), np.uint8),) * 2], 25.0)
        self.assertIsNotNone(worker._temporal_gate)
        # A new live session must not inherit the old session's depth history.
        worker._temporal_gate._lines.append({"col": 1.0, "depths": [200.0]})
        worker.reset_temporal()
        self.assertEqual(worker._temporal_gate._lines, [])

    def test_auto_floor_is_picked_once_and_cached_across_the_session(self):
        """The floor is a property of the scene and the scene holds for a
        session: the first auto job lets the preview pick (None reaches it),
        and the next jobs ride on the cached choice instead of paying for
        the ladder again."""
        worker = app.LiveReconstructWorker()
        answer = {"status": "preview", "cloud": None,
                  "result": {"stereo_floor": 30.5}}
        seen = []
        dark = [(np.zeros((8, 8), np.uint8), np.full((8, 8), 200, np.uint8))]
        with mock.patch("pika_preview.preview_for_stereo_periods") as fake:
            def record(*a, **k):
                seen.append(k.get("min_signal"))
                return answer
            fake.side_effect = record
            worker.reconstruct_stereo(1, dark, None)
            worker.reconstruct_stereo(2, dark, None)
        self.assertEqual(seen, [None, 30.5])

    def test_auto_floor_is_re_picked_when_the_scene_changes(self):
        # p99 jumped 200 -> 220 between the jobs: a new scene, so the cached
        # floor must not ride along.
        worker = app.LiveReconstructWorker()
        answer = {"status": "preview", "cloud": None,
                  "result": {"stereo_floor": 30.5}}
        seen = []
        dark = [(np.zeros((8, 8), np.uint8), np.full((8, 8), 200, np.uint8))]
        bright = [(np.full((8, 8), 100, np.uint8),
                   np.full((8, 8), 220, np.uint8))]
        with mock.patch("pika_preview.preview_for_stereo_periods") as fake:
            def record(*a, **k):
                seen.append(k.get("min_signal"))
                return answer
            fake.side_effect = record
            worker.reconstruct_stereo(1, dark, None)     # picks 30.5
            worker.reconstruct_stereo(2, dark, None)     # rides on it
            worker.reconstruct_stereo(3, bright, None)   # scene moved
        self.assertEqual(seen, [None, 30.5, None])

    def test_reset_temporal_clears_the_auto_floor_too(self):
        # A new live session re-picks the floor for its own scene, so the
        # session's choice must not survive the reset.
        worker = app.LiveReconstructWorker()
        worker._auto_floor = 30.5
        worker._auto_p99 = 200.0
        worker.reset_temporal()
        self.assertIsNone(worker._auto_floor)
        self.assertEqual(worker._auto_p99, 0.0)

    def test_starting_a_live_session_resets_the_temporal_gate(self):
        """A new live session must not inherit the previous session's depth
        history: starting the session emits the reset the worker clears its
        gate on. The log is redirected at a temp folder so the toggle's
        new_session() does not litter the repo's debug_logs/."""
        import pika_debug_log
        window = self.open_window()
        log_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, log_dir, True)
        window._debug_log = pika_debug_log.LiveDebugLog(root=log_dir)
        window._pika = True
        window._live_stereo = True  # stereo needs no calibration to start
        window._live_calibration = None
        emitted = []
        window.live_reset_temporal.connect(lambda: emitted.append(True))
        window._on_pika_live_toggled(True)
        self.assertEqual(emitted, [True])
        self.assertTrue(window._live_recon_active)


class PikaTapeFieldTests(unittest.TestCase):
    """The live window's tape field: the one number the live walk is
    allowed to carry that the reconstruction must never invent (BENCH-02).
    Blank is no reading; anything that is not a finite positive millimetre
    figure is refused, not guessed."""

    def test_the_tape_field_reads_what_a_tape_could_have_said(self):
        from PyQt6.QtWidgets import QApplication
        from panels import CameraPanel
        QApplication.instance() or QApplication([])
        panel = CameraPanel()
        panel.pika_tape.setText("")
        self.assertIsNone(panel.pika_tape_mm())
        panel.pika_tape.setText("200")
        self.assertEqual(panel.pika_tape_mm(), 200.0)
        panel.pika_tape.setText("  200.5 ")
        self.assertEqual(panel.pika_tape_mm(), 200.5)
        panel.pika_tape.setText("twenty")
        self.assertIsNone(panel.pika_tape_mm())
        panel.pika_tape.setText("-200")
        self.assertIsNone(panel.pika_tape_mm())

    def test_the_worker_carries_the_reading_through_to_the_engine(self):
        # The worker's distance_mm is the field's reading, passed whole to
        # the preview, which passes it to the engine: one wire, end to end.
        from app import LiveReconstructWorker
        worker = LiveReconstructWorker()
        seen = {}

        def fake_preview(periods, calibration_path, **kwargs):
            seen.update(kwargs)
            return {"cloud": None, "status": "preview", "result": {}}

        with mock.patch("pika_preview.preview_for_periods", fake_preview):
            worker.reconstruct(1, [], "some/cal.json", None, 200.0)
        self.assertEqual(seen.get("distance_mm"), 200.0)


class MessagePanelStabilityTests(unittest.TestCase):
    """The bench report was the left panel's text box resizing over and over
    as messages arrived: a word-wrapped QLabel's size hint grows with its
    text, and in a form that re-sizes the column on every message. The message
    boxes are fixed-height now, so the panel's height — and the column — must
    not move whatever the messages say."""

    def test_a_longer_message_never_moves_the_panel(self):
        from PyQt6.QtWidgets import QApplication
        from panels import CameraPanel
        QApplication.instance() or QApplication([])
        panel = CameraPanel()
        panel.resize(300, 900)
        panel.show()
        QApplication.processEvents()
        long_msg = (
            "no traced position came back inside the calibration's supported "
            "range (2797 behind-asymptote, 1 row-untraced); this scene traced "
            "the same ranks as the calibration (7 lines) and the target is "
            "outside the 110-390 mm the calibration was fitted for, so "
            "nothing is placed")
        heights = lambda: (panel.pika_live_status_box.height(),
                           panel.pika_alternation_box.height(),
                           panel.pika_status_box.height(),
                           panel.sizeHint().height())
        before = heights()
        panel.pika_live_status.setText(long_msg)
        panel.pika_alternation.setText(
            "the two halves differ, the stamps were 1234 us apart, slots "
            "3340 and 3084, both labelled by the device")
        QApplication.processEvents()
        self.assertEqual(heights(), before)
        panel.pika_live_status.setText("")
        QApplication.processEvents()
        self.assertEqual(heights(), before)


if __name__ == "__main__":
    unittest.main()
