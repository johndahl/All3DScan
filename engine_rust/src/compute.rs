//! The Vulkan compute seam (milestone 11b).
//!
//! This is the machinery every GPU workload plugs into: loader
//! discovery, device choice, persistent host-visible buffers, shader
//! modules built from the SPIR-V that `build.rs` compiles from
//! `shaders/*.wgsl`, and a compute dispatch. It is deliberately small
//! and deliberately boring: one command buffer per dispatch, buffers
//! host-visible, mapped for the buffer's whole life, no suballocator,
//! no async. Offline workloads at current sizes are dominated by the
//! work, not the submission, and 11e says numbers before tuning - if a
//! real workload ever shows submission overhead, the fix lands here
//! with a measurement behind it.
//!
//! Two honesty rules this layer keeps:
//!
//! * The Vulkan loader is optional at *run time*, never at build time.
//!   `Entry::load()` failing is a normal outcome reported through
//!   `vulkan_status()`; nothing else in the engine changes.
//! * The CPU path stays the oracle. This module does not choose
//!   itself: callers ask for it, and every workload's parity test
//!   (11c/11d) compares against the CPU implementation, under the
//!   Adreno *and* under llvmpipe.
//!
//! Device choice: the env var `ALL3DSCAN_VULKAN` set to `0` disables
//! the layer entirely. `ALL3DSCAN_VULKAN_DEVICE` selects among
//! `gpu` (default - discrete or integrated only, so CI machines
//! without a GPU simply report unavailable), `cpu` (the llvmpipe
//! software device, for parity runs where no GPU is meant to be
//! blamed or credited), and `any` (first device with a compute queue,
//! whatever it is).

use ash::vk;
use pyo3::prelude::*;
use pyo3::types::PyDict;

/// The smoke kernel's SPIR-V, compiled from shaders/seam_smoke.wgsl by
/// build.rs. It is the only shader 11b ships; real workloads arrive as
/// sibling files and sibling `include_bytes!` entries.
pub const SEAM_SMOKE_SPV: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/seam_smoke.spv"));

/// Vulkan's SPIR-V magic word, checked before a blob reaches a driver.
const SPIRV_MAGIC: u32 = 0x0723_0203;

fn cstring_name(raw: &[std::ffi::c_char]) -> String {
    let bytes: Vec<u8> = raw
        .iter()
        .take_while(|b| **b != 0)
        .map(|b| *b as u8)
        .collect();
    String::from_utf8_lossy(&bytes).into_owned()
}

fn device_type_name(kind: vk::PhysicalDeviceType) -> &'static str {
    match kind {
        vk::PhysicalDeviceType::DISCRETE_GPU => "discrete_gpu",
        vk::PhysicalDeviceType::INTEGRATED_GPU => "integrated_gpu",
        vk::PhysicalDeviceType::CPU => "cpu",
        vk::PhysicalDeviceType::OTHER => "other",
        _ => "unknown",
    }
}

/// Which physical devices the layer may pick. The default is GPU-only
/// so a headless box without a GPU reports "unavailable" rather than
/// quietly measuring llvmpipe and calling it a GPU number.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Selection {
    Gpu,
    Cpu,
    Any,
}

fn selection_from_env() -> Selection {
    match std::env::var("ALL3DSCAN_VULKAN_DEVICE").as_deref() {
        Ok("cpu") => Selection::Cpu,
        Ok("any") => Selection::Any,
        _ => Selection::Gpu,
    }
}

fn wanted(kind: vk::PhysicalDeviceType, selection: Selection) -> bool {
    match selection {
        Selection::Cpu => matches!(
            kind,
            vk::PhysicalDeviceType::CPU | vk::PhysicalDeviceType::OTHER
        ),
        Selection::Any => true,
        Selection::Gpu => matches!(
            kind,
            vk::PhysicalDeviceType::DISCRETE_GPU | vk::PhysicalDeviceType::INTEGRATED_GPU
        ),
    }
}

