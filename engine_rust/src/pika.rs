//! The Pika's buffers, put back into the frame periods they came from and kept
//! in the order the driver handed them over.
//!
//! The Pika's infrared camera delivers two buffers per frame period about 3 ms
//! apart, and the gap between periods is the negotiated frame period: measured
//! on the bench 2026-11-22, 3.1 + 30.2 ms at 30 fps, 3.1 + 13.5 ms at 60 fps,
//! 3.1 + 5.2 ms at 120 fps.
//!
//! What the two buffers of a period *are* — two exposures of one scene, two
//! views, two patterns, one scene twice — has not been measured, so they are
//! kept as the first and the second and their levels are reported beside them
//! rather than used to rename them. Sorting a pair by brightness relabels it
//! whenever the scene or the light moves: the same scene then lands in the
//! other pane between one frame and the next, which looks like the scanner
//! flickering when it is only the pairing changing its mind.
//!
//! Pairing is by kernel timestamp, never by arrival parity: one dropped buffer
//! shifts every later pairing, and dropped buffers are counted for a reason.
//! The driver's own buffer numbering is kept alongside the timestamps because
//! it says what never arrived even when the timestamps do not, and a buffer the
//! driver marks as damaged is refused rather than paired.
//! The same statistics live in tools/pika_capture.py, which is where they were
//! worked out against the hardware.

use std::cmp::Ordering;
use std::collections::{BTreeMap, VecDeque};

/// Pixels sampled to decide a buffer's level. The thresholds below were
/// measured on subsampled means, so the sampling is part of their meaning.
pub const LEVEL_SAMPLE_STEP: usize = 97;

/// How many buffer levels the alternation test looks at.
const LEVEL_WINDOW: usize = 64;

/// Below this many levels, "the run sits in two clusters" is not a claim yet.
const MIN_LEVELS_FOR_ALTERNATION: usize = 8;

/// Periods held while the caller catches up. Older ones are dropped rather
/// than queued, so a slow consumer reads the live view rather than the past.
const MAX_PERIODS: usize = 4;

/// How far behind the buffer arriving now a supplied exposure tag may still
/// be worth keeping. A tag is read by the buffer it was recorded for, when the
/// period holding that buffer closes — at most the next buffer or two away.
/// A buffer refused before pairing (damaged, or the wrong size) never closes
/// a group, so without this its tag would sit in the map for the rest of the
/// run.
const MAX_TRACKED_SLOTS: u32 = 16;

/// How long the projector takes to settle once its gates are written: measured
/// at ~0.2 s in tools/probe_pika_protocol.py, whose WARMUP_FRAMES = 8 is the
/// same settling counted in buffers at 30 fps. A period taken inside that ramp
/// is the spin-up dip, and reads as "nothing was projected".
///
/// It is a span of time, and the ramp is measured against the stream's own
/// clock rather than a count of periods: a period is one frame period — 16.7 ms
/// at the 60 fps the node was measured at on 2026-11-23, 33.3 ms at 30 — so a
/// count fixed from the rate asked for skips half the ramp whenever the node
/// runs at half the rate it was asked for. See [Pairer::settled].
pub const PROJECTOR_SETTLE_US: u64 = 200_000;

/// One buffer as the driver handed it over: its pixels, and what the driver
/// said about them before a single pixel was looked at.
#[derive(Debug, Clone)]
pub struct Buffer {
    /// The pixels, row-major, exactly as many as the negotiated frame.
    pub bytes: Vec<u8>,
    /// When the driver stamped it, in microseconds on the driver's clock.
    pub timestamp_us: u64,
    /// The driver's own count of the buffers this node delivered. It is the
    /// only identity the device asserts for itself: a jump in it is a buffer
    /// that never reached us, whatever the timestamps say, and a pair of
    /// buffers either side of that jump is not two neighbours of one stream.
    pub sequence: u32,
    /// The subsampled mean of the pixels — what [Pairer::levels_alternate]
    /// judges by, kept with the buffer so a viewer can say what each of the
    /// two halves of a period is at without recomputing it.
    pub level: f64,
}

/// What the driver says about a buffer, before its pixels are read.
#[derive(Debug, Clone, Copy)]
pub struct BufferInfo {
    pub timestamp_us: u64,
    pub sequence: u32,
    /// The driver marked this buffer damaged (V4L2_BUF_FLAG_ERROR): its pixels
    /// are not the scene the rest of the run is, so pairing them with anything
    /// would compare two different moments and call the result one period.
    pub error: bool,
}

/// One frame period: the two buffers it came with, in the order they arrived.
#[derive(Debug, Clone)]
pub struct Period {
    /// When the period's first buffer was stamped by the kernel, in
    /// microseconds on the driver's clock. What the projector's settling is
    /// measured from; see [Pairer::settled].
    pub timestamp_us: u64,
    /// The buffer the driver handed over first.
    pub first: Buffer,
    /// ...and the one that followed it.
    pub second: Buffer,
    /// How far apart the two buffers' timestamps were, in microseconds.
    pub gap_us: u64,
    /// Whether the run's levels really sit in two clusters. That says the two
    /// buffers of a period differ in level, and nothing at all about which is
    /// which: without it, even the claim that they differ is a guess, because
    /// splitting a band of noise at its midpoint puts one buffer either side of
    /// it in every pair.
    pub levels_differ: bool,
    /// The device's exposure tags for `first` and `second`, in arrival order.
    /// 0 is ambient and 1 is pattern-lit. None means the metadata did not give
    /// a safe answer; it does not mean the buffers are unlabelled by the device.
    pub exposure_slots: Option<[u16; 2]>,
}

impl Period {
    /// The buffers the driver's own numbering says are missing between the two
    /// that make this period up. Non-zero means they are not two neighbouring
    /// buffers of the stream, however close their timestamps look.
    pub fn missing_between(&self) -> u32 {
        self.second
            .sequence
            .wrapping_sub(self.first.sequence)
            .saturating_sub(1)
    }
}

/// The mean of a subsample of a raw frame - enough to see a lit frame.
pub fn mean_level(bytes: &[u8]) -> f64 {
    let sample: Vec<u64> = bytes
        .iter()
        .step_by(LEVEL_SAMPLE_STEP)
        .map(|&value| value as u64)
        .collect();
    if sample.is_empty() {
        return 0.0;
    }
    sample.iter().sum::<u64>() as f64 / sample.len() as f64
}

/// Is a set of buffer levels two clusters, or one drifting band?
///
/// Sorting the levels and taking the largest jump between neighbours finds the
/// split if there is one; the noise is the largest of the remaining jumps. A
/// lit run sits in two clusters 3.7 apart whose own spread is 0.02; a flat
/// scene with the projector driven alternates by about 0.45, and an unlit one
/// drifts over 0.3 with no jump larger than its own spread. The split also has
/// to be roughly balanced, because the alternation puts about half the buffers
/// on each side.
pub fn bimodality(levels: &[f64]) -> (f64, f64, bool) {
    let mut sorted = levels.to_vec();
    sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(Ordering::Equal));
    if sorted.len() < 4 {
        return (0.0, 0.0, false);
    }
    let jumps: Vec<f64> = sorted.windows(2).map(|w| w[1] - w[0]).collect();
    let gap = jumps.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
    let noise = jumps
        .iter()
        .filter(|jump| **jump != gap)
        .cloned()
        .fold(0.0, f64::max);
    let split = jumps.iter().position(|jump| *jump == gap).unwrap_or(0);
    let balanced = (split + 1).min(sorted.len() - split - 1) >= 2.max(sorted.len() / 4);
    (gap, noise, gap > 4.0 * noise && gap > 0.2 && balanced)
}

/// The second buffer minus the first, per pixel, in the order they arrived.
///
/// Acquisition order rather than brightness: the sign then carries evidence
/// about what the two buffers are instead of having a conclusion baked into the
/// arithmetic. A period whose second buffer is the dimmer one has its pattern
/// in the negative half, and that is the finding — not something to smooth over
/// by sorting the pair first.
pub fn difference(period: &Period) -> Vec<i16> {
    period
        .second
        .bytes
        .iter()
        .zip(period.first.bytes.iter())
        .map(|(&second, &first)| second as i16 - first as i16)
        .collect()
}

