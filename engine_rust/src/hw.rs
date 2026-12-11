//! The C++ sensor layer (hw_cpp), bridged with cxx: the mock depth camera,
//! the Revopoint POP 4 and the Creality Pika.
//!
//! C++ owns each frame's buffers and reuses them on the next capture, so the
//! wrapper copies a frame into Rust `Vec`s before C++ can overwrite it. The
//! borrow checker enforces the order: the views of C++ memory borrow the
//! sensor, and capturing needs the sensor mutably.

use cxx::CxxVector;
use nalgebra::Point3;
use std::time::{Duration, Instant};

use crate::pika_metadata::{MetadataAssociator, MetadataRecord};

#[cxx::bridge(namespace = "all3dscan::hw")]
mod ffi {
    unsafe extern "C++" {
        include!("all3dscan/MockDepthSensor.h");

        type MockDepthSensor;

        #[cxx_name = "makeMockDepthSensor"]
        fn make_mock_depth_sensor(
            width: u32,
            height: u32,
            seed: u64,
        ) -> Result<UniquePtr<MockDepthSensor>>;

        fn capture(self: Pin<&mut MockDepthSensor>);
        fn points(self: &MockDepthSensor) -> &CxxVector<f32>;
        #[cxx_name = "depthMm"]
        fn depth_mm(self: &MockDepthSensor) -> &CxxVector<u16>;
        fn ir(self: &MockDepthSensor) -> &CxxVector<u8>;
        fn rgb(self: &MockDepthSensor) -> &CxxVector<u8>;
        fn width(self: &MockDepthSensor) -> u32;
        fn height(self: &MockDepthSensor) -> u32;
        fn fx(self: &MockDepthSensor) -> f64;
        fn fy(self: &MockDepthSensor) -> f64;
        fn cx(self: &MockDepthSensor) -> f64;
        fn cy(self: &MockDepthSensor) -> f64;
        #[cxx_name = "frameIndex"]
        fn frame_index(self: &MockDepthSensor) -> u64;
    }

    unsafe extern "C++" {
        include!("all3dscan/Pop4Sensor.h");

        type Pop4Sensor;

        #[cxx_name = "openPop4Sensor"]
        fn open_pop4_sensor() -> Result<UniquePtr<Pop4Sensor>>;
        #[cxx_name = "pop4Present"]
        fn pop4_present() -> bool;

        fn capture(self: Pin<&mut Pop4Sensor>, timeout_ms: i32) -> Result<bool>;
        fn points(self: &Pop4Sensor) -> &CxxVector<f32>;
        #[cxx_name = "depthMm"]
        fn depth_mm(self: &Pop4Sensor) -> &CxxVector<u16>;
        fn ir(self: &Pop4Sensor) -> &CxxVector<u8>;
        #[cxx_name = "depthRgb"]
        fn depth_rgb(self: &Pop4Sensor) -> &CxxVector<u8>;
        #[cxx_name = "colorImage"]
        fn color_image(self: &Pop4Sensor) -> &CxxVector<u8>;
        fn width(self: &Pop4Sensor) -> u32;
        fn height(self: &Pop4Sensor) -> u32;
        #[cxx_name = "colorWidth"]
        fn color_width(self: &Pop4Sensor) -> u32;
        #[cxx_name = "colorHeight"]
        fn color_height(self: &Pop4Sensor) -> u32;
        fn fx(self: &Pop4Sensor) -> f64;
        fn fy(self: &Pop4Sensor) -> f64;
        fn cx(self: &Pop4Sensor) -> f64;
        fn cy(self: &Pop4Sensor) -> f64;
        #[cxx_name = "frameIndex"]
        fn frame_index(self: &Pop4Sensor) -> u64;
        #[cxx_name = "validFraction"]
        fn valid_fraction(self: &Pop4Sensor) -> f32;
        fn connected(self: &Pop4Sensor) -> bool;

        #[cxx_name = "setLight"]
        fn set_light(self: Pin<&mut Pop4Sensor>, light: u8, on: bool) -> Result<bool>;
        #[cxx_name = "setLightLevel"]
        fn set_light_level(self: Pin<&mut Pop4Sensor>, light: u8, level: i32) -> Result<bool>;
        #[cxx_name = "lightOn"]
        fn light_on(self: &Pop4Sensor, light: u8) -> Result<bool>;
        #[cxx_name = "lightLevel"]
        fn light_level(self: &Pop4Sensor, light: u8) -> Result<i32>;
        #[cxx_name = "setExposure"]
        fn set_exposure(self: Pin<&mut Pop4Sensor>, microseconds: i32) -> bool;
        fn exposure(self: &Pop4Sensor) -> i32;
        #[cxx_name = "setScanMode"]
        fn set_scan_mode(self: Pin<&mut Pop4Sensor>, mode: u8) -> Result<bool>;
        #[cxx_name = "scanMode"]
        fn scan_mode(self: &Pop4Sensor) -> u8;
        #[cxx_name = "setDepthRange"]
        fn set_depth_range(self: Pin<&mut Pop4Sensor>, near_mm: f32, far_mm: f32);
        fn serial(self: &Pop4Sensor) -> &CxxString;
        #[cxx_name = "backendName"]
        fn backend_name(self: &Pop4Sensor) -> &CxxString;

        #[cxx_name = "hasColorCalibration"]
        fn has_color_calibration(self: &Pop4Sensor) -> bool;
        #[cxx_name = "colorLens"]
        fn color_lens(self: &Pop4Sensor) -> &CxxVector<f64>;
        #[cxx_name = "colorRotation"]
        fn color_rotation(self: &Pop4Sensor) -> &CxxVector<f64>;
        #[cxx_name = "colorTranslation"]
        fn color_translation(self: &Pop4Sensor) -> &CxxVector<f64>;
        #[cxx_name = "colorCalWidth"]
        fn color_cal_width(self: &Pop4Sensor) -> u32;
        #[cxx_name = "colorCalHeight"]
        fn color_cal_height(self: &Pop4Sensor) -> u32;
        #[cxx_name = "lastError"]
        fn last_error(self: &Pop4Sensor) -> &CxxString;
    }