/// One device buffer, host-visible coherent and mapped for its whole
/// life. Integrated GPUs (the Adreno here) share physical memory
/// anyway, and software devices require host visibility; a real
/// discrete card would want a staging dance, which 11e measures
/// before adding.
pub struct DeviceBuffer {
    device: ash::Device,
    buffer: vk::Buffer,
    memory: vk::DeviceMemory,
    mapped: *mut u8,
    size: usize,
}

impl DeviceBuffer {
    fn new(
        device: &ash::Device,
        physical: vk::PhysicalDevice,
        instance: &ash::Instance,
        bytes: &[u8],
    ) -> Result<Self, String> {
        let size = bytes.len().max(1);
        let create = vk::BufferCreateInfo {
            size: size as vk::DeviceSize,
            usage: vk::BufferUsageFlags::STORAGE_BUFFER | vk::BufferUsageFlags::TRANSFER_DST,
            ..Default::default()
        };
        let buffer = unsafe { device.create_buffer(&create, None) }
            .map_err(|e| format!("create_buffer: {e:?}"))?;
        let requirements = unsafe { device.get_buffer_memory_requirements(buffer) };
        let properties = unsafe { instance.get_physical_device_memory_properties(physical) };
        let index = (0..properties.memory_type_count)
            .filter(|kind| requirements.memory_type_bits & (1u32 << kind) != 0)
            .find(|kind| {
                let flags = properties.memory_types[*kind as usize].property_flags;
                flags.contains(vk::MemoryPropertyFlags::HOST_VISIBLE)
                    && flags.contains(vk::MemoryPropertyFlags::HOST_COHERENT)
            })
            .ok_or("no host-visible coherent memory type")?;
        let allocate = vk::MemoryAllocateInfo {
            allocation_size: requirements.size,
            memory_type_index: index,
            ..Default::default()
        };
        let memory = unsafe { device.allocate_memory(&allocate, None) }
            .map_err(|e| format!("allocate_memory: {e:?}"))?;
        unsafe { device.bind_buffer_memory(buffer, memory, 0) }
            .map_err(|e| format!("bind_buffer_memory: {e:?}"))?;
        let mapped =
            unsafe { device.map_memory(memory, 0, vk::WHOLE_SIZE, vk::MemoryMapFlags::empty()) }
                .map_err(|e| format!("map_memory: {e:?}"))? as *mut u8;
        unsafe { std::ptr::copy_nonoverlapping(bytes.as_ptr(), mapped, bytes.len()) };
        Ok(Self {
            device: device.clone(),
            buffer,
            memory,
            mapped,
            size,
        })
    }

    pub fn contents(&self) -> Vec<u8> {
        let mut out = vec![0u8; self.size];
        unsafe { std::ptr::copy_nonoverlapping(self.mapped, out.as_mut_ptr(), self.size) };
        out
    }
}

impl Drop for DeviceBuffer {
    fn drop(&mut self) {
        unsafe {
            // free_memory releases any live map along with the memory.
            self.device.destroy_buffer(self.buffer, None);
            self.device.free_memory(self.memory, None);
        }
    }
}

/// A compiled compute pipeline with `bindings` storage-buffer slots in
/// binding order. Descriptor sets come from the pipeline's own pool,
/// reset after every dispatch: one more allocation per call, which no
/// workload here can measure.
pub struct Pipeline {
    device: ash::Device,
    pipeline: vk::Pipeline,
    layout: vk::PipelineLayout,
    set_layout: vk::DescriptorSetLayout,
    pool: vk::DescriptorPool,
    bindings: u32,
}