/// Groups the buffers a Pika's depth node hands over into frame periods.
pub struct Pairer {
    nominal_threshold_us: u64,
    threshold_us: u64,
    frame_bytes: usize,
    /// The period still being collected. It closes when a buffer arrives too
    /// far after the last to belong to the same period.
    group: Vec<Buffer>,
    /// The first buffer's timestamp, and whether the driver's clock has moved
    /// since: together they say whether the projector's ramp can be measured
    /// at all. See [Pairer::settled].
    first_timestamp_us: Option<u64>,
    clock_live: bool,
    periods: VecDeque<Period>,
    /// The device's exposure tag supplied for this buffer sequence, if its
    /// metadata packet was safely associated before the buffer was paired.
    slots: BTreeMap<u32, u16>,
    levels: VecDeque<f64>,
    buffers: u64,
    dropped: u64,
    /// Buffers the driver itself marked damaged, refused before pairing.
    errored: u64,
    /// Buffers the driver's own numbering says were delivered to us never to
    /// arrive: the gaps between one accepted sequence and the next.
    sequence_gaps: u64,
    last_sequence: Option<u32>,
    /// Gaps large enough to be candidates for a period boundary. The nominal
    /// half-period is only a lower bound: some Pika cadences put the second
    /// buffer of one period and the first of the next closer together than the
    /// negotiated frame period suggests, so the stream has to teach the splitter
    /// where its own boundaries sit.
    boundary_candidates: Vec<u64>,
}

impl Pairer {
    /// `fps` is the rate the node was asked for; the threshold is half its
    /// period, which is what separates the ~3.1 ms inside a period from the
    /// ~5.2 ms between periods even at 120 fps.
    pub fn new(width: usize, height: usize, fps: u32) -> Self {
        let nominal_threshold_us = if fps > 0 {
            1_000_000u64 / fps as u64 / 2
        } else {
            0
        };
        Pairer {
            nominal_threshold_us,
            threshold_us: nominal_threshold_us,
            frame_bytes: width * height,
            group: Vec::new(),
            first_timestamp_us: None,
            clock_live: false,
            periods: VecDeque::new(),
            slots: BTreeMap::new(),
            levels: VecDeque::new(),
            buffers: 0,
            dropped: 0,
            errored: 0,
            sequence_gaps: 0,
            last_sequence: None,
            boundary_candidates: Vec::new(),
        }
    }

    pub fn threshold_us(&self) -> u64 {
        self.threshold_us
    }

    /// Buffers seen, and buffers thrown away: for the wrong size, or in a group
    /// that was not a period. A number that grows is a stream that is not
    /// keeping up, which is worth saying out loud.
    pub fn counts(&self) -> (u64, u64) {
        (self.buffers, self.dropped)
    }

    /// The second half of [Pairer::counts] on its own: buffers that could not
    /// be paired, because they were the wrong size or alone in a group.
    pub fn dropped(&self) -> u64 {
        self.dropped
    }

    /// Buffers refused because the driver said they were damaged. They are
    /// counted apart from [Pairer::dropped] because they are the device
    /// reporting a fault, rather than this pairing failing to keep up.
    pub fn errored(&self) -> u64 {
        self.errored
    }

    /// Buffers the driver's own numbering says never arrived, counted across
    /// the whole run. A stream whose timestamps look even and whose sequence
    /// numbers jump is a stream with holes in it that the timestamps cannot
    /// see — which is what a period's [Period::missing_between] says for one
    /// period, and this says for the run.
    pub fn sequence_gaps(&self) -> u64 {
        self.sequence_gaps
    }

    /// The kernel timestamp of the first buffer accepted, if any has arrived.
    pub fn first_timestamp_us(&self) -> Option<u64> {
        self.first_timestamp_us
    }

    /// Whether a period began late enough after the stream started that the
    /// projector had settled: [PROJECTOR_SETTLE_US] on the driver's own clock.
    ///
    /// A period inside that ramp is the spin-up dip: both of its buffers are
    /// dark, so it pairs, it looks like a frame, and it says nothing was
    /// projected.
    ///
    /// A driver that stamps every buffer identically cannot say how long the
    /// ramp was, and pairing is broken on such a driver anyway — every buffer
    /// would land inside the threshold of the last. Frames are not held back
    /// forever on a clock that never moves.
    pub fn settled(&self, period: &Period) -> bool {
        match (self.first_timestamp_us, self.clock_live) {
            (Some(first), true) => period.timestamp_us.saturating_sub(first) >= PROJECTOR_SETTLE_US,
            _ => true,
        }
    }

    /// Re-bases the projector's settling window on the next buffer to arrive,
    /// and drops what was collected before the change.
    ///
    /// The ramp belongs to the projector, not to the stream: writing the gates
    /// partway through a run starts it again, and a period taken inside that
    /// ramp is the same spin-up dip the first periods of a run are. The levels
    /// the alternation test judges by go too — a window holding the dark run
    /// before the change and the lit run after it sits in two clusters without
    /// any of those pairs being a lit and an ambient exposure of one scene.
    pub fn restart_settling(&mut self) {
        self.first_timestamp_us = None;
        self.clock_live = false;
        self.levels.clear();
        self.periods.clear();
        self.group.clear();
        self.slots.clear();
        self.boundary_candidates.clear();
    }

    /// Supplies the device tag safely associated with `sequence`.
    ///
    /// This must be called before [Pairer::push] for that buffer. The pairer
    /// deliberately does not read metadata itself: association is a separate,
    /// testable concern, and timestamp pairing remains valid when metadata is
    /// absent or contradictory.
    pub fn set_exposure_slot(&mut self, sequence: u32, slot: Option<u16>) {
        match slot {
            Some(slot) => {
                self.slots.insert(sequence, slot);
            }
            None => {
                self.slots.remove(&sequence);
            }
        }
    }

    /// Takes one buffer as the driver handed it over, and what the driver said
    /// about it.
    ///
    /// The driver's numbering is read for every buffer, including the ones
    /// refused below: it says what the device delivered whether or not what it
    /// delivered was usable, and a refusal that hid the number would hide the
    /// hole the number is reporting.
    pub fn push(&mut self, bytes: &[u8], info: BufferInfo) {
        let contiguous = match self.last_sequence {
            Some(last) => info.sequence.wrapping_sub(last) == 1,
            None => true,
        };
        if let Some(last) = self.last_sequence {
            self.sequence_gaps += info.sequence.wrapping_sub(last).saturating_sub(1) as u64;
        }
        self.last_sequence = Some(info.sequence);
        // Anything the arriving buffer is already past can never be read
        // again: see MAX_TRACKED_SLOTS.
        self.slots
            .retain(|sequence, _| info.sequence.wrapping_sub(*sequence) < MAX_TRACKED_SLOTS);
        if info.error {
            self.errored += 1;
            return;
        }
        if bytes.len() != self.frame_bytes {
            self.dropped += 1;
            return;
        }
        self.buffers += 1;
        match self.first_timestamp_us {
            None => self.first_timestamp_us = Some(info.timestamp_us),
            Some(first) if info.timestamp_us != first => self.clock_live = true,
            Some(_) => {}
        }
        let buffer = Buffer {
            bytes: bytes.to_vec(),
            timestamp_us: info.timestamp_us,
            sequence: info.sequence,
            level: mean_level(bytes),
        };
        self.levels.push_back(buffer.level);
        if self.levels.len() > LEVEL_WINDOW {
            self.levels.pop_front();
        }
        let continues = if let Some(last) = self.group.last() {
            let gap = info.timestamp_us.saturating_sub(last.timestamp_us);
            if gap > self.threshold_us {
                // Only a neighbour the driver says arrived next can teach us
                // where its period edges sit. A gap with missing buffers in it
                // is mostly the time those missing buffers would have taken,
                // and letting it move the threshold merges real periods instead
                // of separating them.
                if contiguous {
                    self.learn_boundary(gap);
                }
                false
            } else {
                true
            }
        } else {
            false
        };
        if !continues {
            self.close_group();
        }
        self.group.push(buffer);
    }

    /// The next complete period, or None while one is still being collected.
    pub fn take(&mut self) -> Option<Period> {
        self.periods.pop_front()
    }

    /// Whether the buffers arriving now sit in two brightness clusters — which
    /// is what says the two buffers of a period differ at all, and nothing
    /// about which of them is which. See [Period::levels_differ].
    pub fn levels_alternate(&self) -> bool {
        if self.levels.len() < MIN_LEVELS_FOR_ALTERNATION {
            return false;
        }
        let levels: Vec<f64> = self.levels.iter().cloned().collect();
        bimodality(&levels).2
    }