    unsafe extern "C++" {
        include!("all3dscan/PikaSensor.h");

        /// The records drained since the last read, in arrival order. The
        /// bridge sees them through an opaque batch with indexed accessors:
        /// cxx carries primitives and opaque types, not a struct of ours,
        /// because a shared struct would have to be defined in the generated
        /// header and this header is the one the bridge includes.
        type PikaMetadataBatch;
        fn size(self: &PikaMetadataBatch) -> usize;
        #[cxx_name = "packetSequence"]
        fn packet_sequence(self: &PikaMetadataBatch, index: usize) -> u32;
        #[cxx_name = "clockNs"]
        fn clock_ns(self: &PikaMetadataBatch, index: usize) -> u64;
        #[cxx_name = "fieldCount"]
        fn field_count(self: &PikaMetadataBatch, index: usize) -> usize;
        fn field(self: &PikaMetadataBatch, index: usize, which: usize) -> u16;

        type PikaSensor;

        #[cxx_name = "openPikaSensor"]
        fn open_pika_sensor(fps: u32) -> Result<UniquePtr<PikaSensor>>;
        #[cxx_name = "pikaPresent"]
        fn pika_present() -> bool;
        /// The rate to ask for when no rate was chosen; 0 means the same thing
        /// to open_pika_sensor.
        #[cxx_name = "pikaDefaultFps"]
        fn pika_default_fps() -> u32;

        /// Waits up to timeout_ms for the depth camera's next buffer. False if
        /// none came, or the node went away; last_error() says which.
        fn read(self: Pin<&mut PikaSensor>, timeout_ms: i32) -> bool;
        /// The newest buffer's pixels, row-major, and the kernel's timestamp
        /// for them. Both valid until the next read().
        fn buffer(self: &PikaSensor) -> &CxxVector<u8>;
        #[cxx_name = "bufferTimestampUs"]
        fn buffer_timestamp_us(self: &PikaSensor) -> u64;
        /// What the driver said about that buffer rather than what can be
        /// computed from it: its own number for the buffer, the flags it came
        /// back with, and whether it marked the pixels damaged. A jump in the
        /// number is a buffer that never reached this reader, and a damaged
        /// buffer is the device saying so before any pixel is looked at.
        #[cxx_name = "bufferSequence"]
        fn buffer_sequence(self: &PikaSensor) -> u32;
        #[cxx_name = "bufferFlags"]
        fn buffer_flags(self: &PikaSensor) -> u32;
        #[cxx_name = "bufferError"]
        fn buffer_error(self: &PikaSensor) -> bool;
        /// Everything the metadata node has ready now, as one batch. These
        /// records arrive in bursts after the image transfer they describe —
        /// measured at 0 to 3.5 ms after that buffer's own kernel stamp — and
        /// packetSequence is the V4L2 packet number that identifies the image
        /// they belong to.
        #[cxx_name = "takeMetadataBatch"]
        fn take_metadata_batch(self: Pin<&mut PikaSensor>) -> UniquePtr<PikaMetadataBatch>;
        #[cxx_name = "metadataError"]
        fn metadata_error(self: &PikaSensor) -> &CxxString;
        /// Whether the depth node's metadata companion opened and is streaming.
        /// False means the device's own label for each buffer was never there to
        /// ask for, which is a different fault from a label that arrives late.
        #[cxx_name = "supportsMetadata"]
        fn metadata_streamed(self: &PikaSensor) -> bool;
        #[cxx_name = "metadataRecordBytes"]
        fn metadata_record_bytes(self: &PikaSensor) -> u32;
        #[cxx_name = "metadataRecords"]
        fn metadata_records(self: &PikaSensor) -> u64;
        fn width(self: &PikaSensor) -> u32;
        fn height(self: &PikaSensor) -> u32;
        /// The rate the camera agreed to run at, which the pairing threshold
        /// is taken from.
        fn fps(self: &PikaSensor) -> u32;
        fn connected(self: &PikaSensor) -> bool;
        /// Whether the vendor control the illumination properties live on is
        /// there, and negotiated a transfer wide enough to write one. Asking
        /// again costs nothing once it has answered.
        #[cxx_name = "illuminationReady"]
        fn illumination_ready(self: Pin<&mut PikaSensor>) -> bool;
        /// One int32 property over that control. False when the device refused
        /// it, which last_error() says the reason for.
        #[cxx_name = "setProperty"]
        fn set_property(self: Pin<&mut PikaSensor>, property: u32, value: i32) -> bool;
        /// The same read back. The return is the three-way answer the policy
        /// needs and cannot infer from a number: 1 put a value in `value`, 0 is
        /// the device answering without one — which is not the same as its
        /// holding 0, because 0 is a value a gate holds — and -1 is the
        /// transport failing, which last_error() says the reason for.
        #[cxx_name = "readProperty"]
        fn read_property(self: Pin<&mut PikaSensor>, property: u32, value: &mut i32) -> i32;
        #[cxx_name = "backendName"]
        fn backend_name(self: &PikaSensor) -> &CxxString;
        #[cxx_name = "lastError"]
        fn last_error(self: &PikaSensor) -> &CxxString;

        type PikaColorSensor;

        #[cxx_name = "openPikaColorSensor"]
        fn open_pika_color_sensor(fps: u32) -> Result<UniquePtr<PikaColorSensor>>;
        #[cxx_name = "pikaColorPresent"]
        fn pika_color_present() -> bool;
        /// The rate to ask for when no rate was chosen; 0 means the same thing
        /// to open_pika_color_sensor.
        #[cxx_name = "pikaColorDefaultFps"]
        fn pika_color_default_fps() -> u32;

        /// Waits up to timeout_ms for the colour camera's next buffer, and
        /// converts it to RGB24. False if none came, or the node went away;
        /// last_error() says which.
        fn read(self: Pin<&mut PikaColorSensor>, timeout_ms: i32) -> bool;
        /// The newest buffer's pixels, row-major RGB24, width() * height() * 3
        /// bytes. Valid until the next read().
        fn buffer(self: &PikaColorSensor) -> &CxxVector<u8>;
        /// The kernel's timestamp for that buffer, and the node's own count of
        /// the buffers it delivered.
        #[cxx_name = "bufferTimestampUs"]
        fn buffer_timestamp_us(self: &PikaColorSensor) -> u64;
        #[cxx_name = "bufferSequence"]
        fn buffer_sequence(self: &PikaColorSensor) -> u32;
        fn width(self: &PikaColorSensor) -> u32;
        fn height(self: &PikaColorSensor) -> u32;
        /// The rate the node agreed to run at, which is not always the one
        /// asked for.
        fn fps(self: &PikaColorSensor) -> u32;
        fn connected(self: &PikaColorSensor) -> bool;
        #[cxx_name = "backendName"]
        fn backend_name(self: &PikaColorSensor) -> &CxxString;
        #[cxx_name = "lastError"]
        fn last_error(self: &PikaColorSensor) -> &CxxString;
    }
}

/// The frame rate the Pika's colour camera is asked for when nothing was
/// chosen. The C++ side owns the number (kPikaColorDefaultFps); the bridge
/// cannot reach a constexpr, so it reaches the function that returns it.
pub fn pika_color_default_fps() -> u32 {
    ffi::pika_color_default_fps()
}

/// The frame rate the Pika's depth camera is asked for when nothing was
/// chosen. The C++ side owns the number (kPikaDefaultFps); the bridge cannot
/// reach a constexpr, so it reaches the function that returns it.
pub fn pika_default_fps() -> u32 {
    ffi::pika_default_fps()
}

// SAFETY: a MockDepthSensor is plain data (its frame buffers and random state)
// with no thread affinity, so it may move to whichever thread drives it. Calls
// still go through & and &mut, so they never overlap.
unsafe impl Send for ffi::MockDepthSensor {}

// SAFETY: a Pop4Sensor holds file descriptors (V4L2), a libusb handle and the
// decoder's CUDA buffers, none of which is tied to the thread that opened
// them. It is not thread-safe, but calls go through & and &mut, so they never
// overlap.
unsafe impl Send for ffi::Pop4Sensor {}

// SAFETY: a PikaSensor holds one V4L2 file descriptor and plain buffers, none
// of which is tied to the thread that opened the node. It is not thread-safe,
// but calls go through & and &mut, so they never overlap.
unsafe impl Send for ffi::PikaSensor {}

// SAFETY: a PikaColorSensor holds one V4L2 file descriptor and plain buffers,
// none of which is tied to the thread that opened the node. It is not
// thread-safe, but calls go through & and &mut, so they never overlap.
unsafe impl Send for ffi::PikaColorSensor {}

