//! Associate Pika metadata records with the image buffers they describe.
//!
//! Recorded captures show that a metadata packet's V4L2 sequence is the same as
//! the sequence of the image buffer whose transfer produced it. That is the
//! ownership key used here. The record clock is retained as a sanity check:
//! records may legally arrive up to about 3.5 ms after their image, but a record
//! far outside the configured association window is not allowed to label that
//! image merely because its packet sequence happens to match.
//!
//! A buffer receives a tag only when every usable record for it agrees. Missing,
//! late, or conflicting metadata deliberately yields no identity rather than a
//! majority vote or another guess.

use std::collections::{BTreeMap, BTreeSet, VecDeque};

pub const EXPOSURE_SLOT_FIELD: usize = 4;
pub const EXPOSURE_SLOT_MASK: u16 = 0x0001;

/// Metadata packets are retained until an image with the matching sequence
/// arrives. The backlog is bounded so a missing image cannot let packets
/// accumulate indefinitely.
pub const MAX_PENDING_METADATA_PACKETS: usize = 64;

/// The narrowest window a record is allowed to be judged by.
///
/// The window is normally half the negotiated frame period, which is generous
/// at 30 fps and tight at 120. Measured over the 399 records of one 24-buffer
/// run, a record's clock sits 0 to 3518 us (median 1499) after the kernel
/// timestamp of the buffer its packet carried, so a window narrower than that
/// would throw away records that belong to their buffer. The sequence number,
/// not the clock, is what owns a record; the window only says a record that
/// claims to describe a buffer nearly a whole period before it was stamped is
/// not describing it.
pub const MIN_ASSOCIATION_WINDOW_US: u64 = 4_000;

/// How many recent images keep taking records. A period is two buffers and a
/// buffer's records land inside its own window, so this is well past the point
/// where a later record could still change which exposure a buffer is.
pub const MAX_TRACKED_IMAGES: usize = 8;

pub fn exposure_tag(field_value: u16) -> u16 {
    field_value & EXPOSURE_SLOT_MASK
}

#[derive(Clone, Debug)]
pub struct MetadataRecord {
    pub packet_sequence: u32,
    pub clock_ns: u64,
    pub fields: Vec<u16>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AssociationReason {
    Matched,
    NoPacket,
    ConflictingTags,
    OutsideWindow,
}

#[derive(Clone, Debug)]
pub struct AssociationResult {
    pub slot: Option<u16>,
    pub reason: AssociationReason,
    pub records: usize,
    pub clock_delta_us: Option<u64>,
}

/// One image buffer the associator is still taking records for.
#[derive(Clone, Debug)]
struct TrackedImage {
    sequence: u32,
    timestamp_us: u64,
    records: Vec<MetadataRecord>,
}

/// Incrementally associates metadata packets with image buffers.
///
/// Metadata normally arrives after the image it describes — measured at 0 to
/// 3.5 ms after that image's own timestamp, which is inside the window in
/// which the period holding that image is still being collected. So this is
/// used as a live stream adapter: push each image when it is dequeued, push
/// records as they arrive, and read [MetadataAssociator::tags] again after
/// every drain. A buffer's answer is whatever its records say so far, and a
/// later record can still change it; the caller re-reads rather than being
/// told once, because the once that matters is when the period closes.
pub struct MetadataAssociator {
    window_us: u64,
    images: VecDeque<TrackedImage>,
    pending: VecDeque<MetadataRecord>,
}

impl MetadataAssociator {
    pub fn new(window_us: u64) -> Self {
        Self {
            window_us: window_us.max(MIN_ASSOCIATION_WINDOW_US),
            images: VecDeque::new(),
            pending: VecDeque::new(),
        }
    }

    /// The window records are actually judged by, after the floor.
    pub fn window_us(&self) -> u64 {
        self.window_us
    }