    fn learn_boundary(&mut self, gap_us: u64) {
        if gap_us <= self.nominal_threshold_us || gap_us == 0 {
            return;
        }
        self.boundary_candidates.push(gap_us);
        if self.boundary_candidates.len() > 8 {
            self.boundary_candidates.remove(0);
        }

        // A boundary candidate is only useful once the stream has shown more
        // than one. One late buffer should not retune the splitter; repeated
        // gaps larger than the nominal half-period are where its real period
        // edges sit. Take the lower median so a single huge gap — a dropped
        // buffer, say — cannot pull the threshold above the ordinary edge, and
        // keep the learned threshold below that edge: jitter around the edge
        // still has to close a period, and an exact repeat of the observed gap
        // must not be read as part of one.
        if self.boundary_candidates.len() < 2 {
            return;
        }
        let mut sorted = self.boundary_candidates.clone();
        sorted.sort_unstable();
        let median = sorted[(sorted.len() - 1) / 2];
        let margin = (median / 4).max(1_000);
        let candidate = median.saturating_sub(margin);
        let candidate = if candidate <= self.nominal_threshold_us {
            self.nominal_threshold_us + 1
        } else {
            candidate
        };
        if candidate > self.threshold_us {
            self.threshold_us = candidate;
        }
    }

    fn close_group(&mut self) {
        if self.group.len() == 2 {
            let first = self.group.remove(0);
            let second = self.group.remove(0);
            let levels_differ = self.levels_alternate();
            let timestamp_us = first.timestamp_us;
            let first_slot = self.slots.remove(&first.sequence);
            let second_slot = self.slots.remove(&second.sequence);
            // A period is labelled only when both buffers have a tag and those
            // tags say they are the two different exposures of one period. This
            // deliberately does not vote, sort by brightness, or infer from the
            // pair's phase: disagreement is unknown identity.
            let exposure_slots = match (first_slot, second_slot) {
                (Some(first_slot), Some(second_slot)) if first_slot != second_slot => {
                    Some([first_slot, second_slot])
                }
                _ => None,
            };
            self.periods.push_back(Period {
                gap_us: second.timestamp_us.saturating_sub(timestamp_us),
                first,
                second,
                timestamp_us,
                levels_differ,
                exposure_slots,
            });
            while self.periods.len() > MAX_PERIODS {
                self.periods.pop_front();
            }
        } else {
            self.dropped += self.group.len() as u64;
        }
        self.group.clear();
    }
}

/// The properties the Pika's illumination is made of, recovered from the
/// reference project (doolan-oss/crealityscan-linux-compat) and confirmed on
/// this unit by tools/probe_pika_protocol.py, which is where the full table of
/// them lives.
///
/// The gates are the emitters' on/off switches: a non-zero gate is light, and
/// light is what contaminates the next run's baseline. The modifiers choose how
/// the lit emitters are driven, and are not freely writable — prop 192 is pinned
/// by the unit's work mode, which holds it at 6 in 'Speckle Scan' and refuses
/// every other value there. So a modifier left where the mode holds it is state
/// rather than light, and saying "the unit is lit" about it would send the next
/// person chasing the wrong thing.
pub const ILLUMINATION_GATES: &[u32] = &[3, 6, 152, 153, 156, 157, 158, 219, 221];
pub const ILLUMINATION_MODIFIERS: &[u32] = &[98, 178, 179, 192];

/// IR exposure as the device reports it: 10..3000, step 10, default 1000.
pub const PROP_EXPOSURE: u32 = 2026;
pub const EXPOSURE_DEFAULT: i32 = 1000;

/// Is this property an emitter switch, as opposed to a modifier of how the
/// switches are driven? The difference decides what a leftover means: a gate
/// left non-zero is a scanner shining, a modifier elsewhere is not.
pub fn is_gate(property: u32) -> bool {
    ILLUMINATION_GATES.contains(&property)
}

/// The presets the engine can drive, mirroring the table in
/// tools/probe_pika_protocol.py — where they were measured, and where the rest
/// of them live. Only 'speckle-lit' and 'mixed-blue' have been seen bright on
/// this unit; the others are the reference project's combinations, kept so a
/// recorded illumination can be asked for again by the name it was recorded
/// under.
pub const PRESETS: &[(&str, &[(u32, i32)])] = &[
    ("off", &[]),
    ("laser1", &[(3, 1)]),
    ("ir-white", &[(157, 1)]),
    ("ir-blue", &[(158, 1)]),
    ("laser-blue", &[(3, 1), (158, 1)]),
    ("mixed-blue", &[(192, 4), (3, 1), (152, 1), (158, 1)]),
    // Measured on this unit rather than taken from the reference: the
    // combination the bench recorded the lit/ambient alternation at — one
    // bright and one dim buffer in every frame period, 3/3 runs at exposure
    // 2000. 192=6 on its own does nothing; gate 3 is what carries the light.
    //
    // Gate 152 is the part of this the unit will not have. Measured 2026-11-24:
    // with 192 held at 6 it refused 152=1 on six tries spread over 1.5 s, and
    // took the same write without a word under 192=4 (mixed-blue). So asking
    // for this preset answers Err — "gate 152 would not go to 1" — while gate 3
    // is lit and shining, which is the light this preset was measured for. The
    // same light without the fight is "line-mode-6".
    ("speckle-lit", &[(192, 6), (3, 1), (152, 1)]),
    ("line-mode-0", &[(192, 0), (3, 1)]),
    ("line-mode-1", &[(192, 1), (3, 1)]),
    ("line-mode-2", &[(192, 2), (3, 1)]),
    ("line-mode-3", &[(192, 3), (3, 1)]),
    ("line-mode-4", &[(192, 4), (3, 1)]),
    ("line-mode-5", &[(192, 5), (3, 1)]),
    ("line-mode-6", &[(192, 6), (3, 1)]),
];

/// The properties a named preset asks the unit to hold.
pub fn preset_values(name: &str) -> Option<&'static [(u32, i32)]> {
    PRESETS
        .iter()
        .find(|(preset, _)| *preset == name)
        .map(|(_, values)| *values)
}

/// The preset names, for the error that says the one asked for was not one of
/// these.
pub fn preset_names() -> Vec<&'static str> {
    PRESETS.iter().map(|(name, _)| *name).collect()
}

/// What a device answers to over the vendor control. Behind a trait so the
/// ordering and the refusals below can be tested without a scanner in front of
/// them: the ordering is what decides whether a half-applied preset leaves a
/// unit dark or shining, and that is not a thing to discover on hardware.
pub trait Properties {
    /// The value a property holds, or None when the device answered without one
    /// — which is not the same as its holding 0, because 0 is a value a gate
    /// really does hold.
    fn get_property(&mut self, property: u32) -> Result<Option<i32>, String>;
    /// One property write. Err says why it did not land: the control not being
    /// there, or the device answering with a refusal code.
    fn set_property(&mut self, property: u32, value: i32) -> Result<(), String>;
}

/// A property the device left somewhere other than it was asked to be.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Unrestored {
    pub property: u32,
    pub held: i32,
    pub wanted: i32,
}

/// Drives the emitters, and puts them back out again.
///
/// What it keeps is the part that cannot be rediscovered later: the value each
/// property held before this engine asked for anything, which is what a restore
/// has to restore to.
#[derive(Default)]
pub struct Illuminator {
    /// What each touched property held the first time it was read.
    baseline: Vec<(u32, i32)>,
    /// The last value each touched property was seen at, or accepted a write at.
    known: Vec<(u32, i32)>,
    /// What each touched property was last asked to hold.
    wanted: Vec<(u32, i32)>,
    /// What they read as after the last apply or restore.
    read_back: Vec<(u32, i32)>,
    /// Writes the device refused, with the reason it gave.
    refusals: Vec<(u32, String)>,
    /// Properties left off target — and the gates among them are the difference
    /// between a scanner that is dark and one that is shining.
    unrestored: Vec<Unrestored>,
    /// The exposure this engine last asked the unit to hold, if it asked at all.
    /// It travels with the emitters because an exposure left raised is a sensor
    /// tuned for a light that is no longer there: the next run's ambient buffer
    /// is brighter than the scene it is meant to be the same scene unlit under.
    exposure: Option<i32>,
}

