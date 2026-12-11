#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace revoscan::usb {
class V4l2Capture;
}

namespace all3dscan::hw {

// The Creality Pika (2bc5:0c0b). Its infrared camera - the one the vendor
// calls "De" - offers uncompressed 8-bit greyscale at 1280x960 at up to 120
// fps, and its colour camera ("RG") enumerates YUYV and MJPG at the same size
// (measured on the bench with v4l2-ctl, 2026-12-10: YUYV 4:2:2 and MJPG,
// 1280x960, discrete rates 5 to 60 fps). PikaColorSensor reads the MJPG mode:
// measured 2026-12-09, the node's YUYV streaming dies at VIDIOC_DQBUF with
// EINVAL at every rate and resolution tried, while MJPG delivers - the
// enumerated format is a promise the firmware does not keep. So a Pika frame
// carries colour as JPEG bytes, decoded by whoever looks at it, even though
// the infrared camera still has no depth until the laser decoder lands.
constexpr uint16_t kPikaVendorId = 0x2bc5;
constexpr uint16_t kPikaProductId = 0x0c0b;
constexpr uint32_t kPikaWidth = 1280;
constexpr uint32_t kPikaHeight = 960;

// The Pika's vendor protocol rides a UVC extension-unit control on the same
// node the infrared image streams on - interface 0, which is where the vendor
// app sends its control traffic too. Unit 4, selector 2, a 64-byte transfer,
// measured on the bench 2026-11-22 by tools/probe_pika_protocol.py.
//
// The properties that matter here are the illumination ones: the gates that
// switch the emitters on and off. Writing them is the only way this project
// has found to make the projector emit - and therefore the only way to put the
// light back out when the unit stops being read.
constexpr uint8_t kPikaXuUnit = 4;
constexpr uint8_t kPikaXuSelector = 2;

// What readProperty came back as. Three outcomes, not two: a device that
// answered a property with no payload in it is not one whose property reads 0,
// and neither is a device that did not answer at all.
constexpr int kReadValue = 1;
constexpr int kReadNoValue = 0;
constexpr int kReadFailed = -1;

// The rate the depth node is asked for. The camera delivers two buffers per
// frame period about 3 ms apart, and the gap between periods is the negotiated
// period: measured on the bench 2026-11-22, 3.1 + 30.2 ms at 30 fps, 3.1 +
// 13.5 ms at 60 fps, 3.1 + 5.2 ms at 120 fps. A period is therefore one frame
// period and not two buffers' worth of time, so the rate periods arrive at is
// the rate the node runs at: 60.3/s measured through the engine on 2026-11-23
// from a node that had agreed to 60. 60 fps leaves the pairing a comfortable
// margin - its threshold is half the negotiated period, 8333 us, between the
// 3.1 ms inside one period and the 13.5 ms between two - and gives sixty
// periods a second to preview.
constexpr uint32_t kPikaDefaultFps = 60;

// The same, for callers that cannot see the constant: the cxx bridge reaches
// functions, not constexprs, so this is how engine_rust asks what to open one
// at.
inline uint32_t pikaDefaultFps() { return kPikaDefaultFps; }

// One buffer as the driver handed it over: the pixels, the timestamp the driver
// stamped them with, and what the driver said about them - its own number for
// the buffer, and whether it marked the pixels damaged.
//
// Buffers are handed over rather than the frame periods they belong to, and
// they are handed over in the order they arrived: putting them back together is
// arithmetic over timestamps, and it lives in engine_rust/src/pika.rs where it
// can be tested without a scanner in front of it. That arithmetic keeps the
// order rather than sorting each pair by brightness: the brightness of a buffer
// is not what says which exposure it is, and this class is the only place the
// device's own answer about each buffer can be had.

// One metadata record the device sent alongside its image buffers, as the
// engine needs it: when the driver stamped it, and the half-words of its
// payload.
//
// A record is 22 bytes: a u64 clock in nanoseconds followed by seven u16s, six
// of which are the 12-byte payload header the bulk-IN stream carries (see
// tools/pika_capture.py's metadata notes). The records are handed over verbatim
// and in arrival order rather than summarised, because the Pika sends a burst
// of them per image buffer - measured on the bench at 4 to 19 records a packet
// at unpredictable rates - so no record count is a frame counter.
//
// The V4L2 sequence of the metadata packet that carried the record is retained
// as well. Recorded captures show that sequence is equal to the image buffer's
// sequence, making it the strongest ownership key available live; the record
// clock remains available for validation and fallback analysis.
struct PikaMetadataRecord {
    uint32_t packetSequence;
    // The record's own clock, nanoseconds. It is the same clock as the
    // kernel's: a record reading 38512717588269 sits on a buffer whose kernel
    // timestamp reads 38512717587 us - the same instant to the microsecond.
    // Measured over the 399 records of one 24-buffer run, that clock runs
    // 0 to 3518 us (median 1499) after the kernel timestamp of the buffer the
    // records arrived with: the burst lands inside the buffer's own window,
    // not at its start.
    uint64_t clockNs;
    std::vector<uint16_t> fields;
};

// The records drained since the last read, in arrival order, handed to the
// bridge as one batch.
//
// This is a class with indexed accessors rather than a std::vector of the
// struct above because of who reads it. cxx carries primitives and opaque
// types across the boundary; it cannot carry a struct of ours by value, and it
// cannot make one shared, because a shared struct is defined in the generated
// header and this header is the one the bridge includes - the C++ side cannot
// include its own generated code. So the batch crosses as a pointer and its
// contents are reached one value at a time.
class PikaMetadataBatch {
public:
    explicit PikaMetadataBatch(std::vector<PikaMetadataRecord> records)
        : records_(std::move(records)) {}