impl Pipeline {
    fn new(device: &ash::Device, spv: &[u8], bindings: u32) -> Result<Self, String> {
        if spv.len() % 4 != 0 {
            return Err("SPIR-V is not a whole number of words".to_string());
        }
        let words: Vec<u32> = spv
            .chunks_exact(4)
            .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
            .collect();
        if words.first() != Some(&SPIRV_MAGIC) {
            return Err("SPIR-V magic number missing - the blob is corrupt".to_string());
        }
        let module = unsafe {
            device.create_shader_module(
                &vk::ShaderModuleCreateInfo {
                    p_code: words.as_ptr(),
                    code_size: words.len() * 4,
                    ..Default::default()
                },
                None,
            )
        }
        .map_err(|e| format!("create_shader_module: {e:?}"))?;
        let binding_layout: Vec<vk::DescriptorSetLayoutBinding> = (0..bindings)
            .map(|slot| vk::DescriptorSetLayoutBinding {
                binding: slot,
                descriptor_type: vk::DescriptorType::STORAGE_BUFFER,
                descriptor_count: 1,
                stage_flags: vk::ShaderStageFlags::COMPUTE,
                ..Default::default()
            })
            .collect();
        let set_layout = unsafe {
            device.create_descriptor_set_layout(
                &vk::DescriptorSetLayoutCreateInfo {
                    p_bindings: binding_layout.as_ptr(),
                    binding_count: binding_layout.len() as u32,
                    ..Default::default()
                },
                None,
            )
        }
        .map_err(|e| format!("create_descriptor_set_layout: {e:?}"))?;
        let layout = unsafe {
            device.create_pipeline_layout(
                &vk::PipelineLayoutCreateInfo {
                    p_set_layouts: std::slice::from_ref(&set_layout).as_ptr(),
                    set_layout_count: 1,
                    ..Default::default()
                },
                None,
            )
        }
        .map_err(|e| format!("create_pipeline_layout: {e:?}"))?;
        let stage = vk::PipelineShaderStageCreateInfo {
            stage: vk::ShaderStageFlags::COMPUTE,
            module,
            p_name: c"main".as_ptr(),
            ..Default::default()
        };
        let created = unsafe {
            device.create_compute_pipelines(
                vk::PipelineCache::null(),
                &[vk::ComputePipelineCreateInfo {
                    stage,
                    layout,
                    ..Default::default()
                }],
                None,
            )
        };
        // The shader module is only needed to build the pipeline; the
        // pipeline keeps its own copy. Destroy it in every path.
        unsafe { device.destroy_shader_module(module, None) };
        let pipeline = match created {
            Ok(mut pipelines) => pipelines.pop().ok_or("no pipeline produced")?,
            Err((_, e)) => Err(format!("create_compute_pipelines: {e:?}"))?,
        };
        let pool_sizes = [vk::DescriptorPoolSize {
            ty: vk::DescriptorType::STORAGE_BUFFER,
            descriptor_count: bindings,
            ..Default::default()
        }];
        let pool = unsafe {
            device.create_descriptor_pool(
                &vk::DescriptorPoolCreateInfo {
                    max_sets: 1,
                    pool_size_count: pool_sizes.len() as u32,
                    p_pool_sizes: pool_sizes.as_ptr(),
                    ..Default::default()
                },
                None,
            )
        }
        .map_err(|e| format!("create_descriptor_pool: {e:?}"))?;
        Ok(Self {
            device: device.clone(),
            pipeline,
            layout,
            set_layout,
            pool,
            bindings,
        })
    }
}

impl Drop for Pipeline {
    fn drop(&mut self) {
        unsafe {
            self.device.destroy_descriptor_pool(self.pool, None);
            self.device.destroy_pipeline(self.pipeline, None);
            self.device.destroy_pipeline_layout(self.layout, None);
            self.device
                .destroy_descriptor_set_layout(self.set_layout, None);
        }
    }
}

pub struct ComputeDevice {
    entry: ash::Entry,
    instance: ash::Instance,
    device: ash::Device,
    physical: vk::PhysicalDevice,
    queue: vk::Queue,
    queue_family: u32,
    command_pool: vk::CommandPool,
    fence: vk::Fence,
    name: String,
    kind: &'static str,
}

impl ComputeDevice {
    /// Open the loader and the chosen device. Every failure is a plain
    /// string the status dict can show; none of them is fatal to the
    /// process, which is the whole point of the seam.
    pub fn open(selection: Selection) -> Result<Self, String> {
        let disabled = std::env::var("ALL3DSCAN_VULKAN").as_deref() == Ok("0");
        Self::open_with(selection, disabled)
    }