/// One frame, copied out of the sensor's C++ buffers. The images are
/// row-major, `width` x `height` pixels, but for the colour image, which is
/// `rgb_width` x `rgb_height`.
#[derive(Debug, Clone, PartialEq)]
pub struct Frame {
    /// The sensor's frame count after this capture.
    pub index: u64,
    pub width: u32,
    pub height: u32,
    /// Millimetres in the camera frame, one point per pixel that has depth.
    pub points: Vec<Point3<f32>>,
    /// Each point's colour, from where the colour camera sees it.
    pub colors: Vec<[u8; 3]>,
    /// Depth in millimetres; 0 where the pixel has none.
    pub depth_mm: Vec<u16>,
    /// Infrared intensity, one byte per pixel.
    pub ir: Vec<u8>,
    /// The colour camera's image, three bytes (R, G, B) per pixel.
    pub rgb: Vec<u8>,
    pub rgb_width: u32,
    pub rgb_height: u32,
}

/// Each point's colour: points come in pixel order, skipping pixels without
/// depth, and `pixel_rgb` holds a colour for every depth pixel.
fn point_colors(depth_mm: &[u16], pixel_rgb: &[u8]) -> Vec<[u8; 3]> {
    let (pixels, _) = pixel_rgb.as_chunks::<3>();
    depth_mm
        .iter()
        .zip(pixels)
        .filter(|&(&depth, _)| depth > 0)
        .map(|(_, &rgb)| rgb)
        .collect()
}

fn points_of(xyz: &CxxVector<f32>) -> Vec<Point3<f32>> {
    let (xyz, rest) = xyz.as_slice().as_chunks::<3>();
    debug_assert!(rest.is_empty(), "C++ point buffer is not x, y, z triples");
    xyz.iter().map(|&[x, y, z]| Point3::new(x, y, z)).collect()
}

/// Where the colour camera sits relative to the depth camera, and what lens
/// it has. The rotation and translation take a point in the depth camera's
/// own frame — which is the frame a scan's points are already in — into the
/// colour camera's.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ColorCalibration {
    pub fx: f64,
    pub fy: f64,
    pub cx: f64,
    pub cy: f64,
    /// k1, k2, p1, p2, k3.
    pub distortion: [f64; 5],
    /// 3x3, row-major.
    pub rotation: [f64; 9],
    /// Millimetres.
    pub translation: [f64; 3],
    pub width: u32,
    pub height: u32,
}

impl ColorCalibration {
    /// Where a point in the depth camera's frame lands in the colour
    /// image, in its own pixels. None when the point is behind the colour
    /// camera, where there is no image to land in.
    ///
    /// The lens bends light, so the straight-line projection is pushed out
    /// again by the same amount the factory measured — without that, the
    /// overlay drifts further from the object the nearer the edge it is.
    pub fn project(&self, point: [f64; 3]) -> Option<(f64, f64)> {
        let r = &self.rotation;
        let moved = [
            r[0] * point[0] + r[1] * point[1] + r[2] * point[2] + self.translation[0],
            r[3] * point[0] + r[4] * point[1] + r[5] * point[2] + self.translation[1],
            r[6] * point[0] + r[7] * point[1] + r[8] * point[2] + self.translation[2],
        ];
        if moved[2] <= 1.0 {
            return None; // behind the camera, or so close it is meaningless
        }
        let (x, y) = (moved[0] / moved[2], moved[1] / moved[2]);
        let [k1, k2, p1, p2, k3] = self.distortion;
        let r2 = x * x + y * y;
        let radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2;
        let bent_x = x * radial + 2.0 * p1 * x * y + p2 * (r2 + 2.0 * x * x);
        let bent_y = y * radial + p1 * (r2 + 2.0 * y * y) + 2.0 * p2 * x * y;
        Some((self.fx * bent_x + self.cx, self.fy * bent_y + self.cy))
    }
}

/// The mock depth camera from hw_cpp.
pub struct MockDepthSensor {
    inner: cxx::UniquePtr<ffi::MockDepthSensor>,
}

impl MockDepthSensor {
    /// Creates a `width` x `height` sensor. The same `seed` gives the same frames.
    pub fn new(width: u32, height: u32, seed: u64) -> Result<Self, cxx::Exception> {
        let inner = ffi::make_mock_depth_sensor(width, height, seed)?;
        Ok(Self { inner })
    }

    /// Captures one frame and copies it out of the C++ buffers.
    pub fn capture(&mut self) -> Frame {
        self.inner.pin_mut().capture();
        let sensor = &*self.inner;
        let depth_mm = sensor.depth_mm().as_slice();
        // The mock's colour camera shares the depth camera's viewpoint, so a
        // point's colour is the colour of its own pixel.
        Frame {
            index: sensor.frame_index(),
            width: sensor.width(),
            height: sensor.height(),
            points: points_of(sensor.points()),
            colors: point_colors(depth_mm, sensor.rgb().as_slice()),
            depth_mm: depth_mm.to_vec(),
            ir: sensor.ir().as_slice().to_vec(),
            rgb: sensor.rgb().as_slice().to_vec(),
            rgb_width: sensor.width(),
            rgb_height: sensor.height(),
        }
    }

    /// The pinhole the frames are projected through: fx, fy, cx, cy.
    pub fn intrinsics(&self) -> [f64; 4] {
        [
            self.inner.fx(),
            self.inner.fy(),
            self.inner.cx(),
            self.inner.cy(),
        ]
    }

    pub fn width(&self) -> u32 {
        self.inner.width()
    }

    pub fn height(&self) -> u32 {
        self.inner.height()
    }

    /// Number of frames captured so far.
    pub fn frame_index(&self) -> u64 {
        self.inner.frame_index()
    }
}

/// A built-in light of the POP 4.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Light {
    /// Draws the scan pattern.
    Projector = 0,
    /// Lights the scene for the colour camera.
    FillLight = 1,
}

/// How the POP 4 projects its pattern.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ScanMode {
    Infrared = 0,
    /// The visible blue laser; measured to give too little depth to scan with yet.
    BlueLaser = 1,
    /// A stronger infrared speckle.
    Speckle = 2,
}

/// The Revopoint POP 4 over USB, from hw_cpp.
pub struct Pop4Sensor {
    inner: cxx::UniquePtr<ffi::Pop4Sensor>,
}

impl Pop4Sensor {
    /// Connects to the scanner and starts it streaming; this takes a few
    /// seconds, longer if the scanner has to be reset first.
    pub fn open() -> Result<Self, cxx::Exception> {
        Ok(Self {
            inner: ffi::open_pop4_sensor()?,
        })
    }

    /// Whether a POP 4 is plugged in, without opening it.
    pub fn present() -> bool {
        ffi::pop4_present()
    }

    /// Waits up to `timeout_ms` for the next frame and copies it out of the
    /// C++ buffers. `Ok(None)` if no frame came; last_error() says why.
    pub fn capture(&mut self, timeout_ms: i32) -> Result<Option<Frame>, cxx::Exception> {
        if !self.inner.pin_mut().capture(timeout_ms)? {
            return Ok(None);
        }
        let sensor = &*self.inner;
        let depth_mm = sensor.depth_mm().as_slice();
        Ok(Some(Frame {
            index: sensor.frame_index(),
            width: sensor.width(),
            height: sensor.height(),
            points: points_of(sensor.points()),
            colors: point_colors(depth_mm, sensor.depth_rgb().as_slice()),
            depth_mm: depth_mm.to_vec(),
            ir: sensor.ir().as_slice().to_vec(),
            rgb: sensor.color_image().as_slice().to_vec(),
            rgb_width: sensor.color_width(),
            rgb_height: sensor.color_height(),
        }))
    }

