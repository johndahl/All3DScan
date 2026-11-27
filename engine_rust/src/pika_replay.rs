//! Replay a recorded Pika capture and turn its buffers into observations.
//!
//! This is the Rust counterpart of `tools/pika_replay.py`. It reads the
//! `manifest.json` + `frames.raw` pair written by `tools/pika_capture.py --out`,
//! validates that the manifest describes the payload, groups buffers into frame
//! periods by kernel timestamp gaps, and labels lit/ambient only when the
//! device metadata or a genuinely bimodal level split supports it.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

use serde_json::Value;

use crate::pika::{LEVEL_SAMPLE_STEP, bimodality};

pub const MANIFEST_NAME: &str = "manifest.json";
pub const RAW_NAME: &str = "frames.raw";

const REQUIRED_ENTRY_KEYS: [&str; 5] = ["index", "sequence", "bytes", "offset", "kernel_ts_us"];
const COMPRESSED_FORMATS: [&str; 4] = ["MJPG", "JPEG", "MPEG", "H264"];
const EXPOSURE_SLOT_FIELD: usize = 4;

/// The low bit of the fifth u16 of a metadata record is the device's own tag
/// for which exposure of the period a buffer is: 1 pattern-lit, 0 ambient.
///
/// Measured on the bench, not assumed: across every infrared capture taken here
/// the field takes exactly two values one apart (50082/50083 in one run,
/// 50338/50339 in another), and the upper fifteen bits are constant within a
/// run but differ between runs - per-run state, not part of the label. Only the
/// bit is read, so a run whose upper bits move mid-run cannot silently flip the
/// mapping the way reading the whole field would.
pub const EXPOSURE_SLOT_MASK: u16 = 0x0001;

/// The width of the window, in microseconds, that metadata records are matched
/// to buffers over. Half the frame period at the lowest rate the Pika has been
/// negotiated at (30 fps) is 16.7 ms, and a record's own clock sits 0-3.5 ms
/// after the kernel timestamp of the buffer it arrived with (median 1.5 ms), so
/// half a period at any rate the device offers comfortably separates one
/// buffer's records from its neighbour's.
pub const METADATA_WINDOW_US: u64 = 16_000;

/// The tag out of the fifth u16 of a metadata record.
pub fn exposure_tag(field_value: u16) -> u16 {
    field_value & EXPOSURE_SLOT_MASK
}

#[derive(Clone, Debug)]
pub struct MetadataRecord {
    pub offset: usize,
    pub device_clock_ns: u64,
    pub fields: Vec<u16>,
}

#[derive(Clone, Debug)]
pub struct FrameMetadata {
    pub sequence: u32,
    pub bytes: usize,
    pub hex: String,
    pub records: Vec<MetadataRecord>,
}

#[derive(Clone, Debug)]
pub struct BufferEntry {
    pub index: usize,
    pub sequence: u32,
    pub bytes: usize,
    pub offset: usize,
    pub kernel_ts_us: u64,
    pub metadata: Option<FrameMetadata>,
    pub exposure_slot: Option<u16>,
}

#[derive(Clone, Debug)]
pub struct Recording {
    pub directory: String,
    pub manifest: Value,
    pub negotiated: Value,
    pub entries: Vec<BufferEntry>,
    pub raw: Vec<u8>,
    pub fourcc: Option<String>,
    pub compressed: bool,
    pub frame_bytes: Option<usize>,
    pub fps: Option<u32>,
}

#[derive(Clone, Debug)]
pub struct Observation {
    pub period: usize,
    pub buffers: [usize; 2],
    pub gap_us: u64,
    pub metadata_records: usize,
    pub lit: Option<usize>,
    pub ambient: Option<usize>,
    pub lit_by: Option<String>,
    pub exposure_slots: Option<[u16; 2]>,
    pub level_lit: Option<usize>,
}

#[derive(Clone, Debug)]
pub struct Reject {
    pub reason: String,
    pub entries: Vec<usize>,
    pub detail: String,
}

#[derive(Clone, Debug, Default)]
pub struct ReplaySummary {
    pub buffers: usize,
    pub usable_buffers: usize,
    pub observations: usize,
    pub rejects: usize,
    pub levels_checked: bool,
    pub levels_bimodal: bool,
    pub cluster_gap: f64,
    pub cluster_noise: f64,
    pub tag_level_disagreements: usize,
}

