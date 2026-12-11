use pyo3::prelude::*;

pub mod compute;
pub mod fitting;
pub mod fusion;
pub mod hw;
pub mod interchange;
pub mod mesh;
pub mod pika;
pub mod pika_calibration;
pub mod pika_line_stereo;
pub mod pika_lines;
pub mod pika_metadata;
pub mod pika_reconstruct;
pub mod pika_replay;
pub mod pika_stereo;
pub mod pika_summary;
pub mod pika_tracer;

pub mod processing;

/// All3DScan's processing engine, imported by the PyQt6 GUI.
///
/// Calls that capture, process or fit a cloud release the GIL while they
/// work, so a worker thread can run them while the GUI thread carries on.
#[pymodule]
mod all3dscan_engine {
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::sync::{Mutex, PoisonError};

    use rayon::prelude::*;

    use nalgebra::{Point3, Vector3};
    use numpy::{
        AllowTypeChange, PyArray1, PyArray2, PyArray3, PyArrayLike1, PyArrayLike2, PyArrayMethods,
        PyUntypedArrayMethods,
    };
    use pyo3::exceptions::{PyOSError, PyValueError};
    use pyo3::prelude::*;
    use pyo3::types::{PyBytes, PyDict, PyList};

    use crate::processing::ProcessingError;
    use crate::{
        compute, fitting, fusion, hw, interchange, mesh, pika_lines, pika_tracer, processing,
    };

    type Projected<'py> = (Bound<'py, PyArray2<f32>>, Bound<'py, PyArray1<bool>>);

    /// The mock depth camera from hw_cpp.
    ///
    /// capture() returns an (N, 3) float32 array of x, y, z in millimetres in
    /// the camera frame (x right, y down, z forward); capture_frame() also
    /// returns the depth, infrared and colour images. The same seed gives the
    /// same frames.
    #[pyclass(frozen)]
    struct MockDepthSensor {
        // Two threads that capture at once take turns instead of racing.
        sensor: Mutex<hw::MockDepthSensor>,
        // Kept outside the lock, so reading them never waits on a capture.
        width: u32,
        height: u32,
        frame_index: AtomicU64,
    }

    /// One captured frame: its point cloud and the images it was made from.
    #[pyclass(frozen)]
    struct Frame {
        /// (N, 3) float32 points in millimetres, camera frame.
        #[pyo3(get)]
        points: Py<PyArray2<f32>>,
        /// (N, 3) uint8 colour of each point.
        #[pyo3(get)]
        colors: Py<PyArray2<u8>>,
        /// (N, 3) float32 unit normal of each point, facing the camera.
        #[pyo3(get)]
        normals: Py<PyArray2<f32>>,
        /// (height, width) uint16 depth in millimetres; 0 where there is none.
        #[pyo3(get)]
        depth_mm: Py<PyArray2<u16>>,
        /// (height, width) uint8 infrared image.
        #[pyo3(get)]
        ir: Py<PyArray2<u8>>,
        /// (height, width, 3) uint8 image from the colour camera, whose size
        /// may differ from the depth's (it is empty until the POP 4's colour
        /// camera has sent one).
        #[pyo3(get)]
        rgb: Py<PyArray3<u8>>,
        /// The sensor's frame count after this capture.
        #[pyo3(get)]
        index: u64,
    }

    #[pymethods]
    impl MockDepthSensor {
        #[new]
        #[pyo3(signature = (width = 640, height = 480, seed = 0))]
        fn new(width: u32, height: u32, seed: u64) -> PyResult<Self> {
            let sensor = hw::MockDepthSensor::new(width, height, seed)
                .map_err(|e| PyValueError::new_err(e.what().to_owned()))?;
            Ok(Self {
                sensor: Mutex::new(sensor),
                width,
                height,
                frame_index: AtomicU64::new(0),
            })
        }