    pub fn set_light(&mut self, light: Light, on: bool) -> Result<(), String> {
        let ok = self.inner.pin_mut().set_light(light as u8, on);
        self.check(ok)
    }

    pub fn set_light_level(&mut self, light: Light, level: i32) -> Result<(), String> {
        let ok = self.inner.pin_mut().set_light_level(light as u8, level);
        self.check(ok)
    }

    pub fn light_on(&self, light: Light) -> bool {
        self.inner.light_on(light as u8).unwrap_or(false)
    }

    pub fn light_level(&self, light: Light) -> i32 {
        self.inner.light_level(light as u8).unwrap_or(0)
    }

    pub fn set_exposure(&mut self, microseconds: i32) -> Result<(), String> {
        let ok = self.inner.pin_mut().set_exposure(microseconds);
        self.check(Ok(ok))
    }

    pub fn exposure(&self) -> i32 {
        self.inner.exposure()
    }

    /// Switches the scan mode. Going back to infrared reboots the scanner,
    /// which takes about 45 seconds.
    pub fn set_scan_mode(&mut self, mode: ScanMode) -> Result<(), String> {
        let ok = self.inner.pin_mut().set_scan_mode(mode as u8);
        self.check(ok)
    }

    pub fn scan_mode(&self) -> ScanMode {
        match self.inner.scan_mode() {
            1 => ScanMode::BlueLaser,
            2 => ScanMode::Speckle,
            _ => ScanMode::Infrared,
        }
    }

    /// The working distance, in millimetres, the depth decoder searches.
    pub fn set_depth_range(&mut self, near_mm: f32, far_mm: f32) {
        self.inner.pin_mut().set_depth_range(near_mm, far_mm);
    }

    /// The share of the newest frame's pixels that got depth.
    pub fn valid_fraction(&self) -> f32 {
        self.inner.valid_fraction()
    }

    /// Whether the scanner is still there. False once it has unplugged or
    /// re-enumerated, after which capture() never succeeds again.
    pub fn connected(&self) -> bool {
        self.inner.connected()
    }

    /// The depth camera's pinhole: fx, fy, cx, cy. All 0 before the first frame.
    pub fn intrinsics(&self) -> [f64; 4] {
        [
            self.inner.fx(),
            self.inner.fy(),
            self.inner.cx(),
            self.inner.cy(),
        ]
    }

    pub fn serial(&self) -> String {
        self.inner.serial().to_string_lossy().into_owned()
    }

    /// Where the colour camera is, relative to the depth camera, and what
    /// lens it has: everything needed to draw the scan over the colour
    /// view. None when the scanner's calibration files could not be read.
    pub fn color_calibration(&self) -> Option<ColorCalibration> {
        if !self.inner.has_color_calibration() {
            return None;
        }
        let lens = self.inner.color_lens().as_slice();
        let rotation = self.inner.color_rotation().as_slice();
        let translation = self.inner.color_translation().as_slice();
        if lens.len() != 9 || rotation.len() != 9 || translation.len() != 3 {
            return None;
        }
        Some(ColorCalibration {
            fx: lens[0],
            fy: lens[1],
            cx: lens[2],
            cy: lens[3],
            distortion: [lens[4], lens[5], lens[6], lens[7], lens[8]],
            rotation: rotation.try_into().ok()?,
            translation: translation.try_into().ok()?,
            width: self.inner.color_cal_width(),
            height: self.inner.color_cal_height(),
        })
    }

    pub fn backend_name(&self) -> String {
        self.inner.backend_name().to_string_lossy().into_owned()
    }

    /// Why the last call that failed did.
    pub fn last_error(&self) -> String {
        self.inner.last_error().to_string_lossy().into_owned()
    }

    fn check(&self, ok: Result<bool, cxx::Exception>) -> Result<(), String> {
        match ok {
            Ok(true) => Ok(()),
            Ok(false) => Err(self.last_error()),
            Err(error) => Err(error.what().to_owned()),
        }
    }
}

/// The Creality Pika over USB, from hw_cpp.
///
/// The C++ side reads the depth camera's buffers one at a time, with what the
/// driver said about each of them; putting them back together into frame periods
/// happens here, where that can be tested without a scanner (see [crate::pika]).
/// A frame is one period: its infrared image is the period's first buffer, and
/// [PikaSensor::difference] is its second minus its first — which is where the
/// projected pattern is, if the two buffers are two exposures at all. Which of
/// them is which is only said when the device itself said it for that period,
/// which is what [PikaSensor::exposure_slots] reports; otherwise neither is
/// named for a light state here. The Pika has no laser decoder yet, so its
/// frames carry no points or depth.
pub struct PikaSensor {
    inner: cxx::UniquePtr<ffi::PikaSensor>,
    pairer: crate::pika::Pairer,
    /// Matches metadata packets to the image buffers that produced them. The
    /// association is deliberately separate from pairing: a period may be
    /// correctly paired by timestamps while its identity remains unknown.
    metadata: MetadataAssociator,
    /// The projector's gates, and what they were before this engine asked for
    /// anything. See [PikaSensor::illuminate] and [PikaSensor::dark].
    illumination: crate::pika::Illuminator,
    width: u32,
    height: u32,
    fps: u32,
    frame_index: u64,
    /// The period the newest frame was made from, for difference().
    last: Option<crate::pika::Period>,
}

impl PikaSensor {
    /// Opens the Pika's depth node and starts it streaming at `fps`, which the
    /// camera may round to the rate it really runs at. Err says why there is
    /// no Pika to read.
    pub fn open(fps: u32) -> Result<Self, cxx::Exception> {
        let sensor = ffi::open_pika_sensor(fps)?;
        // The rate the node agreed to, not the one asked for: the pairing
        // threshold and the warm-up both come from the period the camera
        // really runs at.
        let (width, height, fps) = (sensor.width(), sensor.height(), sensor.fps());
        let window_us = if fps > 0 {
            1_000_000u64 / fps as u64 / 2
        } else {
            16_000
        };
        Ok(Self {
            width,
            height,
            fps,
            pairer: crate::pika::Pairer::new(width as usize, height as usize, fps),
            metadata: MetadataAssociator::new(window_us),
            illumination: crate::pika::Illuminator::default(),
            inner: sensor,
            frame_index: 0,
            last: None,
        })
    }

    /// Whether a Pika is plugged in, without opening it.
    pub fn present() -> bool {
        ffi::pika_present()
    }