    fn open_with(selection: Selection, disabled: bool) -> Result<Self, String> {
        if disabled {
            return Err("disabled by ALL3DSCAN_VULKAN=0".to_string());
        }
        // dlopen'ing the loader is the unsafe part only in ash's view:
        // every function pointer we then take comes from the loader
        // itself, and a loader that cannot supply the core entries
        // fails the load rather than poisoning anything.
        let entry = unsafe { ash::Entry::load() }
            .map_err(|_| "no Vulkan loader (libvulkan.so.1) on this system".to_string())?;
        let app = vk::ApplicationInfo {
            p_application_name: c"All3DScan".as_ptr(),
            api_version: vk::API_VERSION_1_1,
            ..Default::default()
        };
        let instance = unsafe {
            entry.create_instance(
                &vk::InstanceCreateInfo {
                    p_application_info: &app,
                    ..Default::default()
                },
                None,
            )
        }
        .map_err(|e| format!("create_instance: {e:?}"))?;
        let physicals = unsafe { instance.enumerate_physical_devices() }
            .map_err(|e| format!("enumerate_physical_devices: {e:?}"))?;
        let mut chosen: Option<(vk::PhysicalDevice, vk::PhysicalDeviceType, u32)> = None;
        for physical in physicals {
            let properties = unsafe { instance.get_physical_device_properties(physical) };
            if !wanted(properties.device_type, selection) {
                continue;
            }
            let families =
                unsafe { instance.get_physical_device_queue_family_properties(physical) };
            if let Some(family) = families
                .iter()
                .position(|f| f.queue_flags.contains(vk::QueueFlags::COMPUTE) && f.queue_count > 0)
            {
                chosen = Some((physical, properties.device_type, family as u32));
                break;
            }
        }
        let (physical, kind, queue_family) =
            chosen.ok_or("no device with a compute queue matches the selection")?;
        let priority = [1.0f32];
        let queue_infos = [vk::DeviceQueueCreateInfo {
            queue_family_index: queue_family,
            queue_count: priority.len() as u32,
            p_queue_priorities: priority.as_ptr(),
            ..Default::default()
        }];
        let device = unsafe {
            instance.create_device(
                physical,
                &vk::DeviceCreateInfo {
                    p_queue_create_infos: queue_infos.as_ptr(),
                    queue_create_info_count: queue_infos.len() as u32,
                    ..Default::default()
                },
                None,
            )
        }
        .map_err(|e| format!("create_device: {e:?}"))?;
        let queue = unsafe { device.get_device_queue(queue_family, 0) };
        let command_pool = unsafe {
            device.create_command_pool(
                &vk::CommandPoolCreateInfo {
                    queue_family_index: queue_family,
                    flags: vk::CommandPoolCreateFlags::RESET_COMMAND_BUFFER,
                    ..Default::default()
                },
                None,
            )
        }
        .map_err(|e| format!("create_command_pool: {e:?}"))?;
        let fence = unsafe { device.create_fence(&vk::FenceCreateInfo::default(), None) }
            .map_err(|e| format!("create_fence: {e:?}"))?;
        let name =
            cstring_name(&unsafe { instance.get_physical_device_properties(physical) }.device_name);
        Ok(Self {
            entry,
            instance,
            device,
            physical,
            queue,
            queue_family,
            command_pool,
            fence,
            name,
            kind: device_type_name(kind),
        })
    }

    pub fn device_name(&self) -> &str {
        &self.name
    }