impl Illuminator {
    /// Has this engine asked the unit for anything yet? A sensor that only
    /// captured leaves the unit exactly as it found it.
    pub fn touched(&self) -> bool {
        !self.wanted.is_empty() || self.exposure.is_some()
    }

    pub fn read_back(&self) -> &[(u32, i32)] {
        &self.read_back
    }

    pub fn unrestored(&self) -> &[Unrestored] {
        &self.unrestored
    }

    pub fn refusals(&self) -> &[(u32, String)] {
        &self.refusals
    }

    /// The gates reading non-zero, which is what "lit" means on this unit: the
    /// emitters are switches, and a switch left on is light.
    pub fn lit_gates(&self) -> Vec<u32> {
        let mut gates: Vec<u32> = self
            .read_back
            .iter()
            .filter(|(property, value)| is_gate(*property) && *value != 0)
            .map(|(property, _)| *property)
            .collect();
        gates.sort_unstable();
        gates.dedup();
        gates
    }

    pub fn lit(&self) -> bool {
        !self.lit_gates().is_empty()
    }

    /// Reads every illumination property and writes none of them.
    ///
    /// This is what a program asks when it wants to know what it inherited: a
    /// scanner left shining by something that died is invisible to [Self::lit]
    /// until something has been read, because the read-back only ever holds what
    /// a write asked for. Reading is not asking — the unit is not touched, and a
    /// unit this engine only surveyed still has nothing of ours to undo, so
    /// [Self::dark] stays a no-op after it.
    pub fn survey(&mut self, io: &mut dyn Properties) {
        let mut values = Vec::new();
        for property in ILLUMINATION_GATES
            .iter()
            .chain(ILLUMINATION_MODIFIERS.iter())
            .chain(std::iter::once(&PROP_EXPOSURE))
        {
            match io.get_property(*property) {
                Ok(Some(value)) => {
                    self.remember(*property, value);
                    values.push((*property, value));
                }
                Ok(None) => {}
                Err(reason) => self.refusals.push((*property, reason)),
            }
        }
        self.read_back = values;
        self.unrestored.clear();
    }

    /// Asks the unit to hold `values` — a preset's property/value pairs.
    ///
    /// The modifiers go first and the gates last, so the emitters are the last
    /// thing to change: a preset refused partway through then leaves the unit
    /// dark under a pattern, rather than shining under one nobody asked for.
    /// Err says a gate did not do what it was told, which is the difference
    /// between a lit projector and a scan with nothing projected in it.
    pub fn apply(&mut self, io: &mut dyn Properties, values: &[(u32, i32)]) -> Result<(), String> {
        let mut order: Vec<(u32, i32)> = values
            .iter()
            .copied()
            .filter(|(property, _)| !is_gate(*property))
            .collect();
        order.extend(
            values
                .iter()
                .copied()
                .filter(|(property, _)| is_gate(*property)),
        );
        self.wanted = order.clone();
        self.run(io, order)
    }

    /// Asks the unit to integrate at `value` — the IR exposure, which the device
    /// reports as 10..3000 in steps of 10 and holds at [EXPOSURE_DEFAULT] until
    /// something asks otherwise.
    ///
    /// It belongs with the emitters rather than with the camera because the two
    /// are one decision: the lit/ambient alternation the Pika delivers is only
    /// visible if the ambient half still has something to integrate, and the
    /// exposure the alternation was measured at on the bench is not the default.
    /// What the unit ends up holding is what [Self::unrestored] reports, since a
    /// value outside the device's range is clamped by the device rather than by
    /// this engine's guess about what the device supports.
    pub fn set_exposure(&mut self, io: &mut dyn Properties, value: i32) -> Result<(), String> {
        self.exposure = Some(value);
        self.run(io, vec![(PROP_EXPOSURE, value)])
    }

    /// Puts the emitters out: the gates first, then the modifiers and the
    /// exposure back to what they were found at. The order is the one the
    /// reference project restores in, and the one that matters — a unit whose
    /// pattern mode has been put back but whose gates are still on is a unit
    /// that is still shining.
    ///
    /// A unit this engine never asked anything of is left alone: there is
    /// nothing of ours to undo, and reading nine gates on every close to look
    /// for light somebody else left costs patience every time for a state this
    /// engine did not cause.
    pub fn dark(&mut self, io: &mut dyn Properties) -> Result<(), String> {
        if !self.touched() {
            return Ok(());
        }
        let touched: Vec<u32> = self.wanted.iter().map(|(property, _)| *property).collect();
        let mut order: Vec<(u32, i32)> = touched
            .iter()
            .copied()
            .filter(|property| is_gate(*property))
            .map(|property| (property, 0))
            .collect();
        for property in touched.iter().copied().filter(|p| !is_gate(*p)) {
            // Back to what the unit held before this engine asked. A property it
            // would not say the value of is left where it is: writing a guess at
            // a mode selector is worse than leaving the mode alone.
            if let Some(value) = self.baseline_of(property) {
                order.push((property, value));
            }
        }
        // The exposure goes back last, after the light: a unit with dark gates at
        // a long exposure is a unit the next program can still see, while one
        // shining at the exposure this one chose is neither.
        if self.exposure.take().is_some()
            && let Some(value) = self.baseline_of(PROP_EXPOSURE)
        {
            order.push((PROP_EXPOSURE, value));
        }
        self.wanted = order.clone();
        let outcome = self.run(io, order);
        // What the unit took is no longer owed to it. What it did not — a gate
        // that refused, a mode it pins — stays on the list, so a later close
        // still owes the attempt rather than reporting a restore that never
        // happened. This is also what keeps a second dark() from spending
        // transceives re-asking for values the unit already holds.
        self.wanted.retain(|(property, _)| {
            self.unrestored
                .iter()
                .any(|left| left.property == *property)
        });
        outcome
    }

    /// Every property this engine has asked the unit to hold, the exposure last.
    /// It is asked of the device separately from the writes because an exposure
    /// set on its own still has to be read back and put back.
    fn asked_for(&self) -> Vec<(u32, i32)> {
        let mut asked = self.wanted.clone();
        if let Some(value) = self.exposure {
            asked.push((PROP_EXPOSURE, value));
        }
        asked
    }

    /// Writes each pair in the order given, then reads them all back. Err is the
    /// first gate that did not land. A refused modifier is reported rather than
    /// raised, because the unit's own work mode refuses some of them and that is
    /// the device holding its state, not a fault.
    fn run(&mut self, io: &mut dyn Properties, order: Vec<(u32, i32)>) -> Result<(), String> {
        let mut gate_refused: Option<String> = None;
        for (property, value) in order {
            if let Err(reason) = self.write(io, property, value) {
                self.refusals.push((property, reason.clone()));
                if is_gate(property) && gate_refused.is_none() {
                    gate_refused =
                        Some(format!("gate {property} would not go to {value}: {reason}"));
                }
            }
        }
        self.reread(io);
        match gate_refused {
            Some(reason) => Err(reason),
            None => Ok(()),
        }
    }

    /// Reads every touched property back and records which the device left off
    /// target. A refusal is reported rather than assumed away: prop 192 on this
    /// unit has been measured refusing every SET, stream closed and seconds
    /// apart, and a restore that was refused is not a restore.
    fn reread(&mut self, io: &mut dyn Properties) {
        let asked_for = self.asked_for();
        let mut values = Vec::new();
        let mut unrestored = Vec::new();
        for (property, wanted) in asked_for {
            match io.get_property(property) {
                Ok(Some(value)) => {
                    self.remember(property, value);
                    values.push((property, value));
                    if value != wanted {
                        unrestored.push(Unrestored {
                            property,
                            held: value,
                            wanted,
                        });
                    }
                }
                // A property that answers nothing is not a property reading 0.
                // It stays out of the read-back, and out of the judgement.
                Ok(None) => {}
                Err(reason) => self.refusals.push((property, reason)),
            }
        }
        self.read_back = values;
        self.unrestored = unrestored;
    }