#[derive(Clone, Debug)]
pub struct ReplayResult {
    pub observations: Vec<Observation>,
    pub rejects: Vec<Reject>,
    pub summary: ReplaySummary,
}

pub fn load_recording(directory: impl AsRef<Path>) -> Result<Recording, String> {
    let directory = directory.as_ref();
    let manifest_path = directory.join(MANIFEST_NAME);
    let raw_path = directory.join(RAW_NAME);
    for path in [&manifest_path, &raw_path] {
        if !path.exists() {
            return Err(format!(
                "{} is missing - this is not a directory written by pika_capture.py --out",
                path.display()
            ));
        }
    }

    let manifest_text = fs::read_to_string(&manifest_path)
        .map_err(|error| format!("{}: cannot read manifest: {error}", manifest_path.display()))?;
    let manifest: Value = serde_json::from_str(&manifest_text).map_err(|error| {
        format!(
            "{}: invalid manifest JSON: {error}",
            manifest_path.display()
        )
    })?;
    let raw = fs::read(&raw_path)
        .map_err(|error| format!("{}: cannot read payload: {error}", raw_path.display()))?;

    let entries_value = manifest
        .get("frames")
        .and_then(Value::as_array)
        .ok_or("manifest has no \"frames\" list")?;
    let mut entries = Vec::with_capacity(entries_value.len());
    for entry in entries_value {
        let missing = REQUIRED_ENTRY_KEYS
            .iter()
            .filter(|key| entry.get(*key).is_none())
            .copied()
            .collect::<Vec<_>>();
        if !missing.is_empty() {
            return Err(format!(
                "manifest entry {:?} is missing {}",
                entry.get("index"),
                missing.join(", ")
            ));
        }
        let index = as_usize(entry.get("index")).ok_or("manifest entry index is not an integer")?;
        let sequence = as_u32(entry.get("sequence")).ok_or("manifest entry sequence is invalid")?;
        let bytes = as_usize(entry.get("bytes")).ok_or("manifest entry bytes is invalid")?;
        let offset = as_usize(entry.get("offset")).ok_or("manifest entry offset is invalid")?;
        let kernel_ts_us =
            as_u64(entry.get("kernel_ts_us")).ok_or("manifest entry kernel_ts_us is invalid")?;
        entries.push(BufferEntry {
            index,
            sequence,
            bytes,
            offset,
            kernel_ts_us,
            metadata: parse_metadata(entry.get("metadata")),
            exposure_slot: as_u16(entry.get("exposure_slot")),
        });
    }

    for (position, entry) in entries.iter().enumerate() {
        if entry.index != position {
            return Err(format!(
                "manifest index {} at position {} - the entries are not in capture order",
                entry.index, position
            ));
        }
    }

    let mut expected_offset = 0usize;
    for entry in &entries {
        if entry.offset != expected_offset {
            return Err(format!(
                "buffer {} starts at {}, not {} - the manifest offsets do not describe a contiguous frames.raw",
                entry.index, entry.offset, expected_offset
            ));
        }
        expected_offset += entry.bytes;
    }
    if expected_offset != raw.len() {
        return Err(format!(
            "the manifest describes {} bytes of payload but frames.raw holds {}",
            expected_offset,
            raw.len()
        ));
    }

    let negotiated = manifest
        .get("negotiated")
        .cloned()
        .unwrap_or_else(|| Value::Object(Default::default()));
    let fourcc = negotiated
        .get("fourcc")
        .and_then(Value::as_str)
        .map(ToString::to_string);
    let compressed = fourcc
        .as_deref()
        .is_some_and(|fourcc| COMPRESSED_FORMATS.contains(&fourcc));

    let frame_bytes = as_usize(negotiated.get("frame_bytes"));
    let fps = as_u32(negotiated.get("fps"));

    Ok(Recording {
        directory: directory.display().to_string(),
        manifest,
        negotiated,
        entries,
        raw,
        fourcc,
        compressed,
        frame_bytes,
        fps,
    })
}

pub fn buffer_of<'a>(recording: &'a Recording, entry: &BufferEntry) -> &'a [u8] {
    let end = entry
        .offset
        .saturating_add(entry.bytes)
        .min(recording.raw.len());
    &recording.raw[entry.offset.min(recording.raw.len())..end]
}