    // How many records the batch holds. Every accessor below takes an index
    // below this: the reader asks for the size and iterates, so an index past
    // the end is a bug in that loop rather than a case to paper over here.
    std::size_t size() const { return records_.size(); }
    std::uint32_t packetSequence(std::size_t index) const {
        return records_[index].packetSequence;
    }
    std::uint64_t clockNs(std::size_t index) const {
        return records_[index].clockNs;
    }
    // The record's own half-words. Their count is the record's length over
    // seven of them, which is what the reader chunks by rather than assuming.
    std::size_t fieldCount(std::size_t index) const {
        return records_[index].fields.size();
    }
    std::uint16_t field(std::size_t index, std::size_t which) const {
        return records_[index].fields[which];
    }

private:
    std::vector<PikaMetadataRecord> records_;
};

class PikaSensor {
public:
    PikaSensor(std::unique_ptr<revoscan::usb::V4l2Capture> node, uint32_t fps);
    // With the depth node's metadata companion as well, when there is one. It
    // is opened and started before this is called, so a sensor that has it is
    // one whose records are already arriving.
    PikaSensor(std::unique_ptr<revoscan::usb::V4l2Capture> node,
               std::unique_ptr<revoscan::usb::V4l2Capture> metadata,
               uint32_t metadataRecordBytes,
               uint32_t fps);
    ~PikaSensor();

    PikaSensor(const PikaSensor&) = delete;
    PikaSensor& operator=(const PikaSensor&) = delete;

    // Waits up to timeoutMs for the next buffer, and takes it when it comes.
    // False when none arrived in time or the unit is gone; last_error() says
    // which, and connected() goes False when it is the latter.
    bool read(int32_t timeoutMs);

    const std::vector<uint8_t>& buffer() const { return buffer_; }
    uint64_t bufferTimestampUs() const { return bufferTimestampUs_; }
    // What the driver said about the buffer last read, as opposed to what can
    // be computed from its pixels. `bufferSequence` is the node's own count of
    // the buffers it delivered, so a jump in it is a buffer that never reached
    // this reader; `bufferError` is the driver saying the pixels are damaged,
    // which is the one thing no amount of arithmetic over them can work around.
    uint32_t bufferSequence() const { return bufferSequence_; }
    uint32_t bufferFlags() const { return bufferFlags_; }
    bool bufferError() const { return bufferError_; }
    // The gap that separates two buffers of one frame period from two buffers
    // of consecutive ones: half the negotiated frame period.
    uint64_t pairThresholdUs() const;