    /// One write, with the two rules the hardware taught the tools: read a
    /// property before touching it, so a restore has something to restore to,
    /// and do not write what already holds its target, because a redundant SET
    /// answers DEVICE_BUSY and that reads as a fault in what is really a no-op.
    fn write(&mut self, io: &mut dyn Properties, property: u32, value: i32) -> Result<(), String> {
        if self.known_of(property).is_none() {
            match io.get_property(property) {
                Ok(Some(current)) => self.remember(property, current),
                Ok(None) => {}
                Err(reason) => self.refusals.push((property, reason)),
            }
        }
        if self.known_of(property) == Some(value) {
            return Ok(());
        }
        match io.set_property(property, value) {
            Ok(()) => {
                self.set_known(property, value);
                Ok(())
            }
            Err(reason) => Err(reason),
        }
    }

    fn remember(&mut self, property: u32, value: i32) {
        if !self.baseline.iter().any(|(p, _)| *p == property) {
            self.baseline.push((property, value));
        }
        self.set_known(property, value);
    }

    fn set_known(&mut self, property: u32, value: i32) {
        match self.known.iter_mut().find(|(p, _)| *p == property) {
            Some(entry) => entry.1 = value,
            None => self.known.push((property, value)),
        }
    }

    fn known_of(&self, property: u32) -> Option<i32> {
        self.known
            .iter()
            .find(|(p, _)| *p == property)
            .map(|(_, value)| *value)
    }

    fn baseline_of(&self, property: u32) -> Option<i32> {
        self.baseline
            .iter()
            .find(|(p, _)| *p == property)
            .map(|(_, value)| *value)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const W: usize = 4;
    const H: usize = 4;
    const FPS: u32 = 60;
    /// The measured gap inside one period, and the 60 fps period the pairing
    /// splits on.
    const INSIDE: u64 = 3_100;
    const BETWEEN: u64 = 16_666;

    fn buffer(value: u8) -> Vec<u8> {
        vec![value; W * H]
    }

    /// A stream as a driver delivers one: the clock it stamps buffers with, and
    /// the numbering it gives them. Both move with every buffer handed over, so
    /// a test that wants a hole in either moves it itself and says so.
    struct Stream {
        at: u64,
        sequence: u32,
    }

    impl Stream {
        fn new() -> Self {
            Stream { at: 0, sequence: 0 }
        }

        /// The identity of the next buffer, `gap` us after the last one.
        fn info(&mut self, gap: u64) -> BufferInfo {
            self.at += gap;
            let info = BufferInfo {
                timestamp_us: self.at,
                sequence: self.sequence,
                error: false,
            };
            self.sequence += 1;
            info
        }

        /// The identity of a buffer the driver says it delivered damaged.
        fn broken(&mut self, gap: u64) -> BufferInfo {
            let mut info = self.info(gap);
            info.error = true;
            info
        }
    }

    /// Hands over buffers at the measured cadence, starting a new period every
    /// other one, and advancing the clock and the numbering as a stream would.
    fn feed(pairer: &mut Pairer, levels: &[u8], stream: &mut Stream) {
        for (index, &level) in levels.iter().enumerate() {
            let bytes = buffer(level);
            pairer.push(
                &bytes,
                stream.info(if index % 2 == 1 { INSIDE } else { BETWEEN }),
            );
        }
    }

    /// One buffer, for a test that needs the gaps between them rather than a run.
    fn send(pairer: &mut Pairer, stream: &mut Stream, level: u8, gap: u64) {
        let bytes = buffer(level);
        pairer.push(&bytes, stream.info(gap));
    }

    fn periods_of(pairer: &mut Pairer) -> Vec<Period> {
        std::iter::from_fn(|| pairer.take()).collect()
    }

    /// A period built by hand, for the tests that ask about one period's
    /// arithmetic rather than about how it came to be paired.
    fn period(first: &[u8], second: &[u8]) -> Period {
        Period {
            timestamp_us: 0,
            gap_us: INSIDE,
            levels_differ: true,
            first: Buffer {
                bytes: first.to_vec(),
                timestamp_us: 0,
                sequence: 0,
                level: mean_level(first),
            },
            second: Buffer {
                bytes: second.to_vec(),
                timestamp_us: INSIDE,
                sequence: 1,
                level: mean_level(second),
            },
            exposure_slots: None,
        }
    }

    #[test]
    fn buffers_arriving_two_at_a_time_pair_into_periods() {
        let mut pairer = Pairer::new(W, H, FPS);
        assert_eq!(pairer.threshold_us(), 8_333);
        let mut stream = Stream::new();
        feed(&mut pairer, &[10, 40, 10, 40, 10, 40], &mut stream);
        // The last period is still open, so only two of the three are in.
        let periods = periods_of(&mut pairer);
        assert_eq!(periods.len(), 2);
        assert!(periods.iter().all(|period| period.gap_us == INSIDE));
        assert_eq!(pairer.counts(), (6, 0));
    }

    #[test]
    fn the_two_buffers_of_a_period_keep_the_order_they_arrived_in() {
        // Sorting a pair by brightness is what used to happen here, and it is
        // what made the same scene change panes between frames: a run whose
        // first buffer is the brighter one and a run whose second is look the
        // same once they are sorted, so a viewer cannot tell a stream that
        // changed its order from one that merely changed its lighting.
        for levels in [[10u8, 40u8], [40u8, 10u8]] {
            let mut pairer = Pairer::new(W, H, FPS);
            let mut stream = Stream::new();
            feed(&mut pairer, &levels.repeat(6), &mut stream);
            let period = periods_of(&mut pairer).pop().expect("a period");
            assert_eq!(period.first.bytes[0], levels[0]);
            assert_eq!(period.second.bytes[0], levels[1]);
            assert_eq!(period.first.level, mean_level(&buffer(levels[0])));
            assert_eq!(period.second.level, mean_level(&buffer(levels[1])));
        }
    }

    #[test]
    fn a_tag_that_arrives_after_both_buffers_still_labels_the_period() {
        // The ordering the device actually produces: a buffer's records land
        // 0-3.5 ms after that buffer's own stamp, which is after it was
        // dequeued but before the period holding it closes. A pairer that read
        // its tags once, at the moment each buffer arrived, would have nothing
        // to label the period with.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        send(&mut pairer, &mut stream, 10, BETWEEN);
        send(&mut pairer, &mut stream, 40, INSIDE);
        pairer.set_exposure_slot(0, Some(0));
        pairer.set_exposure_slot(1, Some(1));
        send(&mut pairer, &mut stream, 10, BETWEEN);
        let period = periods_of(&mut pairer).pop().expect("a period");
        assert_eq!(period.exposure_slots, Some([0, 1]));
    }

    #[test]
    fn a_period_tagged_the_same_exposure_twice_is_not_labelled() {
        // Two buffers the device calls the same exposure are not the two
        // exposures of one period, however well their timestamps pair.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        send(&mut pairer, &mut stream, 10, BETWEEN);
        send(&mut pairer, &mut stream, 40, INSIDE);
        pairer.set_exposure_slot(0, Some(1));
        pairer.set_exposure_slot(1, Some(1));
        send(&mut pairer, &mut stream, 10, BETWEEN);
        let period = periods_of(&mut pairer).pop().expect("a period");
        assert_eq!(period.exposure_slots, None);
    }

    #[test]
    fn a_period_with_one_unlabelled_buffer_is_not_labelled() {
        // Half an answer about which half is which is not an answer: the
        // labelled buffer alone does not say what the other one is.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        send(&mut pairer, &mut stream, 10, BETWEEN);
        send(&mut pairer, &mut stream, 40, INSIDE);
        pairer.set_exposure_slot(0, Some(0));
        send(&mut pairer, &mut stream, 10, BETWEEN);
        let period = periods_of(&mut pairer).pop().expect("a period");
        assert_eq!(period.exposure_slots, None);
    }

    #[test]
    fn a_tag_withdrawn_after_it_was_given_leaves_the_period_unlabelled() {
        // Re-reading tags() is not monotonic: a record that arrives later can
        // disagree with the ones already accepted, and the honest answer then
        // is that the period has no identity.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        send(&mut pairer, &mut stream, 10, BETWEEN);
        send(&mut pairer, &mut stream, 40, INSIDE);
        pairer.set_exposure_slot(0, Some(0));
        pairer.set_exposure_slot(1, Some(1));
        pairer.set_exposure_slot(1, None);
        send(&mut pairer, &mut stream, 10, BETWEEN);
        let period = periods_of(&mut pairer).pop().expect("a period");
        assert_eq!(period.exposure_slots, None);
    }

    #[test]
    fn two_buffers_of_the_same_level_are_not_reordered_against_each_other() {
        // The case brightness sorting cannot see: two buffers of one period at
        // the same mean level holding different scenes. Equal levels used to put
        // the second of them first, so a viewer showed the scene that arrived
        // second in the pane labelled first.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        let first = buffer(30);
        let mut other = first.clone();
        other[0] = 200; // the same mean, a different picture
        pairer.push(&first, stream.info(BETWEEN));
        pairer.push(&other, stream.info(INSIDE));
        // A period is only known to be over when the next one starts too far
        // after it to be the same one, so the stream has to keep going.
        send(&mut pairer, &mut stream, 30, BETWEEN);
        let period = periods_of(&mut pairer).pop().expect("a period");
        assert_eq!(period.first.bytes[0], 30);
        assert_eq!(period.second.bytes[0], 200);
        assert_eq!(period.first.sequence, 0);
        assert_eq!(period.second.sequence, 1);
        assert_eq!(period.missing_between(), 0);
    }

    #[test]
    fn a_sixty_fps_pika_with_thirteen_millisecond_period_gaps_pairs_by_observed_cadence() {
        // Measured on the bench 2026-11-25: at 60 fps the node delivers buffers
        // with ~3.1 ms inside a period and ~13 ms between periods, not the
        // nominal 8.3 ms half-period. A splitter that trusts only the nominal
        // threshold closes after buffer 0, then pairs buffer 1 with buffer 2 —
        // swapping source identity across panes on every frame.
        let mut pairer = Pairer::new(W, H, FPS);
        assert_eq!(pairer.threshold_us(), 8_333);
        let mut stream = Stream::new();
        for index in 0..6 {
            send(
                &mut pairer,
                &mut stream,
                if index % 2 == 0 { 10 } else { 40 },
                if index % 2 == 1 { INSIDE } else { 13_000 },
            );
        }
        let periods = periods_of(&mut pairer);
        assert_eq!(
            periods.len(),
            2,
            "observed period gaps did not retune pairing"
        );
        assert!(periods.iter().all(|period| period.gap_us == INSIDE));
        assert_eq!(periods[0].first.sequence, 0);
        assert_eq!(periods[0].second.sequence, 1);
        assert_eq!(periods[1].first.sequence, 2);
        assert_eq!(periods[1].second.sequence, 3);
        assert!(
            pairer.threshold_us() > 8_333,
            "the observed edge was not learned"
        );
        assert!(
            pairer.threshold_us() < 13_000,
            "the threshold swallowed the edge"
        );
    }

    #[test]
    fn a_gap_with_missing_buffers_does_not_move_the_pairing_threshold() {
        // Preview throttling can leave the driver numbering holes between the
        // buffers we accept. Those timestamp gaps are mostly the missing
        // buffers' time, not period edges; letting them teach the pairer merges
        // real periods instead of separating them.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        feed(&mut pairer, &[10, 40, 10, 40, 10, 40], &mut stream);
        assert!(
            pairer.threshold_us() > 8_333,
            "the observed edge was not learned"
        );
        assert!(
            pairer.threshold_us() < BETWEEN,
            "the threshold swallowed the edge"
        );

        stream.sequence += 5;
        send(&mut pairer, &mut stream, 10, 100_000);
        send(&mut pairer, &mut stream, 40, INSIDE);
        assert!(
            pairer.threshold_us() < BETWEEN,
            "a gap with missing buffers moved the threshold"
        );
    }

    #[test]
    fn a_buffer_the_driver_marks_damaged_is_refused_and_counted() {
        // The device saying "this one is wrong" is evidence no arithmetic over
        // the pixels can supply, and pairing it anyway would compare two
        // different moments and call the result one frame period.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        send(&mut pairer, &mut stream, 10, BETWEEN);
        let bytes = buffer(40);
        pairer.push(&bytes, stream.broken(INSIDE));
        send(&mut pairer, &mut stream, 40, BETWEEN);
        send(&mut pairer, &mut stream, 10, INSIDE);
        send(&mut pairer, &mut stream, 20, BETWEEN);
        let periods = periods_of(&mut pairer);
        assert_eq!(periods.len(), 1, "a damaged buffer was paired");
        assert_eq!(periods[0].first.bytes[0], 40);
        assert_eq!(periods[0].second.bytes[0], 10);
        assert_eq!(periods[0].first.sequence, 2);
        assert_eq!(pairer.errored(), 1);
        // The buffer the damaged one was paired with is a dropped one: its
        // partner never arrived usable, so that period is lost and said so.
        assert_eq!(pairer.counts(), (4, 1));
    }

    #[test]
    fn a_hole_in_the_drivers_numbering_is_counted_and_said() {
        // Timestamps alone cannot see this one: a buffer dropped between the two
        // of a period leaves them close together and not neighbours.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        send(&mut pairer, &mut stream, 10, BETWEEN);
        stream.sequence += 1; // delivered by the driver, never seen by us
        send(&mut pairer, &mut stream, 40, INSIDE);
        send(&mut pairer, &mut stream, 20, BETWEEN);
        let period = periods_of(&mut pairer).pop().expect("a period");
        assert_eq!(period.missing_between(), 1);
        assert_eq!(pairer.sequence_gaps(), 1);
        assert_eq!(
            pairer.counts(),
            (3, 0),
            "a buffer that never arrived was counted as one that was dropped"
        );
    }

    #[test]
    fn a_driver_that_does_not_number_its_buffers_invents_no_holes() {
        // A node that leaves every sequence at 0 says nothing about holes; it
        // must not be read as a stream with one in every buffer.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        for index in 0..4 {
            let bytes = buffer(20);
            pairer.push(
                &bytes,
                BufferInfo {
                    timestamp_us: stream.at,
                    sequence: 0,
                    error: false,
                },
            );
            stream.at += if index % 2 == 1 { BETWEEN } else { INSIDE };
        }
        assert_eq!(pairer.sequence_gaps(), 0);
        assert_eq!(pairer.counts(), (4, 0));
    }