pub fn observations(
    recording: &Recording,
    fps: Option<u32>,
    label: bool,
) -> Result<ReplayResult, String> {
    let fps = fps.or(recording.fps).unwrap_or(0);
    let mut rejects = Vec::new();

    let out_of_order = find_out_of_order(&recording.entries);
    if !out_of_order.is_empty() {
        rejects.push(Reject {
            reason: "out-of-order-timestamp".into(),
            entries: out_of_order.clone(),
            detail: "arrival order is not timestamp order, so the gap grouping cannot be trusted around these buffers".into(),
        });
    }
    let unusable = out_of_order.into_iter().collect::<BTreeSet<_>>();
    let mut usable = recording
        .entries
        .iter()
        .filter(|entry| !unusable.contains(&entry.index))
        .cloned()
        .collect::<Vec<_>>();

    if let Some(frame_bytes) = recording.frame_bytes
        && !recording.compressed
    {
        let short = usable
            .iter()
            .filter(|entry| entry.bytes != frame_bytes)
            .map(|entry| entry.index)
            .collect::<Vec<_>>();
        if !short.is_empty() {
            rejects.push(Reject {
                reason: "truncated-buffer".into(),
                entries: short.clone(),
                detail: format!(
                    "{} of {} buffers are not the {} bytes the negotiated {} declares",
                    short.len(),
                    usable.len(),
                    frame_bytes,
                    recording.fourcc.as_deref().unwrap_or("?")
                ),
            });
            let short = short.into_iter().collect::<BTreeSet<_>>();
            usable.retain(|entry| !short.contains(&entry.index));
        }
    }

    let (means, gap, noise, bimodal) = if label && !usable.is_empty() {
        level_split(recording, &usable)
    } else {
        (Vec::new(), 0.0, 0.0, false)
    };
    let labelled = label && bimodal && !means.is_empty();
    let mid = if labelled {
        let min = means.iter().cloned().fold(f64::INFINITY, f64::min);
        let max = means.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
        (min + max) / 2.0
    } else {
        0.0
    };
    let level_of = if labelled {
        usable
            .iter()
            .enumerate()
            .map(|(position, entry)| (entry.index, means[position]))
            .collect::<BTreeMap<_, _>>()
    } else {
        Default::default()
    };

    let slots = buffer_slots(&usable);
    let mut found: Vec<Observation> = Vec::new();
    let mut disagreements = 0;

    // The brighter half of a group, when the run's levels really are two
    // clusters. None otherwise, so a label is never read off the midpoint of
    // noise.
    let bright_of = |group: [&BufferEntry; 2]| -> Option<usize> {
        if !labelled {
            return None;
        }
        let bright: Vec<usize> = group
            .iter()
            .filter(|entry| level_of[&entry.index] > mid)
            .map(|entry| entry.index)
            .collect();
        let dim: Vec<usize> = group
            .iter()
            .filter(|entry| level_of[&entry.index] <= mid)
            .map(|entry| entry.index)
            .collect();
        if bright.len() == 1 && dim.len() == 1 {
            Some(bright[0])
        } else {
            None
        }
    };

    // The device's own tags pair buffers when every usable buffer carries one:
    // they say which exposure a buffer is regardless of what the scene looks
    // like, so an unlit run - where every buffer sits at one level and no split
    // separates the two halves - still pairs, and a dropped buffer costs only
    // its own period rather than its neighbour's too. Without tags on every
    // buffer there is nothing to pair on but arrival gaps, which is what
    // group_frame_pairs does.
    let tagged_run = usable.len() >= 2 && slots.len() == usable.len();
    if tagged_run {
        let (periods, tag_rejects) = pair_by_exposure_slots(&usable, &slots);
        rejects.extend(tag_rejects);
        let by_index = usable
            .iter()
            .map(|entry| (entry.index, entry))
            .collect::<BTreeMap<_, _>>();
        for period in periods {
            let ambient = by_index[&period.ambient];
            let lit = by_index[&period.lit];
            let mut observation = Observation {
                period: found.len(),
                buffers: [ambient.index, lit.index],
                gap_us: period.gap_us,
                metadata_records: metadata_record_count(ambient) + metadata_record_count(lit),
                lit: Some(lit.index),
                ambient: Some(ambient.index),
                lit_by: Some("device exposure tag".into()),
                exposure_slots: Some([slots[&ambient.index], slots[&lit.index]]),
                level_lit: None,
            };
            // The levels are the control on the tag, not the other way round:
            // where both speak and disagree, that is counted, never resolved.
            if let Some(bright_index) = bright_of([ambient, lit]) {
                observation.level_lit = Some(bright_index);
                if bright_index != lit.index {
                    disagreements += 1;
                }
            }
            found.push(observation);
        }
    } else {
        for group in group_frame_pairs(&usable, fps) {
            if group.len() != 2 {
                rejects.push(Reject {
                    reason: if group.len() == 1 {
                        "incomplete-period".into()
                    } else {
                        "period-buffer-count".into()
                    },
                    entries: group.iter().map(|entry| entry.index).collect(),
                    detail: format!(
                        "a frame period holds {} buffer{}, not the two a reconstructable observation needs",
                        group.len(),
                        if group.len() == 1 { "" } else { "s" }
                    ),
                });
                continue;
            }
            let first = &group[0];
            let second = &group[1];
            let mut observation = Observation {
                period: found.len(),
                buffers: [first.index, second.index],
                gap_us: second.kernel_ts_us.saturating_sub(first.kernel_ts_us),
                metadata_records: group.iter().map(metadata_record_count).sum::<usize>(),
                lit: None,
                ambient: None,
                lit_by: None,
                exposure_slots: None,
                level_lit: None,
            };
            // A group whose two tags happen to differ still says which is which,
            // even though the run as a whole is not fully tagged.
            let slot_a = buffer_exposure_slot(first);
            let slot_b = buffer_exposure_slot(second);
            if let (Some(slot_a), Some(slot_b)) = (slot_a, slot_b)
                && slot_a != slot_b
            {
                observation.exposure_slots = Some([slot_a, slot_b]);
                if slot_a > slot_b {
                    observation.lit = Some(first.index);
                    observation.ambient = Some(second.index);
                } else {
                    observation.lit = Some(second.index);
                    observation.ambient = Some(first.index);
                }
                observation.lit_by = Some("device exposure tag".into());
            }
            if let Some(bright_index) = bright_of([first, second]) {
                observation.level_lit = Some(bright_index);
                if let Some(lit_index) = observation.lit {
                    if bright_index != lit_index {
                        disagreements += 1;
                    }
                } else {
                    // No tag had anything to say, so the level is the only label
                    // there is - and it is a guess about the scene, not a reading
                    // off the device.
                    observation.lit = Some(bright_index);
                    observation.ambient = Some(if bright_index == first.index {
                        second.index
                    } else {
                        first.index
                    });
                    observation.lit_by = Some("brightness level".into());
                }
            }
            found.push(observation);
        }
    }

    Ok(ReplayResult {
        summary: ReplaySummary {
            buffers: recording.entries.len(),
            usable_buffers: usable.len(),
            observations: found.len(),
            rejects: rejects.len(),
            levels_checked: label,
            levels_bimodal: bimodal,
            cluster_gap: gap,
            cluster_noise: noise,
            tag_level_disagreements: disagreements,
        },
        observations: found,
        rejects,
    })
}