    /// Note an image buffer, so the records that arrive for it afterwards have
    /// something to belong to. `timestamp_us` is the kernel's stamp for it,
    /// which is what a record's clock is checked against.
    pub fn push_image(&mut self, sequence: u32, timestamp_us: u64) {
        if self
            .images
            .back()
            .is_some_and(|last| last.sequence == sequence)
        {
            return;
        }
        let mut image = TrackedImage {
            sequence,
            timestamp_us,
            records: Vec::new(),
        };
        // A record that arrived before its image — the metadata node running
        // ahead of the image node — is already here, so it moves over now.
        let early: Vec<MetadataRecord> = self
            .pending
            .iter()
            .filter(|record| record.packet_sequence == sequence)
            .cloned()
            .collect();
        self.pending
            .retain(|record| record.packet_sequence != sequence);
        image.records = early;
        self.images.push_back(image);
        while self.images.len() > MAX_TRACKED_IMAGES {
            self.images.pop_front();
        }
    }

    /// Add records read from the metadata node. A record whose packet sequence
    /// names an image still being tracked belongs to it; one that names an
    /// image not seen yet waits in the bounded backlog for it.
    pub fn push_records(&mut self, records: impl IntoIterator<Item = MetadataRecord>) {
        for record in records {
            match self
                .images
                .iter_mut()
                .find(|image| image.sequence == record.packet_sequence)
            {
                Some(image) => image.records.push(record),
                None => self.pending.push_back(record),
            }
        }
        while self.pending.len() > MAX_PENDING_METADATA_PACKETS {
            self.pending.pop_front();
        }
    }

    /// What each tracked image's records say so far, oldest image first: the
    /// tag, or None when its records are missing, late, or disagree.
    ///
    /// Non-destructive, so it is read again after every drain. The caller
    /// feeds these to the pairer, which keeps the answer until the period
    /// holding that buffer closes — by which time the burst for it has landed.
    pub fn tags(&self) -> Vec<(u32, Option<u16>)> {
        self.images
            .iter()
            .map(|image| {
                let result = associate_records(
                    image.sequence,
                    image.timestamp_us,
                    &image.records,
                    self.window_us,
                );
                (image.sequence, result.slot)
            })
            .collect()
    }

    /// The full answer for one tracked image: the tag and why, including how
    /// many records were usable and how far the first of them sat from the
    /// image's own stamp. None when that image is no longer tracked.
    pub fn result(&self, sequence: u32) -> Option<AssociationResult> {
        self.images
            .iter()
            .find(|image| image.sequence == sequence)
            .map(|image| {
                associate_records(
                    image.sequence,
                    image.timestamp_us,
                    &image.records,
                    self.window_us,
                )
            })
    }