    /// Waits up to `timeout_ms` for one exposure period to complete, reading
    /// buffers until it has both of them. `Ok(None)` if none came in time;
    /// [PikaSensor::last_error] says why, and [PikaSensor::connected] says
    /// whether the scanner is still there.
    pub fn capture(&mut self, timeout_ms: i32) -> Result<Option<Frame>, cxx::Exception> {
        let deadline = Instant::now() + Duration::from_millis(timeout_ms.max(0) as u64);
        loop {
            if let Some(period) = self.pairer.take() {
                // The projector takes ~0.2 s to settle once its gates are
                // written, and a period inside that ramp is the spin-up dip:
                // both of its buffers are dark, so it pairs, it looks like a
                // frame, and it says nothing was projected. The ramp is a span
                // of the stream's own time, not a count of periods — see
                // [crate::pika::Pairer::settled].
                if !self.pairer.settled(&period) {
                    continue;
                }
                self.frame_index += 1;
                let frame = Frame {
                    index: self.frame_index,
                    width: self.width,
                    height: self.height,
                    points: Vec::new(),
                    colors: Vec::new(),
                    depth_mm: vec![0; (self.width * self.height) as usize],
                    // The period's first buffer — the one the driver handed
                    // over first, not the brighter of the two. The device's own
                    // label for it is [PikaSensor::exposure_slots], and it is
                    // only an answer when that says so.
                    ir: period.first.bytes.clone(),
                    rgb: Vec::new(),
                    rgb_width: 0,
                    rgb_height: 0,
                };
                self.last = Some(period);
                return Ok(Some(frame));
            }

            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Ok(None);
            }
            let ms = left.as_millis().min(i32::MAX as u128) as i32;
            if self.inner.pin_mut().read(ms) {
                let sequence = self.inner.buffer_sequence();
                let timestamp_us = self.inner.buffer_timestamp_us();
                self.metadata.push_image(sequence, timestamp_us);
                let batch = self.inner.pin_mut().take_metadata_batch();
                let records = (0..batch.size())
                    .map(|index| MetadataRecord {
                        packet_sequence: batch.packet_sequence(index),
                        clock_ns: batch.clock_ns(index),
                        fields: (0..batch.field_count(index))
                            .map(|which| batch.field(index, which))
                            .collect(),
                    })
                    .collect::<Vec<_>>();
                drop(batch);
                self.metadata.push_records(records);
                // Every tracked buffer's tag is re-read, not just this
                // buffer's: the device's burst for a buffer lands 0-3.5 ms
                // after that buffer's own stamp, so the records that answer
                // for a buffer are still arriving while the period it belongs
                // to is being collected. Reading once at the drain after the
                // dequeue would leave the late half of that burst unused.
                for (tagged, slot) in self.metadata.tags() {
                    self.pairer.set_exposure_slot(tagged, slot);
                }
                self.pairer.push(
                    self.inner.buffer().as_slice(),
                    crate::pika::BufferInfo {
                        timestamp_us,
                        sequence,
                        error: self.inner.buffer_error(),
                    },
                );
            } else if !self.inner.connected() {
                // The node is gone; waiting longer would only spin here.
                return Ok(None);
            }
        }
    }

    /// The newest period's second buffer minus its first, as signed values so a
    /// pixel darker in the second one still counts. Empty before the first
    /// frame.
    pub fn difference(&self) -> Vec<i16> {
        self.last
            .as_ref()
            .map(crate::pika::difference)
            .unwrap_or_default()
    }

    /// The newest period's second buffer: the one the driver handed over after
    /// the one capture() returned. Empty before the first frame.
    ///
    /// It is not called the unlit or ambient buffer: [PikaSensor::exposure_slots]
    /// is what says which of the two is which, and only when the device said so
    /// for that period. What the two buffers of a Pika period are — two exposures
    /// of one scene, two views, two patterns, one scene twice — is what the
    /// difference's sign is for, and naming them before that is known is what
    /// makes a decoder read the wrong half of the pair.
    pub fn second(&self) -> Vec<u8> {
        self.last
            .as_ref()
            .map(|period| period.second.bytes.clone())
            .unwrap_or_default()
    }

    /// The device's exposure tags for the newest period, in arrival order.
    /// 0 is ambient and 1 is pattern-lit; None means its metadata was missing,
    /// late, or self-contradictory. A tag is accepted only when its V4L2 packet
    /// sequence identifies this exact image buffer and its clock lies inside the
    /// association window.
    pub fn exposure_slots(&self) -> Option<[u16; 2]> {
        self.last.as_ref().and_then(|period| period.exposure_slots)
    }

    /// Whether [PikaSensor::exposure_slots] came from matching metadata packets.
    /// False means one or both buffers had no safe packet-identified tag, so the
    /// period's identity is unknown rather than merely unvalidated.
    pub fn exposure_slots_validated(&self) -> bool {
        self.last
            .as_ref()
            .is_some_and(|period| period.exposure_slots.is_some())
    }

    /// What the metadata node last said against itself — empty when it has
    /// been reading cleanly. This is the difference between "the device tagged
    /// this buffer ambiguously" and "there is no metadata to tag it with": a
    /// run with unknown exposure identity and an error here is a run whose
    /// metadata node is not answering, which is worth saying out loud rather
    /// than reporting as an unlabelled stream.
    pub fn metadata_error(&self) -> String {
        self.inner.metadata_error().to_string_lossy().into_owned()
    }

    /// The window metadata records are associated by: half the negotiated
    /// frame period, floored at what the device's own burst delay measures at.
    pub fn metadata_window_us(&self) -> u64 {
        self.metadata.window_us()
    }

    /// Whether the depth node's metadata companion opened and is streaming.
    ///
    /// This is the difference between the device having nothing to say about a
    /// buffer and the engine never having asked: both leave [exposure_slots]
    /// answering None, and only one of them is a fault in this program. The
    /// Pika's metadata node is a UVC payload-header stream that reports a packet
    /// size and no record width, and a node opened for it that insisted on one
    /// was refused — which looked, from here, exactly like a device that labels
    /// nothing.
    pub fn metadata_streamed(&self) -> bool {
        self.inner.metadata_streamed()
    }

    /// What the metadata node says one record is, in bytes; 0 when it streams a
    /// format that does not describe a record width, which is what a UVC
    /// payload-header stream does.
    pub fn metadata_record_bytes(&self) -> u32 {
        self.inner.metadata_record_bytes()
    }

    /// How many metadata records the node has produced since this sensor opened.
    /// Non-zero with [exposure_slots] still None means the records arrived and
    /// did not survive association; zero with [metadata_streamed] true means the
    /// node is open and silent.
    pub fn metadata_records(&self) -> u64 {
        self.inner.metadata_records()
    }

    /// How far apart the newest period's two buffers were, in microseconds.
    /// The measured gap inside a period is ~3.1 ms at every rate; much more
    /// than the pairing threshold says the two buffers were not really one
    /// period, which is what levels_alternate() is there to catch.
    pub fn gap_us(&self) -> u64 {
        self.last.as_ref().map(|period| period.gap_us).unwrap_or(0)
    }

    /// Whether the newest period's two buffers really sit at different
    /// exposure levels: false means the two of it are not distinguishable at
    /// all, so difference() is noise and the frame should be dropped. Says
    /// nothing about which of the two is which — see [PikaSensor::second].
    pub fn levels_alternate(&self) -> bool {
        self.last
            .as_ref()
            .is_some_and(|period| period.levels_differ)
    }

    /// The buffers the driver's own numbering says are missing from the newest
    /// period, between the two that were paired. Non-zero means the two buffers
    /// of the frame being looked at are not neighbours in the stream, however
    /// close their timestamps are — a case the timestamps cannot report.
    pub fn missing_buffers(&self) -> u64 {
        self.last
            .as_ref()
            .map(|period| period.missing_between() as u64)
            .unwrap_or(0)
    }

    /// Buffers the camera sent that could not be paired — one of a period
    /// missing — since opening.
    pub fn dropped_buffers(&self) -> u64 {
        self.pairer.dropped()
    }

    /// Buffers refused because the driver said they were damaged, counted apart
    /// from [PikaSensor::dropped_buffers]: this one is the device reporting a
    /// fault, the other is this reader failing to keep up.
    pub fn errored_buffers(&self) -> u64 {
        self.pairer.errored()
    }

    /// Buffers the driver's numbering says were delivered and never arrived,
    /// across the whole run. A stream can look even by timestamp and still have
    /// holes in it; this is the only way to see them.
    pub fn sequence_gaps(&self) -> u64 {
        self.pairer.sequence_gaps()
    }

    /// The flags the driver stamped the newest buffer it handed over with, raw.
    /// The pairing reads one bit out of them — damaged pixels, which is what
    /// [PikaSensor::errored_buffers] counts — and this is the whole of what the
    /// driver said, for when that count moves and which bit it was matters.
    /// V4L2_BUF_FLAG_ERROR is 0x4; the timestamp bits say how to read the
    /// timestamps the pairing splits periods on.
    pub fn last_buffer_flags(&self) -> u32 {
        self.inner.buffer_flags()
    }

    /// The camera's width and height, and the rate it agreed to run at.
    pub fn width(&self) -> u32 {
        self.width
    }

    pub fn height(&self) -> u32 {
        self.height
    }

    pub fn fps(&self) -> u32 {
        self.fps
    }

    /// The gap the pairer currently uses to separate one frame period from the
    /// next. Worth reading when [PikaSensor::dropped_buffers] grows: buffers
    /// arriving further apart than this are what costs a period.
    pub fn pair_threshold_us(&self) -> u64 {
        self.pairer.threshold_us()
    }

    pub fn frame_index(&self) -> u64 {
        self.frame_index
    }

    /// Whether the depth node is still there. False once the scanner has
    /// unplugged, after which capture() never gives another frame.
    pub fn connected(&self) -> bool {
        !self.inner.is_null() && self.inner.connected()
    }

    pub fn backend_name(&self) -> String {
        self.inner.backend_name().to_string_lossy().into_owned()
    }

    /// Why the last call that failed did.
    pub fn last_error(&self) -> String {
        self.inner.last_error().to_string_lossy().into_owned()
    }

    /// Drives the projector with a named preset — see [crate::pika::PRESETS],
    /// where "speckle-lit" is the combination measured on this unit to produce
    /// the alternation in level the depth camera's two buffers per period show.
    ///
    /// Ok says every gate took the value it was told. A refused modifier is not
    /// an error, because the unit's own work mode pins some of them; what
    /// decides whether a scan has anything projected into it is whether a gate
    /// is on, which [PikaSensor::lit] answers from what the unit read back.
    ///
    /// The projector's settling window starts again either way, so the periods
    /// after a change are the ramp rather than a run of frames that look like
    /// nothing was projected.
    pub fn illuminate(&mut self, preset: &str) -> Result<(), String> {
        let Some(values) = crate::pika::preset_values(preset) else {
            return Err(format!(
                "unknown illumination preset {preset:?}; the engine knows {}",
                crate::pika::preset_names().join(", ")
            ));
        };
        if !self.inner.pin_mut().illumination_ready() {
            return Err(self.inner.last_error().to_string_lossy().into_owned());
        }
        let outcome = self
            .illumination
            .apply(&mut VendorControl(&mut self.inner), values);
        self.pairer.restart_settling();
        self.metadata.clear();
        outcome
    }

    /// Puts the emitters out: the gates to 0 first, then the modifiers and the
    /// exposure back to what they were found at. [Drop] does this on the way
    /// down, so a scanner this engine lit does not stay lit after it lets go.
    pub fn dark(&mut self) -> Result<(), String> {
        if !self.illumination.touched() {
            return Ok(());
        }
        let outcome = self.illumination.dark(&mut VendorControl(&mut self.inner));
        self.pairer.restart_settling();
        self.metadata.clear();
        outcome
    }

    /// Asks the unit to integrate at `value` — the infrared exposure, which the
    /// device reports as 10..3000 in steps of 10 and holds at
    /// [crate::pika::EXPOSURE_DEFAULT] until something asks otherwise.
    ///
    /// This belongs with the emitters because the two are one decision: the
    /// alternation in level the Pika's two buffers per period show is only
    /// visible if the dimmer of them still has something to integrate, and the
    /// exposure the alternation was measured at on the bench is not the default.
    /// The engine does not second-guess the device's range — a value it will not
    /// take shows up in [PikaSensor::unrestored_illumination] as what it holds
    /// instead. [PikaSensor::dark] puts the exposure back with the light.
    pub fn set_exposure(&mut self, value: i32) -> Result<(), String> {
        if !self.inner.pin_mut().illumination_ready() {
            return Err(self.inner.last_error().to_string_lossy().into_owned());
        }
        let outcome = self
            .illumination
            .set_exposure(&mut VendorControl(&mut self.inner), value);
        self.pairer.restart_settling();
        self.metadata.clear();
        outcome
    }

    /// Whether a gate reads non-zero: the projector is emitting light.
    pub fn lit(&self) -> bool {
        self.illumination.lit()
    }

    /// Which gates those are, so a light left on can be named rather than
    /// counted.
    pub fn lit_gates(&self) -> Vec<u32> {
        self.illumination.lit_gates()
    }

    /// What the illumination properties read as, as (property, value).
    pub fn illumination(&self) -> Vec<(u32, i32)> {
        self.illumination.read_back().to_vec()
    }

    /// Reads every illumination property off the unit and writes none of them,
    /// returning what it holds as (property, value).
    ///
    /// This is the question "what did the last program leave behind?" — [Drop]
    /// darks what this engine asked for, but a scanner left shining by something
    /// that died has never been read by this sensor, so [PikaSensor::lit] has
    /// nothing to answer with until something is. After this, `lit` and
    /// `lit_gates` speak for the device rather than for this session.
    pub fn probe_illumination(&mut self) -> Result<Vec<(u32, i32)>, String> {
        if !self.inner.pin_mut().illumination_ready() {
            return Err(self.inner.last_error().to_string_lossy().into_owned());
        }
        self.illumination
            .survey(&mut VendorControl(&mut self.inner));
        Ok(self.illumination.read_back().to_vec())
    }

    /// Properties the device left somewhere other than they were asked to be,
    /// as (property, value it holds, value wanted). A gate in that list is
    /// light; a modifier is the unit holding its own mode.
    pub fn unrestored(&self) -> Vec<(u32, i32, i32)> {
        self.illumination
            .unrestored()
            .iter()
            .map(|left| (left.property, left.held, left.wanted))
            .collect()
    }

    /// Writes the device refused, with the reason it gave.
    pub fn illumination_refusals(&self) -> Vec<(u32, String)> {
        self.illumination.refusals().to_vec()
    }
}