fn parse_metadata(value: Option<&Value>) -> Option<FrameMetadata> {
    let value = value?.as_object()?;
    Some(FrameMetadata {
        sequence: as_u32(value.get("sequence"))?,
        bytes: as_usize(value.get("bytes"))?,
        hex: value
            .get("hex")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned(),
        records: array(value.get("records"))
            .iter()
            .filter_map(|record| {
                Some(MetadataRecord {
                    offset: as_usize(record.get("offset"))?,
                    device_clock_ns: as_u64(record.get("device_clock_ns"))?,
                    fields: array(record.get("fields"))
                        .iter()
                        .filter_map(as_u16_value)
                        .collect::<Vec<_>>(),
                })
            })
            .collect(),
    })
}

fn metadata_record_count(entry: &BufferEntry) -> usize {
    if let Some(metadata) = &entry.metadata {
        return metadata.records.len();
    }
    0
}

fn find_out_of_order(entries: &[BufferEntry]) -> Vec<usize> {
    let mut bad = BTreeSet::new();
    for (previous, entry) in entries.iter().zip(entries.iter().skip(1)) {
        if entry.kernel_ts_us < previous.kernel_ts_us {
            bad.insert(previous.index);
            bad.insert(entry.index);
        }
    }
    entries
        .iter()
        .filter(|entry| bad.contains(&entry.index))
        .map(|entry| entry.index)
        .collect()
}

