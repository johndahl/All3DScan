"""Tests of the Pika backend with a real scanner: what its depth camera really
sends, judged by the buffers it hands over (CLAUDE.md, "Prefer evidence the
device itself gives you").

They hold the scanner for a few seconds, so they only run when asked, with a
Pika plugged in:

    ALL3DSCAN_PIKA_TESTS=1 .venv/bin/python -m unittest gui_python/tests/test_pika_hardware.py

The numbers checked here are the ones measured on the bench and written up in
tools/pika_capture.py: 1280x960 greyscale from the node whose name holds "De",
two buffers per frame period about 3.1 ms apart, and one period per frame
period — 60.3 periods/s steady state from a node that agreed to 60 fps on
2026-11-23, the next period's first buffer 13.5 ms after the previous period's
second. So the pairing threshold, half the negotiated period, is 8333 us at
60 fps and sits between the two, and the projector's 0.2 s settling costs
twelve periods rather than the six a count at half the rate would skip.

test_3 needs the projector driven, and the engine drives it now: illuminate()
with a preset and set_exposure() with the window the alternation was measured
at. Which preset is a measured question, not a matter of taste: on this unit
gate 3 carries the light, and gate 152 refuses to be lit while modifier 192
holds 6, so the run asks for "line-mode-6" — that light without the gate the
unit will not have. The illumination tests below drive "speckle-lit" anyway,
because a preset the unit answers half-refused is a case the API has to report
rather than hide. Whether the two buffers of a period then sit at different
levels is a question about what is in front of the scanner: measured on
2026-11-24 the lit gates moved the frame maximum from 18 to 72 and the frame
means not at all, and the test says so rather than calling a split of the noise
a pattern.
"""

import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

import all3dscan_engine as engine  # noqa: E402

ASKED = os.environ.get("ALL3DSCAN_PIKA_TESTS") == "1"

# Measured on the bench 2026-11-22, and what the C++ backend opens the node at.
WIDTH, HEIGHT = 1280, 960

# The one buffer flag the backend acts on, from linux/videodev2.h: "buffer is
# ready, but the data contained within is corrupted". Spelled out here because
# the neighbouring bits mean something else entirely — 0x4 is "buffer is ready",
# 0x1 that it is mapped — and reading the wrong one of them says a damaged frame
# arrived when none did.
V4L2_BUF_FLAG_ERROR = 0x00000040