    pub fn clear(&mut self) {
        self.images.clear();
        self.pending.clear();
    }
}

/// Associate complete metadata packets with recorded image entries.
///
/// `records` is `(packet_sequence, record)`; `entries` are the recording's image
/// buffers in arrival order. This returns only buffers whose packet exists and
/// whose usable records agree on one tag.
pub fn associate_recorded_metadata(
    entries: &[(u32, u64)],
    records: &[(u32, MetadataRecord)],
    window_us: u64,
) -> BTreeMap<u32, AssociationResult> {
    let mut by_packet: BTreeMap<u32, Vec<MetadataRecord>> = BTreeMap::new();
    for (packet_sequence, record) in records {
        if record.packet_sequence != *packet_sequence {
            return BTreeMap::new();
        }
        by_packet
            .entry(*packet_sequence)
            .or_default()
            .push(record.clone());
    }

    entries
        .iter()
        .map(|(sequence, timestamp_us)| {
            let matching = by_packet.get(sequence).cloned().unwrap_or_default();
            (
                *sequence,
                associate_records(*sequence, *timestamp_us, &matching, window_us),
            )
        })
        .collect()
}

fn associate_records(
    sequence: u32,
    timestamp_us: u64,
    records: &[MetadataRecord],
    window_us: u64,
) -> AssociationResult {
    let records = records
        .iter()
        .filter(|record| record.packet_sequence == sequence)
        .collect::<Vec<_>>();
    if records.is_empty() {
        return AssociationResult {
            slot: None,
            reason: AssociationReason::NoPacket,
            records: 0,
            clock_delta_us: None,
        };
    }

    let mut tags = BTreeSet::new();
    let mut usable = 0;
    let mut outside_window = false;
    let mut first_delta = None;
    for record in records {
        let Some(field) = record.fields.get(EXPOSURE_SLOT_FIELD) else {
            continue;
        };
        let clock_us = record.clock_ns / 1_000;
        if clock_us < timestamp_us || clock_us - timestamp_us > window_us {
            outside_window = true;
            continue;
        }
        usable += 1;
        first_delta.get_or_insert(clock_us - timestamp_us);
        tags.insert(exposure_tag(*field));
    }

    let slot = if usable == 0 || tags.len() != 1 {
        None
    } else {
        tags.into_iter().next()
    };
    let reason = if slot.is_some() {
        AssociationReason::Matched
    } else if outside_window && usable == 0 {
        AssociationReason::OutsideWindow
    } else {
        AssociationReason::ConflictingTags
    };
    AssociationResult {
        slot,
        reason,
        records: usable,
        clock_delta_us: first_delta,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The stamp the buffers in these tests are given, so a record's delay is
    /// written as a delay rather than as an absolute clock.
    const BASE_US: u64 = 1_000_000;

    /// A record for `packet`, stamped `delay_us` after BASE_US and tagged `tag`.
    fn record(packet: u32, delay_us: i64, tag: u16) -> MetadataRecord {
        MetadataRecord {
            packet_sequence: packet,
            clock_ns: (BASE_US as i64 + delay_us) as u64 * 1_000,
            fields: vec![0, 0, 0, 0, tag],
        }
    }

    #[test]
    fn a_record_after_its_image_labels_it() {
        // The ordering the bench measures: the buffer is dequeued, then its
        // records arrive.
        let mut associator = MetadataAssociator::new(16_667);
        associator.push_image(10, 1_000_000);
        assert_eq!(associator.tags(), vec![(10, None)]);
        associator.push_records([record(10, 1_500, 1)]);
        assert_eq!(associator.tags(), vec![(10, Some(1))]);
    }

    #[test]
    fn a_record_before_its_image_labels_it_once_the_image_arrives() {
        // The metadata node running ahead of the image node.
        let mut associator = MetadataAssociator::new(16_667);
        associator.push_records([record(10, 1_500, 0)]);
        assert_eq!(associator.tags(), vec![]);
        associator.push_image(10, 1_000_000);
        assert_eq!(associator.tags(), vec![(10, Some(0))]);
    }

    #[test]
    fn a_late_record_changes_an_earlier_answer() {
        // The point of reading tags() again after every drain rather than once:
        // a buffer's burst straddles the moment its own buffer was dequeued, so
        // the first read of it is legitimately empty and a later read is not.
        let mut associator = MetadataAssociator::new(16_667);
        associator.push_image(10, 1_000_000);
        associator.push_image(11, 1_008_000);
        assert_eq!(associator.tags(), vec![(10, None), (11, None)]);
        associator.push_records([record(10, 3_000, 1), record(11, 8_500, 0)]);
        assert_eq!(associator.tags(), vec![(10, Some(1)), (11, Some(0))]);
    }

    #[test]
    fn the_measured_burst_delay_is_inside_the_window() {
        // 3518 us is the largest record-to-buffer delay measured over the 399
        // records of one run, and MIN_ASSOCIATION_WINDOW_US is the floor the
        // window is raised to. A window asked for narrower still has to take it.
        let mut associator = MetadataAssociator::new(1_000);
        assert_eq!(associator.window_us(), MIN_ASSOCIATION_WINDOW_US);
        associator.push_image(10, 1_000_000);
        associator.push_records([record(10, 3_518, 1)]);
        assert_eq!(associator.tags(), vec![(10, Some(1))]);
        let result = associator.result(10).unwrap();
        assert_eq!(result.reason, AssociationReason::Matched);
        assert_eq!(result.clock_delta_us, Some(3_518));
    }

    #[test]
    fn a_record_nearly_a_period_after_its_buffer_is_not_its_record() {
        // The clock is only a sanity check, but it is a check: a record that
        // claims a buffer almost a period before it was stamped is not
        // describing it, whatever its packet number says.
        let mut associator = MetadataAssociator::new(16_667);
        associator.push_image(10, 1_000_000);
        associator.push_records([record(10, 20_000, 1)]);
        assert_eq!(associator.tags(), vec![(10, None)]);
        assert_eq!(
            associator.result(10).unwrap().reason,
            AssociationReason::OutsideWindow
        );
    }

    #[test]
    fn records_that_disagree_leave_the_buffer_unlabelled() {
        let mut associator = MetadataAssociator::new(16_667);
        associator.push_image(10, 1_000_000);
        associator.push_records([record(10, 500, 0), record(10, 900, 1)]);
        assert_eq!(associator.tags(), vec![(10, None)]);
        assert_eq!(
            associator.result(10).unwrap().reason,
            AssociationReason::ConflictingTags
        );
    }

    #[test]
    fn a_record_for_a_buffer_never_seen_waits_then_goes() {
        // Records for a buffer this reader never dequeued — one it refused, or
        // one that never arrived — sit in the backlog, and the backlog is
        // bounded so they cannot grow without limit.
        let mut associator = MetadataAssociator::new(16_667);
        let overflow: Vec<MetadataRecord> = (0..=(MAX_PENDING_METADATA_PACKETS as u32))
            .map(|which| record(100 + which, 500, 1))
            .collect();
        associator.push_records(overflow);
        // The oldest of them was pushed out to keep the backlog bounded.
        associator.push_image(100, 1_000_000);
        assert_eq!(associator.tags(), vec![(100, None)]);
        // The newest still waits for its buffer, and finds it.
        let newest = 100 + MAX_PENDING_METADATA_PACKETS as u32;
        associator.push_image(newest, 1_000_000);
        assert_eq!(associator.tags().last(), Some(&(newest, Some(1))));
    }

    #[test]
    fn a_buffer_that_stops_being_tracked_stops_taking_records() {
        // Tracked images are bounded, and a record for one that has aged out is
        // not allowed to answer for a buffer nobody is asking about any more.
        let mut associator = MetadataAssociator::new(16_667);
        let last = MAX_TRACKED_IMAGES as u32 + 4;
        for sequence in 0..=last {
            associator.push_image(sequence, 1_000_000 + u64::from(sequence) * 8_000);
        }
        assert_eq!(associator.tags().len(), MAX_TRACKED_IMAGES);
        assert!(associator.result(0).is_none());
        assert!(associator.result(last).is_some());
    }

    #[test]
    fn the_same_buffer_pushed_twice_is_tracked_once() {
        let mut associator = MetadataAssociator::new(16_667);
        associator.push_image(10, 1_000_000);
        associator.push_image(10, 1_000_000);
        assert_eq!(associator.tags().len(), 1);
    }

    #[test]
    fn clear_forgets_buffers_and_records_alike() {
        let mut associator = MetadataAssociator::new(16_667);
        associator.push_image(10, 1_000_000);
        associator.push_records([record(11, 500, 1)]);
        associator.clear();
        assert!(associator.tags().is_empty());
        // The record that was waiting is gone with it, so a restart cannot
        // label a fresh buffer with the last run's metadata.
        associator.push_image(11, 1_000_000);
        assert_eq!(associator.tags(), vec![(11, None)]);
    }

    #[test]
    fn recorded_metadata_is_labelled_by_packet_ownership() {
        // The offline path: the whole recording at once, keyed the same way.
        let entries = vec![(10u32, BASE_US), (11, BASE_US + 8_000)];
        let records = vec![
            (10, record(10, 1_500, 0)),
            (11, record(11, 11_000, 1)),
            (12, record(12, 500, 0)),
        ];
        let labelled = associate_recorded_metadata(&entries, &records, 16_667);
        assert_eq!(labelled.len(), 2);
        assert_eq!(labelled[&10].slot, Some(0));
        assert_eq!(labelled[&11].slot, Some(1));
    }
}