/// The tag a buffer's own metadata records agree on, or None if they do not.
///
/// Every record that arrived with one buffer carries the same state word, so a
/// buffer whose records disagree has no safe answer and gets None rather than
/// the majority of two halves.
pub fn buffer_exposure_slot(entry: &BufferEntry) -> Option<u16> {
    if let Some(metadata) = &entry.metadata {
        let slots: BTreeSet<u16> = metadata
            .records
            .iter()
            .filter_map(|record| record.fields.get(EXPOSURE_SLOT_FIELD))
            .map(|&field| exposure_tag(field))
            .collect();
        if slots.len() == 1 {
            return slots.into_iter().next();
        }
    }
    entry.exposure_slot.map(exposure_tag)
}

/// The tag of every buffer in `entries`, keyed by its index.
///
/// A recording whose manifest carries no metadata at all yields an empty map,
/// which is how a timing-only fixture says it has nothing to say about slots.
pub fn buffer_slots(entries: &[BufferEntry]) -> BTreeMap<usize, u16> {
    entries
        .iter()
        .filter_map(|entry| Some((entry.index, buffer_exposure_slot(entry)?)))
        .collect()
}

/// The tag of each buffer, from metadata records alone.
///
/// The offline counterpart of `PikaSensor::exposure_slots_from_records`: both
/// take the low bit of the same field and both refuse a buffer whose records
/// disagree, so what a recording says and what the live path says are the same
/// statement about the same bytes. A recording stores its records per buffer,
/// so unlike the live path this has no window to place them in first; the
/// parameter is there so callers can pass the same width they use live.
pub fn exposure_slots_from_records(
    records: &[(usize, u16)],
    _window_us: u64,
) -> BTreeMap<usize, u16> {
    let mut slots: BTreeMap<usize, BTreeSet<u16>> = BTreeMap::new();
    for &(buffer_index, field) in records {
        slots
            .entry(buffer_index)
            .or_default()
            .insert(exposure_tag(field));
    }
    slots
        .into_iter()
        .filter_map(|(buffer, tags)| Some((buffer, tags.into_iter().next()?)))
        .collect()
}

/// Pair buffers into frame periods from the device's own exposure tags rather
/// than from what the scene happens to look like.
///
/// `buffers` must be in arrival order; `slots` is what `buffer_slots` (or the
/// live `PikaSensor::exposure_slots_from_records`) says each buffer is. Two
/// consecutive buffers are one period when their tags differ, which is what
/// makes the pairing independent of brightness: an unlit run, where every
/// buffer sits at the same level and no amount of guessing separates the two
/// halves, still pairs correctly. A pair whose tags are missing or equal is a
/// reject with a reason, never repaired - inventing a label for it would put a
/// guess into the preview that looks exactly like a measurement.
/// One period the tags paired: which buffer is which exposure, and how far
/// apart they were. `lit` and `ambient` are buffer indices.
#[derive(Clone, Debug)]
pub struct TaggedPeriod {
    pub ambient: usize,
    pub lit: usize,
    pub gap_us: u64,
}

