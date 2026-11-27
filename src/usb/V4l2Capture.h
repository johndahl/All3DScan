#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace revoscan::usb {

struct V4l2MetaPacket {
    std::vector<uint8_t> bytes;
    uint64_t timestampUs = 0;
    uint32_t sequence = 0;
};

struct V4l2Frame {
    std::vector<uint8_t> bytes;
    uint64_t timestampUs = 0;
    // The driver's own numbering of the buffers this node delivered. It is the
    // only identity the device asserts for itself: a jump in it is a buffer
    // that never reached the reader, whatever the timestamps look like, and
    // timestamps alone cannot see that hole.
    uint32_t sequence = 0;
    // The flags the driver came back with, and the one of them that matters on
    // its own: a buffer marked V4L2_BUF_FLAG_ERROR is the device saying these
    // pixels are damaged, which no arithmetic over them can undo.
    uint32_t flags = 0;
    bool error = false;
};

// Finds a V4L2 capture node belonging to the requested USB device and
// advertising the exact pixel format and frame size. Node numbers are never
// assumed because they vary with probe order.
std::optional<std::string> findV4l2CaptureNode(uint16_t vendorId,
                                               uint16_t productId,
                                               uint32_t pixelFormat,
                                               uint32_t width,
                                               uint32_t height);

// Like findV4l2CaptureNode, but only considers nodes whose sysfs `name`
// contains nameSubstring (case-sensitive), e.g. "RGB" vs "Depth".
std::optional<std::string> findV4l2CaptureNodeNamed(uint16_t vendorId,
                                                    uint16_t productId,
                                                    uint32_t pixelFormat,
                                                    uint32_t width,
                                                    uint32_t height,
                                                    const std::string& nameSubstring);

// Finds the metadata-only companion node for the requested USB device whose
// sysfs `name` contains nameSubstring. The Pika's De image node has one; its
// records carry the same payload-header state word seen on the bulk stream.
std::optional<std::string> findV4l2MetadataNodeNamed(uint16_t vendorId,
                                                     uint16_t productId,
                                                     const std::string& nameSubstring);

// When uvcvideo is bound to the POP4 depth interfaces but no /dev/video*
// nodes exist (common after XU detach/reattach), force an unbind+bind cycle
// so the streaming interface re-registers. Returns true if sysfs writes were
// attempted successfully.
bool rebindUvcvideoForUsbDevice(uint16_t vendorId, uint16_t productId);

// UVC extension-unit SET_CUR through uvcvideo (UVCIOC_CTRL_QUERY) on an
// open video node. Unlike a raw libusb control transfer it needs no driver
// detach, so it works while the node is streaming.
bool uvcExtensionSetCur(int fd, uint8_t unit, uint8_t selector, const uint8_t* data,
                        uint16_t size, std::string* error = nullptr);

// The read half of the same control. The Pika's vendor protocol is a
// request/response pair riding one extension-unit control: SET_CUR carries the
// request, and the device's answer is read back with GET_CUR on the same unit
// and selector. GET_CUR reads `data.size()` bytes into it, so the caller has to
// size the buffer first — which is what GET_LEN is for.
bool uvcExtensionGetCur(int fd, uint8_t unit, uint8_t selector,
                        std::vector<uint8_t>& data, std::string* error = nullptr);

// The transfer length the control negotiated, little-endian in the reply. A
// request narrower than it has to be padded up to it (the ioctl truncates
// anything wider), and a reply is only trustworthy at that width.
bool uvcExtensionGetLen(int fd, uint8_t unit, uint8_t selector, uint16_t& length,
                        std::string* error = nullptr);

class V4l2Capture {
public:
    V4l2Capture() = default;
    ~V4l2Capture();

    V4l2Capture(const V4l2Capture&) = delete;
    V4l2Capture& operator=(const V4l2Capture&) = delete;

    bool open(const std::string& path,
              uint32_t pixelFormat,
              uint32_t width,
              uint32_t height,
              uint32_t bufferCount = 4,
              uint32_t fps = 15);

    // Opens a UVC metadata-only companion node. The Pika's De image node has
    // such a node carrying the same payload-header records seen on the bulk
    // stream; reading it is what lets the engine route each image buffer by
    // the device's own source tag instead of guessing from pixel brightness.
    bool openMetadata(const std::string& path, uint32_t bufferCount = 4);
    // The size of one record of a metadata-only node, as the node itself
    // reported it - 0 before openMetadata, and 0 after it too when the node
    // streams a format that does not describe a record width. A UVC
    // payload-header stream is one of those: it gives a packet size and no
    // bytesperline. Reading a packet into records is the caller's job either
    // way, because only its clock can say which image buffer they belong to.
    uint32_t metadataRecordBytes() const { return recordBytes_; }
    void close();

    bool start();
    void stop();
    bool isOpen() const { return fd_ >= 0; }
    bool isStreaming() const { return streaming_; }
    // True once the node reported the device gone (poll hang-up or error, or
    // an ioctl with ENODEV): the scanner unplugged or re-enumerated, and this
    // descriptor will never deliver another frame. Cleared by close().
    bool deviceGone() const { return deviceGone_; }
    int fd() const { return fd_; }

    // Waits up to timeoutMs for a frame. With newest, takes the newest one the

    // driver has ready and gives the older ones back unread: a consumer slower

    // than the camera otherwise always gets the oldest of the queued buffers,

    // which runs as many frames behind as there are buffers.

    std::optional<V4l2Frame> readFrame(int timeoutMs, bool newest = false);
    // Waits up to timeoutMs for one packet from a metadata-only node. The Pika
    // sends many payload-header records per image buffer, so callers must not
    // assume one metadata packet equals one frame; they correlate by arrival
    // window and the records' own state words instead.
    std::optional<V4l2MetaPacket> readMetadata(int timeoutMs);
    const std::string& lastError() const { return lastError_; }

private:
    struct Buffer {
        void* address = nullptr;
        size_t length = 0;
    };

    void setError(const std::string& operation);

    int fd_ = -1;
    bool streaming_ = false;
    bool deviceGone_ = false;
    // What the node's buffers are queued as, for every call that names them:
    // a video node and a metadata-only node take the same ioctls at different
    // buffer types, and one reader has to know which it is holding. Kept as an
    // int so this header does not pull linux/videodev2.h into every translation
    // unit that includes it; V4L2_BUF_TYPE_* is what the value is.
    int bufferType_ = 0 /* V4L2_BUF_TYPE_VIDEO_CAPTURE */;
    // Bytes per record of a metadata-only node, from the node's own G_FMT.
    uint32_t recordBytes_ = 0;
    std::vector<Buffer> buffers_;
    std::string lastError_;
};

} // namespace revoscan::usb
