# Virtual camera

The Windows DirectShow filter consumes the sidecar's NV12 program. Its
[COM identity](include/solin/virtual_camera/windows_virtual_camera_contract.hpp),
[v3 handshake](include/solin/virtual_camera/virtual_camera_broker_protocol.hpp)
and [v2 shared ring](src/shared_video_frame_channel.cpp) are common to x64
and x86. The broker name is scoped to the user and session. A filter opens
the advertised file read-only and keeps the pipe open for the consumer lease.
A stalled heartbeat or frame sequence switches output to standby. The
[media profiles](windows/directshow_virtual_camera/media_profiles.hpp) support
NV12 and YUY2 at 30 fps.

```mermaid
flowchart LR
    Producer[Sidecar] -->|NV12| Ring[Three shared slots]
    Ring -->|Read only| Filter[DirectShow filter]
    Producer <-->|Broker handshake and lease| Filter
    Filter -->|Negotiated samples| Consumer[Capture application]
```

Run from the checkout root with the project interpreter and CMake. Windows
requires MSVC with both x64 and x86 tools installed.

```sh
python -m tools.native virtual-camera
python -m pytest tests/platform/test_directshow_filter.py tests/unit/test_virtual_camera_packaging.py
```

- Windows builds and tests both Release filters. The isolated DLL under
  `build/native/foundation/virtual-camera-{x64,x86}/test/Release` uses a
  process-specific broker. The harness and broker probe are under
  `build/native/foundation/virtual-camera-{x64,x86}/Release`. The probe accepts an explicit local test pipe and
  either a duration in milliseconds or `--first-frame`. No registration is needed.
- The builder never reserves a production endpoint. Only the standalone
  harness's explicit `--production-broker` mode for installer testing uses
  that endpoint. It requires exclusive ownership before loading the filter.
- Quality uses `--skip-benchmark` for functional tests. The default Windows
  build also checks the adaptation budget. Linux and macOS only run portable
  contract tests.
- The default Windows payload is `build/native/foundation/virtual-camera`.
  To stage directly for the [installer](../../packaging/windows/installer/setup.iss),
  pass `--application-dir build/main.dist` after building the application.
  Both DLLs, [notices](THIRD_PARTY.md) and the verified manifest are staged
  together under `native/virtual-camera` in that directory.