    // Whether the depth node has a metadata companion that opened, and how
    // many bytes a record of it is - 0 when there is no such stream to ask
    // for. The engine asks once after opening: a unit with no metadata stream
    // is paired by other means, not guessed at.
    bool supportsMetadata() const { return meta_ != nullptr; }
    uint32_t metadataRecordBytes() const { return metaRecordBytes_; }

    // How many records the metadata node has produced since the sensor opened,
    // taken or not. This is what tells a node that is there and silent from one
    // that was never opened: both leave exposure_slots answering None, and only
    // one of them is something the engine can do anything about.
    uint64_t metadataRecords() const { return metaRecords_; }

    // The metadata records read since the last call - arrival order, oldest
    // first. Empty between reads is normal: the device sends bursts of records
    // per image buffer on its own clock, so it is the whole run that has to be
    // considered, not one read against one buffer. Draining happens inside
    // read(), so these are the records that arrived around the buffers read.
    //
    // The batch is a pointer rather than a container because the bridge cannot
    // carry PikaMetadataRecord itself; see the class for why.
    std::unique_ptr<PikaMetadataBatch> takeMetadataBatch();
    // A transport problem seen while draining metadata. This is deliberately
    // separate from last_error(): a metadata failure must not be mistaken for
    // an image-read failure, and an old error must not be attributed to a later
    // packet after a successful drain.
    const std::string& metadataError() const { return metadataError_; }

    // Whether the vendor control the illumination properties live on answered
    // GET_LEN, and negotiated a transfer wide enough for a property write.
    // Cheap to call again: once it has answered, nothing is asked of the device.
    bool illuminationReady();
    // The transfer width that control negotiated, 0 until it has been asked.
    uint16_t xuTransferBytes() const { return xuBytes_; }

    // One int32 property over that control. A write the device refused - a
    // pattern mode it is holding against us, a control it will not answer -
    // comes back false with last_error() saying which; a read that the device
    // answered with no payload comes back nullopt rather than 0, because 0 is
    // a value a gate really holds.
    bool setProperty(uint32_t property, int32_t value);
    // One int32 property read back. The return is the three-way answer a number
    // cannot carry on its own: kReadValue with the value in `value`,
    // kReadNoValue when the device answered this property with no payload -
    // which is not the same as its holding 0, because 0 is a value a gate really
    // holds - and kReadFailed when the transport did not answer, which
    // last_error() says the reason for.
    int readProperty(uint32_t property, int32_t& value);

    uint32_t width() const { return kPikaWidth; }
    uint32_t height() const { return kPikaHeight; }
    uint32_t fps() const { return fps_; }
    bool connected() const;
    const std::string& backendName() const { return backendName_; }
    const std::string& lastError() const { return lastError_; }

private:
    // Sends one framed request and waits for the reply that answers it,
    // matched on both its request id and the opcode it carries.
    bool transceive(const std::vector<uint8_t>& request, std::vector<uint8_t>& reply);
    uint16_t nextRequestId();

    // Takes everything the metadata node has ready right now, without waiting
    // for more than what is already queued: the records arrive in bursts, and
    // a reader that waited on them would stall the image stream they belong to.
    void drainMetadata();