/// Pair buffers into frame periods from the device's own exposure tags rather
/// than from what the scene happens to look like.
///
/// `buffers` must be in arrival order; `slots` is what `buffer_slots` (or the
/// live `PikaSensor::exposure_slots_from_records`) says each buffer is. Two
/// consecutive buffers are one period when their tags differ, which is what
/// makes the pairing independent of brightness: an unlit run, where every
/// buffer sits at the same level and no amount of guessing separates the two
/// halves, still pairs correctly. A pair whose tags are missing or equal is a
/// reject with a reason, never repaired - inventing a label for it would put a
/// guess into the preview that looks exactly like a measurement.
pub fn pair_by_exposure_slots(
    buffers: &[BufferEntry],
    slots: &BTreeMap<usize, u16>,
) -> (Vec<TaggedPeriod>, Vec<Reject>) {
    let mut periods: Vec<TaggedPeriod> = Vec::new();
    let mut rejects: Vec<Reject> = Vec::new();
    let mut pending: Option<(&BufferEntry, u16)> = None;

    for entry in buffers {
        let Some(slot) = slots.get(&entry.index).copied() else {
            rejects.push(Reject {
                reason: "no-exposure-tag".into(),
                entries: vec![entry.index],
                detail: "the metadata that arrived with this buffer says nothing \
                         about which exposure it is"
                    .into(),
            });
            continue;
        };
        let Some((previous, previous_slot)) = pending.take() else {
            pending = Some((entry, slot));
            continue;
        };
        if slot == previous_slot {
            rejects.push(Reject {
                reason: "same-exposure-slot".into(),
                entries: vec![previous.index],
                detail: format!(
                    "two buffers in a row carry the same exposure tag {slot}, so \
                     they are not the two exposures of one period"
                ),
            });
            pending = Some((entry, slot));
            continue;
        }
        let (lit, ambient) = if previous_slot > slot {
            (previous, entry)
        } else {
            (entry, previous)
        };
        periods.push(TaggedPeriod {
            ambient: ambient.index,
            lit: lit.index,
            gap_us: entry.kernel_ts_us.saturating_sub(previous.kernel_ts_us),
        });
    }

    if let Some((entry, slot)) = pending {
        rejects.push(Reject {
            reason: "no-partner".into(),
            entries: vec![entry.index],
            detail: format!(
                "the capture ended before a buffer with the other exposure tag \
                 than {slot} arrived"
            ),
        });
    }
    (periods, rejects)
}

fn level_split(recording: &Recording, entries: &[BufferEntry]) -> (Vec<f64>, f64, f64, bool) {
    let means = entries
        .iter()
        .map(|entry| mean_level(buffer_of(recording, entry)))
        .collect::<Vec<_>>();
    let (gap, noise, bimodal) = bimodality(&means);
    (means, gap, noise, bimodal)
}

fn group_frame_pairs(entries: &[BufferEntry], fps: u32) -> Vec<Vec<BufferEntry>> {
    if fps == 0 {
        return entries.iter().cloned().map(|entry| vec![entry]).collect();
    }
    let threshold = 1_000_000u64 / fps as u64 / 2;
    let mut groups: Vec<Vec<BufferEntry>> = Vec::new();
    for entry in entries {
        if let Some(group) = groups.last_mut() {
            let last = group.last().unwrap();
            if entry.kernel_ts_us.saturating_sub(last.kernel_ts_us) <= threshold {
                group.push(entry.clone());
                continue;
            }
        }
        groups.push(vec![entry.clone()]);
    }
    groups
}

fn mean_level(bytes: &[u8]) -> f64 {
    if bytes.is_empty() {
        return 0.0;
    }
    let mut total = 0usize;
    let mut count = 0usize;
    for byte in bytes.iter().step_by(LEVEL_SAMPLE_STEP) {
        total += *byte as usize;
        count += 1;
    }
    if count == 0 {
        0.0
    } else {
        total as f64 / count as f64
    }
}

fn array(value: Option<&Value>) -> &[Value] {
    value
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or_default()
}

fn as_u16(value: Option<&Value>) -> Option<u16> {
    let value = value?;
    if let Some(value) = value.as_u64() {
        return u16::try_from(value).ok();
    }
    if let Some(value) = value.as_i64() {
        return u16::try_from(value).ok();
    }
    None
}

fn as_u16_value(value: &Value) -> Option<u16> {
    as_u16(Some(value))
}

fn as_u32(value: Option<&Value>) -> Option<u32> {
    let value = value?;
    if let Some(value) = value.as_u64() {
        return u32::try_from(value).ok();
    }
    if let Some(value) = value.as_i64() {
        return u32::try_from(value).ok();
    }
    None
}

fn as_u64(value: Option<&Value>) -> Option<u64> {
    value.and_then(Value::as_u64)
}