        /// Captures a frame as an (N, 3) array. With voxel_mm, thins it to one
        /// point per voxel first, like voxel_downsample().
        #[pyo3(signature = (voxel_mm = None))]
        fn capture<'py>(
            &self,
            py: Python<'py>,
            voxel_mm: Option<f32>,
        ) -> PyResult<Bound<'py, PyArray2<f32>>> {
            check_voxel_size(voxel_mm)?;
            let xyz = py
                .detach(|| {
                    let frame = self.next_frame();
                    match voxel_mm {
                        Some(size) => {
                            processing::voxel_downsample(&frame.points, size).map(|p| flatten(&p))
                        }
                        None => Ok(flatten(&frame.points)),
                    }
                })
                .map_err(value_error)?;
            into_array(py, xyz)
        }

        /// Captures a frame with its colours, normals and depth, infrared and
        /// colour images. With voxel_mm, thins the points to one per voxel,
        /// averaging their colours and normals, as capture() does.
        #[pyo3(signature = (voxel_mm = None))]
        fn capture_frame(&self, py: Python<'_>, voxel_mm: Option<f32>) -> PyResult<Frame> {
            check_voxel_size(voxel_mm)?;
            let parts = py
                .detach(|| FrameParts::new(self.next_frame(), voxel_mm))
                .map_err(value_error)?;
            parts.into_py(py)
        }

        #[getter]
        fn width(&self) -> u32 {
            self.width
        }

        #[getter]
        fn height(&self) -> u32 {
            self.height
        }

        /// Number of frames captured so far.
        #[getter]
        fn frame_index(&self) -> u64 {
            self.frame_index.load(Ordering::Relaxed)
        }

        /// The pinhole the frames are projected through: fx, fy, cx, cy.
        #[getter]
        fn intrinsics(&self) -> (f64, f64, f64, f64) {
            let lens = self
                .sensor
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .intrinsics();
            (lens[0], lens[1], lens[2], lens[3])
        }
    }

    impl MockDepthSensor {
        /// The sensor's next frame. Called without the GIL.
        fn next_frame(&self) -> hw::Frame {
            let frame = self
                .sensor
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .capture();
            self.frame_index.store(frame.index, Ordering::Relaxed);
            frame
        }
    }

    /// A frame's arrays, made without the GIL: its normals, taken from the
    /// whole pixel grid, then its points thinned to voxel_mm if asked.
    struct FrameParts {
        xyz: Vec<f32>,
        colors: Vec<u8>,
        normals: Vec<f32>,
        frame: hw::Frame,
    }

    impl FrameParts {
        fn new(mut frame: hw::Frame, voxel_mm: Option<f32>) -> Result<Self, ProcessingError> {
            let (w, h) = (frame.width as usize, frame.height as usize);
            let normals = processing::organized_normals(&frame.points, &frame.depth_mm, w, h);
            let mut cloud = processing::Cloud {
                points: std::mem::take(&mut frame.points),
                colors: std::mem::take(&mut frame.colors),
                normals,
            };
            if let Some(size) = voxel_mm {
                cloud = processing::voxel_downsample_cloud(&cloud, size)?;
            }
            Ok(Self {
                xyz: flatten(&cloud.points),
                colors: cloud.colors.into_iter().flatten().collect(),
                normals: cloud.normals.iter().flat_map(|n| [n.x, n.y, n.z]).collect(),
                frame,
            })
        }

        fn into_py(self, py: Python<'_>) -> PyResult<Frame> {
            let frame = self.frame;
            let (h, w) = (frame.height as usize, frame.width as usize);
            let (rgb_h, rgb_w) = (frame.rgb_height as usize, frame.rgb_width as usize);
            let n = self.xyz.len() / 3;
            Ok(Frame {
                points: into_array(py, self.xyz)?.unbind(),
                colors: PyArray1::from_vec(py, self.colors)
                    .reshape([n, 3])?
                    .unbind(),
                normals: PyArray1::from_vec(py, self.normals)
                    .reshape([n, 3])?
                    .unbind(),
                depth_mm: PyArray1::from_vec(py, frame.depth_mm)
                    .reshape([h, w])?
                    .unbind(),
                ir: PyArray1::from_vec(py, frame.ir).reshape([h, w])?.unbind(),
                rgb: PyArray1::from_vec(py, frame.rgb)
                    .reshape([rgb_h, rgb_w, 3])?
                    .unbind(),
                index: frame.index,
            })
        }
    }

    /// The Revopoint POP 4 over USB.
    ///
    /// Opening one connects to the scanner and starts it streaming, which
    /// takes a few seconds, longer if it has to be reset first; it raises
    /// OSError with the scanner's reason if it cannot. capture_frame() gives
    /// the same Frame as MockDepthSensor, or None if no frame came in time.
    /// The lights are "projector" and "fill light"; the scan modes
    /// "infrared", "blue laser" and "speckle". Leaving blue laser or speckle
    /// reboots the scanner, which takes about 45 seconds. close() lets the
    /// scanner go, as dropping the object does: lights back as connecting
    /// left them, and back in infrared.
    #[pyclass(frozen)]
    struct Pop4Sensor {
        // None once closed. Captures and controls from different threads
        // take turns.
        sensor: Mutex<Option<hw::Pop4Sensor>>,
        frame_index: AtomicU64,
    }

    #[pymethods]
    impl Pop4Sensor {
        #[new]
        fn new(py: Python<'_>) -> PyResult<Self> {
            let sensor = py
                .detach(hw::Pop4Sensor::open)
                .map_err(|e| PyOSError::new_err(e.what().to_owned()))?;
            Ok(Self {
                sensor: Mutex::new(Some(sensor)),
                frame_index: AtomicU64::new(0),
            })
        }

        /// Waits up to timeout_ms for the next frame; None if none came (see
        /// last_error). voxel_mm thins it as MockDepthSensor.capture_frame does.
        #[pyo3(signature = (voxel_mm = None, timeout_ms = 2000))]
        fn capture_frame(
            &self,
            py: Python<'_>,
            voxel_mm: Option<f32>,
            timeout_ms: i32,
        ) -> PyResult<Option<Frame>> {
            check_voxel_size(voxel_mm)?;
            let parts = py.detach(|| -> PyResult<Option<FrameParts>> {
                let frame = self
                    .with(|sensor| sensor.capture(timeout_ms))?
                    .map_err(|e| PyOSError::new_err(e.what().to_owned()))?;
                let Some(frame) = frame else {
                    return Ok(None);
                };
                self.frame_index.store(frame.index, Ordering::Relaxed);
                FrameParts::new(frame, voxel_mm)
                    .map(Some)
                    .map_err(value_error)
            })?;
            parts.map(|parts| parts.into_py(py)).transpose()
        }

        /// Turns a light on or off.
        fn set_light(&self, py: Python<'_>, light: &str, on: bool) -> PyResult<()> {
            let light = parse_light(light)?;
            py.detach(|| self.with(|sensor| sensor.set_light(light, on)))?
                .map_err(PyOSError::new_err)
        }

        /// Sets a light's level, 0 to 255.
        fn set_light_level(&self, py: Python<'_>, light: &str, level: i32) -> PyResult<()> {
            let light = parse_light(light)?;
            py.detach(|| self.with(|sensor| sensor.set_light_level(light, level)))?
                .map_err(PyOSError::new_err)
        }

        fn light_on(&self, light: &str) -> PyResult<bool> {
            let light = parse_light(light)?;
            self.with(|sensor| sensor.light_on(light))
        }

        fn light_level(&self, light: &str) -> PyResult<i32> {
            let light = parse_light(light)?;
            self.with(|sensor| sensor.light_level(light))
        }

        /// Sets the depth camera's exposure, in microseconds.
        fn set_exposure(&self, py: Python<'_>, microseconds: i32) -> PyResult<()> {
            py.detach(|| self.with(|sensor| sensor.set_exposure(microseconds)))?
                .map_err(PyOSError::new_err)
        }

        #[getter]
        fn exposure_us(&self) -> PyResult<i32> {
            self.with(|sensor| sensor.exposure())
        }

        /// Switches the scan mode; back to "infrared" takes about 45 seconds.
        fn set_scan_mode(&self, py: Python<'_>, mode: &str) -> PyResult<()> {
            let mode = match mode {
                "infrared" => hw::ScanMode::Infrared,
                "blue laser" => hw::ScanMode::BlueLaser,
                "speckle" => hw::ScanMode::Speckle,
                other => {
                    return Err(PyValueError::new_err(format!(
                        "scan mode must be \"infrared\", \"blue laser\" or \"speckle\", got {other:?}"
                    )));
                }
            };
            py.detach(|| self.with(|sensor| sensor.set_scan_mode(mode)))?
                .map_err(PyOSError::new_err)
        }

        #[getter]
        fn scan_mode(&self) -> PyResult<&'static str> {
            self.with(|sensor| match sensor.scan_mode() {
                hw::ScanMode::Infrared => "infrared",
                hw::ScanMode::BlueLaser => "blue laser",
                hw::ScanMode::Speckle => "speckle",
            })
        }

        /// The working distance, in millimetres, that the depth decoder searches.
        fn set_depth_range(&self, near_mm: f32, far_mm: f32) -> PyResult<()> {
            if !(near_mm.is_finite() && far_mm.is_finite() && 0.0 < near_mm && near_mm < far_mm) {
                return Err(PyValueError::new_err(format!(
                    "depth range must be 0 < near < far, got {near_mm} to {far_mm}"
                )));
            }
            self.with(|sensor| sensor.set_depth_range(near_mm, far_mm))
        }

        /// The share of the newest frame's pixels that got depth.
        #[getter]
        fn valid_fraction(&self) -> PyResult<f32> {
            self.with(|sensor| sensor.valid_fraction())
        }

        /// Whether the scanner is still there. False once it has unplugged
        /// or re-enumerated, after which capture_frame() never gives another
        /// frame: close this one and open a new one.
        #[getter]
        fn connected(&self) -> bool {
            self.lock().as_ref().is_some_and(hw::Pop4Sensor::connected)
        }

        #[getter]
        fn serial(&self) -> PyResult<String> {
            self.with(|sensor| sensor.serial())
        }

        /// Which decoder and calibration are in use.
        #[getter]
        fn backend(&self) -> PyResult<String> {
            self.with(|sensor| sensor.backend_name())
        }

        /// The depth camera's pinhole: fx, fy, cx, cy. All 0 until the
        /// first frame has come back.
        #[getter]
        fn intrinsics(&self) -> PyResult<(f64, f64, f64, f64)> {
            let lens = self.with(|sensor| sensor.intrinsics())?;
            Ok((lens[0], lens[1], lens[2], lens[3]))
        }

        /// Why the last call that failed did, such as a capture that returned None.
        #[getter]
        fn last_error(&self) -> PyResult<String> {
            self.with(|sensor| sensor.last_error())
        }

        /// Where the colour camera sits relative to the depth camera, read
        /// from the scanner's own calibration files while connecting. None
        /// when they could not be read, which costs only the colour
        /// overlay.
        ///
        /// A dict of fx, fy, cx, cy, distortion (5), rotation (9, row-major),
        /// translation (3, mm), width and height — everything
        /// project_to_color() needs.
        #[getter]
        fn color_calibration<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyDict>>> {
            let Some(cal) = self.with(|sensor| sensor.color_calibration())? else {
                return Ok(None);
            };
            let found = PyDict::new(py);
            found.set_item("fx", cal.fx)?;
            found.set_item("fy", cal.fy)?;
            found.set_item("cx", cal.cx)?;
            found.set_item("cy", cal.cy)?;
            found.set_item("distortion", cal.distortion.to_vec())?;
            found.set_item("rotation", cal.rotation.to_vec())?;
            found.set_item("translation", cal.translation.to_vec())?;
            found.set_item("width", cal.width)?;
            found.set_item("height", cal.height)?;
            Ok(Some(found))
        }

        /// Number of frames captured so far.
        #[getter]
        fn frame_index(&self) -> u64 {
            self.frame_index.load(Ordering::Relaxed)
        }

        #[getter]
        fn closed(&self) -> bool {
            self.lock().is_none()
        }

        /// Lets the scanner go. Calls after this raise ValueError.
        fn close(&self, py: Python<'_>) {
            py.detach(|| drop(self.lock().take()));
        }

        fn __enter__(slf: Py<Self>) -> Py<Self> {
            slf
        }

        fn __exit__(
            &self,
            py: Python<'_>,
            _type: Option<Bound<'_, PyAny>>,
            _value: Option<Bound<'_, PyAny>>,
            _traceback: Option<Bound<'_, PyAny>>,
        ) {
            self.close(py);
        }
    }

    impl Pop4Sensor {
        fn lock(&self) -> std::sync::MutexGuard<'_, Option<hw::Pop4Sensor>> {
            self.sensor.lock().unwrap_or_else(PoisonError::into_inner)
        }

        fn with<R>(&self, f: impl FnOnce(&mut hw::Pop4Sensor) -> R) -> PyResult<R> {
            match self.lock().as_mut() {
                Some(sensor) => Ok(f(sensor)),
                None => Err(PyValueError::new_err("the POP 4 is closed")),
            }
        }
    }

    /// The Creality Pika over USB: its infrared depth camera, as the driver
    /// hands it over.
    ///
    /// The Pika sends two buffers per frame period. capture() waits for a period
    /// to complete and hands back the first of its two buffers — the first one
    /// the driver gave up, not the brighter one; second() is the other, and
    /// difference() is second minus first, which is where the projected pattern
    /// is if the two buffers are two exposures at all. Which of them is which
    /// has not been measured, so neither is called lit or ambient. There is no
    /// laser decoder yet, so a Pika frame is an infrared image rather than a
    /// range image: no points, no depth, no colour.
    #[pyclass(frozen)]
    struct PikaSensor {
        // None once closed. Captures from different threads take turns.
        sensor: Mutex<Option<hw::PikaSensor>>,
        // Kept outside the lock, so reading them never waits on a capture.
        width: u32,
        height: u32,
        fps: u32,
        frame_index: AtomicU64,
    }

    #[pymethods]
    impl PikaSensor {
        #[new]
        #[pyo3(signature = (fps = None))]
        fn new(py: Python<'_>, fps: Option<u32>) -> PyResult<Self> {
            let sensor = py
                .detach(|| hw::PikaSensor::open(fps.unwrap_or_else(hw::pika_default_fps)))
                .map_err(|e| PyOSError::new_err(e.what().to_owned()))?;
            let (width, height, fps) = (sensor.width(), sensor.height(), sensor.fps());
            Ok(Self {
                sensor: Mutex::new(Some(sensor)),
                width,
                height,
                fps,
                frame_index: AtomicU64::new(0),
            })
        }

        /// Waits up to timeout_ms for one frame period to complete, and hands
        /// back the first of its two buffers as a (height, width) uint8 array.
        /// None if no period completed in time, which last_error says the reason
        /// for.
        #[pyo3(signature = (timeout_ms = 1000))]
        fn capture<'py>(
            &self,
            py: Python<'py>,
            timeout_ms: i32,
        ) -> PyResult<Option<Bound<'py, PyArray2<u8>>>> {
            let ir = py.detach(|| -> PyResult<Option<Vec<u8>>> {
                let Some(frame) = self
                    .with(|sensor| sensor.capture(timeout_ms))?
                    .map_err(|e| PyOSError::new_err(e.what().to_owned()))?
                else {
                    return Ok(None);
                };
                self.frame_index.store(frame.index, Ordering::Relaxed);
                Ok(Some(frame.ir))
            })?;
            ir.map(|ir| gray_image(py, ir, self.height, self.width))
                .transpose()
        }

        /// The newest period's second buffer minus its first, as int16. Where
        /// the projected pattern is, if the two buffers are two exposures at
        /// all; which of the two is which is only known when exposure_slots
        /// says so, so the sign is part of the answer. Empty — a (0, 0) array —
        /// before the first capture.
        fn difference<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyArray2<i16>>> {
            let values = self.with(|sensor| sensor.difference())?;
            let (height, width) = self.image_shape(values.len());
            PyArray1::<i16>::from_vec(py, values).reshape([height, width])
        }

        /// The newest period's second buffer: the one the driver handed over
        /// after the one capture() returned, as a (height, width) uint8 array.
        /// Empty — a (0, 0) array — before the first capture, like difference().
        ///
        /// Not called the ambient or unlit buffer: exposure_slots is what says
        /// which of the two is which, and only when the device said so.
        fn second<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyArray2<u8>>> {
            let pixels = self.with(|sensor| sensor.second())?;
            let (height, width) = self.image_shape(pixels.len());
            PyArray1::<u8>::from_vec(py, pixels).reshape([height, width])
        }

        /// The device's exposure tags for the newest period, in arrival order.
        /// `(0, 1)` means its first buffer is ambient and second pattern-lit;
        /// `(1, 0)` is the reverse. None means metadata was missing, late, or
        /// contradictory. Tags are accepted only when their V4L2 packet sequence
        /// identifies the corresponding image buffer and their clocks lie inside
        /// the association window.
        #[getter]
        fn exposure_slots(&self) -> PyResult<Option<(u16, u16)>> {
            self.with(|sensor| sensor.exposure_slots().map(|slots| (slots[0], slots[1])))
        }

        /// Whether `exposure_slots` was validated by packet ownership and its
        /// time window. False means the newest period has no safe identity, not
        /// that a fallback label is being presented as measured.
        #[getter]
        fn exposure_slots_validated(&self) -> PyResult<bool> {
            self.with(|sensor| sensor.exposure_slots_validated())
        }

        /// What the metadata node last said against itself — empty when it has
        /// been reading cleanly. Read this with `exposure_slots_validated`
        /// being False: a non-empty answer here says there was no metadata to
        /// label the buffers with, which is a different fault from the device
        /// labelling them ambiguously.
        #[getter]
        fn metadata_error(&self) -> PyResult<String> {
            self.with(|sensor| sensor.metadata_error())
        }

        /// The window metadata records are associated by, in microseconds: half
        /// the negotiated frame period, floored at the delay the device's own
        /// record burst measures at.
        #[getter]
        fn metadata_window_us(&self) -> PyResult<u64> {
            self.with(|sensor| sensor.metadata_window_us())
        }

        /// Whether the depth node's metadata companion opened and is streaming.
        /// False means the device's own label for each buffer was never there to
        /// ask for — a different fault from a label that arrives late or
        /// contradicts itself, and the one to check first when exposure_slots
        /// answers None for every period.
        #[getter]
        fn metadata_streamed(&self) -> PyResult<bool> {
            self.with(|sensor| sensor.metadata_streamed())
        }

        /// How many metadata records the node has produced since this sensor
        /// opened. Non-zero with exposure_slots still None means the records
        /// arrived and did not survive association; zero with metadata_streamed
        /// true means the node is open and saying nothing.
        #[getter]
        fn metadata_records(&self) -> PyResult<u64> {
            self.with(|sensor| sensor.metadata_records())
        }

        /// What the metadata node says one record is, in bytes; 0 when it
        /// streams a format that does not describe a record width, which is what
        /// a UVC payload-header stream does.
        #[getter]
        fn metadata_record_bytes(&self) -> PyResult<u32> {
            self.with(|sensor| sensor.metadata_record_bytes())
        }

        /// Whether the newest period's two buffers really sit at different
        /// exposure levels. False means the two of it cannot be told apart, so
        /// difference() is noise and the frame should be dropped. Says nothing
        /// about which of the two is which.
        #[getter]
        fn levels_alternate(&self) -> PyResult<bool> {
            self.with(|sensor| sensor.levels_alternate())
        }

        /// Buffers the camera sent that could not be paired — one of a period
        /// missing — since opening. A number that grows is a stream that is not
        /// keeping up.
        #[getter]
        fn dropped_buffers(&self) -> PyResult<u64> {
            self.with(|sensor| sensor.dropped_buffers())
        }

        /// Buffers refused because the driver said they came through damaged,
        /// since opening. Counted apart from dropped_buffers(): this is the
        /// device reporting a fault, that is this reader failing to keep up.
        #[getter]
        fn errored_buffers(&self) -> PyResult<u64> {
            self.with(|sensor| sensor.errored_buffers())
        }

        /// Buffers the driver's own numbering says were delivered and never
        /// arrived, since opening. A stream can look even by timestamp and still
        /// have holes in it, and this is the only way to see them: a driver that
        /// does not number its buffers leaves this at zero, which is not a
        /// promise that none are missing.
        #[getter]
        fn sequence_gaps(&self) -> PyResult<u64> {
            self.with(|sensor| sensor.sequence_gaps())
        }

        /// The buffers the driver's numbering says are missing from the newest
        /// period, between the two that were paired. Non-zero means the two
        /// buffers of the frame being looked at are not neighbours in the
        /// stream, however close their timestamps are.
        #[getter]
        fn missing_buffers(&self) -> PyResult<u64> {
            self.with(|sensor| sensor.missing_buffers())
        }

        /// The flags the driver stamped the newest buffer it handed over with,
        /// raw. errored_buffers() is the one bit of these the pairing acts on:
        /// V4L2_BUF_FLAG_ERROR, 0x40, "buffer is ready, but the data contained
        /// within is corrupted". The bits beside it mean something else — 0x4 is
        /// DONE, 0x1 that the buffer is mapped — so the count and the raw stamp
        /// are read together, not by guessing which bit was which. A Pika on the
        /// bench 2026-11-24 stamped every buffer 0x00012001: mapped, monotonic
        /// timestamps, start-of-exposure source, and the corrupted bit never set.
        #[getter]
        fn last_buffer_flags(&self) -> PyResult<u32> {
            self.with(|sensor| sensor.last_buffer_flags())
        }

        /// How far apart the newest period's two buffers were, in microseconds.
        #[getter]
        fn gap_us(&self) -> PyResult<u64> {
            self.with(|sensor| sensor.gap_us())
        }

        /// The gap that separates the two buffers of one period from the two of
        /// the next, at the rate the node runs at, in microseconds.
        #[getter]
        fn pair_threshold_us(&self) -> PyResult<u64> {
            self.with(|sensor| sensor.pair_threshold_us())
        }

        #[getter]
        fn width(&self) -> u32 {
            self.width
        }

        #[getter]
        fn height(&self) -> u32 {
            self.height
        }

        /// The rate the depth camera agreed to run at, which is not always the
        /// one asked for.
        #[getter]
        fn fps(&self) -> u32 {
            self.fps
        }

        #[getter]
        fn frame_index(&self) -> u64 {
            self.frame_index.load(Ordering::Relaxed)
        }

        /// Whether the depth node is still there. False once the scanner has
        /// unplugged, after which capture() never gives another frame: close
        /// this one and open a new one.
        #[getter]
        fn connected(&self) -> bool {
            self.lock().as_ref().is_some_and(hw::PikaSensor::connected)
        }

        #[getter]
        fn backend(&self) -> PyResult<String> {
            self.with(|sensor| sensor.backend_name())
        }

        /// Why the last call that failed did, such as a capture that returned None.
        #[getter]
        fn last_error(&self) -> PyResult<String> {
            self.with(|sensor| sensor.last_error())
        }
        /// Drives the projector with a named illumination preset — the names are
        /// pika_illumination_presets(), and "speckle-lit" is the combination
        /// measured on the bench to produce the alternation in level the depth
        /// camera's two buffers per period show.
        ///
        /// OSError says a gate did not take the value it was told, which is the
        /// difference between a lit projector and a scan with nothing projected
        /// in it. A modifier the unit's own work mode pins is not an error; it
        /// shows up in unrestored_illumination instead.
        fn illuminate(&self, py: Python<'_>, preset: &str) -> PyResult<()> {
            py.detach(|| self.with(|sensor| sensor.illuminate(preset)))?
                .map_err(PyOSError::new_err)
        }

        /// Puts the emitters out: the gates to 0 first, then the modifiers and
        /// the exposure back to what they were found at. close() does this on
        /// the way down, so a scanner this engine lit does not stay lit.
        fn dark(&self, py: Python<'_>) -> PyResult<()> {
            py.detach(|| self.with(|sensor| sensor.dark()))?
                .map_err(PyOSError::new_err)
        }

        /// Asks the unit to integrate at `value` — the infrared exposure, which
        /// the device reports as 10..3000 in steps of 10 and holds at 1000 until
        /// something asks otherwise.
        ///
        /// The alternation in level the Pika's two buffers per period show is
        /// only visible if the dimmer of them still has something to integrate,
        /// and the exposure it was measured at on the bench is not the default.
        /// A value
        /// the unit will not take is not an error: what it holds instead shows up
        /// in unrestored_illumination. dark() puts the exposure back with the
        /// light, so a scan that needed a longer window does not leave the next
        /// one tuned to a light that is no longer shining.
        fn set_exposure(&self, py: Python<'_>, value: i32) -> PyResult<()> {
            py.detach(|| self.with(|sensor| sensor.set_exposure(value)))?
                .map_err(PyOSError::new_err)
        }

        /// Whether a gate reads non-zero: the projector is emitting light.
        #[getter]
        fn lit(&self) -> PyResult<bool> {
            self.with(|sensor| sensor.lit())
        }

        /// Which gates those are, so a light left on can be named rather than
        /// counted.
        #[getter]
        fn lit_gates(&self) -> PyResult<Vec<u32>> {
            self.with(|sensor| sensor.lit_gates())
        }

        /// What the illumination properties read as, as (property, value) pairs.
        #[getter]
        fn illumination(&self) -> PyResult<Vec<(u32, i32)>> {
            self.with(|sensor| sensor.illumination())
        }

        /// Reads every illumination property off the unit and writes none of
        /// them, returning what it holds as (property, value) pairs.
        ///
        /// This is the question "what did the last program leave behind?". A
        /// scanner this engine lit is dark by the time close() returns; a scanner
        /// something else died inside is still shining, and this is how the next
        /// program finds out. After it, `lit` and `lit_gates` speak for the
        /// device rather than for this session.
        fn probe_illumination(&self, py: Python<'_>) -> PyResult<Vec<(u32, i32)>> {
            py.detach(|| self.with(|sensor| sensor.probe_illumination()))?
                .map_err(PyOSError::new_err)
        }

        /// Properties the device left somewhere other than they were asked to
        /// be, as (property, value it holds, value wanted). A gate in that list
        /// is light; a modifier is the unit holding its own mode.
        #[getter]
        fn unrestored_illumination(&self) -> PyResult<Vec<(u32, i32, i32)>> {
            self.with(|sensor| sensor.unrestored())
        }

        /// Writes the device refused, as (property, reason) pairs.
        #[getter]
        fn illumination_refusals(&self) -> PyResult<Vec<(u32, String)>> {
            self.with(|sensor| sensor.illumination_refusals())
        }

        #[getter]
        fn closed(&self) -> bool {
            self.lock().is_none()
        }

        /// Lets the camera go. Calls after this raise ValueError.
        fn close(&self, py: Python<'_>) {
            py.detach(|| drop(self.lock().take()));
        }

        fn __enter__(slf: Py<Self>) -> Py<Self> {
            slf
        }

        fn __exit__(
            &self,
            py: Python<'_>,
            _type: Option<Bound<'_, PyAny>>,
            _value: Option<Bound<'_, PyAny>>,
            _traceback: Option<Bound<'_, PyAny>>,
        ) {
            self.close(py);
        }
    }

    impl PikaSensor {
        fn lock(&self) -> std::sync::MutexGuard<'_, Option<hw::PikaSensor>> {
            self.sensor.lock().unwrap_or_else(PoisonError::into_inner)
        }

        fn with<R>(&self, f: impl FnOnce(&mut hw::PikaSensor) -> R) -> PyResult<R> {
            match self.lock().as_mut() {
                Some(sensor) => Ok(f(sensor)),
                None => Err(PyValueError::new_err("the Pika is closed")),
            }
        }

        /// The (height, width) to hand an image back as: the frame's size when
        /// there are pixels, and (0, 0) when there are none. Before the first
        /// capture there is no image to describe, and reshaping an empty buffer
        /// to the frame's size would raise rather than say so.
        fn image_shape(&self, pixels: usize) -> (usize, usize) {
            if pixels == 0 {
                (0, 0)
            } else {
                (self.height as usize, self.width as usize)
            }
        }
    }

    /// The Creality Pika's colour camera - the node the vendor calls "RG" -
    /// as JPEG bytes, exactly as the node delivered them. It is the scene the
    /// scanner is looking at, not a measurement: opened best-effort beside the
    /// depth sensor, whose stream it shares the USB link with, and never in
    /// its place - a unit whose colour node is held elsewhere still has its
    /// infrared stream. Measured 2026-12-09: the node enumerates YUYV but
    /// only MJPG streams (YUYV dies at VIDIOC_DQBUF with EINVAL at every rate
    /// tried), so the frames arrive as JPEG and decoding is the caller's
    /// business - the window shows them through Pillow, and the debug log
    /// writes the JPEG as it arrived.
    #[pyclass(frozen)]
    struct PikaColorSensor {
        // None once closed. Captures from different threads take turns.
        sensor: Mutex<Option<hw::PikaColorSensor>>,
        // Kept outside the lock, so reading them never waits on a capture.
        width: u32,
        height: u32,
        fps: u32,
        frame_index: AtomicU64,
    }

    #[pymethods]
    impl PikaColorSensor {
        #[new]
        #[pyo3(signature = (fps = None))]
        fn new(py: Python<'_>, fps: Option<u32>) -> PyResult<Self> {
            let sensor = py
                .detach(|| {
                    hw::PikaColorSensor::open(fps.unwrap_or_else(hw::pika_color_default_fps))
                })
                .map_err(|e| PyOSError::new_err(e.what().to_owned()))?;
            let (width, height, fps) = (sensor.width(), sensor.height(), sensor.fps());
            Ok(Self {
                sensor: Mutex::new(Some(sensor)),
                width,
                height,
                fps,
                frame_index: AtomicU64::new(0),
            })
        }

        /// Waits up to timeout_ms for one colour frame and hands it back as
        /// its JPEG bytes. None if no frame completed in time, which
        /// last_error() says the reason for.
        #[pyo3(signature = (timeout_ms = 1000))]
        fn capture<'py>(
            &self,
            py: Python<'py>,
            timeout_ms: i32,
        ) -> PyResult<Option<Bound<'py, PyBytes>>> {
            let rgb = py.detach(|| -> PyResult<Option<Vec<u8>>> {
                let outcome = self.with(|sensor| sensor.capture(timeout_ms))?;
                match outcome {
                    Ok(Some(pixels)) => {
                        if let Some(sensor) = self.lock().as_ref() {
                            self.frame_index
                                .store(sensor.frame_index(), Ordering::Relaxed);
                        }
                        Ok(Some(pixels))
                    }
                    Ok(None) => Ok(None),
                    Err(e) => Err(PyOSError::new_err(e.what().to_owned())),
                }
            })?;
            match rgb {
                Some(pixels) => Ok(Some(PyBytes::new(py, &pixels))),
                None => Ok(None),
            }
        }

        #[getter]
        fn width(&self) -> u32 {
            self.width
        }

        #[getter]
        fn height(&self) -> u32 {
            self.height
        }

        /// The rate the colour camera agreed to run at, which is not always
        /// the one asked for.
        #[getter]
        fn fps(&self) -> u32 {
            self.fps
        }

        #[getter]
        fn frame_index(&self) -> u64 {
            self.frame_index.load(Ordering::Relaxed)
        }

        /// Whether the colour node is still there. False once the scanner has
        /// unplugged, after which capture() never gives another frame.
        #[getter]
        fn connected(&self) -> bool {
            self.lock()
                .as_ref()
                .is_some_and(hw::PikaColorSensor::connected)
        }

        #[getter]
        fn backend(&self) -> PyResult<String> {
            self.with(|sensor| sensor.backend_name())
        }

        /// Why the last call that failed did, such as a capture that returned None.
        #[getter]
        fn last_error(&self) -> PyResult<String> {
            self.with(|sensor| sensor.last_error())
        }

        #[getter]
        fn closed(&self) -> bool {
            self.lock().is_none()
        }

        /// Lets the camera go. Calls after this raise ValueError.
        fn close(&self, py: Python<'_>) {
            py.detach(|| drop(self.lock().take()));
        }

        fn __enter__(slf: Py<Self>) -> Py<Self> {
            slf
        }

        fn __exit__(
            &self,
            py: Python<'_>,
            _type: Option<Bound<'_, PyAny>>,
            _value: Option<Bound<'_, PyAny>>,
            _traceback: Option<Bound<'_, PyAny>>,
        ) {
            self.close(py);
        }
    }

    impl PikaColorSensor {
        fn lock(&self) -> std::sync::MutexGuard<'_, Option<hw::PikaColorSensor>> {
            self.sensor.lock().unwrap_or_else(PoisonError::into_inner)
        }

        fn with<R>(&self, f: impl FnOnce(&mut hw::PikaColorSensor) -> R) -> PyResult<R> {
            match self.lock().as_mut() {
                Some(sensor) => Ok(f(sensor)),
                None => Err(PyValueError::new_err("the Pika colour sensor is closed")),
            }
        }
    }

    /// A row-major buffer of pixels as a (height, width) uint8 image. No
    /// pixels means there is no image rather than one of the wrong size, so it
    /// comes back (0, 0) instead of failing to reshape.
    fn gray_image<'py>(
        py: Python<'py>,
        pixels: Vec<u8>,
        height: u32,
        width: u32,
    ) -> PyResult<Bound<'py, PyArray2<u8>>> {
        let shape = if pixels.is_empty() {
            [0, 0]
        } else {
            [height as usize, width as usize]
        };
        PyArray1::<u8>::from_vec(py, pixels).reshape(shape)
    }

    fn parse_light(light: &str) -> PyResult<hw::Light> {
        match light {
            "projector" => Ok(hw::Light::Projector),
            "fill light" => Ok(hw::Light::FillLight),
            other => Err(PyValueError::new_err(format!(
                "light must be \"projector\" or \"fill light\", got {other:?}"
            ))),
        }
    }

    /// Drops the points that have far fewer neighbours within `radius_mm`
    /// than the cloud's points typically do: the speckle a depth camera
    /// leaves in mid-air, which has nothing around it, where a surface
    /// point has its neighbours.
    ///
    /// A point is kept when at least `share` of the typical neighbour count
    /// surrounds it. The measure comes from the cloud itself, so the same
    /// settings suit a dense scan and a sparse one.
    #[pyfunction]
    #[pyo3(signature = (points, colors, normals, radius_mm = 3.0, share = 0.2))]
    fn remove_speckle<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        colors: PyArrayLike2<'py, u8, AllowTypeChange>,
        normals: PyArrayLike2<'py, f32, AllowTypeChange>,
        radius_mm: f32,
        share: f32,
    ) -> PyResult<Cloud<'py>> {
        let cloud = processing::Cloud {
            points: triples(&points, "points")?,
            colors: colour_rows(&colors, points.as_array().nrows())?,
            normals: triples(&normals, "normals")?,
        };
        if cloud.normals.len() != cloud.points.len() {
            return Err(PyValueError::new_err(format!(
                "normals must match points, got {} normals for {} points",
                cloud.normals.len(),
                cloud.points.len()
            )));
        }
        let kept = py
            .detach(|| processing::remove_speckle(&cloud, radius_mm, share))
            .map_err(value_error)?;
        cloud_into_py(py, &kept)
    }

    /// Keeps the object and drops the room around it.
    ///
    /// A scan of something on a desk is mostly desk, and the clutter behind
    /// it comes too. This takes out the flat surface the object stands on or
    /// in front of, and then everything not joined to the largest remaining
    /// piece — in that order, since the object is usually joined to the rest
    /// of the room through the surface it stands on.
    ///
    /// Both steps are guarded: a cloud that is mostly one flat thing is
    /// taken to be a scan of something flat and kept whole, and a step that
    /// would leave almost nothing is not taken. `gap_mm` is how far apart
    /// two points may be and still count as joined; None works it out from
    /// the cloud's own spacing.
    ///
    /// Returns the kept cloud, the indices it kept, whether a surface was
    /// removed, and how many separate pieces the cloud fell into.
    #[pyfunction]
    #[pyo3(signature = (points, colors, normals, gap_mm = None))]
    fn isolate<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        colors: PyArrayLike2<'py, u8, AllowTypeChange>,
        normals: PyArrayLike2<'py, f32, AllowTypeChange>,
        gap_mm: Option<f32>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let rows = points.as_array().nrows();
        let cloud = processing::Cloud {
            points: triples(&points, "points")?,
            colors: colour_rows(&colors, rows)?,
            // Normals are optional here: without them no surface is looked
            // for, and only the joined-up step runs.
            normals: if normals.as_array().nrows() == 0 {
                Vec::new()
            } else {
                triples(&normals, "normals")?
            },
        };
        if !cloud.normals.is_empty() && cloud.normals.len() != cloud.points.len() {
            return Err(PyValueError::new_err(format!(
                "normals must match points, got {} normals for {} points",
                cloud.normals.len(),
                cloud.points.len()
            )));
        }
        let found = py
            .detach(|| processing::isolate(&cloud, gap_mm))
            .map_err(value_error)?;
        let (kept_points, kept_colors, kept_normals) = cloud_into_py(py, &found.cloud)?;
        let out = PyDict::new(py);
        out.set_item("points", kept_points)?;
        out.set_item("colors", kept_colors)?;
        out.set_item("normals", kept_normals)?;
        out.set_item("kept", PyArray1::from_vec(py, found.kept))?;
        out.set_item("surface_removed", found.surface_removed)?;
        out.set_item("pieces", found.pieces)?;
        Ok(out)
    }

    /// The pieces a cloud falls into, largest first, as arrays of indices.
    ///
    /// Two points belong to the same piece when a chain of points no more
    /// than `gap_mm` apart joins them.
    #[pyfunction]
    #[pyo3(signature = (points, gap_mm))]
    fn pieces<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        gap_mm: f32,
    ) -> PyResult<Vec<Bound<'py, PyArray1<u32>>>> {
        let cloud: Vec<Point3<f32>> = triples(&points, "points")?;
        let found = py
            .detach(move || processing::pieces(&cloud, gap_mm))
            .map_err(value_error)?;
        Ok(found
            .into_iter()
            .map(|piece| PyArray1::from_vec(py, piece))
            .collect())
    }

    /// Fits one smooth surface through a point cloud, using its normals.
    ///
    /// For a cloud with no depth views behind it: one opened from a file, or
    /// from a scanner All3DScan cannot drive. A scan taken here keeps its
    /// views, and Fusion.surface() makes a better job of those, because it
    /// knows where the scanner looked and saw nothing.
    ///
    /// `detail` is how finely space is divided — each step doubles the
    /// detail and roughly doubles the work. `trim` cuts away the share of
    /// the surface with the least data behind it: the reconstruction closes
    /// over everything, including the places a scan never reached, and this
    /// is what takes that invented part off again. 0 keeps it closed.
    ///
    /// Returns the (N, 3) float32 vertices in millimetres, an (N, 3) unit
    /// normal each, the (M, 3) uint32 triangles, and what the trim removed.
    #[pyfunction]
    #[pyo3(signature = (points, normals, detail = 8, trim = 0.10))]
    fn cloud_surface<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        normals: PyArrayLike2<'py, f32, AllowTypeChange>,
        detail: i32,
        trim: f32,
    ) -> PyResult<Bound<'py, PyDict>> {
        let cloud: Vec<Point3<f32>> = triples(&points, "points")?;
        let directions: Vec<Vector3<f32>> = triples(&normals, "normals")?;
        if directions.len() != cloud.len() {
            return Err(PyValueError::new_err(format!(
                "normals must match points, got {} normals for {} points",
                directions.len(),
                cloud.len()
            )));
        }
        let settings = mesh::CloudSurfaceSettings {
            depth: detail,
            trim,
        };
        let (surface, trimmed) = py
            .detach(move || mesh::cloud_surface(&cloud, &directions, settings))
            .map_err(|e| PyValueError::new_err(e.what().to_owned()))?;
        let triangles = surface.triangles();
        let found = PyDict::new(py);
        found.set_item("vertices", into_array(py, flatten(&surface.vertices))?)?;
        found.set_item("normals", into_array(py, surface.normals)?)?;
        found.set_item(
            "triangles",
            PyArray1::from_vec(py, surface.indices).reshape([triangles, 3])?,
        )?;
        found.set_item("trimmed_vertices", trimmed.vertices)?;
        found.set_item("trimmed_triangles", trimmed.triangles)?;
        Ok(found)
    }

    /// Where each scan point lands in the colour camera's image.
    ///
    /// `points` are (N, 3) millimetres in the depth camera's frame, which
    /// is the frame a scan's cloud is already in, and `calibration` is what
    /// Pop4Sensor.color_calibration gives. Returns the (N, 2) pixel
    /// positions and an (N,) mask of the points that landed on the image at
    /// all — a point behind the colour camera, or off the side of it, has
    /// nowhere to go.
    #[pyfunction]
    fn project_to_color<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        calibration: &Bound<'py, PyDict>,
    ) -> PyResult<Projected<'py>> {
        let number = |name: &str| -> PyResult<f64> {
            calibration
                .get_item(name)?
                .ok_or_else(|| PyValueError::new_err(format!("the calibration has no {name}")))?
                .extract()
        };
        let many = |name: &str, wanted: usize| -> PyResult<Vec<f64>> {
            let found: Vec<f64> = calibration
                .get_item(name)?
                .ok_or_else(|| PyValueError::new_err(format!("the calibration has no {name}")))?
                .extract()?;
            if found.len() != wanted {
                return Err(PyValueError::new_err(format!(
                    "{name} must have {wanted} numbers, got {}",
                    found.len()
                )));
            }
            Ok(found)
        };
        let cal = hw::ColorCalibration {
            fx: number("fx")?,
            fy: number("fy")?,
            cx: number("cx")?,
            cy: number("cy")?,
            distortion: many("distortion", 5)?.try_into().unwrap(),
            rotation: many("rotation", 9)?.try_into().unwrap(),
            translation: many("translation", 3)?.try_into().unwrap(),
            width: number("width")? as u32,
            height: number("height")? as u32,
        };
        let cloud: Vec<Point3<f32>> = triples(&points, "points")?;
        let (pixels, landed) = py.detach(move || {
            let mut pixels = Vec::with_capacity(cloud.len() * 2);
            let mut landed = Vec::with_capacity(cloud.len());
            for point in &cloud {
                match cal.project([f64::from(point.x), f64::from(point.y), f64::from(point.z)]) {
                    Some((u, v)) => {
                        let on = u >= 0.0
                            && v >= 0.0
                            && u < f64::from(cal.width)
                            && v < f64::from(cal.height);
                        pixels.push(u as f32);
                        pixels.push(v as f32);
                        landed.push(on);
                    }
                    None => {
                        pixels.push(f32::NAN);
                        pixels.push(f32::NAN);
                        landed.push(false);
                    }
                }
            }
            (pixels, landed)
        });
        let n = landed.len();
        Ok((
            PyArray1::from_vec(py, pixels).reshape([n, 2])?,
            PyArray1::from_vec(py, landed),
        ))
    }

    /// Whether a POP 4 is plugged in, without opening it.
    #[pyfunction]
    fn pop4_present() -> bool {
        hw::Pop4Sensor::present()
    }

    /// Whether a Pika is plugged in, without opening it. Its depth node is a
    /// V4L2 camera, so this asks the same question of the same nodes the sensor
    /// would open.
    #[pyfunction]
    fn pika_present() -> bool {
        hw::PikaSensor::present()
    }

    /// Whether a Pika's colour camera node is on the system, without opening
    /// it. The colour camera shares the rig with the depth one, so this asks
    /// the same question of the same device.
    #[pyfunction]
    fn pika_color_present() -> bool {
        hw::PikaColorSensor::present()
    }

    /// The rate a Pika's colour camera is asked for when nothing was chosen.
    /// The camera may settle on a different one, which the sensor's fps says.
    #[pyfunction]
    fn pika_color_default_fps() -> u32 {
        hw::pika_color_default_fps()
    }

    /// The rate a Pika's depth camera is asked for when nothing was chosen.
    /// The camera may settle on a different one, which the sensor's fps says.
    #[pyfunction]
    fn pika_default_fps() -> u32 {
        hw::pika_default_fps()
    }

    /// Trace the laser lines of a lit-minus-ambient pattern as curves,
    /// mirroring tools/pika_scene.py's trace_curves: ridge detection plus a
    /// follower that re-detects the ridge at every step, so a line that
    /// bends toward horizontal or is interrupted by speckle survives where
    /// the band tracer loses it.
    ///
    /// Returns (tracks, axis). Each track is a dict with the same keys the
    /// Python tools' tracks have - points and rows (the same (along, across)
    /// pairs, ordered along the curve), row_step, span, width, mid,
    /// mid_along, drift, slope, residual, peak, weak, ambiguous, clipped,
    /// arc, id - so a consumer written against one reads the other.
    /// `min_signal` defaults to 1.0, `axis` to the pattern's own
    /// ("vertical" or "horizontal"), and `min_length` to a quarter of the
    /// frame's along-extent, exactly as in the Python tool.
    #[pyfunction]
    #[pyo3(signature = (pattern, *, min_signal = 1.0, axis = None, min_length = None))]
    fn pika_trace_curves<'py>(
        py: Python<'py>,
        pattern: PyArrayLike2<'py, f64, AllowTypeChange>,
        min_signal: f64,
        axis: Option<&str>,
        min_length: Option<f64>,
    ) -> PyResult<(Bound<'py, PyList>, String)> {
        let array = pattern.as_array();
        let (rows, cols) = (array.nrows(), array.ncols());
        let image = pika_tracer::Gray::new(rows, cols, array.iter().copied().collect());
        let (tracks, axis) = pika_tracer::trace_curves(&image, min_signal, axis, min_length);
        let out = PyList::empty(py);
        for track in tracks {
            let dict = PyDict::new(py);
            let samples: Vec<[f64; 2]> = track.points.iter().map(|p| [p.0, p.1]).collect();
            dict.set_item("points", PyList::new(py, samples.clone())?)?;
            dict.set_item("rows", PyList::new(py, samples)?)?;
            dict.set_item("row_step", track.row_step)?;
            dict.set_item("span", track.span)?;
            dict.set_item("width", track.width)?;
            dict.set_item("mid", track.mid)?;
            dict.set_item("mid_along", track.mid_along)?;
            dict.set_item("drift", track.drift)?;
            dict.set_item("slope", track.slope)?;
            dict.set_item("residual", track.residual)?;
            dict.set_item("peak", track.peak)?;
            dict.set_item("weak", 0)?;
            dict.set_item("ambiguous", 0)?;
            dict.set_item("clipped", 0)?;
            dict.set_item("arc", track.arc)?;
            dict.set_item("id", track.id)?;
            let breaks: Vec<[f64; 4]> = track.breaks.clone();
            dict.set_item("breaks", PyList::new(py, breaks)?)?;
            out.append(dict)?;
        }
        Ok((out, axis))
    }

    /// Every laser line in one already-subtracted observation, in Rust:
    /// the same measurement tools/pika_scene.py's measure_pattern returns.
    /// One pass over contiguous rows instead of a numpy call per column
    /// per window - the 11a profile showed that expression, not the
    /// algorithm, was what cost 46% of the summarize stage.
    ///
    /// Returns a list of dicts with the Python tool's keys: center,
    /// window, columns, first_column, last_column, median_row, min_row,
    /// max_row, profile (column -> centroid row), saturated_columns,
    /// peak_signal.
    #[pyfunction]
    #[pyo3(signature = (pattern, lit, *, min_signal = 1.0, saturated_at = 250.0,
                        min_prominence = 8.0, min_separation = 4,
                        along_columns = false))]
    fn pika_measure_pattern<'py>(
        py: Python<'py>,
        pattern: PyArrayLike2<'py, f64, AllowTypeChange>,
        lit: PyArrayLike2<'py, f64, AllowTypeChange>,
        min_signal: f64,
        saturated_at: f64,
        min_prominence: f64,
        min_separation: usize,
        along_columns: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let array = pattern.as_array();
        let (rows, cols) = (array.nrows(), array.ncols());
        let image = pika_tracer::Gray::new(rows, cols, array.iter().copied().collect());
        let lit_array = lit.as_array();
        if (lit_array.nrows(), lit_array.ncols()) != (rows, cols) {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "the lit frame and the pattern must be the same shape",
            ));
        }
        let lit_image = pika_tracer::Gray::new(
            lit_array.nrows(),
            lit_array.ncols(),
            lit_array.iter().copied().collect(),
        );
        let lines = pika_lines::measure_pattern(
            &image,
            &lit_image,
            min_signal,
            saturated_at,
            min_prominence,
            min_separation,
            along_columns,
        );
        let out = PyList::empty(py);
        for line in lines {
            let dict = PyDict::new(py);
            dict.set_item("center", line.center)?;
            dict.set_item("window", (line.window.0, line.window.1))?;
            dict.set_item("columns", line.columns)?;
            dict.set_item("first_column", line.first_column)?;
            dict.set_item("last_column", line.last_column)?;
            dict.set_item("median_row", line.median_row)?;
            dict.set_item("min_row", line.min_row)?;
            dict.set_item("max_row", line.max_row)?;
            let profile = PyDict::new(py);
            for (column, row) in line.profile {
                profile.set_item(column, row)?;
            }
            dict.set_item("profile", profile)?;
            dict.set_item("saturated_columns", line.saturated_columns)?;
            dict.set_item("peak_signal", line.peak_signal)?;
            out.append(dict)?;
        }
        Ok(out)
    }

    /// Follow the laser lines band by band and read them row by row, in
    /// Rust: the band tracer tools/pika_scene.py's trace_lines, same
    /// decisions, rebuilt cost structure. Returns (tracks, axis); each
    /// track carries the Python tool's keys (points, rows, row_step,
    /// span, width, mid, mid_along, drift, slope, residual, peak, weak,
    /// ambiguous, clipped, id). `lit`, when given, is the lit frame the
    /// difference came from - it is what lets a row built on clipped
    /// pixels be refused rather than read.
    #[pyfunction]
    #[pyo3(signature = (pattern, *, lit = None, min_signal = 1.0, axis = None,
                        band = None, max_jump = 32.0, min_span = 0.5,
                        row_step = 4, saturated_at = 250.0))]
    fn pika_trace_lines<'py>(
        py: Python<'py>,
        pattern: PyArrayLike2<'py, f64, AllowTypeChange>,
        lit: Option<PyArrayLike2<'py, f64, AllowTypeChange>>,
        min_signal: f64,
        axis: Option<&str>,
        band: Option<usize>,
        max_jump: f64,
        min_span: f64,
        row_step: usize,
        saturated_at: f64,
    ) -> PyResult<(Bound<'py, PyList>, String)> {
        let array = pattern.as_array();
        let (rows, cols) = (array.nrows(), array.ncols());
        let image = pika_tracer::Gray::new(rows, cols, array.iter().copied().collect());
        let lit_image = match lit {
            Some(lit) => {
                let lit_array = lit.as_array();
                if (lit_array.nrows(), lit_array.ncols()) != (rows, cols) {
                    return Err(pyo3::exceptions::PyValueError::new_err(format!(
                        "the lit frame is {}x{} and the pattern is {}x{}: \
                         the clip guard has to compare the same pixel of each",
                        lit_array.nrows(),
                        lit_array.ncols(),
                        rows,
                        cols
                    )));
                }
                Some(pika_tracer::Gray::new(
                    lit_array.nrows(),
                    lit_array.ncols(),
                    lit_array.iter().copied().collect(),
                ))
            }
            None => None,
        };
        let (tracks, axis) = pika_lines::trace_lines(
            &image,
            min_signal,
            band,
            max_jump,
            min_span,
            axis,
            row_step,
            lit_image.as_ref(),
            saturated_at,
        );
        let out = PyList::empty(py);
        for track in tracks {
            let dict = PyDict::new(py);
            let points: Vec<[f64; 2]> = track.points.iter().map(|p| [p.0, p.1]).collect();
            let rows_refined: Vec<[f64; 2]> = track.rows.iter().map(|p| [p.0, p.1]).collect();
            dict.set_item("points", PyList::new(py, points)?)?;
            dict.set_item("rows", PyList::new(py, rows_refined)?)?;
            dict.set_item("row_step", track.row_step)?;
            dict.set_item("span", track.span)?;
            dict.set_item("width", track.width)?;
            dict.set_item("mid", track.mid)?;
            dict.set_item("mid_along", track.mid_along)?;
            dict.set_item("drift", track.drift)?;
            dict.set_item("slope", track.slope)?;
            dict.set_item("residual", track.residual)?;
            dict.set_item("peak", track.peak)?;
            dict.set_item("weak", track.weak)?;
            dict.set_item("ambiguous", track.ambiguous)?;
            dict.set_item("clipped", track.clipped)?;
            dict.set_item("id", track.id)?;
            out.append(dict)?;
        }
        Ok((out, axis))
    }

    /// Turns parallel lit/ambient frame lists into the pattern and lit
    /// frames the summarize phase wants, checking that they are one
    /// movie rather than a pile of frames. Shared by `pika_summarize`
    /// and `pika_reconstruct`, which is the same phase plus the fit.
    /// Copies out of the Python arrays while the GIL is held; the
    /// compute then runs off it (`py.detach`), because a live
    /// window's capture thread must not stall behind a reconstruction.
    /// Returns owned frames and the frame's (width, height).
    fn grays_from_frames<'py>(
        lit_frames: &[PyArrayLike2<'py, u8, AllowTypeChange>],
        ambient_frames: &[PyArrayLike2<'py, u8, AllowTypeChange>],
        control_mean: Option<&PyArrayLike2<'py, f64, AllowTypeChange>>,
        camera_bit: Option<i32>,
    ) -> PyResult<(
        Vec<pika_tracer::Gray>,
        Vec<pika_tracer::Gray>,
        Option<pika_tracer::Gray>,
        usize,
        usize,
    )> {
        if lit_frames.len() != ambient_frames.len() {
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "{} lit frames and {} ambient frames: an observation needs \
                 both halves of its period",
                lit_frames.len(),
                ambient_frames.len()
            )));
        }
        // Per-camera routing, mirroring `tools/pika_scene.py`'s
        // `analyze(camera_bit=...)`: on a two-camera run the period's
        // difference is camera-against-camera, the positive half is the
        // bit1 camera's lines and the negative half the bit0 camera's.
        // `camera_bit` keeps one half as that camera's single-camera
        // pattern (and its own buffer as the lit set); None keeps the
        // historical merged difference.
        let (clamp, from_ambient) = match camera_bit {
            None => (false, false),
            Some(1) => (true, false),
            Some(0) => (true, true),
            Some(other) => {
                return Err(pyo3::exceptions::PyValueError::new_err(format!(
                    "camera_bit must be 0, 1 or None, not {other}"
                )));
            }
        };
        let mut patterns = Vec::new();
        let mut lits = Vec::new();
        let mut shape: Option<(usize, usize)> = None;
        // The shape checks and the numpy borrows stay on the calling
        // thread, in frame order; the copies are pure Rust over borrowed
        // memory and run across cores when there are enough frames to
        // pay for the pool (measured 2026-12-07: the sequential
        // conversion was 7.5% of a single-threaded 16-frame job, and a
        // 2-frame job measured slower with the pool than without).
        let borrowed: Vec<_> = lit_frames
            .iter()
            .zip(ambient_frames.iter())
            .map(|(lit, ambient)| (lit.as_array(), ambient.as_array()))
            .collect();
        for (lit_array, ambient_array) in &borrowed {
            let frame_shape = (lit_array.nrows(), lit_array.ncols());
            if (ambient_array.nrows(), ambient_array.ncols()) != frame_shape {
                return Err(pyo3::exceptions::PyValueError::new_err(format!(
                    "an ambient frame is {}x{} over a lit frame of {}x{}",
                    ambient_array.nrows(),
                    ambient_array.ncols(),
                    frame_shape.0,
                    frame_shape.1
                )));
            }
            if let Some(expected) = shape {
                if frame_shape != expected {
                    return Err(pyo3::exceptions::PyValueError::new_err(format!(
                        "a frame is {}x{}, not the {}x{} the observations are",
                        frame_shape.0, frame_shape.1, expected.0, expected.1
                    )));
                }
            } else {
                shape = Some(frame_shape);
            }
        }
        if borrowed.len() >= 8 {
            patterns = borrowed
                .par_iter()
                .map(|(lit_array, ambient_array)| {
                    let (bright, dim) = if from_ambient {
                        (ambient_array, lit_array)
                    } else {
                        (lit_array, ambient_array)
                    };
                    pika_tracer::Gray::new(
                        bright.nrows(),
                        bright.ncols(),
                        bright
                            .iter()
                            .zip(dim.iter())
                            .map(|(b, d)| {
                                let diff = *b as f64 - *d as f64;
                                if clamp { diff.max(0.0) } else { diff }
                            })
                            .collect(),
                    )
                })
                .collect();
            lits = borrowed
                .par_iter()
                .map(|(lit_array, ambient_array)| {
                    let source = if from_ambient {
                        ambient_array
                    } else {
                        lit_array
                    };
                    pika_tracer::Gray::new(
                        source.nrows(),
                        source.ncols(),
                        source.iter().copied().map(|v| v as f64).collect(),
                    )
                })
                .collect();
        } else {
            for (lit_array, ambient_array) in &borrowed {
                let (bright, dim) = if from_ambient {
                    (ambient_array, lit_array)
                } else {
                    (lit_array, ambient_array)
                };
                patterns.push(pika_tracer::Gray::new(
                    bright.nrows(),
                    bright.ncols(),
                    bright
                        .iter()
                        .zip(dim.iter())
                        .map(|(b, d)| {
                            let diff = *b as f64 - *d as f64;
                            if clamp { diff.max(0.0) } else { diff }
                        })
                        .collect(),
                ));
                let source = if from_ambient {
                    ambient_array
                } else {
                    lit_array
                };
                lits.push(pika_tracer::Gray::new(
                    source.nrows(),
                    source.ncols(),
                    source.iter().copied().map(|v| v as f64).collect(),
                ));
            }
        }
        let (height, width) = shape.unwrap_or((0, 0));
        let control = control_mean.map(|control| {
            let array = control.as_array();
            pika_tracer::Gray::new(
                array.nrows(),
                array.ncols(),
                array.iter().copied().collect(),
            )
        });
        Ok((patterns, lits, control, width, height))
    }

    /// The summarize phase, whole, in one call: lit/ambient periods in,
    /// the scene summary out. This is the single crossing the straight
    /// pipeline makes (CLAUDE.md, 2026-12-03): the difference, the
    /// scene's own threshold, the axis, the per-line measurement,
    /// their merging across observations, the tracing and the repeat
    /// all happen inside the engine, in Rust, with no Python stage in
    /// between. `tools/pika_scene.py`'s `summarize_patterns` is the
    /// prototype this is pinned against; it stays the harness view.
    ///
    /// `lit_frames` and `ambient_frames` are parallel lists of whole
    /// GREY frames, one pair per observation. `camera_bit` routes the
    /// period's difference to one IR camera's view (see
    /// `grays_from_frames`); None keeps the merged difference. Returns
    /// the summary dict with the prototype's keys (min_signal,
    /// signal_level, line_axis, shape, threshold_sweep,
    /// lines_per_observation, lines, tracks with `repeat`, control,
    /// pattern_mean, pattern_max, clipped pixels, profile numbers); the
    /// recording-derived `meta` fields stay with the harness that knows
    /// them.
    #[pyfunction]
    #[pyo3(signature = (lit_frames, ambient_frames, *, min_signal = None,
                        saturated_at = 250.0, min_prominence = 8.0,
                        min_separation = 4, trace = true, tracer = "lines",
                        control_mean = None, camera_bit = None))]
    fn pika_summarize<'py>(
        py: Python<'py>,
        lit_frames: Vec<PyArrayLike2<'py, u8, AllowTypeChange>>,
        ambient_frames: Vec<PyArrayLike2<'py, u8, AllowTypeChange>>,
        min_signal: Option<f64>,
        saturated_at: f64,
        min_prominence: f64,
        min_separation: usize,
        trace: bool,
        tracer: &str,
        control_mean: Option<PyArrayLike2<'py, f64, AllowTypeChange>>,
        camera_bit: Option<i32>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let (patterns, lits, control, width, height) = grays_from_frames(
            &lit_frames,
            &ambient_frames,
            control_mean.as_ref(),
            camera_bit,
        )?;
        let control_given = control_mean.is_some();
        let tracer = tracer.to_owned();
        let summary = py.detach(move || {
            crate::pika_summary::summarize(
                &patterns,
                &lits,
                width,
                height,
                min_signal,
                saturated_at,
                min_prominence,
                min_separation,
                trace,
                &tracer,
                control.as_ref(),
            )
        });
        let dict = PyDict::new(py);
        dict.set_item("min_signal", summary.min_signal)?;
        dict.set_item("min_signal_given", summary.min_signal_given)?;
        dict.set_item("saturated_at", summary.saturated_at)?;
        dict.set_item("min_prominence", summary.min_prominence)?;
        dict.set_item("min_separation", summary.min_separation)?;
        dict.set_item("pattern_mean", summary.pattern_mean)?;
        dict.set_item(
            "signal_level",
            match summary.signal_level {
                Some(level) => level.into_pyobject(py)?.into_any(),
                None => py.None().into_bound(py),
            },
        )?;
        dict.set_item("pattern_max", summary.pattern_max)?;
        dict.set_item("clipped_pixels", summary.clipped_pixels)?;
        dict.set_item("lit_clipped_pixels", summary.lit_clipped_pixels)?;
        let shape_dict = PyDict::new(py);
        shape_dict.set_item("blobs", summary.shape.blobs)?;
        shape_dict.set_item(
            "line_like",
            summary.shape.fields.as_ref().map_or(false, |f| f.line_like),
        )?;
        if let Some(fields) = summary.shape.fields.as_ref() {
            shape_dict.set_item("median_area", fields.median_area)?;
            shape_dict.set_item("median_span", fields.median_span)?;
            shape_dict.set_item("median_height", fields.median_height)?;
            shape_dict.set_item("widest_span", fields.widest_span)?;
            shape_dict.set_item("tallest_height", fields.tallest_height)?;
            shape_dict.set_item("widest_span_fraction", fields.widest_span_fraction)?;
            shape_dict.set_item("orientation", &fields.orientation)?;
            shape_dict.set_item("median_elongation", fields.median_elongation)?;
            shape_dict.set_item(
                "median_neighbour_distance",
                match fields.median_neighbour_distance {
                    Some(distance) => distance.into_pyobject(py)?.into_any(),
                    None => py.None().into_bound(py),
                },
            )?;
        } else if let Some(note) = summary.shape.note.as_ref() {
            shape_dict.set_item("note", note)?;
        }
        dict.set_item("shape", shape_dict)?;
        dict.set_item("line_axis", &summary.line_axis)?;
        dict.set_item("line_axis_note", &summary.line_axis_note)?;
        dict.set_item("rows_with_signal", summary.rows_with_signal)?;
        dict.set_item("profile_median", summary.profile_median)?;
        dict.set_item("profile_widest", summary.profile_widest)?;
        let sweep = PyList::empty(py);
        for row in &summary.threshold_sweep {
            let entry = PyDict::new(py);
            entry.set_item("multiple", row.multiple)?;
            entry.set_item("threshold", row.threshold)?;
            entry.set_item("rows_with_signal", row.rows_with_signal)?;
            entry.set_item("median_width", row.median_width)?;
            entry.set_item("widest_row", row.widest_row)?;
            entry.set_item("peaks", row.peaks)?;
            sweep.append(entry)?;
        }
        dict.set_item("threshold_sweep", sweep)?;
        dict.set_item("lines_per_observation", summary.lines_per_observation)?;
        let fans = PyList::empty(py);
        for fan in &summary.fan_phases {
            let entry = PyDict::new(py);
            entry.set_item("spacing", fan.spacing)?;
            entry.set_item("offset", fan.offset)?;
            entry.set_item(
                "rms",
                match fan.rms {
                    Some(value) => value.into_pyobject(py)?.into_any(),
                    None => py.None().into_bound(py),
                },
            )?;
            entry.set_item("observations", fan.observations.clone())?;
            entry.set_item("mean_lines", fan.mean_lines)?;
            fans.append(entry)?;
        }
        dict.set_item("fan_phases", fans)?;
        dict.set_item(
            "fan_dominant",
            match summary.fan_dominant {
                Some(index) => index.into_pyobject(py)?.into_any(),
                None => py.None().into_bound(py),
            },
        )?;
        dict.set_item(
            "fan_selected",
            match summary.fan_selected {
                Some(index) => index.into_pyobject(py)?.into_any(),
                None => py.None().into_bound(py),
            },
        )?;
        dict.set_item("fan_unclassified", summary.fan_unclassified.clone())?;
        // No control given: the prototype's control key is None, and a
        // reader branches on it - "the difference is then the whole
        // difference, standing offsets included".
        if !control_given {
            dict.set_item("control", py.None())?;
        } else {
            let control_dict = PyDict::new(py);
            control_dict.set_item(
                "correlation",
                match summary.control.correlation {
                    Some(value) => value.into_pyobject(py)?.into_any(),
                    None => py.None().into_bound(py),
                },
            )?;
            control_dict.set_item(
                "pattern_mean_after",
                match summary.control.pattern_mean_after {
                    Some(value) => value.into_pyobject(py)?.into_any(),
                    None => py.None().into_bound(py),
                },
            )?;
            dict.set_item("control", control_dict)?;
        }
        let lines = PyList::empty(py);
        for line in &summary.lines {
            let entry = PyDict::new(py);
            entry.set_item("center", line.center)?;
            entry.set_item("window", (line.window.0, line.window.1))?;
            entry.set_item("observations", line.observations)?;
            entry.set_item("columns", line.columns)?;
            entry.set_item("first_column", line.first_column)?;
            entry.set_item("last_column", line.last_column)?;
            entry.set_item("median_row", line.median_row)?;
            entry.set_item("min_row", line.min_row)?;
            entry.set_item("max_row", line.max_row)?;
            let profile = PyDict::new(py);
            for (column, row) in &line.profile {
                profile.set_item(*column, *row)?;
            }
            entry.set_item("profile", profile)?;
            entry.set_item("saturated_columns", line.saturated_columns)?;
            entry.set_item("peak_signal", line.peak_signal)?;
            lines.append(entry)?;
        }
        dict.set_item("lines", lines)?;
        let tracks = PyList::empty(py);
        for (track, repeat) in &summary.tracks {
            let entry = PyDict::new(py);
            match track {
                crate::pika_summary::SummaryTrack::Band(band) => {
                    let points: Vec<[f64; 2]> = band.points.iter().map(|p| [p.0, p.1]).collect();
                    let rows: Vec<[f64; 2]> = band.rows.iter().map(|p| [p.0, p.1]).collect();
                    entry.set_item("points", PyList::new(py, points)?)?;
                    entry.set_item("rows", PyList::new(py, rows)?)?;
                    entry.set_item("row_step", band.row_step)?;
                    entry.set_item("span", band.span)?;
                    entry.set_item("width", band.width)?;
                    entry.set_item("mid", band.mid)?;
                    entry.set_item("mid_along", band.mid_along)?;
                    entry.set_item("drift", band.drift)?;
                    entry.set_item("slope", band.slope)?;
                    entry.set_item("residual", band.residual)?;
                    entry.set_item("peak", band.peak)?;
                    entry.set_item("weak", band.weak)?;
                    entry.set_item("ambiguous", band.ambiguous)?;
                    entry.set_item("clipped", band.clipped)?;
                    entry.set_item("id", band.id)?;
                }
                crate::pika_summary::SummaryTrack::Curve(curve) => {
                    let samples: Vec<[f64; 2]> = curve.points.iter().map(|p| [p.0, p.1]).collect();
                    entry.set_item("points", PyList::new(py, samples.clone())?)?;
                    entry.set_item("rows", PyList::new(py, samples)?)?;
                    entry.set_item("row_step", curve.row_step)?;
                    entry.set_item("span", curve.span)?;
                    entry.set_item("width", curve.width)?;
                    entry.set_item("mid", curve.mid)?;
                    entry.set_item("mid_along", curve.mid_along)?;
                    entry.set_item("drift", curve.drift)?;
                    entry.set_item("slope", curve.slope)?;
                    entry.set_item("residual", curve.residual)?;
                    entry.set_item("peak", curve.peak)?;
                    entry.set_item("weak", 0)?;
                    entry.set_item("ambiguous", 0)?;
                    entry.set_item("clipped", 0)?;
                    entry.set_item("arc", curve.arc)?;
                    entry.set_item("id", curve.id)?;
                    let breaks: Vec<[f64; 4]> = curve.breaks.clone();
                    entry.set_item("breaks", PyList::new(py, breaks)?)?;
                }
            }
            let repeat_dict = PyDict::new(py);
            repeat_dict.set_item("observations", repeat.observations)?;
            repeat_dict.set_item("spread", repeat.spread)?;
            repeat_dict.set_item("std", repeat.std)?;
            entry.set_item("repeat", repeat_dict)?;
            tracks.append(entry)?;
        }
        dict.set_item("tracks", tracks)?;
        Ok(dict)
    }

    /// The reconstruct phase, whole, in one call: lit/ambient periods
    /// and a calibration in, 3-D points or a reasoned refusal out. The
    /// summarize phase runs first, inside the same call, then the
    /// identity decoding and the triangulation, with no Python stage
    /// in between (CLAUDE.md, 2026-12-03: a phase runs end-to-end in
    /// one language). `tools/pika_depth.py`'s `reconstruct` is the
    /// prototype this is pinned against.
    ///
    /// `calibration` is a path to the calibration JSON, or the parsed
    /// dict. `distance_mm` is the scene's tape reading, when there is
    /// one: it measures the per-point error and anchors the position
    /// assignment, and reconstructs nothing itself. `source` names the
    /// scene for the points' provenance. `settings_signature` is the
    /// scene's device-settings signature - preset and read-back as
    /// sorted JSON, what `_settings_signature` builds in the
    /// prototype; None when the scene carries none, which then only
    /// matches a calibration carrying none. `camera_bit` routes the
    /// period's difference to one IR camera's view before the phase
    /// runs (see `grays_from_frames`): on a two-camera run each camera
    /// is summarized and triangulated on its own lines, which is what
    /// the offline `summaries_by_camera` does per camera. None keeps
    /// the historical merged difference.
    #[pyfunction]
    #[pyo3(signature = (lit_frames, ambient_frames, calibration, *,
                        min_signal = None, saturated_at = 250.0,
                        min_prominence = 8.0, min_separation = 4,
                        trace = true, tracer = "lines", control_mean = None,
                        distance_mm = None, source = None,
                        settings_signature = None, camera_bit = None))]
    fn pika_reconstruct<'py>(
        py: Python<'py>,
        lit_frames: Vec<PyArrayLike2<'py, u8, AllowTypeChange>>,
        ambient_frames: Vec<PyArrayLike2<'py, u8, AllowTypeChange>>,
        calibration: Bound<'py, PyAny>,
        min_signal: Option<f64>,
        saturated_at: f64,
        min_prominence: f64,
        min_separation: usize,
        trace: bool,
        tracer: &str,
        control_mean: Option<PyArrayLike2<'py, f64, AllowTypeChange>>,
        distance_mm: Option<f64>,
        source: Option<&str>,
        settings_signature: Option<&str>,
        camera_bit: Option<i32>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let (patterns, lits, control, width, height) = grays_from_frames(
            &lit_frames,
            &ambient_frames,
            control_mean.as_ref(),
            camera_bit,
        )?;
        let text = if calibration.is_instance_of::<pyo3::types::PyString>() {
            let path = calibration.extract::<String>()?;
            std::fs::read_to_string(&path).map_err(|error| {
                PyOSError::new_err(format!("cannot read the calibration {path}: {error}"))
            })?
        } else {
            // A dict goes through Python's json so the calibration
            // arrives as text either way; the engine then owns one
            // parser for it.
            py.import("json")?
                .call_method1("dumps", (&calibration,))?
                .extract::<String>()?
        };
        let calibration = crate::pika_reconstruct::Calibration::from_json(&text)
            .map_err(PyValueError::new_err)?;
        let tracer = tracer.to_owned();
        let source = source.unwrap_or("?").to_owned();
        let settings_signature = settings_signature.map(str::to_owned);
        // The whole phase - difference, summary, decode, triangulation -
        // runs detached from the interpreter (pyo3 0.30 detach), so a live window's frame delivery
        // never queues behind a reconstruction.
        let reconstruction = py.detach(move || {
            let summary = crate::pika_summary::summarize(
                &patterns,
                &lits,
                width,
                height,
                min_signal,
                saturated_at,
                min_prominence,
                min_separation,
                trace,
                &tracer,
                control.as_ref(),
            );
            crate::pika_reconstruct::reconstruct_scene(
                &summary,
                &calibration,
                distance_mm,
                Some((width, height)),
                &source,
                settings_signature.as_deref(),
                camera_bit,
            )
        });
        let dict = PyDict::new(py);
        dict.set_item("status", &reconstruction.status)?;
        // Only a calibration that knows the cameras names one; the
        // single blended model's output carries no such key, exactly
        // as it never did.
        if let Some(name) = &reconstruction.camera {
            dict.set_item("camera", name)?;
        }
        let points = PyList::empty(py);
        for point in &reconstruction.points {
            let entry = PyDict::new(py);
            entry.set_item("identity", &point.identity)?;
            entry.set_item("track_id", point.track_id)?;
            entry.set_item("along", point.along)?;
            entry.set_item("across", point.across)?;
            entry.set_item("row", point.row)?;
            entry.set_item("column", point.column)?;
            entry.set_item("depth_mm", point.depth_mm)?;
            entry.set_item("within_row_support", point.within_row_support)?;
            entry.set_item("source", &point.source)?;
            if let Some((x, y, z)) = point.xyz {
                entry.set_item("x_mm", x)?;
                entry.set_item("y_mm", y)?;
                entry.set_item("z_mm", z)?;
            }
            if let Some(error) = point.distance_error_mm {
                entry.set_item("distance_error_mm", error)?;
            }
            points.append(entry)?;
        }
        dict.set_item("points", points)?;
        let rejected = PyList::empty(py);
        for rejection in &reconstruction.rejected {
            let entry = PyDict::new(py);
            entry.set_item(
                "identity",
                match rejection.identity.as_deref() {
                    Some(identity) => identity.into_pyobject(py)?.into_any(),
                    None => py.None().into_bound(py),
                },
            )?;
            entry.set_item("along", rejection.along)?;
            entry.set_item("across", rejection.across)?;
            entry.set_item("reason", &rejection.reason)?;
            rejected.append(entry)?;
        }
        dict.set_item("rejected", rejected)?;
        let counts = PyDict::new(py);
        for (reason, n) in &reconstruction.counts {
            counts.set_item(reason, *n)?;
        }
        dict.set_item("counts", counts)?;
        // Depths of samples whose only fault was the range gate: not
        // points, a distance estimate - the gauge uses it when a whole
        // scene inverts outside the calibrated range.
        dict.set_item("depth_estimates", &reconstruction.depth_estimates)?;
        dict.set_item("problems", &reconstruction.problems)?;
        if let Some(camera) = reconstruction.camera.as_ref() {
            dict.set_item("camera", camera)?;
        }
        if let Some(matching) = reconstruction.matching.as_ref() {
            let matching_dict = PyDict::new(py);
            matching_dict.set_item("traced", matching.traced)?;
            matching_dict.set_item("fitted", matching.fitted)?;
            matching_dict.set_item("matched", matching.matched)?;
            matching_dict.set_item("by_position", matching.by_position)?;
            // Fix 2's drop report: what position matching could not
            // place is counted here instead of refusing the scene.
            matching_dict.set_item("dropped", matching.dropped)?;
            matching_dict.set_item("dropped_ids", &matching.dropped_ids)?;
            dict.set_item("matching", matching_dict)?;
        }
        Ok(dict)
    }
    /// Line stereo, whole, in one call: two IR camera views in, a point
    /// cloud in the left camera's frame out. The stereo phase - trace both
    /// frames' lines, match them across the rig's epipolar geometry,
    /// triangulate - runs end to end here with no Python stage in between
    /// (CLAUDE.md, 2026-12-03), detached from the interpreter so a live
    /// window's frame delivery never queues behind it.
    ///
    /// `left` and `right` are the two cameras' views (u8 frames, the same
    /// shape); the rig is the stereo calibration shipped in resources/,
    /// embedded at compile time. The rig is not symmetric - swapping the
    /// two cameras mis-triangulates - so the caller pairs them by content
    /// (which ordering actually lands lines on the other camera's epipolar
    /// curves), not by a metadata tag. `min_signal` is the tracer's signal
    /// floor for both frames; real IR captures peak far below a synthetic
    /// scene's amplitude, so the default suits bench captures, not the
    /// 2500-amplitude test scenes.
    #[pyfunction]
    #[pyo3(signature = (left, right, *, min_signal = 60.0,
                        max_epipolar_px = 3.0, max_gap_mm = 2.0,
                        track_dedup_px = 10.0, depth_range_mm = None,
                        width_refine = false, adaptive_floor = None,
                        trace_seed_strength = None))]
    fn pika_line_stereo<'py>(
        py: Python<'py>,
        left: PyArrayLike2<'py, u8, AllowTypeChange>,
        right: PyArrayLike2<'py, u8, AllowTypeChange>,
        min_signal: f64,
        max_epipolar_px: f64,
        max_gap_mm: f64,
        track_dedup_px: f64,
        depth_range_mm: Option<(f64, f64)>,
        width_refine: bool,
        adaptive_floor: Option<(f64, usize, f64, f64)>,
        trace_seed_strength: Option<f64>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let left_array = left.as_array();
        let right_array = right.as_array();
        let (rows, cols) = (left_array.nrows(), left_array.ncols());
        if (right_array.nrows(), right_array.ncols()) != (rows, cols) {
            return Err(PyValueError::new_err(format!(
                "the two camera views are {}x{} and {}x{}; line stereo \
                 needs the same shape",
                rows,
                cols,
                right_array.nrows(),
                right_array.ncols()
            )));
        }
        let left_gray =
            pika_tracer::Gray::new(rows, cols, left_array.iter().map(|&v| v as f64).collect());
        let right_gray =
            pika_tracer::Gray::new(rows, cols, right_array.iter().map(|&v| v as f64).collect());
        let rig = crate::pika_stereo::PikaStereo::from_resource();
        let mut config = crate::pika_line_stereo::LineStereoConfig::default();
        config.trace_min_signal = min_signal;
        config.max_epipolar_px = max_epipolar_px;
        config.max_gap_mm = max_gap_mm;
        config.track_dedup_px = track_dedup_px;
        config.width_refine = width_refine;
        config.adaptive_floor = adaptive_floor
            .map(|(k, block, lo, hi)| crate::pika_tracer::AdaptiveFloor { k, block, lo, hi });
        config.trace_seed_strength = trace_seed_strength;
        if let Some(range) = depth_range_mm {
            config.depth_range_mm = range;
        }
        let result = py.detach(move || {
            crate::pika_line_stereo::line_stereo(&left_gray, &right_gray, &rig, &config)
        });
        let dict = PyDict::new(py);
        let points = PyList::empty(py);
        for m in &result.matches {
            let entry = PyDict::new(py);
            entry.set_item("x_mm", m.point[0])?;
            entry.set_item("y_mm", m.point[1])?;
            entry.set_item("z_mm", m.point[2])?;
            // The gauge reads depth_mm; in the left camera's frame the
            // triangulated z is that depth.
            entry.set_item("depth_mm", m.point[2])?;
            entry.set_item("column", m.left_pixel.0)?;
            entry.set_item("row", m.left_pixel.1)?;
            entry.set_item("track_id", m.track)?;
            entry.set_item("gap_mm", m.gap_mm)?;
            points.append(entry)?;
        }
        dict.set_item("points", points)?;
        dict.set_item("coverage", result.coverage)?;
        dict.set_item("tracks_left", result.tracks_left)?;
        dict.set_item("tracks_right", result.tracks_right)?;
        dict.set_item("short_tracks", result.short_tracks)?;
        dict.set_item("median_depth_mm", result.median_depth_mm())?;
        // Which track assignment produced the matches: "continuous"
        // (the smoothness-regularized DP), "epipolar" (the fallback) or
        // "none". Observability only, as the chosen camera is.
        dict.set_item("track_assignment", result.track_assignment)?;
        let per_track = PyList::empty(py);
        for t in &result.per_track {
            let entry = PyDict::new(py);
            entry.set_item("track", t.track)?;
            entry.set_item("samples", t.samples)?;
            entry.set_item("matched", t.matched)?;
            entry.set_item("rejected_gap", t.rejected_gap)?;
            entry.set_item("unmatched", t.unmatched)?;
            entry.set_item("median_depth_mm", t.median_depth_mm)?;
            per_track.append(entry)?;
        }
        dict.set_item("per_track", per_track)?;
        Ok(dict)
    }

    /// "speckle-lit" is the combination measured on the bench to produce the
    /// alternation in level the depth camera's two buffers per period show; the
    /// others are the
    /// single emitters, kept so a scan can be taken with one of them and the
    /// difference read back to say what each contributes.
    /// The illumination presets PikaSensor.illuminate() takes, by name.
    #[pyfunction]
    fn pika_illumination_presets() -> Vec<&'static str> {
        crate::pika::preset_names()
    }

    /// The sensors this machine can be asked for right now, by the key the
    /// device list uses for each: "mock" always, "pop4" when a POP 4 is on
    /// USB, "pika" when a Pika's depth node is. Opening one that is not here
    /// raises OSError saying why.
    #[pyfunction]
    fn available_sensors() -> Vec<&'static str> {
        let mut found = vec!["mock"];
        if hw::Pop4Sensor::present() {
            found.push("pop4");
        }
        if hw::PikaSensor::present() {
            found.push("pika");
        }
        found
    }

    /// A surface handed back to Python: vertices, their normals, and the
    /// triples of indices that make its triangles.
    type Surface<'py> = (
        Bound<'py, PyArray2<f32>>,
        Bound<'py, PyArray2<f32>>,
        Bound<'py, PyArray2<u32>>,
    );

    /// A cloud handed back to Python: its points, colours and normals.
    type Cloud<'py> = (
        Bound<'py, PyArray2<f32>>,
        Bound<'py, PyArray2<u8>>,
        Bound<'py, PyArray2<f32>>,
    );

    /// A cloud's points, colours and normals, as three numpy arrays.
    fn cloud_into_py<'py>(py: Python<'py>, cloud: &processing::Cloud) -> PyResult<Cloud<'py>> {
        let n = cloud.points.len();
        let rgb: Vec<u8> = cloud.colors.iter().copied().flatten().collect();
        let normals: Vec<f32> = cloud.normals.iter().flat_map(|v| [v.x, v.y, v.z]).collect();
        Ok((
            into_array(py, flatten(&cloud.points))?,
            PyArray1::from_vec(py, rgb).reshape([n, 3])?,
            into_array(py, normals)?,
        ))
    }

    /// The rows of an (N, 3) uint8 array, after checking its shape.
    fn colour_rows(
        array: &PyArrayLike2<'_, u8, AllowTypeChange>,
        points: usize,
    ) -> PyResult<Vec<[u8; 3]>> {
        let view = array.as_array();
        if view.ncols() != 3 || view.nrows() != points {
            return Err(PyValueError::new_err(format!(
                "colors must have shape ({points}, 3), got {:?}",
                view.shape()
            )));
        }
        if let Some(flat) = view.as_slice() {
            return Ok(flat.as_chunks::<3>().0.to_vec());
        }
        Ok(view
            .rows()
            .into_iter()
            .map(|r| [r[0], r[1], r[2]])
            .collect())
    }

    /// Builds one point cloud out of a scan's frames.
    ///
    /// Each frame is aligned onto the model built so far, with point-to-plane
    /// ICP against the Qt app's own tracker, and merged into it, thinned to
    /// one point per voxel. The first frame becomes the model and fixes the
    /// axes the rest are placed in. A frame that cannot be placed is left out
    /// rather than smeared across the model, and add() says so.
    #[pyclass(frozen)]
    struct Fusion {
        // Adding from one thread while the GUI reads the model from another
        // takes turns instead of racing.
        fusion: Mutex<fusion::Fusion>,
        model_points: AtomicU64,
    }

    #[pymethods]
    impl Fusion {
        #[new]
        #[pyo3(signature = (voxel_mm = 1.0))]
        fn new(voxel_mm: f32) -> PyResult<Self> {
            let fusion = fusion::Fusion::new(voxel_mm)
                .map_err(|e| PyValueError::new_err(e.what().to_owned()))?;
            Ok(Self {
                fusion: Mutex::new(fusion),
                model_points: AtomicU64::new(0),
            })
        }

        /// Aligns an (N, 3) frame onto the model and merges it, carrying its
        /// colours and normals across. Returns how it sat: whether it was
        /// merged, the share of its points on the model's surface, their RMS
        /// distance in millimetres, and the points in the model afterwards.
        ///
        /// With `depth_mm`, the frame's (height, width) depth image, the
        /// view is kept for building a surface later, if the scanner has
        /// moved far enough since the last one kept.
        #[pyo3(signature = (points, colors, normals, depth_mm = None))]
        fn add<'py>(
            &self,
            py: Python<'py>,
            points: PyArrayLike2<'py, f32, AllowTypeChange>,
            colors: PyArrayLike2<'py, u8, AllowTypeChange>,
            normals: PyArrayLike2<'py, f32, AllowTypeChange>,
            depth_mm: Option<PyArrayLike2<'py, u16>>,
        ) -> PyResult<Bound<'py, PyDict>> {
            // depth_mm is TypeMustMatch on purpose, where points/colors/normals
            // are AllowTypeChange: it is the one argument carrying a metric
            // measurement. Probed on 2026-12-03, AllowTypeChange accepted a
            // float depth image and cast it elementwise into u16 - a negative
            // float came back as a huge positive one (numpy's invalid-value
            // cast, RuntimeWarning and no error), i.e. a depth of -1 mm could
            // be kept as a view at 65535 mm. Truncation the caller never
            // asked for and nothing downstream can undo. A wrong dtype here
            // is now a TypeError, and the call sites all pass u16 already.
            // Copied while attached: other Python threads may change the
            // arrays once the GIL is released.
            let frame = processing::Cloud {
                points: triples(&points, "points")?,
                colors: colour_rows(&colors, points.as_array().nrows())?,
                normals: triples(&normals, "normals")?,
            };
            if frame.normals.len() != frame.points.len() {
                return Err(PyValueError::new_err(format!(
                    "normals must match points, got {} normals for {} points",
                    frame.normals.len(),
                    frame.points.len()
                )));
            }
            let view = depth_mm.map(|image| {
                let grid = image.as_array();
                (
                    grid.iter().copied().collect::<Vec<u16>>(),
                    grid.ncols() as u32,
                    grid.nrows() as u32,
                )
            });
            let fit = py
                .detach(|| {
                    let mut fusion = self.locked();
                    let fit = fusion.add(&frame)?;
                    if fit.merged
                        && let Some((depth, width, height)) = view
                    {
                        fusion.keep_view(&depth, width, height);
                    }
                    Ok::<_, fusion::FusionError>(fit)
                })
                .map_err(|e| PyValueError::new_err(e.to_string()))?;
            self.model_points.store(fit.model_points, Ordering::Relaxed);
            let result = PyDict::new(py);
            result.set_item("merged", fit.merged)?;
            result.set_item("overlap", fit.overlap)?;
            result.set_item("rmse_mm", fit.rmse_mm)?;
            result.set_item("model_points", fit.model_points)?;
            Ok(result)
        }

        /// The model so far, as an (N, 3) float32 array of millimetres in the
        /// first frame's axes, and its (N, 3) uint8 colours.
        fn cloud<'py>(&self, py: Python<'py>) -> PyResult<Cloud<'py>> {
            let copied = py.detach(|| self.locked().cloud().clone());
            cloud_into_py(py, &copied)
        }

        /// Melts the depth views kept during the scan into one closed
        /// surface over the model: its (N, 3) float32 vertices in
        /// millimetres, an (N, 3) unit normal each, and an (M, 3) uint32
        /// index per triangle. `intrinsics` is the depth camera's fx, fy,
        /// cx, cy. Comes back empty when there is nothing to build from.
        #[pyo3(signature = (intrinsics, voxel_mm = 1.0, smoothing = 8))]
        fn surface<'py>(
            &self,
            py: Python<'py>,
            intrinsics: (f64, f64, f64, f64),
            voxel_mm: f32,
            smoothing: i32,
        ) -> PyResult<Surface<'py>> {
            let (fx, fy, cx, cy) = intrinsics;
            let built = py
                .detach(|| self.locked().surface([fx, fy, cx, cy], voxel_mm, smoothing))
                .map_err(|e| PyValueError::new_err(e.what().to_owned()))?;
            let triangles = built.triangles();
            Ok((
                into_array(py, flatten(&built.vertices))?,
                into_array(py, built.normals)?,
                PyArray1::from_vec(py, built.indices).reshape([triangles, 3])?,
            ))
        }

        /// How many depth views are being held for the surface.
        #[getter]
        fn views(&self) -> usize {
            self.locked().views()
        }

        /// Throws the model away and starts again.
        fn clear(&self, py: Python<'_>) {
            py.detach(|| self.locked().clear());
            self.model_points.store(0, Ordering::Relaxed);
        }

        #[getter]
        fn model_points(&self) -> u64 {
            self.model_points.load(Ordering::Relaxed)
        }

        /// Frames handed over, and of those, the ones that were merged.
        #[getter]
        fn frames(&self) -> u64 {
            self.locked().frames()
        }

        #[getter]
        fn merged(&self) -> u64 {
            self.locked().merged()
        }
    }

    impl Fusion {
        fn locked(&self) -> std::sync::MutexGuard<'_, fusion::Fusion> {
            self.fusion.lock().unwrap_or_else(PoisonError::into_inner)
        }
    }

    #[pymethods]
    impl Frame {
        fn __repr__(&self, py: Python<'_>) -> String {
            let points = self.points.bind(py).shape()[0];
            let size = self.ir.bind(py).shape();
            format!(
                "Frame(index={}, points={points}, {}x{} pixels)",
                self.index, size[1], size[0]
            )
        }
    }

    /// Thins an (N, 3) array of points to one point per cube of edge voxel_mm:
    /// the centroid of the points inside it. Points with a NaN or infinite
    /// coordinate are dropped.
    #[pyfunction]
    fn voxel_downsample<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        voxel_mm: f32,
    ) -> PyResult<Bound<'py, PyArray2<f32>>> {
        // Copied while attached: other Python threads may change the array
        // once the GIL is released.
        let cloud: Vec<Point3<f32>> = triples(&points, "points")?;
        let xyz = py
            .detach(|| processing::voxel_downsample(&cloud, voxel_mm).map(|p| flatten(&p)))
            .map_err(value_error)?;
        into_array(py, xyz)
    }

    /// Thins a cloud to one point per cube of edge `voxel_mm`, keeping each
    /// point's colour and normal with it: a cube's centroid takes the average
    /// of the colours of the points inside it, and their summed normal
    /// renormalised.
    ///
    /// Unlike `voxel_downsample`, which answers with points alone and so
    /// leaves a caller to guess what happened to the rest of the cloud, this
    /// hands back all three in step: a dict of "points" (N, 3) float32,
    /// "colors" (N, 3) uint8 and "normals" (N, 3) float32, one row of each per
    /// surviving point. Colours and normals must have one row per point.
    #[pyfunction]
    #[pyo3(signature = (points, colors, normals, voxel_mm))]
    fn simplify_cloud<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        colors: PyArrayLike2<'py, u8, AllowTypeChange>,
        normals: PyArrayLike2<'py, f32, AllowTypeChange>,
        voxel_mm: f32,
    ) -> PyResult<Bound<'py, PyDict>> {
        // Refused before the cloud is copied, so a mistyped size costs nothing.
        check_voxel_size(Some(voxel_mm))?;
        let rows = points.as_array().nrows();
        let cloud = processing::Cloud {
            points: triples(&points, "points")?,
            colors: colour_rows(&colors, rows)?,
            normals: triples(&normals, "normals")?,
        };
        // Averaging a cube's normals needs one per point; without that the
        // rows would no longer describe the points they are handed back with.
        if cloud.normals.len() != cloud.points.len() {
            return Err(PyValueError::new_err(format!(
                "normals must match points, got {} normals for {} points",
                cloud.normals.len(),
                cloud.points.len()
            )));
        }
        let thinned = py
            .detach(|| processing::voxel_downsample_cloud(&cloud, voxel_mm))
            .map_err(value_error)?;
        let (kept, kept_colors, kept_normals) = cloud_into_py(py, &thinned)?;
        let found = PyDict::new(py);
        found.set_item("points", kept)?;
        found.set_item("colors", kept_colors)?;
        found.set_item("normals", kept_normals)?;
        Ok(found)
    }

    /// Roughly how far apart neighbouring points are, in millimetres.
    ///
    /// Judged from how many points share a 10 mm cube, so it needs no order in
    /// the cloud and answers for a sparse scan and a dense one alike. A caller
    /// choosing a voxel size to thin to, or a distance at which two points
    /// still count as joined, works from this rather than from a number that
    /// only suits one scan.
    #[pyfunction]
    fn typical_spacing<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
    ) -> PyResult<f32> {
        let cloud: Vec<Point3<f32>> = triples(&points, "points")?;
        py.detach(move || processing::typical_spacing(&cloud))
            .map_err(value_error)
    }

    /// Fits the plane with the most support to a cloud with RANSAC: points
    /// (N, 3) in millimetres and their unit normals (N, 3), with candidates
    /// (indices into them) limiting the fit to some of the points. A point
    /// supports the plane if it lies within threshold_mm of it and its normal
    /// agrees. Returns None if no plane has min_inliers points, or a dict: the
    /// plane's normal, facing the sensor, and origin (the inliers' centroid);
    /// two axes in the plane and the inliers' extent along each, from the
    /// origin; the inliers' indices, the indices the fit claims (the inliers
    /// and the noise beside them), and the inliers' rms_mm distance from it.
    #[pyfunction]
    #[pyo3(signature = (
        points, normals, candidates = None, *,
        threshold_mm = 1.5, iterations = 2000, min_inliers = 200, seed = 0,
    ))]
    #[allow(clippy::too_many_arguments)]
    fn fit_plane<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        normals: PyArrayLike2<'py, f32, AllowTypeChange>,
        candidates: Option<PyArrayLike1<'py, u32, AllowTypeChange>>,
        threshold_mm: f32,
        iterations: u32,
        min_inliers: usize,
        seed: u64,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let (cloud, directions, candidates) = fit_input(&points, &normals, candidates)?;
        let settings = ransac(threshold_mm, iterations, min_inliers, seed)?;
        let Some(fit) =
            py.detach(|| fitting::fit_plane(&cloud, &directions, &candidates, settings))
        else {
            return Ok(None);
        };
        let [u, v] = fit.axes;
        let [(u0, u1), (v0, v1)] = fit.extent;
        let result = PyDict::new(py);
        result.set_item("normal", PyArray1::from_slice(py, fit.normal.as_slice()))?;
        result.set_item(
            "origin",
            PyArray1::from_slice(py, fit.origin.coords.as_slice()),
        )?;
        result.set_item(
            "axes",
            PyArray1::from_vec(py, [u, v].iter().flat_map(|a| [a.x, a.y, a.z]).collect())
                .reshape([2, 3])?,
        )?;
        result.set_item(
            "extent",
            PyArray1::from_vec(py, vec![u0, u1, v0, v1]).reshape([2, 2])?,
        )?;
        result.set_item("inliers", PyArray1::from_vec(py, fit.inliers))?;
        result.set_item("claimed", PyArray1::from_vec(py, fit.claimed))?;
        result.set_item("rms_mm", fit.rms_mm)?;
        Ok(Some(result))
    }

    /// Fits the cylinder with the most support to a cloud with RANSAC, as
    /// fit_plane() does: the convex side of one, seen from outside, with a
    /// radius between radius_mm[0] and radius_mm[1]. Returns None if no
    /// cylinder has min_inliers points, or a dict: the cylinder's unit axis
    /// and its base (the point on the axis level with the lowest inlier),
    /// its radius_mm and height_mm (the inliers' extent along the axis), and
    /// inliers, claimed and rms_mm as fit_plane() gives them.
    #[pyfunction]
    #[pyo3(signature = (
        points, normals, candidates = None, *, radius_mm = (2.0, 1000.0),
        threshold_mm = 1.5, iterations = 2000, min_inliers = 200, seed = 0,
    ))]
    #[allow(clippy::too_many_arguments)]
    fn fit_cylinder<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        normals: PyArrayLike2<'py, f32, AllowTypeChange>,
        candidates: Option<PyArrayLike1<'py, u32, AllowTypeChange>>,
        radius_mm: (f32, f32),
        threshold_mm: f32,
        iterations: u32,
        min_inliers: usize,
        seed: u64,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let (cloud, directions, candidates) = fit_input(&points, &normals, candidates)?;
        let settings = ransac(threshold_mm, iterations, min_inliers, seed)?;
        let (lo, hi) = radius_mm;
        if !(lo.is_finite() && hi.is_finite() && 0.0 < lo && lo <= hi) {
            return Err(PyValueError::new_err(format!(
                "radius_mm must be two finite radii, 0 < low <= high, got ({lo}, {hi})"
            )));
        }
        let Some(fit) = py.detach(|| {
            fitting::fit_cylinder(&cloud, &directions, &candidates, settings, radius_mm)
        }) else {
            return Ok(None);
        };
        let result = PyDict::new(py);
        result.set_item("axis", PyArray1::from_slice(py, fit.axis.as_slice()))?;
        result.set_item("base", PyArray1::from_slice(py, fit.base.coords.as_slice()))?;
        result.set_item("radius_mm", fit.radius_mm)?;
        result.set_item("height_mm", fit.height_mm)?;
        result.set_item("inliers", PyArray1::from_vec(py, fit.inliers))?;
        result.set_item("claimed", PyArray1::from_vec(py, fit.claimed))?;
        result.set_item("rms_mm", fit.rms_mm)?;
        Ok(Some(result))
    }

    /// A cloud's points, normals and candidates, copied out of their arrays
    /// and checked against each other.
    #[allow(clippy::type_complexity)]
    fn fit_input(
        points: &PyArrayLike2<'_, f32, AllowTypeChange>,
        normals: &PyArrayLike2<'_, f32, AllowTypeChange>,
        candidates: Option<PyArrayLike1<'_, u32, AllowTypeChange>>,
    ) -> PyResult<(Vec<Point3<f32>>, Vec<Vector3<f32>>, Vec<u32>)> {
        let cloud: Vec<Point3<f32>> = triples(points, "points")?;
        let directions: Vec<Vector3<f32>> = triples(normals, "normals")?;
        if directions.len() != cloud.len() {
            return Err(PyValueError::new_err(format!(
                "normals must match points, got {} normals for {} points",
                directions.len(),
                cloud.len()
            )));
        }
        let n = u32::try_from(cloud.len())
            .map_err(|_| PyValueError::new_err("a cloud may hold at most 2^32 - 1 points"))?;
        let candidates = match candidates {
            None => (0..n).collect(),
            Some(indices) => indices.as_array().to_vec(),
        };
        if let Some(&bad) = candidates.iter().find(|&&k| k >= n) {
            return Err(PyValueError::new_err(format!(
                "candidate {bad} is out of range for {n} points"
            )));
        }
        Ok((cloud, directions, candidates))
    }

    fn ransac(
        threshold_mm: f32,
        iterations: u32,
        min_inliers: usize,
        seed: u64,
    ) -> PyResult<fitting::Ransac> {
        if !(threshold_mm.is_finite() && threshold_mm > 0.0) || iterations == 0 {
            return Err(PyValueError::new_err(format!(
                "threshold_mm must be positive and finite and iterations at least 1, \
                 got {threshold_mm} and {iterations}"
            )));
        }
        Ok(fitting::Ransac {
            threshold_mm,
            iterations,
            min_inliers,
            seed,
        })
    }

    /// The rows of an (N, 3) array as points or vectors, after checking its shape.
    fn triples<T: From<[f32; 3]>>(
        array: &PyArrayLike2<'_, f32, AllowTypeChange>,
        name: &str,
    ) -> PyResult<Vec<T>> {
        let view = array.as_array();
        if view.ncols() != 3 {
            return Err(PyValueError::new_err(format!(
                "{name} must have shape (N, 3), got {:?}",
                view.shape()
            )));
        }
        // Walked in one go when the array lies flat in memory, which every
        // cloud this module hands out does: a bounds check per coordinate
        // adds up over the millions of points in a scan.
        if let Some(flat) = view.as_slice() {
            return Ok(flat
                .as_chunks::<3>()
                .0
                .iter()
                .map(|c| T::from(*c))
                .collect());
        }
        Ok(view
            .rows()
            .into_iter()
            .map(|r| T::from([r[0], r[1], r[2]]))
            .collect())
    }

    /// Report on the Vulkan compute layer: whether a loader and a
    /// matching device exist here, what device was chosen, and whether
    /// the seam's smoke kernel ran bit-exact on it. `ALL3DSCAN_VULKAN=0`
    /// disables the layer; `ALL3DSCAN_VULKAN_DEVICE=gpu|cpu|any` picks
    /// the device class (default `gpu`, so a headless box reports
    /// `available: false` rather than quietly running llvmpipe and
    /// calling the numbers GPU numbers).
    #[pyfunction]
    fn vulkan_status(py: Python<'_>) -> PyResult<Py<PyDict>> {
        compute::vulkan_status(py)
    }

    #[pymodule_init]
    fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
        // Every array this module returns needs numpy; without it, fail here
        // with an ImportError rather than in the middle of a capture.
        m.py().import("numpy")?;
        m.add("__version__", env!("CARGO_PKG_VERSION"))
    }

    fn value_error(e: ProcessingError) -> PyErr {
        PyValueError::new_err(e.to_string())
    }

    /// Refuses a bad voxel size before a frame is captured, so that the
    /// frame is not taken and then thrown away.
    fn check_voxel_size(voxel_mm: Option<f32>) -> PyResult<()> {
        voxel_mm.map_or(Ok(()), |size| {
            processing::check_voxel_size(size).map_err(value_error)
        })
    }

    /// Works out a unit normal for each point of a cloud that has no order
    /// to it — one read from a file, rather than laid out as a depth
    /// camera's pixels.
    ///
    /// Each normal is the direction its neighbours within radius_mm are
    /// least spread in, turned to face `towards` (the sensor's direction,
    /// (0, 0, -1) by default). A point with too few neighbours to judge gets
    /// a zero normal rather than a made-up one.
    #[pyfunction]
    #[pyo3(signature = (points, radius_mm = 3.0, towards = (0.0, 0.0, -1.0)))]
    fn estimate_normals<'py>(
        py: Python<'py>,
        points: PyArrayLike2<'py, f32, AllowTypeChange>,
        radius_mm: f32,
        towards: (f32, f32, f32),
    ) -> PyResult<Bound<'py, PyArray2<f32>>> {
        let cloud: Vec<Point3<f32>> = triples(&points, "points")?;
        let facing = Vector3::new(towards.0, towards.1, towards.2);
        let normals = py
            .detach(move || processing::estimate_normals(&cloud, radius_mm, facing))
            .map_err(value_error)?;
        into_array(py, normals.iter().flat_map(|n| [n.x, n.y, n.z]).collect())
    }

    /// Reads a scan file that another tool or another scanner wrote.
    ///
    /// Takes .ply, .obj, .stl, .pcd, .asc, .xyz, .pts, .txt and .p3, working
    /// out which from the name and, failing that, from what is inside. Comes
    /// back as a dict: "points" (N, 3) float32, "colors" (N, 3) uint8 or
    /// None, "normals" (N, 3) float32 or None, "triangles" (M, 3) uint32 or
    /// None, and "extent", the (lowest, highest) corner of the box the
    /// points fill — lengths exactly as the file gave them, so a caller can
    /// see from the extent whether it was written in metres.
    #[pyfunction]
    fn read_scan<'py>(py: Python<'py>, path: &str) -> PyResult<Bound<'py, PyDict>> {
        let owned = path.to_owned();
        let scene = py
            .detach(move || interchange::read(std::path::Path::new(&owned)))
            .map_err(scan_file_error)?;
        let n = scene.points.len();
        // Before the arrays below move the scene's parts out of it.
        let extent = scene
            .extent()
            .map(|(low, high)| ((low.x, low.y, low.z), (high.x, high.y, high.z)));
        let found = PyDict::new(py);
        found.set_item("points", into_array(py, flatten(&scene.points))?)?;
        found.set_item(
            "colors",
            if scene.has_colors() {
                let rgb: Vec<u8> = scene.colors.iter().copied().flatten().collect();
                Some(PyArray1::from_vec(py, rgb).reshape([n, 3])?)
            } else {
                None
            },
        )?;
        found.set_item(
            "normals",
            if scene.has_normals() {
                let normals: Vec<f32> =
                    scene.normals.iter().flat_map(|v| [v.x, v.y, v.z]).collect();
                Some(into_array(py, normals)?)
            } else {
                None
            },
        )?;
        let triangles = scene.triangles();
        found.set_item(
            "triangles",
            if triangles > 0 {
                Some(PyArray1::from_vec(py, scene.indices).reshape([triangles, 3])?)
            } else {
                None
            },
        )?;
        found.set_item("extent", extent)?;
        Ok(found)
    }

    /// Writes a scan for another tool to open.
    ///
    /// `format` is one of the names scan_formats() gives, or None to take it
    /// from the path's extension. Triangles are (M, 3) indices into the
    /// points; passing them to a format that holds no mesh drops them, and
    /// passing none to STL, which holds nothing else, is an error.
    #[pyfunction]
    #[pyo3(signature = (path, points, colors = None, normals = None, triangles = None, format = None))]
    fn write_scan(
        py: Python<'_>,
        path: &str,
        points: PyArrayLike2<'_, f32, AllowTypeChange>,
        colors: Option<PyArrayLike2<'_, u8, AllowTypeChange>>,
        normals: Option<PyArrayLike2<'_, f32, AllowTypeChange>>,
        triangles: Option<PyArrayLike2<'_, u32, AllowTypeChange>>,
        format: Option<&str>,
    ) -> PyResult<String> {
        let scene = interchange::Scene {
            points: triples(&points, "points")?,
            colors: match &colors {
                Some(rgb) => colour_rows(rgb, points.shape()[0])?,
                None => Vec::new(),
            },
            normals: match &normals {
                Some(n) => triples(n, "normals")?,
                None => Vec::new(),
            },
            indices: match &triangles {
                Some(faces) => {
                    let shape = faces.shape();
                    if shape.len() != 2 || shape[1] != 3 {
                        return Err(PyValueError::new_err(format!(
                            "triangles must be an (M, 3) array, got {shape:?}"
                        )));
                    }
                    faces.as_array().iter().copied().collect()
                }
                None => Vec::new(),
            },
        };
        let chosen = match format {
            Some(name) => Some(named_format(name)?),
            None => None,
        };
        let owned = path.to_owned();
        let written = py
            .detach(move || {
                let path = std::path::Path::new(&owned);
                let path = match chosen {
                    Some(f) if interchange::Format::of_path(path) != Some(f) => {
                        interchange::with_extension(path, f)
                    }
                    _ => path.to_path_buf(),
                };
                interchange::write(&path, &scene, chosen).map(|()| path)
            })
            .map_err(scan_file_error)?;
        Ok(written.display().to_string())
    }

    /// The formats write_scan() takes: each a (name, what it is, file
    /// extension, whether it keeps triangles, whether it keeps colour).
    #[pyfunction]
    fn scan_formats() -> Vec<(&'static str, &'static str, &'static str, bool, bool)> {
        use interchange::Format;
        [
            (
                Format::Ply,
                "ply",
                "PLY, binary — points, colour, normals and mesh",
            ),
            (
                Format::PlyText,
                "ply-text",
                "PLY, text — the same, readable",
            ),
            (
                Format::Stl,
                "stl",
                "STL, binary — a mesh on its own, for printing",
            ),
            (Format::StlText, "stl-text", "STL, text"),
            (Format::Obj, "obj", "OBJ — a mesh or a cloud, widely read"),
            (Format::Pcd, "pcd", "PCD — the point cloud format of PCL"),
            (Format::Asc, "asc", "Plain columns of numbers"),
        ]
        .into_iter()
        .map(|(format, name, what)| {
            (
                name,
                what,
                match format {
                    Format::Ply | Format::PlyText => "ply",
                    Format::Stl | Format::StlText => "stl",
                    Format::Obj => "obj",
                    Format::Pcd => "pcd",
                    Format::Asc => "asc",
                },
                format.keeps_triangles(),
                format.keeps_colors(),
            )
        })
        .collect()
    }

    fn named_format(name: &str) -> PyResult<interchange::Format> {
        use interchange::Format;
        Ok(match name {
            "ply" => Format::Ply,
            "ply-text" => Format::PlyText,
            "stl" => Format::Stl,
            "stl-text" => Format::StlText,
            "obj" => Format::Obj,
            "pcd" => Format::Pcd,
            "asc" => Format::Asc,
            other => {
                return Err(PyValueError::new_err(format!(
                    "{other} is not a scan format: try ply, ply-text, stl, stl-text, \
                     obj, pcd or asc"
                )));
            }
        })
    }

    /// A file that would not read or write, as the Python error that fits
    /// it: something the caller got wrong, or something the disk did.
    fn scan_file_error(why: interchange::InterchangeError) -> PyErr {
        use interchange::InterchangeError;
        match why {
            InterchangeError::Io(_) => PyOSError::new_err(why.to_string()),
            _ => PyValueError::new_err(why.to_string()),
        }
    }

    fn flatten(points: &[Point3<f32>]) -> Vec<f32> {
        points.iter().flat_map(|p| [p.x, p.y, p.z]).collect()
    }

    /// Hands x, y, z triples to numpy as an (N, 3) array without copying them.
    fn into_array(py: Python<'_>, xyz: Vec<f32>) -> PyResult<Bound<'_, PyArray2<f32>>> {
        let n = xyz.len() / 3;
        PyArray1::from_vec(py, xyz).reshape([n, 3])
    }
}