@unittest.skipUnless(ASKED, "set ALL3DSCAN_PIKA_TESTS=1 to test with a real Pika")
class PikaSensorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not engine.pika_present():
            raise unittest.SkipTest("no Pika depth node on this machine")
        cls.sensor = engine.PikaSensor()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "sensor"):
            cls.sensor.close()

    def periods(self, count: int, timeout_ms: int = 1000) -> list:
        """The next `count` frame periods, as each period's first buffer: the
        one the driver gave up first, which is not the same thing as the
        brighter one."""
        seen = []
        deadline = time.monotonic() + 2.0 + 0.2 * count
        while len(seen) < count:
            if time.monotonic() > deadline:
                raise AssertionError(
                    f"only {len(seen)} of {count} periods came: {self.sensor.last_error}")
            image = self.sensor.capture(timeout_ms)
            if image is not None:
                seen.append(image)
        return seen

    def test_0_there_is_no_image_before_the_first_capture(self):
        """Before a period has completed there is no image to describe, and
        difference() and second() say so the same way: a (0, 0) array of the
        dtype a real one would use. Reshaping an empty buffer to the frame's
        size would raise instead, and a caller checking .size would then have to
        know which of the two the backend does. A capture with no time to wait
        gives up rather than blocking, and the node is still there after it."""
        for name, image, dtype in (("difference()", self.sensor.difference(), np.int16),
                                   ("second()", self.sensor.second(), np.uint8)):
            self.assertEqual(image.shape, (0, 0), f"{name} before the first capture")
            self.assertEqual(image.dtype, dtype, name)
        self.assertIsNone(self.sensor.capture(0), "a capture with no timeout waited anyway")
        self.assertTrue(self.sensor.connected)

    def test_1_it_opens_at_the_measured_size_and_rate(self):
        self.assertEqual((self.sensor.width, self.sensor.height), (WIDTH, HEIGHT))
        self.assertEqual(self.sensor.backend, "V4L2")
        self.assertTrue(self.sensor.connected)
        self.assertGreaterEqual(self.sensor.fps, 30)
        self.assertLessEqual(self.sensor.fps, 120)
        # Half the period the camera agreed to, which is what the pairing of
        # two buffers into one exposure period splits on.
        self.assertEqual(self.sensor.pair_threshold_us,
                         1_000_000 // self.sensor.fps // 2)

    def test_2_periods_come_two_buffers_at_a_time(self):
        self.periods(12)  # past the projector's ramp, so the rate is steady state
        start = time.monotonic()
        images = self.periods(40)
        rate = len(images) / (time.monotonic() - start)
        print(f"\n  {rate:.1f} periods/s steady state from a {self.sensor.fps} fps node; "
              f"dropped buffers {self.sensor.dropped_buffers}")
        for image in images:
            self.assertEqual(image.shape, (HEIGHT, WIDTH))
            self.assertEqual(image.dtype, np.uint8)
        # A period is one frame period — 60.3/s measured from a node that agreed
        # to 60 — so the steady-state period rate is the node's rate. Half that
        # is buffers dropped in pairs; twice it is the pairing splitting single
        # buffers into periods.
        self.assertGreater(rate, self.sensor.fps * 0.6, "slower than the node runs")
        self.assertLess(rate, self.sensor.fps * 1.6, "faster than the node runs")
        self.assertLess(self.sensor.gap_us, self.sensor.pair_threshold_us)

    def test_3_the_two_buffers_of_a_period_are_two_exposures(self):
        # difference() is only worth having when the period's two buffers
        # really sit at different levels. With the emitters dark they collapse
        # together, and levels_alternate says so rather than calling a split of
        # the noise a pattern. So light the projector here and watch the
        # alternation appear: that is what the preset is for, and the settling
        # window the sensor restarts when the gates move is what stops periods
        # from before the write being read as ones from after it.
        self.periods(40)  # enough buffers for the alternation test to judge
        if not self.sensor.levels_alternate:
            # The light this unit will actually take: gate 3 with the pattern
            # modifier at 6. "speckle-lit" asks for gate 152 as well, and this
            # unit refuses it while 192 holds 6 — see the preset table in
            # engine_rust/src/pika.rs. The exposure is part of the same
            # decision: the alternation was measured at 2000, and the darker
            # half of each period has to still have something to integrate.
            self.sensor.set_exposure(2000)
            self.sensor.illuminate("line-mode-6")
            self.assertTrue(self.sensor.lit,
                            f"no gate took the light the preset asked for: "
                            f"{self.sensor.illumination}")
            self.periods(40)
        print(f"\n  levels alternate: {self.sensor.levels_alternate}; "
              f"gap {self.sensor.gap_us} us; lit gates {self.sensor.lit_gates}")
        if not self.sensor.levels_alternate:
            self.skipTest(f"the gates are lit and the exposure raised, and the "
                          f"levels still do not alternate: what is in front of "
                          f"the scanner is too flat to see the light on "
                          f"({self.sensor.lit_gates} lit, "
                          f"{self.sensor.illumination_refusals} refused)")
        difference = self.sensor.difference()
        self.assertEqual(difference.shape, (HEIGHT, WIDTH))
        self.assertEqual(difference.dtype, np.int16)
        self.assertGreater(float(np.abs(difference).mean()), 0.5)

    def test_4_the_two_buffers_of_a_period_are_the_same_scene_twice(self):
        """The pair is one period's two buffers, whichever of them the light is
        in: the same size, both kept until the next period arrives, and
        difference() the second minus the first in the order they arrived.

        Which of the two is the brighter is a measured question, so it is
        printed rather than asserted: a run that puts the light in the second
        buffer is a finding about this unit, not a failure of the pairing."""
        self.periods(4)
        first = self.sensor.capture()
        self.assertIsNotNone(first)
        second = self.sensor.second()
        difference = self.sensor.difference()
        self.assertEqual(first.shape, second.shape)
        self.assertEqual(difference.shape, (HEIGHT, WIDTH))
        self.assertEqual(difference.dtype, np.int16)
        print(f"\n  first mean {first.mean():.1f}, second mean {second.mean():.1f}; "
              f"levels differ: {self.sensor.levels_alternate}")
        if self.sensor.levels_alternate:
            self.assertNotEqual(float(first.mean()), float(second.mean()),
                                "levels_alternate, and a period whose two "
                                "buffers have the same mean")
        # The order the driver gave them up in is what difference() is built
        # from, so the sign is part of the answer rather than a conclusion the
        # backend reached by sorting the pair first.
        self.assertTrue(
            np.array_equal(difference,
                           second.astype(np.int16) - first.astype(np.int16)),
            "difference() is not the second buffer minus the first, in arrival order")
        # The newest period's pair, kept until the next period arrives rather
        # than spent on reading: capturing once and then looking at both buffers
        # is the whole point of the two-buffer design.
        self.assertEqual(self.sensor.second().tolist(), second.tolist())
        self.assertEqual(self.sensor.difference().tolist(), difference.tolist())

    def test_5_the_driver_says_what_it_delivered(self):
        """What the node stamps its buffers with, read back through the sensor:
        its own numbering, and whether it says a buffer came through damaged.

        A period whose two buffers are not neighbours in the numbering is not
        two exposures of one moment however close their timestamps look, and a
        buffer the driver marks damaged is refused before pairing rather than
        compared with its neighbour and called a frame. The three counters are
        kept apart because they mean three different things: this reader failing
        to pair, the device reporting a fault, and buffers that never arrived."""
        self.periods(20)
        gaps = self.sensor.sequence_gaps
        errored = self.sensor.errored_buffers
        dropped = self.sensor.dropped_buffers
        # The flags of the newest buffer the node gave up, as it stamped them.
        # Only one bit of them is acted on — the corrupted-data one, which is
        # what errored_buffers counts — and this is the rest of what it said,
        # which is what the count is read against when it moves.
        flags = self.sensor.last_buffer_flags
        print(f"\n  sequence gaps {gaps}; errored buffers {errored}; "
              f"dropped buffers {dropped}; missing from the newest period "
              f"{self.sensor.missing_buffers}; newest buffer's flags "
              f"0x{flags:08x}")
        self.assertFalse(
            flags & V4L2_BUF_FLAG_ERROR,
            f"the newest buffer came through with the driver's corrupted-data "
            f"bit set (flags 0x{flags:08x}) and was paired anyway")
        self.assertEqual(
            self.sensor.missing_buffers, 0,
            "the newest period's two buffers are not neighbours in the driver's "
            "own numbering: something arrived between them and was not seen")
        self.periods(20)
        self.assertGreaterEqual(self.sensor.sequence_gaps, gaps,
                                "the count of buffers that never arrived went down")
        self.assertGreaterEqual(self.sensor.errored_buffers, errored,
                                "the count of damaged buffers went down")
        self.assertGreaterEqual(self.sensor.dropped_buffers, dropped,
                                "the count of buffers that could not be paired went down")

    def test_6_the_device_labels_its_own_buffers(self):
        """The device's own answer about which of a period's two buffers is
        which, read back through exposure_slots.

        The order the buffers arrive in is not that answer — over one run the
        dimmer of a pair came first in nine periods and second in two — and
        sorting each pair by brightness is not it either: with nothing in front
        of the scanner the two levels collapse together and the brighter of the
        two is whichever caught more noise. So the label has to come from the
        device, and this checks that it does and that it is used honestly:

          * it is None, not a guess, whenever the metadata did not validate;
          * when it is there, the period's two buffers hold the two different
            slots, which is what gives difference() a sign worth reading;
          * it is the device's answer and not one read off arrival order, which
            is what the two slots appearing as a period's first buffer says.
        """
        self.periods(40)  # past the projector's ramp, so metadata is steady
        # The node has to be open before any of the rest of this means anything.
        # One that never opened leaves exposure_slots None for every period,
        # which from here is indistinguishable from a device that labels nothing
        # at all — and the Pika's metadata node is a UVC payload-header stream
        # that reports a packet size with no record width, so an opener that
        # insisted on a width refused the only node carrying the label and every
        # period went unlabelled. Say which of the two it is before asserting
        # anything about the labels.
        self.assertTrue(
            self.sensor.metadata_streamed,
            f"the depth node has no metadata companion open to ask: "
            f"{self.sensor.last_error}")
        self.assertGreater(
            self.sensor.metadata_records, 0,
            "the metadata node is open but produced no record in 40 periods, so "
            "nothing here can be labelled by the device")
        dropped = self.sensor.dropped_buffers
        labelled = []
        periods_seen = 0
        deadline = time.monotonic() + 14.0
        while periods_seen < 60 and time.monotonic() < deadline:
            if self.sensor.capture(1000) is None:
                continue
            periods_seen += 1
            slots = self.sensor.exposure_slots
            self.assertTrue(
                self.sensor.exposure_slots_validated or slots is None,
                "exposure_slots_validated is False and exposure_slots answered "
                "anyway: the engine labelled the buffers without the device "
                "saying which of them is which")
            if slots is not None:
                labelled.append(slots)
        firsts = [slots[0] for slots in labelled]
        dropped = self.sensor.dropped_buffers - dropped
        changes = sum(one != two for one, two in zip(firsts, firsts[1:]))
        print(f"\n  {len(labelled)} of {periods_seen} periods labelled by the "
              f"device; first-buffer slots {firsts[:20]}; phase moved {changes} "
              f"times over {len(firsts)} labelled periods, {dropped} buffers "
              f"dropped; {self.sensor.metadata_records} records read; window "
              f"{self.sensor.metadata_window_us} us; metadata error "
              f"{self.sensor.metadata_error!r}")
        # The device sends metadata records for every buffer it sends — 19 of
        # them over each of 426 buffers at 60 fps, read straight off the two
        # nodes — so a period with no label is a period whose records arrived
        # late or disagreed, and most periods having none means the association
        # is not working rather than that the device is quiet.
        self.assertGreaterEqual(
            len(labelled), periods_seen * 9 // 10,
            f"the device labelled only {len(labelled)} of {periods_seen} "
            f"periods: {self.sensor.metadata_error}")
        for slots in labelled:
            self.assertEqual(sorted(slots), [0, 1],
                             f"a period's two buffers are not the two exposures: "
                             f"{slots}")
        # The phase of the pair is the device's, and the device does not hold
        # it. Read straight off the two nodes over 426 buffers at 60 fps, the
        # low bit of the state word splits all 210 two-buffer periods into the
        # two exposures, and the first buffer's slot changes 108 times across
        # them — which is what docs/protocol/RE_NOTES.md already counted on the
        # wire: the lit exposure lands first in 1,155 of 3,204 periods. So a
        # first slot that never moved here would be the engine inventing a
        # phase rather than reporting one, and the way it would invent one is
        # by reading the label off arrival order. That is the failure this
        # catches; the wandering it used to fail on is the device, not a bug.
        self.assertEqual(
            set(firsts), {0, 1},
            f"every labelled period names slot {firsts[0]} as its first buffer, "
            f"over {len(firsts)} periods ({dropped} buffers dropped): the label "
            f"is being read off arrival order rather than off the device")

    def test_7_closing_is_idempotent_and_takes_the_images_with_it(self):
        """close() is what a finally: block calls and what the context manager
        calls, so a second close must not raise — or the error that matters gets
        replaced by one about the sensor. After it there is nothing to ask: the
        last period's images go with the sensor rather than sitting around
        looking current."""
        self.sensor.close()
        self.sensor.close()
        self.assertTrue(self.sensor.closed)
        self.assertFalse(self.sensor.connected)
        for name, call in (("capture", lambda: self.sensor.capture()),
                           ("second", self.sensor.second),
                           ("difference", self.sensor.difference),
                           ("exposure_slots", lambda: self.sensor.exposure_slots),
                           ("metadata_records", lambda: self.sensor.metadata_records),
                           ("last_error", lambda: self.sensor.last_error)):
            with self.assertRaises(ValueError, msg=name):
                call()


@unittest.skipUnless(ASKED, "set ALL3DSCAN_PIKA_TESTS=1 to test with a real Pika")
class PikaSensorRampTests(unittest.TestCase):
    """The projector's settling, watched from the moment a sensor opens.

    The ramp is measured from the first buffer the stream delivers, so it can
    only be seen by a sensor that has just been opened: one that has been
    streaming for a second has already waited it out. That is why this is a
    second class with a sensor of its own rather than another test in the first.
    """

    @classmethod
    def setUpClass(cls):
        if not engine.pika_present():
            raise unittest.SkipTest("no Pika depth node on this machine")

    def test_the_first_frame_is_past_the_projectors_settling(self):
        # The projector takes ~0.2 s to settle once its gates are written, and a
        # period inside that ramp is the spin-up dip: it pairs, it looks like a
        # frame, and it says nothing was projected. The sensor waits that span
        # out on the stream's own clock rather than counting periods, so the
        # first frame cannot arrive before it — and cannot take so long that a
        # caller gives up on a working scanner either.
        started = time.monotonic()
        sensor = engine.PikaSensor()
        try:
            image = sensor.capture(3000)
            waited = time.monotonic() - started
            self.assertIsNotNone(image, sensor.last_error)
            self.assertGreaterEqual(waited, 0.15, "a frame from inside the settling ramp")
            self.assertLess(waited, 1.5, "the ramp is a fifth of a second, not a stall")
        finally:
            sensor.close()


@unittest.skipUnless(ASKED, "set ALL3DSCAN_PIKA_TESTS=1 to test with a real Pika")
class PikaIlluminationTests(unittest.TestCase):
    """The emitters driven, read back, and put back.

    That a light the engine turned on is off again when the sensor closes is not
    something the depth camera can say for itself: with the gates dark its two
    buffers collapse together, which is also exactly what a scanner that was
    never lit looks like. So the claim is checked against the device's own
    property reads - and, in the second test, through a sensor opened after the
    close, which is what the next program to touch the scanner finds.
    """

    @classmethod
    def setUpClass(cls):
        if not engine.pika_present():
            raise unittest.SkipTest("no Pika depth node on this machine")

    def test_the_preset_lights_gates_and_dark_puts_them_out(self):
        sensor = engine.PikaSensor()
        try:
            # Read before writing: what the unit holds before this session asks
            # for anything is the state the close has to leave it in, and a gate
            # found already lit is a leftover from an earlier run rather than
            # light this one turned on.
            found = dict(sensor.probe_illumination())
            self.assertTrue(found,
                            "the unit answered none of its illumination properties")
            refused = None
            try:
                sensor.illuminate("speckle-lit")
            except OSError as exc:
                # Measured on 2026-11-24: this unit refuses gate 152 while 192
                # holds 6, and says so rather than pretending the whole preset
                # went in. The light that preset is for is gate 3, and whether
                # the run has any is what the assertion below decides.
                refused = str(exc)
            self.assertTrue(sensor.lit,
                            f"no gate took the light the preset asked for: "
                            f"{sensor.illumination}")
            if refused:
                self.assertTrue(sensor.illumination_refusals,
                                f"illuminate() raised with nothing recorded: "
                                f"{refused}")
            gates = sensor.lit_gates
            self.assertTrue(gates, "lit without naming a gate")
            moved = {pid: value for pid, value in dict(sensor.illumination).items()
                     if found.get(pid, 0) != value}
            # Either the write moved a gate, or a gate was already lit when we
            # opened - which is what the close test below is there to catch.
            self.assertTrue(any(pid in gates for pid in moved)
                            or any(found.get(pid, 0) != 0 for pid in gates),
                            f"nothing lit moved: found {found}, "
                            f"now {sensor.illumination}")
            print(f"\n  found {found}; lit gates {gates}; moved {moved}; "
                  f"held by the unit {sensor.unrestored_illumination}")

            sensor.dark()
            self.assertFalse(sensor.lit,
                             f"dark() left a gate lit: {sensor.illumination}")
            # The verdict is the device's, not the engine's echo of what it
            # wrote: read the properties back off the unit and ask which gates
            # it says are shining.
            after = dict(sensor.probe_illumination())
            self.assertFalse(sensor.lit_gates,
                             f"the unit still reads lit after dark(): {after}")
            off_target = {pid: (found.get(pid), value) for pid, value in after.items()
                          if found.get(pid) != value}
            if off_target:
                # A modifier the unit's own work mode pins is the device's answer
                # rather than a light left on: it is reported, and it is not a
                # gate, which the assertion above already established.
                print(f"  held by the unit, not restored: {off_target}; "
                      f"refusals: {sensor.illumination_refusals}")
        finally:
            sensor.close()

    def test_closing_leaves_nothing_lit_for_the_next_program(self):
        """close() darks on the way down, so a scanner this engine lit is not
        left shining at whoever opens it next."""
        sensor = engine.PikaSensor()
        try:
            try:
                sensor.illuminate("speckle-lit")
            except OSError:
                pass  # the unit's refusal of gate 152, as above; gate 3 is the light
            self.assertTrue(sensor.lit,
                            f"no gate took the light the preset asked for: "
                            f"{sensor.illumination}")
            lit_before_close = sensor.lit_gates
        finally:
            sensor.close()

        reopened = engine.PikaSensor()
        try:
            # A freshly opened sensor has asked nothing of the unit, so `lit`
            # would be vacuously false; the probe is what makes the next
            # program's view of the scanner the device's rather than a default.
            found = dict(reopened.probe_illumination())
            self.assertTrue(lit_before_close,
                            "nothing was lit, so there was nothing to put out")
            self.assertFalse(reopened.lit_gates,
                             f"{lit_before_close} survived the close: {found}")
        finally:
            reopened.close()


if __name__ == "__main__":
    unittest.main()