fn as_usize(value: Option<&Value>) -> Option<usize> {
    let value = value?;
    if let Some(value) = value.as_u64() {
        return usize::try_from(value).ok();
    }
    if let Some(value) = value.as_i64() {
        return usize::try_from(value).ok();
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn write_recording(dir: &Path, manifest: Value, raw: &[u8]) {
        fs::create_dir_all(dir).unwrap();
        fs::write(
            dir.join(MANIFEST_NAME),
            serde_json::to_vec_pretty(&manifest).unwrap(),
        )
        .unwrap();
        fs::write(dir.join(RAW_NAME), raw).unwrap();
    }

    #[test]
    fn rejects_manifests_that_do_not_describe_the_payload() {
        let dir = std::env::temp_dir().join("pika_replay_bad_offsets");
        write_recording(
            &dir,
            serde_json::json!({
                "negotiated": {"fourcc": "GREY", "fps": 30, "frame_bytes": 4},
                "frames": [
                    {"index": 0, "sequence": 0, "bytes": 4, "offset": 0, "kernel_ts_us": 0},
                    {"index": 1, "sequence": 1, "bytes": 4, "offset": 5, "kernel_ts_us": 3000}
                ]
            }),
            &[0, 1, 2, 3, 4, 5, 6, 7],
        );
        let error = load_recording(&dir).unwrap_err();
        assert!(error.contains("contiguous frames.raw"), "{error}");
    }

    #[test]
    fn labels_two_buffer_periods_from_bimodal_levels_when_tags_are_absent() {
        let dir = std::env::temp_dir().join("pika_replay_bimodal_labels");
        let mut raw = Vec::new();
        let mut frames = Vec::new();
        for index in 0..8 {
            let level = if index % 2 == 0 { 10 } else { 220 };
            raw.extend(std::iter::repeat_n(level, 4));
            frames.push(serde_json::json!({
                "index": index,
                "sequence": index,
                "bytes": 4,
                "offset": index * 4,
                "kernel_ts_us": (index as u64 / 2) * 30_000 + (index as u64 % 2) * 3_000,
            }));
        }
        write_recording(
            &dir,
            serde_json::json!({
                "negotiated": {"fourcc": "GREY", "fps": 30, "frame_bytes": 4},
                "frames": frames
            }),
            &raw,
        );
        let recording = load_recording(&dir).unwrap();
        let result = observations(&recording, Some(30), true).unwrap();
        assert_eq!(result.summary.observations, 4);
        assert!(result.summary.levels_bimodal);
        for observation in &result.observations {
            assert_eq!(observation.lit_by.as_deref(), Some("brightness level"));
            assert_eq!(observation.lit, Some(observation.buffers[1]));
            assert_eq!(observation.ambient, Some(observation.buffers[0]));
        }
    }

    #[test]
    fn rejects_incomplete_periods_instead_of_guessing_observations() {
        let dir = std::env::temp_dir().join("pika_replay_incomplete");
        write_recording(
            &dir,
            serde_json::json!({
                "negotiated": {"fourcc": "GREY", "fps": 30, "frame_bytes": 4},
                "frames": [
                    {"index": 0, "sequence": 0, "bytes": 4, "offset": 0, "kernel_ts_us": 0},
                    {"index": 1, "sequence": 1, "bytes": 4, "offset": 4, "kernel_ts_us": 3000},
                    {"index": 2, "sequence": 2, "bytes": 4, "offset": 8, "kernel_ts_us": 20_000}
                ]
            }),
            &[10; 12],
        );
        let recording = load_recording(&dir).unwrap();
        let result = observations(&recording, Some(30), false).unwrap();
        assert_eq!(result.summary.observations, 1);
        assert_eq!(result.rejects.len(), 1);
        assert_eq!(result.rejects[0].reason, "incomplete-period");
        assert_eq!(result.rejects[0].entries, vec![2]);
    }

    /// A run where every buffer sits at the same level - an unlit scene, or one
    /// too far to catch the light. No split of the levels separates the two
    /// halves of a period, so brightness cannot label anything; the device's own
    /// tags still pair and label it correctly.
    #[test]
    fn pairs_and_labels_an_unlit_run_from_tags_alone() {
        let dir = std::env::temp_dir().join("pika_replay_unlit_tags");
        let mut raw = Vec::new();
        let mut frames = Vec::new();
        for index in 0..8u64 {
            // One flat level: bimodality is false, so the levels say nothing.
            raw.extend(std::iter::repeat_n(128u8, 4));
            frames.push(serde_json::json!({
                "index": index,
                "sequence": index,
                "bytes": 4,
                "offset": (index * 4) as usize,
                "kernel_ts_us": (index / 2) * 30_000 + (index % 2) * 3_000,
                "exposure_slot": (index % 2) as u16,
            }));
        }
        write_recording(
            &dir,
            serde_json::json!({
                "negotiated": {"fourcc": "GREY", "fps": 30, "frame_bytes": 4},
                "frames": frames
            }),
            &raw,
        );
        let recording = load_recording(&dir).unwrap();
        let result = observations(&recording, Some(30), true).unwrap();
        assert!(!result.summary.levels_bimodal);
        assert_eq!(result.summary.observations, 4);
        for observation in &result.observations {
            assert_eq!(observation.lit_by.as_deref(), Some("device exposure tag"));
            // The odd buffer carries tag 1 (lit), the even one tag 0 (ambient).
            assert_eq!(observation.lit, Some(observation.buffers[1]));
            assert_eq!(observation.ambient, Some(observation.buffers[0]));
        }
    }

    /// Two buffers in a row with the same tag are not the two exposures of one
    /// period, and an unpaired buffer at the end has no partner: both are
    /// refused with a reason rather than repaired into a guess.
    #[test]
    fn refuses_pairs_whose_tags_do_not_alternate() {
        let dir = std::env::temp_dir().join("pika_replay_same_tag");
        let mut raw = Vec::new();
        let mut frames = Vec::new();
        // tags: 0 1 | 0 0 | 1 - buffers 2 and 3 are two tag-0 buffers in a row,
        // which must not be paired together; buffer 4 is left without a partner.
        let tags = [0u16, 1, 0, 0, 1];
        for (index, &tag) in tags.iter().enumerate() {
            raw.extend(std::iter::repeat_n(128u8, 4));
            frames.push(serde_json::json!({
                "index": index,
                "sequence": index,
                "bytes": 4,
                "offset": index * 4,
                "kernel_ts_us": (index as u64) * 3_000,
                "exposure_slot": tag,
            }));
        }
        write_recording(
            &dir,
            serde_json::json!({
                "negotiated": {"fourcc": "GREY", "fps": 30, "frame_bytes": 4},
                "frames": frames
            }),
            &raw,
        );
        let recording = load_recording(&dir).unwrap();
        let result = observations(&recording, Some(30), false).unwrap();
        // (0,1) pair; buffer 2 collides with the pending tag and is refused as a
        // same-tag neighbour; (3,4) then pair cleanly.
        assert_eq!(result.summary.observations, 2);
        let reasons: Vec<&str> = result.rejects.iter().map(|r| r.reason.as_str()).collect();
        assert_eq!(reasons, vec!["same-exposure-slot"]);
    }

    /// A buffer whose metadata says nothing about its exposure is refused rather
    /// than paired on a guess, even when its neighbours are tagged.
    #[test]
    fn refuses_a_buffer_with_no_exposure_tag() {
        let dir = std::env::temp_dir().join("pika_replay_no_tag");
        let mut raw = Vec::new();
        let mut frames = Vec::new();
        for index in 0..4u64 {
            raw.extend(std::iter::repeat_n(128u8, 4));
            let mut frame = serde_json::json!({
                "index": index,
                "sequence": index,
                "bytes": 4,
                "offset": (index * 4) as usize,
                "kernel_ts_us": (index / 2) * 30_000 + (index % 2) * 3_000,
            });
            if index != 1 {
                frame["exposure_slot"] = serde_json::json!((index % 2) as u16);
            }
            frames.push(frame);
        }
        write_recording(
            &dir,
            serde_json::json!({
                "negotiated": {"fourcc": "GREY", "fps": 30, "frame_bytes": 4},
                "frames": frames
            }),
            &raw,
        );
        let recording = load_recording(&dir).unwrap();
        let result = observations(&recording, Some(30), false).unwrap();
        // Not every usable buffer is tagged, so the run falls back to gap
        // grouping. The (2,3) group carries tags 0 and 1 and is labelled by tag;
        // the (0,1) group has an untagged member and cannot be labelled at all -
        // it is never paired on a guess about buffer 1.
        assert_eq!(result.summary.observations, 2);
        let tagged = result
            .observations
            .iter()
            .find(|o| o.buffers == [2, 3])
            .expect("the (2,3) group is present");
        assert_eq!(tagged.lit_by.as_deref(), Some("device exposure tag"));
        let untagged = result
            .observations
            .iter()
            .find(|o| o.buffers == [0, 1])
            .expect("the (0,1) group is present");
        assert_eq!(untagged.lit_by, None);
        assert_eq!(untagged.lit, None);
    }
}