    std::unique_ptr<revoscan::usb::V4l2Capture> node_;
    // The depth node's metadata companion, when there is one. Its records are
    // what say which exposure an image buffer is - the one thing about a buffer
    // that cannot be computed from its pixels.
    std::unique_ptr<revoscan::usb::V4l2Capture> meta_;
    uint32_t metaRecordBytes_ = 0;
    uint64_t metaRecords_ = 0;
    // Records read and not yet handed to the engine.
    std::vector<PikaMetadataRecord> pendingMeta_;
    std::vector<uint8_t> buffer_;
    uint64_t bufferTimestampUs_ = 0;
    uint32_t bufferSequence_ = 0;
    uint32_t bufferFlags_ = 0;
    bool bufferError_ = false;
    uint32_t fps_;
    // The vendor control's negotiated transfer width; 0 until GET_LEN ran.
    uint16_t xuBytes_ = 0;
    // Requests are matched by id, so every one gets a new one. The device
    // leaves a failed request's reply in its out queue, and an id that repeats
    // would let that stale answer read as the answer to the new one.
    uint16_t requestId_ = 0;
    std::string backendName_;
    std::string lastError_;
    std::string metadataError_;
};

// Opens the Pika's depth node and starts it streaming, so that a sensor that
// opens is one that really delivers. Throws std::runtime_error saying why
// there is no Pika to read.
std::unique_ptr<PikaSensor> openPikaSensor(uint32_t fps = kPikaDefaultFps);

// Whether a Pika depth node is on the system, without opening it.
bool pikaPresent();

// The rate the colour camera is asked for. Its frames are for looking at the
// scene, not for measurement: the depth camera's stream is the one with a
// schedule, and 15 fps of MJPG 1280x960 (about 1-2 MB/s of compressed video)
// leaves the SuperSpeed link room for both. The node may settle on another
// rate, which fps() says.
constexpr uint32_t kPikaColorDefaultFps = 15;

// The same, for callers that cannot see the constant.
inline uint32_t pikaColorDefaultFps() { return kPikaColorDefaultFps; }

// The Pika's colour camera - the node the vendor calls "RG" - as one JPEG per
// frame, the bytes exactly as the node delivered them (validated as a JPEG:
// SOI and EOI markers, nothing more). It shares the rig with the depth node:
// both stream over the same SuperSpeed link, and this sensor is opened
// best-effort beside the depth one, never in its place - a unit whose colour
// node is held elsewhere still has its infrared stream. Decoding is the
// caller's business: the window shows the frames through Pillow, and the
// debug log writes the JPEG as it arrived.
class PikaColorSensor {
public:
    explicit PikaColorSensor(std::unique_ptr<revoscan::usb::V4l2Capture> node,
                             uint32_t fps);
    ~PikaColorSensor();

    PikaColorSensor(const PikaColorSensor&) = delete;
    PikaColorSensor& operator=(const PikaColorSensor&) = delete;

    // Waits up to timeoutMs for the next buffer, takes it if it is a JPEG,
    // and keeps it. False when none arrived in time or the unit is gone;
    // last_error() says which, and connected() goes False when it is the
    // latter.
    bool read(int32_t timeoutMs);

    // The newest buffer as the JPEG bytes the node delivered. Valid until the
    // next read().
    const std::vector<uint8_t>& buffer() const { return buffer_; }
    uint64_t bufferTimestampUs() const { return bufferTimestampUs_; }
    // The node's own count of the buffers it delivered: a jump in it is a
    // buffer that never reached this reader.
    uint32_t bufferSequence() const { return bufferSequence_; }

    uint32_t width() const { return kPikaWidth; }
    uint32_t height() const { return kPikaHeight; }
    uint32_t fps() const { return fps_; }
    bool connected() const;
    const std::string& backendName() const { return backendName_; }
    const std::string& lastError() const { return lastError_; }

private:
    std::unique_ptr<revoscan::usb::V4l2Capture> node_;
    std::vector<uint8_t> buffer_;  // the JPEG bytes, as delivered
    uint64_t bufferTimestampUs_ = 0;
    uint32_t bufferSequence_ = 0;
    uint32_t fps_;
    std::string backendName_;
    std::string lastError_;
};

// Opens the Pika's colour node and starts it streaming. Throws
// std::runtime_error saying why there is no colour camera to read - a caller
// that treats it as best-effort keeps the infrared stream either way.
std::unique_ptr<PikaColorSensor> openPikaColorSensor(uint32_t fps = kPikaColorDefaultFps);

// Whether a Pika colour node is on the system, without opening it.
bool pikaColorPresent();

} // namespace all3dscan::hw