/// The vendor control as [crate::pika::Properties]: the bridge calls, with the
/// C++ error text as the reason a write did not land.
struct VendorControl<'a>(&'a mut cxx::UniquePtr<ffi::PikaSensor>);

/// What the C++ readProperty came back as — the same three numbers as
/// kReadValue/kReadNoValue/kReadFailed in all3dscan/PikaSensor.h, which the
/// bridge cannot carry as constants.
const PROPERTY_READ: i32 = 1;
const PROPERTY_ANSWERED_NOTHING: i32 = 0;

impl crate::pika::Properties for VendorControl<'_> {
    fn get_property(&mut self, property: u32) -> Result<Option<i32>, String> {
        let mut value = 0;
        match self.0.pin_mut().read_property(property, &mut value) {
            PROPERTY_READ => Ok(Some(value)),
            // The device answered this property with no payload. Not a 0, and
            // not a failure: the policy leaves such a property out of the
            // read-back rather than restoring a value it never read.
            PROPERTY_ANSWERED_NOTHING => Ok(None),
            _ => Err(self.0.last_error().to_string_lossy().into_owned()),
        }
    }

    fn set_property(&mut self, property: u32, value: i32) -> Result<(), String> {
        if self.0.pin_mut().set_property(property, value) {
            return Ok(());
        }
        Err(self.0.last_error().to_string_lossy().into_owned())
    }
}