    #[test]
    fn a_dropped_buffer_costs_one_period_and_not_the_rest() {
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        // One buffer, then the next a whole period later: the partner this one
        // belonged to never came, so that period is lost.
        send(&mut pairer, &mut stream, 10, BETWEEN);
        send(&mut pairer, &mut stream, 40, BETWEEN);
        // The rest arrive two at a time, as they should, and pair again.
        send(&mut pairer, &mut stream, 10, INSIDE);
        send(&mut pairer, &mut stream, 40, BETWEEN);
        send(&mut pairer, &mut stream, 10, INSIDE);
        send(&mut pairer, &mut stream, 40, BETWEEN);
        assert_eq!(periods_of(&mut pairer).len(), 2);
        assert_eq!(pairer.counts(), (6, 1));
    }

    #[test]
    fn a_run_of_one_level_is_not_called_alternating() {
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        feed(&mut pairer, &[20u8; 12], &mut stream);
        let period = periods_of(&mut pairer).pop().expect("a period");
        assert!(!period.levels_differ);
        assert!(!pairer.levels_alternate());
    }

    #[test]
    fn two_clusters_are_called_alternating() {
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        feed(
            &mut pairer,
            &[10u8, 40u8, 12u8, 42u8, 11u8, 41u8, 10u8, 40u8, 12u8, 41u8],
            &mut stream,
        );
        let period = periods_of(&mut pairer).pop().expect("a period");
        assert!(period.levels_differ);
        assert!(pairer.levels_alternate());
    }

    #[test]
    fn a_period_is_only_marked_once_there_are_enough_levels_to_tell() {
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream::new();
        feed(&mut pairer, &[10u8, 40u8, 12u8, 42u8], &mut stream);
        let periods = periods_of(&mut pairer);
        assert_eq!(periods.len(), 1);
        assert!(!periods[0].levels_differ);
    }

    #[test]
    fn a_buffer_of_the_wrong_size_is_dropped() {
        let mut pairer = Pairer::new(W, H, FPS);
        // One pixel short of what the node declared: not a whole image, so it
        // cannot be paired with anything, and pairing it with the next would
        // compare two different scenes.
        let short = buffer(9);
        pairer.push(
            &short[..W * H - 1],
            BufferInfo {
                timestamp_us: 1_000,
                sequence: 0,
                error: false,
            },
        );
        assert_eq!(pairer.counts(), (0, 1));
    }