    pub fn device_kind(&self) -> &'static str {
        self.kind
    }

    pub fn buffer(&self, bytes: &[u8]) -> Result<DeviceBuffer, String> {
        DeviceBuffer::new(&self.device, self.physical, &self.instance, bytes)
    }

    pub fn pipeline(&self, spv: &[u8], bindings: u32) -> Result<Pipeline, String> {
        Pipeline::new(&self.device, spv, bindings)
    }

    /// Run `pipeline` over `buffers` (binding order) in `workgroups`
    /// x 1 x 1 groups, and block until done. Buffers are the
    /// persistently mapped ones, so the result is readable through
    /// `contents()` the moment this returns.
    pub fn run(
        &self,
        pipeline: &Pipeline,
        workgroups: u32,
        buffers: &[&DeviceBuffer],
    ) -> Result<(), String> {
        if buffers.len() as u32 != pipeline.bindings {
            return Err(format!(
                "pipeline expects {} bindings, got {}",
                pipeline.bindings,
                buffers.len()
            ));
        }
        let sets = unsafe {
            self.device
                .allocate_descriptor_sets(&vk::DescriptorSetAllocateInfo {
                    descriptor_pool: pipeline.pool,
                    descriptor_set_count: 1,
                    p_set_layouts: std::slice::from_ref(&pipeline.set_layout).as_ptr(),
                    ..Default::default()
                })
        }
        .map_err(|e| format!("allocate_descriptor_sets: {e:?}"))?;
        let infos: Vec<vk::DescriptorBufferInfo> = buffers
            .iter()
            .map(|buffer| vk::DescriptorBufferInfo {
                buffer: buffer.buffer,
                offset: 0,
                range: vk::WHOLE_SIZE,
                ..Default::default()
            })
            .collect();
        let writes: Vec<vk::WriteDescriptorSet> = infos
            .iter()
            .enumerate()
            .map(|(slot, info)| vk::WriteDescriptorSet {
                dst_set: sets[0],
                dst_binding: slot as u32,
                descriptor_count: 1,
                descriptor_type: vk::DescriptorType::STORAGE_BUFFER,
                p_buffer_info: std::slice::from_ref(info).as_ptr(),
                ..Default::default()
            })
            .collect();
        unsafe {
            self.device.update_descriptor_sets(&writes, &[]);
            let commands = self
                .device
                .allocate_command_buffers(&vk::CommandBufferAllocateInfo {
                    command_pool: self.command_pool,
                    level: vk::CommandBufferLevel::PRIMARY,
                    command_buffer_count: 1,
                    ..Default::default()
                })
                .map_err(|e| format!("allocate_command_buffers: {e:?}"))?;
            let command = commands[0];
            self.device
                .begin_command_buffer(
                    command,
                    &vk::CommandBufferBeginInfo {
                        flags: vk::CommandBufferUsageFlags::ONE_TIME_SUBMIT,
                        ..Default::default()
                    },
                )
                .map_err(|e| format!("begin_command_buffer: {e:?}"))?;
            self.device.cmd_bind_pipeline(
                command,
                vk::PipelineBindPoint::COMPUTE,
                pipeline.pipeline,
            );
            self.device.cmd_bind_descriptor_sets(
                command,
                vk::PipelineBindPoint::COMPUTE,
                pipeline.layout,
                0,
                &sets,
                &[],
            );
            self.device.cmd_dispatch(command, workgroups, 1, 1);
            self.device
                .end_command_buffer(command)
                .map_err(|e| format!("end_command_buffer: {e:?}"))?;
            self.device
                .reset_fences(std::slice::from_ref(&self.fence))
                .map_err(|e| format!("reset_fences: {e:?}"))?;
            self.device
                .queue_submit(
                    self.queue,
                    &[vk::SubmitInfo {
                        command_buffer_count: 1,
                        p_command_buffers: std::slice::from_ref(&command).as_ptr(),
                        ..Default::default()
                    }],
                    self.fence,
                )
                .map_err(|e| format!("queue_submit: {e:?}"))?;
            self.device
                .wait_for_fences(std::slice::from_ref(&self.fence), true, u64::MAX)
                .map_err(|e| format!("wait_for_fences: {e:?}"))?;
            self.device
                .free_command_buffers(self.command_pool, std::slice::from_ref(&command));
            self.device
                .reset_descriptor_pool(pipeline.pool, vk::DescriptorPoolResetFlags::empty())
                .map_err(|e| format!("reset_descriptor_pool: {e:?}"))?;
        }
        Ok(())
    }

    /// The seam's end-to-end proof: run the smoke kernel (exact i32
    /// addition over 4096 words) and verify every word bit-exactly.
    /// Any mismatch is machinery - the expected result is exact by
    /// definition, WGSL i32 addition wraps on all conformant devices,
    /// and Rust's wrapping_add wraps the same way.
    pub fn smoke(&self) -> Result<bool, String> {
        const N: usize = 4096;
        let mut state: u32 = 0x5EED;
        let mut next = move || {
            state = state.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            (state >> 6) as i32
        };
        let a: Vec<i32> = (0..N).map(|_| next()).collect();
        let b: Vec<i32> = (0..N).map(|_| next()).collect();
        let to_bytes =
            |values: &[i32]| -> Vec<u8> { values.iter().flat_map(|v| v.to_le_bytes()).collect() };
        let buffer_a = self.buffer(&to_bytes(&a))?;
        let buffer_b = self.buffer(&to_bytes(&b))?;
        let buffer_out = self.buffer(&vec![0u8; N * 4])?;
        let pipeline = self.pipeline(SEAM_SMOKE_SPV, 3)?;
        self.run(
            &pipeline,
            (N / 64) as u32,
            &[&buffer_a, &buffer_b, &buffer_out],
        )?;
        let out = buffer_out.contents();
        for (index, expected) in a
            .iter()
            .zip(b.iter())
            .map(|(x, y)| x.wrapping_add(*y))
            .enumerate()
        {
            let got = i32::from_le_bytes([
                out[index * 4],
                out[index * 4 + 1],
                out[index * 4 + 2],
                out[index * 4 + 3],
            ]);
            if got != expected {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

impl Drop for ComputeDevice {
    fn drop(&mut self) {
        unsafe {
            self.device.destroy_fence(self.fence, None);
            self.device.destroy_command_pool(self.command_pool, None);
            self.device.destroy_device(None);
            self.instance.destroy_instance(None);
            // The entry owns the dlopen'd loader; it outlives the
            // instance and device implicitly, and dropping it last is
            // what keeps the function pointers valid until here.
            let _ = &self.entry;
        }
    }
}

/// What the GUI and the CLI report: the dict behind `vulkan_status()`.
/// Running the smoke kernel is part of answering "available" - a
/// driver that creates a device but cannot run a kernel has not been
/// available to anything, and finding that out here is cheaper than
/// finding it out inside a workload.
pub fn vulkan_status(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let status = PyDict::new(py);
    let selection = selection_from_env();
    match ComputeDevice::open(selection) {
        Ok(device) => {
            status.set_item("available", true)?;
            status.set_item("device", device.device_name())?;
            status.set_item("device_type", device.device_kind())?;
            status.set_item(
                "selection",
                match selection {
                    Selection::Cpu => "cpu",
                    Selection::Any => "any",
                    Selection::Gpu => "gpu",
                },
            )?;
            match device.smoke() {
                Ok(exact) => status.set_item("smoke_exact", exact)?,
                Err(error) => status.set_item("smoke_error", error)?,
            }
        }
        Err(reason) => {
            status.set_item("available", false)?;
            status.set_item("reason", reason)?;
        }
    }
    Ok(status.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn smoke_is_exact_on_the_gpu_when_one_exists() {
        match ComputeDevice::open(Selection::Gpu) {
            Ok(device) => {
                assert!(
                    device.smoke().expect("the smoke run itself failed"),
                    "the smoke kernel disagreed with the CPU on {}",
                    device.device_name()
                );
            }
            Err(reason) => eprintln!("skipped: {reason}"),
        }
    }

    #[test]
    fn smoke_is_exact_on_the_software_device_too() {
        // Parity runs are stated against Turnip *and* llvmpipe; the
        // software device has to drive the seam as well as the GPU,
        // or CI without a GPU could not run them at all.
        match ComputeDevice::open(Selection::Cpu) {
            Ok(device) => {
                assert!(
                    device.smoke().expect("the smoke run itself failed"),
                    "the smoke kernel disagreed with the CPU on {}",
                    device.device_name()
                );
            }
            Err(reason) => eprintln!("skipped: {reason}"),
        }
    }

    #[test]
    fn every_open_failure_is_a_string_never_a_panic() {
        // The contract of the layer: unavailable is data, not an
        // exception. ALL3DSCAN_VULKAN=0 exercises the refusal without
        // depending on what drivers the machine happens to have.
        let refusal = ComputeDevice::open_with(Selection::Any, true);
        assert!(matches!(refusal, Err(reason) if reason.contains("ALL3DSCAN_VULKAN")));
    }
}
