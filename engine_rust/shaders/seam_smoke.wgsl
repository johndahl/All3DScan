// The compute seam's placeholder workload (milestone 11b).
//
// 11b builds the Vulkan machinery - device choice, buffers, dispatch -
// and needs *some* kernel to prove the machinery end to end without
// claiming a real workload. Exact integer addition is the honest
// choice: its expected output is bit-exact by definition, so a
// mismatch can only be the machinery's fault, never the shader math's.
// The real workloads (Fusion TSDF integration, then the ridge
// detector) arrive in 11c/11d as new .wgsl files beside this one.

@group(0)
@binding(0)
var<storage, read> a: array<i32>;

@group(0)
@binding(1)
var<storage, read> b: array<i32>;

@group(0)
@binding(2)
var<storage, read_write> out: array<i32>;

@compute
@workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let i = gid.x;
    if (i < u32(arrayLength(&out))) {
        out[i] = a[i] + b[i];
    }
}