    #[test]
    fn difference_is_the_second_buffer_minus_the_first() {
        // Not the brighter minus the dimmer: the sign is what says which way the
        // stream ran, and sorting first would spend that evidence.
        let pair = period(&[10, 200, 0], &[40, 150, 5]);
        assert_eq!(difference(&pair), vec![30, -50, 5]);
        let flipped = period(&[40, 150, 5], &[10, 200, 0]);
        assert_eq!(difference(&flipped), vec![-30, 50, -5]);
    }

    #[test]
    fn the_projectors_ramp_is_measured_on_the_streams_clock_not_by_counting() {
        // Measured on the bench 2026-11-23: a period is one frame period —
        // 60.3 periods/s from a node that agreed to 60 fps — so 0.2 s of
        // projector settling costs twelve periods at 60 fps and six at 30.
        // A count fixed from the rate asked for skips half the ramp when the
        // node runs at half that rate, which is what this replaces.
        let mut pairer = Pairer::new(W, H, FPS);
        let levels = [10u8, 40u8, 12u8, 42u8, 11u8, 41u8];
        let mut stream = Stream::new();
        // Drained as they close: the pairer keeps only MAX_PERIODS at a time.
        let mut ramps: Vec<u64> = Vec::new();
        let mut settled: Vec<bool> = Vec::new();
        for (index, &level) in levels.iter().cycle().take(30).enumerate() {
            let bytes = buffer(level);
            pairer.push(
                &bytes,
                stream.info(if index % 2 == 1 { INSIDE } else { BETWEEN }),
            );
            while let Some(period) = pairer.take() {
                ramps.push(period.timestamp_us - BETWEEN);
                settled.push(pairer.settled(&period));
            }
        }
        // 30 buffers arrive two at a time; the last period is still open.
        assert_eq!(settled.len(), 14);
        assert_eq!(ramps[0], 0);
        // Eleven of the fourteen began inside the ramp — twelve periods at the
        // 60 fps this cadence is, not the six a count at half the rate gives.
        assert_eq!(settled.iter().filter(|s| !**s).count(), 11);
        assert!(ramps[10] < PROJECTOR_SETTLE_US);
        assert!(ramps[11] >= PROJECTOR_SETTLE_US);
        assert!(!settled[10]);
        assert!(settled[11]);
    }

    #[test]
    fn a_driver_that_stamps_nothing_does_not_hold_every_frame_back() {
        let period = period(&buffer(10), &buffer(40));
        // Nothing has arrived yet, so there is no ramp to wait out.
        let fresh = Pairer::new(W, H, FPS);
        assert_eq!(fresh.first_timestamp_us(), None);
        assert!(fresh.settled(&period));

        // A driver stamping every buffer identically cannot say how long the
        // ramp was. Holding frames back on a clock that never moves would turn
        // a missing clock into a sensor that never answers.
        let mut pairer = Pairer::new(W, H, FPS);
        for level in [10u8, 40u8] {
            let bytes = buffer(level);
            pairer.push(
                &bytes,
                BufferInfo {
                    timestamp_us: 0,
                    sequence: 0,
                    error: false,
                },
            );
        }
        assert_eq!(pairer.first_timestamp_us(), Some(0));
        assert!(pairer.settled(&period));
    }

    #[test]
    fn bimodality_separates_two_clusters_from_a_drifting_band() {
        let lit: Vec<f64> = (0..16)
            .map(|i| {
                if i % 2 == 0 {
                    10.0
                } else {
                    40.0 + i as f64 * 0.001
                }
            })
            .collect();
        assert!(bimodality(&lit).2);
        // A flat scene with the projector driven measured 0.45 between its two
        // clusters, so the absolute floor has to sit below that while still
        // leaving a drifting unlit band alone.
        let flat_lit: Vec<f64> = (0..16)
            .map(|i| if i % 2 == 0 { 18.5 } else { 18.95 })
            .collect();
        assert!(bimodality(&flat_lit).2);
        let unlit: Vec<f64> = (0..16).map(|i| 20.0 + i as f64 * 0.02).collect();
        assert!(!bimodality(&unlit).2);
        // A flat band with a couple of outliers in it is not two exposures.
        assert!(!bimodality(&[20.0, 20.0, 20.0, 20.0, 20.0, 20.0, 20.0, 90.0]).2);
        assert!(!bimodality(&[1.0, 2.0, 3.0]).2);
    }

    #[test]
    fn lighting_the_projector_mid_run_starts_the_settling_window_again() {
        // The ramp belongs to the projector, not to the stream. Writing the
        // gates partway through a run starts it again, and a period taken
        // inside that ramp is the same spin-up dip the first periods of a run
        // are — both buffers dark, it pairs, and it says nothing was projected.
        let mut pairer = Pairer::new(W, H, FPS);
        let mut stream = Stream {
            at: 1_000_000,
            sequence: 0,
        };
        feed(&mut pairer, &[10, 40, 10, 40, 10, 40, 10, 40], &mut stream);
        assert!(pairer.levels_alternate());
        // The gates are written here.
        pairer.restart_settling();
        assert!(
            !pairer.levels_alternate(),
            "the levels from before the change still counted"
        );
        assert!(
            periods_of(&mut pairer).is_empty(),
            "periods collected before the change were kept"
        );

        feed(&mut pairer, &[10, 40, 10, 40], &mut stream);
        let just_after = periods_of(&mut pairer);
        assert!(!just_after.is_empty());
        assert!(
            just_after.iter().all(|period| !pairer.settled(period)),
            "a period inside the ramp was let through"
        );

        // A fifth of a second of stream later, the ramp is over.
        stream.at += PROJECTOR_SETTLE_US;
        feed(&mut pairer, &[10, 40, 10, 40, 10, 40, 10, 40], &mut stream);
        let past = periods_of(&mut pairer);
        assert!(
            past.iter().any(|period| pairer.settled(period)),
            "nothing was ever past the ramp again"
        );
    }

    // --- the illumination policy, against a device that answers -------------
    //
    // What is checked here is the ordering and the refusals, because those are
    // what decide whether a half-applied preset leaves a scanner dark or
    // shining. A scanner on the bench cannot be asked to refuse, so the fake
    // device below does.
    #[derive(Default)]
    struct FakeDevice {
        /// What the unit holds, property id -> value.
        values: Vec<(u32, i32)>,
        /// Every write the unit accepted, in the order it was asked for them.
        accepted: Vec<(u32, i32)>,
        /// Properties this fake refuses, as the unit's work mode refuses prop
        /// 192 in 'Speckle Scan'.
        refuse: Vec<u32>,
        /// Properties that answer with no value at all.
        unreadable: Vec<u32>,
    }

    impl Properties for FakeDevice {
        fn get_property(&mut self, property: u32) -> Result<Option<i32>, String> {
            if self.unreadable.contains(&property) {
                return Ok(None);
            }
            Ok(self
                .values
                .iter()
                .find(|(p, _)| *p == property)
                .map(|(_, value)| *value))
        }

        fn set_property(&mut self, property: u32, value: i32) -> Result<(), String> {
            if self.refuse.contains(&property) {
                return Err("FORBIDDEN (0x4)".to_string());
            }
            self.accepted.push((property, value));
            match self.values.iter_mut().find(|(p, _)| *p == property) {
                Some(entry) => entry.1 = value,
                None => self.values.push((property, value)),
            }
            Ok(())
        }
    }

    fn held(device: &FakeDevice, property: u32) -> Option<i32> {
        device
            .values
            .iter()
            .find(|(p, _)| *p == property)
            .map(|(_, value)| *value)
    }

    #[test]
    fn a_preset_asks_for_the_pattern_before_it_lights_the_emitters() {
        let mut device = FakeDevice::default();
        let mut light = Illuminator::default();
        light
            .apply(&mut device, preset_values("speckle-lit").unwrap())
            .unwrap();
        let order = device.accepted.clone();
        // 192 is the modifier, 3 and 152 are the gates. Asked for the other way
        // round, a refusal in the middle would leave the unit shining under a
        // pattern nobody chose.
        let modifier = order.iter().position(|(p, _)| *p == 192).unwrap();
        let first_gate = order.iter().position(|(p, _)| is_gate(*p)).unwrap();
        assert!(modifier < first_gate, "the gates went first: {order:?}");
        assert!(light.lit());
    }