impl Drop for PikaSensor {
    fn drop(&mut self) {
        // The emitters go out before the node closes. A scanner left shining
        // hands the next run a lit baseline and calls it ambient, which is the
        // failure the bench tools guard hardest against. The C++ destructor
        // stops and closes the node after this runs, so the vendor control is
        // still open to write to.
        let _ = self.dark();
    }
}

/// The Creality Pika's colour camera (the "RG" node) over V4L2: MJPG frames
/// handed over exactly as the node delivered them (validated as JPEG in
/// hw_cpp). Measured 2026-12-09: the node enumerates YUYV but only MJPG
/// streams, so decoding is the caller's business. It shares the rig's
/// SuperSpeed link with the depth node, so callers open it best-effort beside
/// the depth sensor and treat its absence as "no colour", never as a fault.
pub struct PikaColorSensor {
    inner: cxx::UniquePtr<ffi::PikaColorSensor>,
    width: u32,
    height: u32,
    fps: u32,
    frame_index: u64,
}

impl PikaColorSensor {
    /// Opens the Pika's colour node and starts it streaming at `fps`, which
    /// the camera may round to the rate it really runs at. Err says why there
    /// is no colour camera to read.
    pub fn open(fps: u32) -> Result<Self, cxx::Exception> {
        let sensor = ffi::open_pika_color_sensor(fps)?;
        let (width, height, fps) = (sensor.width(), sensor.height(), sensor.fps());
        Ok(Self {
            inner: sensor,
            width,
            height,
            fps,
            frame_index: 0,
        })
    }

    /// Whether a Pika colour node is on the system, without opening it.
    pub fn present() -> bool {
        ffi::pika_color_present()
    }

    /// Waits up to `timeout_ms` for one colour buffer and copies its JPEG
    /// bytes out. `Ok(None)` if none came in time; [PikaColorSensor::last_error]
    /// says why, and [PikaColorSensor::connected] says whether the scanner is
    /// still there.
    pub fn capture(&mut self, timeout_ms: i32) -> Result<Option<Vec<u8>>, cxx::Exception> {
        if !self.inner.pin_mut().read(timeout_ms) {
            return Ok(None);
        }
        let rgb = self.inner.buffer().as_slice();
        self.frame_index += 1;
        Ok(Some(rgb.to_vec()))
    }

    pub fn width(&self) -> u32 {
        self.width
    }

    pub fn height(&self) -> u32 {
        self.height
    }

    /// The rate the node agreed to run at, which is not always the one asked
    /// for.
    pub fn fps(&self) -> u32 {
        self.fps
    }

    /// The sensor's frame count since it opened.
    pub fn frame_index(&self) -> u64 {
        self.frame_index
    }

    /// Whether the colour node is still there. False once the scanner has
    /// unplugged, after which capture() never gives another frame.
    pub fn connected(&self) -> bool {
        self.inner.connected()
    }

    pub fn backend_name(&self) -> String {
        self.inner.backend_name().to_string_lossy().into_owned()
    }

    /// Why the last call that failed did, such as a capture that returned None.
    pub fn last_error(&self) -> String {
        self.inner.last_error().to_string_lossy().into_owned()
    }
}

#[cfg(test)]
mod tests {

    /// The POP 4's own colour calibration, as read off the scanner
    /// (serial D26545575B6S00E1B, 2026-10-30) from /data/camparam.
    fn real_color_calibration() -> ColorCalibration {
        ColorCalibration {
            fx: 1557.55,
            fy: 1557.55,
            cx: 633.89,
            cy: 518.03,
            distortion: [0.12374, -0.60751, -0.0003, -0.00024, 1.091],
            rotation: [
                0.99517, -0.00260, -0.09809, //
                0.00234, 0.99999, -0.00274, //
                0.09810, 0.00249, 0.99517,
            ],
            translation: [-24.033, 0.027, -2.404],
            width: 1280,
            height: 1024,
        }
    }

    #[test]
    fn a_point_on_the_depth_axis_lands_near_the_middle_of_the_colour_image() {
        let cal = real_color_calibration();
        // Straight ahead at 400 mm. The colour camera sits 24 mm to the
        // side and turned about 5.6 degrees, so it does not land exactly
        // in the middle — but it must land well inside the image.
        let (u, v) = cal.project([0.0, 0.0, 400.0]).unwrap();
        assert!(
            (0.0..1280.0).contains(&u) && (0.0..1024.0).contains(&v),
            "({u}, {v}) is off the colour image"
        );
        // The two cameras are nearly level, so the row should be close to
        // the middle; the column is pulled aside by the baseline.
        assert!((v - 518.0).abs() < 60.0, "row {v} is not near the middle");
    }

    #[test]
    fn a_point_further_away_lands_nearer_the_middle() {
        // The two cameras are side by side, so the parallax between them
        // shrinks with distance: a far point is nearly straight ahead for
        // both, a near one is well off to the side.
        let cal = real_color_calibration();
        let near = cal.project([0.0, 0.0, 250.0]).unwrap();
        let far = cal.project([0.0, 0.0, 2000.0]).unwrap();
        assert!(
            (far.0 - cal.cx).abs() < (near.0 - cal.cx).abs(),
            "far {far:?} should sit nearer the middle than near {near:?}"
        );
    }

    #[test]
    fn moving_right_in_the_scan_moves_right_in_the_colour_image() {
        let cal = real_color_calibration();
        let left = cal.project([-40.0, 0.0, 400.0]).unwrap();
        let middle = cal.project([0.0, 0.0, 400.0]).unwrap();
        let right = cal.project([40.0, 0.0, 400.0]).unwrap();
        assert!(
            left.0 < middle.0 && middle.0 < right.0,
            "{left:?} {middle:?} {right:?} are not in order"
        );
        let up = cal.project([0.0, -40.0, 400.0]).unwrap();
        let down = cal.project([0.0, 40.0, 400.0]).unwrap();
        assert!(up.1 < down.1, "down should be further down the image");
    }

    #[test]
    fn a_point_behind_the_colour_camera_has_nowhere_to_land() {
        let cal = real_color_calibration();
        assert!(cal.project([0.0, 0.0, -500.0]).is_none());
        assert!(cal.project([0.0, 0.0, 0.0]).is_none());
    }

    #[test]
    fn the_lens_bending_is_applied_and_grows_towards_the_edge() {
        let cal = real_color_calibration();
        let straight = ColorCalibration {
            distortion: [0.0; 5],
            ..cal
        };
        // In the middle the bending is nothing; out at the edge it matters.
        let middle_bent = cal.project([0.0, 0.0, 400.0]).unwrap();
        let middle_straight = straight.project([0.0, 0.0, 400.0]).unwrap();
        let middle_gap =
            (middle_bent.0 - middle_straight.0).hypot(middle_bent.1 - middle_straight.1);
        let edge_bent = cal.project([110.0, 90.0, 400.0]).unwrap();
        let edge_straight = straight.project([110.0, 90.0, 400.0]).unwrap();
        let edge_gap = (edge_bent.0 - edge_straight.0).hypot(edge_bent.1 - edge_straight.1);
        assert!(
            edge_gap > middle_gap + 1.0,
            "bending should grow towards the edge: {middle_gap} then {edge_gap}"
        );
    }
    use super::*;

