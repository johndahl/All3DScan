# nlohmann/json, as vendored here

JSON for Modern C++, by Niels Lohmann. All3DScan uses it to read
`resources/devices.json` and to exchange JSON with the Python pipeline worker
(`src/usb/UsbDevice.cpp`, `src/bridge/PythonWorker.cpp`,
`src/processing/ScanPipeline.cpp`).

It is vendored rather than required as a system package because it is not
packaged under every distribution the project is built on: on the development
machine there is no system `nlohmann/json` and no system CMake package for it,
so a build that demanded one would fail there.

## Where it came from

- Upstream: <https://github.com/nlohmann/json>
- Version **3.12.0**, stated in the header itself (`NLOHMANN_JSON_VERSION_*`,
  and the banner at the top of `json.hpp`). The upstream tag is `v3.12.0`.
- Only `include/nlohmann/json.hpp` is kept — the single-header amalgamation,
  953 KB, which is the whole of what the project includes. Upstream's tests,
  docs, benchmarks and CMake project files are not here.
- `cmake/nlohmann_jsonConfig.cmake` is **not upstream's**. It is a small
  hand-written shim in this repository that defines the
  `nlohmann_json::nlohmann_json` imported target against the vendored
  `include/`, so `find_package(nlohmann_json REQUIRED)` in the top-level
  `CMakeLists.txt` resolves without the upstream CMake project.

Nothing in `json.hpp` has been edited.

## Licence

**MIT**, "SPDX-License-Identifier: MIT", "SPDX-FileCopyrightText: 2013 - 2025
Niels Lohmann" — stated at the top of the vendored header. MIT is compatible
with All3DScan's own MIT licence. The copyright notice and licence identifier
travel in the header of the file itself, which is what a distribution needs to
reproduce.

## What has and has not been checked

Checked: the version string and SPDX header in the vendored file; that it is
the unmodified single-header amalgamation by size and banner; that it compiles
under the project's C++ standard in both build paths (CMake, and `engine_rust`'s
`build.rs` which compiles `src/usb/UsbDevice.cpp`).

Not checked: the library's internals. It is a widely used, well-regarded
single-header library, and that is the basis for trusting it; it is not an
audit.