    #[test]
    fn dark_puts_the_emitters_out_before_anything_else_moves() {
        let mut device = FakeDevice {
            values: vec![(192, 0)],
            ..Default::default()
        };
        let mut light = Illuminator::default();
        light
            .apply(&mut device, preset_values("mixed-blue").unwrap())
            .unwrap();
        assert!(light.lit());
        device.accepted.clear();
        light.dark(&mut device).unwrap();
        let order = device.accepted.clone();
        let last_gate = order.iter().rposition(|(p, _)| is_gate(*p)).unwrap();
        let modifier = order.iter().position(|(p, _)| *p == 192).unwrap();
        assert!(
            last_gate < modifier,
            "the mode moved before the light went out: {order:?}"
        );
        assert!(
            !light.lit(),
            "a gate still reads on: {:?}",
            light.lit_gates()
        );
        // The modifier goes back to what the unit held before this engine asked,
        // not to a value this engine invented for it.
        assert_eq!(held(&device, 192), Some(0));
    }

    #[test]
    fn a_property_already_at_its_target_is_not_written_again() {
        // A redundant SET answers DEVICE_BUSY, which would read as a fault in
        // what is really a no-op.
        let mut device = FakeDevice {
            values: vec![(3, 1)],
            ..Default::default()
        };
        let mut light = Illuminator::default();
        light
            .apply(&mut device, preset_values("laser1").unwrap())
            .unwrap();
        assert!(
            device.accepted.is_empty(),
            "wrote a gate that was already on: {:?}",
            device.accepted
        );
        assert!(light.lit());
    }

    #[test]
    fn a_modifier_the_unit_holds_is_reported_and_not_called_light() {
        // 'Speckle Scan' pins prop 192 at 6 and refuses every other value. That
        // is the device holding its mode, not a scanner shining, so it is
        // reported and the run carries on.
        let mut device = FakeDevice {
            values: vec![(192, 6)],
            refuse: vec![192],
            ..Default::default()
        };
        let mut light = Illuminator::default();
        light.apply(&mut device, &[(192, 4)]).unwrap();
        assert_eq!(
            light.unrestored().to_vec(),
            vec![Unrestored {
                property: 192,
                held: 6,
                wanted: 4
            }]
        );
        assert!(!light.lit());
        assert!(light.lit_gates().is_empty());
    }

    #[test]
    fn a_gate_that_refuses_is_the_failure_that_matters() {
        let mut device = FakeDevice {
            refuse: vec![3],
            ..Default::default()
        };
        let mut light = Illuminator::default();
        let Err(reason) = light.apply(&mut device, preset_values("laser1").unwrap()) else {
            panic!("a refused gate read as success");
        };
        assert!(reason.contains("gate 3"), "{reason}");
        assert!(!light.lit());
    }

    #[test]
    fn closing_after_a_preset_leaves_no_gate_lit() {
        let mut device = FakeDevice::default();
        let mut light = Illuminator::default();
        for name in ["speckle-lit", "mixed-blue", "line-mode-3"] {
            light
                .apply(&mut device, preset_values(name).unwrap())
                .unwrap();
            assert!(light.lit(), "{name} did not leave a gate on");
            light.dark(&mut device).unwrap();
            assert!(!light.lit(), "{name} left {:?} on", light.lit_gates());
        }
    }

    #[test]
    fn a_unit_that_was_never_asked_for_anything_is_left_alone() {
        // A sensor that only captured must not spend a close writing to a unit
        // it never touched, and must not claim to have restored it.
        let mut device = FakeDevice {
            values: vec![(3, 1)],
            ..Default::default()
        };
        let mut light = Illuminator::default();
        light.dark(&mut device).unwrap();
        assert!(!light.touched());
        assert!(device.accepted.is_empty());
        assert_eq!(held(&device, 3), Some(1));
    }

    #[test]
    fn a_unit_left_shining_by_someone_else_is_found_without_touching_it() {
        // A scanner left lit by a program that died has never been asked for
        // anything by this engine, so `lit` has no read-back to speak for it and
        // is vacuously false. The survey is what makes an inherited light
        // visible — and it is reading, not asking: nothing gets written, and
        // there is still nothing of ours for dark() to undo afterwards.
        let mut device = FakeDevice {
            values: vec![(192, 6), (3, 1)],
            ..Default::default()
        };
        let mut light = Illuminator::default();
        assert!(!light.lit(), "lit spoke for a property never read");
        light.survey(&mut device);
        assert!(light.lit(), "a gate the unit holds lit went unnoticed");
        assert_eq!(light.lit_gates(), vec![3]);
        assert!(!light.touched());
        light.dark(&mut device).unwrap();
        assert!(
            device.accepted.is_empty(),
            "a survey wrote to a unit it only read: {:?}",
            device.accepted
        );
        assert_eq!(
            held(&device, 3),
            Some(1),
            "the inherited light was rewritten"
        );
    }

    #[test]
    fn an_exposure_this_engine_raised_goes_back_with_the_light() {
        // An exposure is not light, but it is a sensor tuned for light: leave it
        // raised and the next run's ambient buffer is brighter than the same
        // scene unlit, which is the failure the ambient test exists to catch.
        let mut device = FakeDevice {
            values: vec![(PROP_EXPOSURE, EXPOSURE_DEFAULT)],
            ..Default::default()
        };
        let mut light = Illuminator::default();
        light.set_exposure(&mut device, 2000).unwrap();
        assert_eq!(held(&device, PROP_EXPOSURE), Some(2000));
        light
            .apply(&mut device, preset_values("speckle-lit").unwrap())
            .unwrap();
        light.dark(&mut device).unwrap();
        assert_eq!(
            held(&device, PROP_EXPOSURE),
            Some(EXPOSURE_DEFAULT),
            "the unit was left integrating for a light that is no longer there"
        );
        assert!(!light.lit());
        assert!(
            !light.touched(),
            "a restored run still owes the unit nothing"
        );
    }

    #[test]
    fn an_exposure_the_unit_refuses_is_reported_rather_than_believed() {
        // An exposure the unit will not take is not a fault in the light: the
        // emitters can still be driven, and the run has to say what the sensor
        // is really integrating at rather than echo what was asked for.
        let mut device = FakeDevice {
            values: vec![(PROP_EXPOSURE, EXPOSURE_DEFAULT)],
            refuse: vec![PROP_EXPOSURE],
            ..Default::default()
        };
        let mut light = Illuminator::default();
        light.set_exposure(&mut device, 2000).unwrap();
        assert_eq!(
            light.unrestored().to_vec(),
            vec![Unrestored {
                property: PROP_EXPOSURE,
                held: EXPOSURE_DEFAULT,
                wanted: 2000
            }]
        );
        assert!(
            light
                .refusals()
                .iter()
                .any(|(property, _)| *property == PROP_EXPOSURE)
        );
    }

    #[test]
    fn a_property_that_answers_nothing_is_not_a_property_reading_zero() {
        // Taking "no answer" for 0 would put the gate in the read-back as dark,
        // and a restore would then have a baseline it never read.
        let mut device = FakeDevice {
            unreadable: vec![192],
            ..Default::default()
        };
        let mut light = Illuminator::default();
        light.apply(&mut device, &[(192, 4)]).unwrap();
        assert!(light.read_back().is_empty(), "{:?}", light.read_back());
        assert!(light.unrestored().is_empty());
        assert!(!light.lit());
    }

    #[test]
    fn the_presets_only_name_properties_the_tools_measured() {
        assert_eq!(preset_values("no such preset"), None);
        assert_eq!(preset_values("off").unwrap().len(), 0);
        assert!(preset_names().contains(&"speckle-lit"));
        // A preset with no gate in it cannot light anything, which is the point
        // of asking for one.
        let lit = preset_values("speckle-lit").unwrap();
        assert!(
            lit.iter().any(|(p, v)| is_gate(*p) && *v != 0),
            "speckle-lit has no gate to carry the light"
        );
        for (name, values) in PRESETS {
            for (property, _) in *values {
                assert!(
                    is_gate(*property)
                        || ILLUMINATION_MODIFIERS.contains(property)
                        || *property == PROP_EXPOSURE,
                    "{name} writes {property}, which is neither a gate nor a modifier"
                );
            }
        }
    }
}