    #[test]
    fn capture_copies_out_one_point_per_returned_pixel() {
        let mut sensor = MockDepthSensor::new(64, 48, 7).unwrap();
        let frame = sensor.capture();

        // About 2% of pixels drop out; every other pixel gives one point.
        let pixels = 64 * 48;
        let points = &frame.points;
        assert!(
            points.len() <= pixels && points.len() > pixels * 9 / 10,
            "{} points",
            points.len()
        );
        assert_eq!((frame.index, sensor.frame_index()), (1, 1));

        // Depths run from the front of the ball (330 mm) to the wall (600 mm),
        // give or take the 0.5 mm noise.
        let (near, far) = points.iter().fold((f32::MAX, f32::MIN), |(lo, hi), p| {
            (lo.min(p.z), hi.max(p.z))
        });
        assert!((near - 330.0).abs() < 3.0, "nearest depth {near}");
        assert!((far - 600.0).abs() < 3.0, "farthest depth {far}");
    }

    #[test]
    fn images_cover_the_frame_and_agree_with_the_points() {
        let frame = MockDepthSensor::new(64, 48, 7).unwrap().capture();
        let pixels = 64 * 48;
        assert_eq!((frame.width, frame.height), (64, 48));
        assert_eq!(frame.depth_mm.len(), pixels);
        assert_eq!(frame.ir.len(), pixels);
        assert_eq!(frame.rgb.len(), pixels * 3);
        assert_eq!((frame.rgb_width, frame.rgb_height), (64, 48));

        // A pixel has depth exactly when it produced a point, and each point
        // carries its pixel's colour.
        let with_depth: Vec<usize> = (0..pixels).filter(|&i| frame.depth_mm[i] > 0).collect();
        assert_eq!(with_depth.len(), frame.points.len());
        assert_eq!(frame.colors.len(), frame.points.len());
        for (k, &i) in with_depth.iter().enumerate().step_by(97) {
            assert_eq!(
                frame.colors[k],
                [frame.rgb[3 * i], frame.rgb[3 * i + 1], frame.rgb[3 * i + 2]]
            );
        }

        // The orange ball fills the middle of the colour image; the grey wall
        // shows in the corner.
        let colour = |u: usize, v: usize| {
            let i = 3 * (v * 64 + u);
            (frame.rgb[i], frame.rgb[i + 1], frame.rgb[i + 2])
        };
        let (r, g, b) = colour(32, 24);
        assert!(r > g && g > b, "centre {:?}", (r, g, b));
        let (r, g, b) = colour(0, 0);
        assert!(
            r.abs_diff(b) < 30 && r.abs_diff(g) < 30,
            "corner {:?}",
            (r, g, b)
        );
    }

    #[test]
    fn same_seed_gives_the_same_frames() {
        let mut a = MockDepthSensor::new(32, 24, 42).unwrap();
        let mut b = MockDepthSensor::new(32, 24, 42).unwrap();
        for _ in 0..3 {
            assert_eq!(a.capture(), b.capture());
        }
    }

    #[test]
    fn invalid_size_comes_back_as_an_error() {
        let err = MockDepthSensor::new(0, 48, 1)
            .err()
            .expect("a zero-width sensor should be rejected");
        assert!(err.what().contains("width and height"), "{}", err.what());
    }

    /// Needs a POP 4 on USB: `cargo test --release -- --ignored pop4`.
    #[test]
    #[ignore = "needs a POP 4 plugged in"]
    fn pop4_streams_frames_whose_parts_agree() {
        assert!(Pop4Sensor::present(), "no POP 4 on USB");
        let mut sensor = Pop4Sensor::open().unwrap_or_else(|e| panic!("{}", e.what()));
        assert!(
            sensor.backend_name().contains("POP4"),
            "{}",
            sensor.backend_name()
        );
        assert!(!sensor.serial().is_empty());
        let frames: Vec<Frame> = (0..10)
            .filter_map(|_| sensor.capture(2000).unwrap())
            .collect();
        println!(
            "{} of 10 frames; {}; serial {}; last frame {} points, {:.1}% valid, colour {}x{}",
            frames.len(),
            sensor.backend_name(),
            sensor.serial(),
            frames.last().map_or(0, |f| f.points.len()),
            100.0 * sensor.valid_fraction(),
            frames.last().map_or(0, |f| f.rgb_width),
            frames.last().map_or(0, |f| f.rgb_height),
        );
        assert!(frames.len() >= 5, "only {} of 10 frames came", frames.len());
        for frame in &frames {
            let pixels = (frame.width * frame.height) as usize;
            assert_eq!(frame.depth_mm.len(), pixels);
            assert_eq!(frame.ir.len(), pixels);
            assert_eq!(frame.colors.len(), frame.points.len());
            assert_eq!(
                frame.depth_mm.iter().filter(|&&d| d > 0).count(),
                frame.points.len()
            );
            assert_eq!(
                frame.rgb.len(),
                (frame.rgb_width * frame.rgb_height * 3) as usize
            );
            assert!(
                frame
                    .points
                    .iter()
                    .all(|p| p.z > 0.0 && p.coords.iter().all(|c| c.is_finite()))
            );
        }
        assert!(frames.windows(2).all(|w| w[1].index > w[0].index));
    }

    #[test]
    fn sensor_can_be_driven_from_another_thread() {
        let mut sensor = MockDepthSensor::new(16, 12, 3).unwrap();
        let captured = std::thread::spawn(move || sensor.capture().points.len());
        assert!(captured.join().unwrap() > 0);
    }

    /// Compiles only if `T` may be moved to another thread, which is what the
    /// GUI's capture worker needs the sensor wrappers to be.
    fn assert_send<T: Send>() {}

    #[test]
    fn a_pika_can_be_handed_to_the_thread_that_reads_it() {
        assert_send::<PikaSensor>();
    }

    #[test]
    fn the_pika_default_rate_is_one_the_pairing_can_work_with() {
        // The threshold the pairing splits on has to sit between the ~3.1 ms
        // inside a period and the ~5.2 ms between periods, which at 120 fps is
        // the tightest the camera is set to run at. A default outside that
        // would pair every buffer wrong, and nothing downstream would say so.
        let fps = pika_default_fps();
        assert!(fps > 0 && fps <= 120, "unusable default: {fps} fps");
        let pairer = crate::pika::Pairer::new(4, 4, fps);
        assert_eq!(pairer.threshold_us(), 1_000_000 / fps as u64 / 2);
        assert!(pairer.threshold_us() > 3_100, "splits inside a period");
        // The projector's ramp is a span of the stream's time, so it has to be
        // at least one period long for any period to be skipped at this rate.
        assert!(crate::pika::PROJECTOR_SETTLE_US >= 1_000_000 / fps as u64);
    }

    #[test]
    fn a_pika_that_is_not_there_says_why_rather_than_panicking() {
        if PikaSensor::present() {
            // Plugged in, so opening it belongs to the hardware test rather
            // than to a machine that may be someone else's bench.
            return;
        }
        let Err(error) = PikaSensor::open(0) else {
            panic!("a Pika opened on a machine that says there is none");
        };
        assert!(!error.what().is_empty(), "an open failure must say why");
    }
}
