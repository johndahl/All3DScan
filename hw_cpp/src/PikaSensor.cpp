#include "all3dscan/PikaSensor.h"

#include <linux/videodev2.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <algorithm>
#include <sstream>
#include <stdexcept>
#include <utility>  // std::exchange, for handing the pending records over

#include "usb/V4l2Capture.h"

namespace all3dscan::hw {
namespace {

// The depth node's name in sysfs is "Creality Pika De"; "De" is what the
// vendor's own tools match on, and it is what separates that node from the
// colour camera's "RG" ones.
constexpr const char* kDepthNodeName = "De";

// The colour node's name in sysfs is "Creality Pika RG"; "RG" is what the
// vendor's own tools match on, and it separates that node from the depth
// camera's "De" ones.
constexpr const char* kColorNodeName = "RG";

// One YUYV 4:2:2 macro-pair (Y0 Cb Y1 Cr) to two RGB24 pixels was the first
// plan for this node, and the bench refused it (measured with v4l2-ctl,
// 2026-12-09): the RG node enumerates YUYV 4:2:2 and MJPG at 1280x960, but
// YUYV streaming dies at VIDIOC_DQBUF with EINVAL at every rate tried (15,
// 30 and 60 fps) and at 640x480 too, while MJPG delivers frames at the same
// rates. The enumerated format is a promise the firmware does not keep; what
// it actually streams is MJPG, so PikaColorSensor reads MJPG and hands the
// JPEG bytes over untouched. Decoding is the caller's business: the window
// shows it through Pillow, and the debug log writes the JPEG as it arrived -
// evidence of a scene, not input to a replay, so nothing needs to decode it
// twice.

// Enough buffers for the driver to keep filling while the reader is busy
// pairing, few enough that a reader which falls behind is not reading images
// from a quarter of a second ago.
constexpr uint32_t kBufferCount = 4;

// A metadata record on the Pika's metadata node: measured on a live unit, the
// packets came back 220, 242, 286 and 418 bytes - 10, 11, 13 and 19 records -
// and consecutive packets differed at a stride of exactly 22 bytes.
constexpr size_t kMetadataRecordBytes = 22;

// How many metadata packets one drain takes at most. A burst is a few to about
// a dozen records (well under four packets' worth), and the guard is there so a
// node that never runs dry cannot hold read() open indefinitely.
constexpr int kMetadataDrainPackets = 8;

// The rate the node settled on, which is not necessarily the one asked for:
// S_PARM is advisory, and the pairing threshold is taken from the period the
// camera really runs at. Falls back to what was asked for when it will not say.
uint32_t negotiatedFps(const revoscan::usb::V4l2Capture& node, uint32_t asked) {
    v4l2_streamparm parm{};
    parm.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    if (ioctl(node.fd(), VIDIOC_G_PARM, &parm) < 0) {
        return asked;
    }
    // The period is numerator/denominator seconds, so a driver reporting
    // 1000/60000 means 60 fps.
    const uint32_t numerator = parm.parm.capture.timeperframe.numerator;
    const uint32_t denominator = parm.parm.capture.timeperframe.denominator;
    if (numerator == 0 || denominator == 0) {
        return asked;
    }
    const uint32_t rate = denominator / numerator;
    return rate > 0 ? rate : asked;
}

// The vendor framing, as tools/probe_pika_protocol.py worked it out against the
// device: an 8-byte request header, and a reply with a 10-byte header of its
// own. Everything in both is little-endian.
constexpr uint16_t kRequestMagic = 0x4d47;   // 'MG'
constexpr uint16_t kResponseMagic = 0x4252;  // 'BR'
constexpr uint16_t kOpcodeGetProperty = 1;
constexpr uint16_t kOpcodeSetProperty = 2;
// The device answers this when it is still busy with what it was asked to do -
// most often a property written while its stream is being torn down. It is a
// "not yet" rather than a "no", so the write is tried again rather than believed.
constexpr uint16_t kErrorDeviceBusy = 0x0003;
constexpr size_t kRequestHeaderBytes = 8;
constexpr size_t kReplyHeaderBytes = 10;
// A GET_PROPERTY reply carries five int32s. A shorter declared payload is the
// device saying nothing, and the rest of the buffer is padding.
constexpr uint16_t kPropertyReplyBytes = 20;
// The reference project waits 10 ms between the SET_CUR that carries a request
// and the GET_CUR that reads its answer; reading sooner returns nothing.
constexpr useconds_t kRequestToReplyDelayUs = 10 * 1000;
// A SET the device answers DEVICE_BUSY to is asked again: the vendor control is
// a queue, and a write can arrive while it is still working on the one before
// it. The wait grows between tries rather than repeating, and the last attempt's
// busy answer is returned as the answer rather than swallowed, so the caller
// reports what the unit said.
//
// Measured 2026-11-24, so that patience is not sold as a cure: waiting does not
// talk a determined refusal out of this unit. Gate 152 refused 152=1 on six
// tries spread over 1.5 s while modifier 192 held 6, and took the same write
// without refusing under 192=4. That is a mode that will not have a gate, not a
// queue that needed longer, and three tries is the transient's budget.
constexpr useconds_t kBusyRetryDelayUs = 100 * 1000;
constexpr int kTransceiveAttempts = 3;
// A transfer that failed after the request reached the device leaves that
// request's reply sitting in the device's out queue, and the next GET_CUR reads
// *that* instead of its own answer - which shows up as a property reporting
// some other property's value, not as an error. Draining until the ids line up
// is what makes a read after a failed write trustworthy.
constexpr int kDrainReplies = 8;

uint16_t le16(const uint8_t* at) {
    return static_cast<uint16_t>(at[0] | (at[1] << 8));
}

uint32_t le32(const uint8_t* at) {
    return static_cast<uint32_t>(at[0]) | (static_cast<uint32_t>(at[1]) << 8) |
           (static_cast<uint32_t>(at[2]) << 16) | (static_cast<uint32_t>(at[3]) << 24);
}

void putLe16(std::vector<uint8_t>& out, uint16_t value) {
    out.push_back(static_cast<uint8_t>(value & 0xff));
    out.push_back(static_cast<uint8_t>(value >> 8));
}

void putLe32(std::vector<uint8_t>& out, uint32_t value) {
    for (int shift = 0; shift < 32; shift += 8) {
        out.push_back(static_cast<uint8_t>((value >> shift) & 0xff));
    }
}

// The reply's error code as the SDK names it, with the number beside it: a
// refusal that only says "refused" is what sends the next person back to
// probing the device from the beginning.
std::string describeError(uint16_t error) {
    const char* name = "UNKNOWN";
    switch (error) {
        case 0x0000: name = "OK"; break;
        case 0x0001: name = "INVALID_REQUEST"; break;
        case 0x0002: name = "UNSUPPORTED"; break;
        case 0x0003: name = "DEVICE_BUSY"; break;
        case 0x0004: name = "FORBIDDEN"; break;
        case 0x0005: name = "ERROR_COMMAND"; break;
        case 0x0006: name = "NOT_FOUND"; break;
        case 0x8000: name = "REPETITIVE"; break;
    }
    std::ostringstream text;
    text << name << " (0x" << std::hex << error << ")";
    return text.str();
}

} // namespace

PikaSensor::PikaSensor(std::unique_ptr<revoscan::usb::V4l2Capture> node, uint32_t fps)
    : node_(std::move(node)), fps_(fps), backendName_("V4L2") {}

PikaSensor::PikaSensor(std::unique_ptr<revoscan::usb::V4l2Capture> node,
                       std::unique_ptr<revoscan::usb::V4l2Capture> metadata,
                       uint32_t metadataRecordBytes, uint32_t fps)
    : node_(std::move(node)),
      meta_(std::move(metadata)),
      metaRecordBytes_(metadataRecordBytes),
      fps_(fps),
      backendName_("V4L2") {}

PikaSensor::~PikaSensor() {
    if (node_) {
        node_->stop();
        node_->close();
    }
    if (meta_) {
        meta_->stop();
        meta_->close();
    }
}

bool PikaSensor::read(int32_t timeoutMs) {
    if (!node_) {
        lastError_ = "the Pika is closed";
        return false;
    }
    if (node_->deviceGone()) {
        lastError_ = node_->lastError().empty() ? "the Pika is no longer connected"
                                                : node_->lastError();
        return false;
    }
    if (!node_->isStreaming() && !node_->start()) {
        lastError_ = node_->lastError().empty() ? "could not start the stream"
                                                : node_->lastError();
        return false;
    }
    // Oldest first, deliberately: the two buffers of one exposure period have
    // to be read in the order the camera sent them, and jumping ahead to the
    // newest would leave a period with only half of it.
    auto frame = node_->readFrame(timeoutMs);
    if (!frame) {
        lastError_ = node_->lastError().empty() ? "no buffer within the timeout"
                                                : node_->lastError();
        return false;
    }
    buffer_ = std::move(frame->bytes);
    bufferTimestampUs_ = frame->timestampUs;
    bufferSequence_ = frame->sequence;
    bufferFlags_ = frame->flags;
    bufferError_ = frame->error;
    drainMetadata();
    return true;
}

void PikaSensor::drainMetadata() {
    metadataError_.clear();
    if (!meta_ || !meta_->isStreaming()) {
        return;
    }
    // Non-blocking and bounded, in that order: the records come in bursts of a
    // few to about a dozen spanning 2-4 ms, so everything ready now is what
    // arrived around the buffer just read, and waiting for more would hold the
    // image stream behind a queue that has no schedule of its own.
    for (int guard = 0; guard < kMetadataDrainPackets; ++guard) {
        auto packet = meta_->readMetadata(0);
        if (!packet) {
            if (!meta_->lastError().empty() &&
                meta_->lastError() != "V4L2 metadata timeout") {
                metadataError_ = meta_->lastError();
            }
            return;
        }
        // A record is 22 bytes: a u64 clock in nanoseconds, then seven u16s.
        // The stride comes from the node when it reports one; the Pika's
        // metadata node is a UVC payload-header stream and reports none, so the
        // measured 22 is the fallback — packets of 308, 330, 352 and 418 bytes
        // over one run, every one a whole number of them.
        //
        // The trailing fragment of a short packet is dropped rather than
        // padded - half a record says nothing, and inventing one from it would
        // put a made-up tag where the device said nothing at all.
        const size_t recordBytes = metaRecordBytes_ > 0
                                       ? static_cast<size_t>(metaRecordBytes_)
                                       : kMetadataRecordBytes;
        for (size_t offset = 0; offset + recordBytes <= packet->bytes.size(); offset += recordBytes) {
            const uint8_t* record = packet->bytes.data() + offset;
            PikaMetadataRecord parsed;
            parsed.packetSequence = packet->sequence;
            parsed.clockNs = 0;
            for (size_t byte = 0; byte < 8; ++byte) {
                parsed.clockNs |= static_cast<uint64_t>(record[byte]) << (8 * byte);
            }
            parsed.fields.reserve(7);
            for (size_t field = 0; field < 7; ++field) {
                const size_t at = 8 + field * 2;
                parsed.fields.push_back(static_cast<uint16_t>(record[at]) |
                                        static_cast<uint16_t>(record[at + 1]) << 8);
            }
            pendingMeta_.push_back(std::move(parsed));
            ++metaRecords_;
        }
    }
}

std::unique_ptr<PikaMetadataBatch> PikaSensor::takeMetadataBatch() {
    drainMetadata();
    return std::make_unique<PikaMetadataBatch>(std::exchange(pendingMeta_, {}));
}

uint64_t PikaSensor::pairThresholdUs() const {
    return fps_ > 0 ? 1000000ULL / fps_ / 2ULL : 0;
}

bool PikaSensor::connected() const {
    return node_ && node_->isOpen() && !node_->deviceGone();
}

uint16_t PikaSensor::nextRequestId() {
    requestId_ = static_cast<uint16_t>(requestId_ + 1);
    return requestId_;
}

bool PikaSensor::illuminationReady() {
    if (!node_ || !node_->isOpen()) {
        lastError_ = "the Pika is closed";
        return false;
    }
    if (xuBytes_ != 0) {
        return true;  // already negotiated; nothing to ask the device again
    }
    std::string error;
    uint16_t length = 0;
    if (!revoscan::usb::uvcExtensionGetLen(node_->fd(), kPikaXuUnit, kPikaXuSelector,
                                           length, &error)) {
        lastError_ = error;
        return false;
    }
    // The widest request sent here is the 8-byte header plus an 8-byte property
    // payload. A control that negotiated less cannot carry one, and the ioctl
    // would truncate the frame inside the payload without saying so.
    if (length < kRequestHeaderBytes + 8) {
        lastError_ = "the Pika's vendor control negotiated " + std::to_string(length) +
                     " bytes, too narrow for a property write";
        return false;
    }
    xuBytes_ = length;
    return true;
}

bool PikaSensor::transceive(const std::vector<uint8_t>& request, std::vector<uint8_t>& reply) {
    reply.clear();
    if (!illuminationReady()) {
        return false;
    }
    if (request.size() < kRequestHeaderBytes || request.size() > xuBytes_) {
        lastError_ = "a " + std::to_string(request.size()) + "-byte request does not fit the " +
                     std::to_string(xuBytes_) + "-byte vendor control";
        return false;
    }
    const uint16_t wantId = le16(request.data() + 6);
    const uint16_t wantOpcode = le16(request.data() + 4);
    std::string error;
    for (int attempt = 0; attempt < kTransceiveAttempts; ++attempt) {
        // Padded up to the negotiated width: the control is read at that width,
        // and a frame the device cannot see whole is worse than one it can.
        std::vector<uint8_t> out(xuBytes_, 0);
        std::copy(request.begin(), request.end(), out.begin());
        if (!revoscan::usb::uvcExtensionSetCur(node_->fd(), kPikaXuUnit, kPikaXuSelector,
                                               out.data(), xuBytes_, &error)) {
            lastError_ = error;
            return false;
        }
        usleep(kRequestToReplyDelayUs);
        for (int drain = 0; drain < kDrainReplies; ++drain) {
            std::vector<uint8_t> in(xuBytes_, 0);
            if (!revoscan::usb::uvcExtensionGetCur(node_->fd(), kPikaXuUnit, kPikaXuSelector,
                                                   in, &error)) {
                lastError_ = error;
                return false;
            }
            if (in.size() < kReplyHeaderBytes || le16(in.data()) != kResponseMagic) {
                continue;
            }
            // The id alone is not enough. The SDK rejects a reply whose opcode
            // does not match the request it answers, and every reply measured
            // on this unit echoes the opcode it answers: an answer to something
            // else is not this request's answer, whatever its id looks like.
            if (le16(in.data() + 6) != wantId || le16(in.data() + 4) != wantOpcode) {
                continue;
            }
            if (le16(in.data() + 8) == kErrorDeviceBusy && attempt + 1 < kTransceiveAttempts) {
                // Backing off, not just waiting: the device is busy with the
                // write before this one, and asking again at the same rate is
                // how a queue gets kept busy.
                usleep(kBusyRetryDelayUs * static_cast<unsigned>(attempt + 1));
                break;  // the device did not take the value; send the request again
            }
            reply = std::move(in);
            return true;
        }
    }
    lastError_ = "the Pika never answered the request";
    return false;
}

bool PikaSensor::setProperty(uint32_t property, int32_t value) {
    std::vector<uint8_t> request;
    request.reserve(kRequestHeaderBytes + 8);
    putLe16(request, kRequestMagic);
    putLe16(request, 4);  // propertyId + value = 8 bytes = 4 half-words
    putLe16(request, kOpcodeSetProperty);
    putLe16(request, nextRequestId());
    putLe32(request, property);
    putLe32(request, static_cast<uint32_t>(value));
    std::vector<uint8_t> reply;
    if (!transceive(request, reply)) {
        return false;
    }
    const uint16_t error = le16(reply.data() + 8);
    if (error != 0) {
        lastError_ = "property " + std::to_string(property) + " was refused: " +
                     describeError(error);
        return false;
    }
    return true;
}

int PikaSensor::readProperty(uint32_t property, int32_t& value) {
    std::vector<uint8_t> request;
    request.reserve(kRequestHeaderBytes + 4);
    putLe16(request, kRequestMagic);
    putLe16(request, 2);  // propertyId = 4 bytes = 2 half-words
    putLe16(request, kOpcodeGetProperty);
    putLe16(request, nextRequestId());
    putLe32(request, property);
    std::vector<uint8_t> reply;
    if (!transceive(request, reply)) {
        return kReadFailed;  // transceive() said why
    }
    const uint16_t error = le16(reply.data() + 8);
    if (error != 0) {
        lastError_ = "property " + std::to_string(property) + " was not read: " +
                     describeError(error);
        return kReadFailed;
    }
    // sizeInHalfWords counts what the device put after its own header, the error
    // code included, so the answer is that many bytes minus 2. The buffer is
    // always the full negotiated width, so its length says nothing about how
    // much of it is the answer - only the declared length does.
    const uint16_t halfWords = le16(reply.data() + 2);
    const uint16_t declared = halfWords >= 1 ? static_cast<uint16_t>(halfWords * 2 - 2) : 0;
    if (declared < kPropertyReplyBytes) {
        // The device answered, and answered this property with nothing in it.
        // That is not a property reading 0 - 0 is a value a gate really holds -
        // and it is not a transport that failed either, so last_error_ is left
        // as it was: a caller that asks why afterwards is told about a call
        // that really did fail, and this one did not.
        return kReadNoValue;
    }
    value = static_cast<int32_t>(le32(reply.data() + kReplyHeaderBytes));
    return kReadValue;
}

std::unique_ptr<PikaSensor> openPikaSensor(uint32_t fps) {
    const uint32_t asked = fps > 0 ? fps : kPikaDefaultFps;
    const auto path = revoscan::usb::findV4l2CaptureNodeNamed(
        kPikaVendorId, kPikaProductId, V4L2_PIX_FMT_GREY, kPikaWidth, kPikaHeight,
        kDepthNodeName);
    if (!path) {
        throw std::runtime_error(
            "no Creality Pika depth camera (2bc5:0c0b) offering 1280x960 greyscale: "
            "it is unplugged, or another program has it open");
    }
    auto node = std::make_unique<revoscan::usb::V4l2Capture>();
    if (!node->open(*path, V4L2_PIX_FMT_GREY, kPikaWidth, kPikaHeight, kBufferCount, asked)) {
        throw std::runtime_error("could not open " + *path + ": " + node->lastError());
    }
    // Opening one that cannot deliver is worse than opening one that can: the
    // stream is started here so that a sensor which opens is one that streams.
    const uint32_t rate = negotiatedFps(*node, asked);
    if (!node->start()) {
        throw std::runtime_error("could not start " + *path + ": " + node->lastError());
    }

    // The depth node's metadata companion, opened best-effort. A unit whose
    // metadata node another program holds, or which offers none, still streams
    // images and is paired by other means; but what it costs when the node is
    // there and left unopened is the one fact about each buffer no arithmetic
    // over its pixels can give - which exposure it is. So it is tried every
    // time, and whether it came up is something the engine can ask rather than
    // guess at.
    std::unique_ptr<revoscan::usb::V4l2Capture> metadata;
    uint32_t recordBytes = 0;
    const auto metaPath =
        revoscan::usb::findV4l2MetadataNodeNamed(kPikaVendorId, kPikaProductId, kDepthNodeName);
    if (metaPath) {
        auto candidate = std::make_unique<revoscan::usb::V4l2Capture>();
        if (candidate->openMetadata(*metaPath, kBufferCount) && candidate->start()) {
            recordBytes = candidate->metadataRecordBytes();
            metadata = std::move(candidate);
        }
    }
    return std::make_unique<PikaSensor>(std::move(node), std::move(metadata), recordBytes, rate);
}

bool pikaPresent() {
    return revoscan::usb::findV4l2CaptureNodeNamed(kPikaVendorId, kPikaProductId,
                                                   V4L2_PIX_FMT_GREY, kPikaWidth,
                                                   kPikaHeight, kDepthNodeName)
        .has_value();
}

PikaColorSensor::PikaColorSensor(std::unique_ptr<revoscan::usb::V4l2Capture> node,
                                 uint32_t fps)
    : node_(std::move(node)), fps_(fps), backendName_("V4L2") {}

PikaColorSensor::~PikaColorSensor() {
    if (node_) {
        node_->stop();
        node_->close();
    }
}

bool PikaColorSensor::read(int32_t timeoutMs) {
    if (!node_) {
        lastError_ = "the Pika colour sensor is closed";
        return false;
    }
    if (node_->deviceGone()) {
        lastError_ = node_->lastError().empty() ? "the Pika is no longer connected"
                                                : node_->lastError();
        return false;
    }
    if (!node_->isStreaming() && !node_->start()) {
        lastError_ = node_->lastError().empty() ? "could not start the stream"
                                                : node_->lastError();
        return false;
    }
    auto frame = node_->readFrame(timeoutMs);
    if (!frame) {
        lastError_ = node_->lastError().empty() ? "no buffer within the timeout"
                                                : node_->lastError();
        return false;
    }
    // The node streams MJPG (see the note above the YUYV history). A buffer
    // that is not a JPEG is the device saying something other than what it
    // enumerated, and passing it on would hand the caller a decode error far
    // from its cause: say so here instead.
    const auto& bytes = frame->bytes;
    if (bytes.size() < 4 || bytes[0] != 0xFF || bytes[1] != 0xD8 ||
        bytes[bytes.size() - 2] != 0xFF || bytes[bytes.size() - 1] != 0xD9) {
        lastError_ = "the colour node sent " + std::to_string(bytes.size()) +
                     " bytes that are not a JPEG";
        return false;
    }
    buffer_ = bytes;
    bufferTimestampUs_ = frame->timestampUs;
    bufferSequence_ = frame->sequence;
    return true;
}

bool PikaColorSensor::connected() const {
    return node_ && node_->isOpen() && !node_->deviceGone();
}

std::unique_ptr<PikaColorSensor> openPikaColorSensor(uint32_t fps) {
    const uint32_t asked = fps > 0 ? fps : kPikaColorDefaultFps;
    // MJPG, not the YUYV the node also enumerates: measured 2026-12-09, YUYV
    // streaming dies at VIDIOC_DQBUF with EINVAL at every rate and resolution
    // tried, and only MJPG delivers frames. See the note in the .cpp.
    const auto path = revoscan::usb::findV4l2CaptureNodeNamed(
        kPikaVendorId, kPikaProductId, V4L2_PIX_FMT_MJPEG, kPikaWidth, kPikaHeight,
        kColorNodeName);
    if (!path) {
        throw std::runtime_error(
            "no Creality Pika colour camera (2bc5:0c0b) offering 1280x960 "
            "MJPG: it is unplugged, or another program has it open");
    }
    auto node = std::make_unique<revoscan::usb::V4l2Capture>();
    if (!node->open(*path, V4L2_PIX_FMT_MJPEG, kPikaWidth, kPikaHeight, kBufferCount,
                    asked)) {
        throw std::runtime_error("could not open " + *path + ": " + node->lastError());
    }
    const uint32_t rate = negotiatedFps(*node, asked);
    if (!node->start()) {
        throw std::runtime_error("could not start " + *path + ": " + node->lastError());
    }
    return std::make_unique<PikaColorSensor>(std::move(node), rate);
}

bool pikaColorPresent() {
    return revoscan::usb::findV4l2CaptureNodeNamed(kPikaVendorId, kPikaProductId,
                                                   V4L2_PIX_FMT_MJPEG, kPikaWidth,
                                                   kPikaHeight, kColorNodeName)
        .has_value();
}

} // namespace all3dscan::hw
