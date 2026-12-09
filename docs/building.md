# Building and platform requirements

Build targets are Windows x86-64, macOS 13+ on Intel and Apple Silicon, and Linux
x86-64 with glibc 2.43 or newer. Each target requires native runtime and packaged
application qualification before distribution. Generated files are written
under `build/` or `dist/` and must not be committed.

Build recipes generate Qt `.qm` catalogs from versioned `.ts` sources before
packaging; no precompiled catalog is required in the checkout. Wheels use the
same compiler through setuptools, with a pinned PySide6 build dependency for
isolated builds. See [Translations](translations.md#development-and-builds) for
development preparation and the source/distribution resource contract.

`src/solin/qml` is the import root for the named `Solin` and `Solin.Shell`
modules. When adding a named QML type, declare it in its module's `qmldir`.
Source runs and wheels load these files directly. Standalone builds use
`scripts/package_qml_runtime.py` and PySide6's `pyside6-rcc` to embed the same
modules under `qrc:/qt/qml` in `solin/qml/solin-qml.rcc`. The packaged
`--verify-qml-runtime` smoke test opens both modules through the shared QML host
and checks their resource URLs.

Playback and scenes use the supervised libobs sidecar. Source runs and wheel
installations launch its Python module; standalone builds launch the Solin
executable with
`--scene-engine-sidecar`, before importing the GUI or opening a profile.
Each build includes the `pylibobs` Python modules and stages the installed native
runtime under `pylibobs/_libs/<platform>/<architecture>`, including its plugins,
shader resources, dependencies and redistribution notices. Builds copy Solin's
`LICENSE` and `NOTICE` under `licenses/solin`. They also stage
the OBS mux helper beside Solin so recording works in read-only installations;
Windows additionally stages the native encoder probe helpers.

Builds run `scripts/package_libobs_runtime.py` before producing release artifacts.
It validates the runtime files, adjusts private library paths on Linux/macOS and
requires a real packaged IPC handshake, decoded image pixels through preview
egress, media playback progress, heartbeat and clean shutdown. Runtime startup
or missing-plugin failures fail the build. Linux qualification needs a graphics
session; CI uses Xvfb. macOS
qualification runs in the macOS workflow and cannot be established by Windows
tests alone.

Packaged smoke tests also launch the delivered executable in its headless
`--verify-http-runtime` role. A local HTTP server verifies gzip decoding,
streamed responses and HTTP error handling through the production adapter,
without opening the GUI, changing preferences or contacting external services.

The compiled executable also accepts the isolated
`--verify-media-runtime <fixture-directory>` role. Packaged smokes pass
`tests/fixtures/media_extract` and require ordered metadata, frame, video-cover,
audio-cover and absent-cover checks through the delivered Python client and its
production helper locator. The role emits `solin.media-runtime.v1` JSON and exits
after closing its owned extraction processes, before importing Qt or creating
application state. The E2E harness clears PATH, graphics variables and injected
loader paths; the AppImage launcher uses shell builtins for payload discovery.

Titles, durations, embedded cover art, and video thumbnails use Solin's small
`solin-media-extract` executable and the FFmpeg libraries already supplied with
the private libobs runtime. No external `ffprobe` or `ffmpeg` executable is
required. Extraction does not initialize OBS, a graphics session, or a render
context.

## Native media dependencies

Install Python dependencies as described in [Contributing](../CONTRIBUTING.md#before-starting).
The [dependency manifests](../CONTRIBUTING.md#dependencies) define the binding
version used by source runs, CI and delivery. Verified OBS source versions and
digests live in [`scripts/obs_sources.py`](../scripts/obs_sources.py); SDK archives
and checksums live in [`scripts/build_media_extract.py`](../scripts/build_media_extract.py).
Solin builds its extraction helper, playback module and corrected Windows core
separately against that runtime.

When upgrading the binding or OBS runtime:

1. Update the dependency manifests, verified OBS source/archive digests and
   platform requirements together. Inspect the actual release artifacts and
   their native dependencies; wheel tags alone do not establish compatibility.
2. Rebase the ordered native patch series and rerun its behavioral tests. Match
   SDK headers to the loaded FFmpeg ABI; retire corrections only after qualifying
   their upstream replacements.
3. Check plugin discovery, helper locations, framework resources, private loader
   paths and redistribution notices against the new layout. Update the shared
   runtime staging contract rather than adding compatibility copies.
4. Run the [dependency ABI and capability contracts](../tests/contract/test_dependency_contracts.py)
   against the release dependency artifacts. Rebuild and qualify the final layout
   on every target, including packaged IPC, decoded pixels, playback, recording,
   shutdown and upgrade checks. A local dependency override does not qualify the
   artifacts selected by the manifests.

Before running from source or executing the Python suites, install Git, CMake 3.25+
and a C++17 toolchain (MSVC on Windows, Clang on macOS, the Ubuntu build tools on
Linux), then run with the application's Python interpreter:

```text
python scripts/build_media_extract.py
python scripts/build_media_playback.py
```

The build uses `native/media_extract`, writes compiler output under
`build/native/media-extract`, and installs the qualified helper next to the
installed `pylibobs/_libs/<platform>/<architecture>` runtime. It replaces only
Solin's own helper. Linux fills missing dependency files from the same installed
Ubuntu packages without overwriting existing wheel libraries; macOS adds relative
FFmpeg library aliases when necessary. Release recipes run this bootstrap
automatically. Python dependency installation alone does not compile the helper.

The playback build installs `solin-media-source` in the runtime's platform plugin
directory. It compiles a verified subset of the matching OBS sources with the
ordered corrections in [`patches/series.json`](../native/media_playback/patches/series.json).
See the [native module reference](../native/media_playback/README.md) for playback
behavior, regression tests and the upstream retirement procedure. The build
records its source checksum, the hashes of the patches Git applied and the
installed binary in `media-playback-manifest.json`. Packaging requires the module
and its receipt.
Each invocation configures and compiles in a temporary tree under `--build-dir`
(default `build/native/media-playback`). Only that invocation's binaries are
used for qualification and publication. Subsequent builds reuse the verified
downloads in `--cache-dir` and compile in a fresh tree.
Builds targeting the same installed runtime serialize publication with the
packaging snapshot. The next build or packaging run restores the previous files
for each interrupted module publication. Modules whose publication completed
remain installed.
On macOS the same build also installs `solin-recording-audio`. It uses a
macOS 14.2 or newer SDK and targets macOS 13. The recording receipt binds the
qualified binary to both CMake recipes and the target sources and headers listed
in [`build-inputs.txt`](../native/macos_recording_audio/build-inputs.txt). Update
that list when adding or removing target inputs and rebuild after changes. Packaging
checks `macos-recording-audio-manifest.json` and verifies that the packaged
sidecar registers the microphone and system audio sources. Build qualification
uses an invalid device UID to exercise the runtime status reader and the native
`stop_capture` procedure without opening an audio device. Use the
[signed recording check](#signed-macos-system-audio-check) to verify capture.

Windows additionally requires `python scripts/build_obs_runtime.py` with CMake
3.28+ and MSVC x64. This builds the ABI-matched OBS core with the WASAPI monitoring
reserve from [`native/obs_runtime`](../native/obs_runtime/README.md). Original
plugins and dependency DLLs remain supplied by pylibobs. Packaging verifies the
core against `obs-runtime-manifest.json`. Linux and macOS keep their distributed
cores and platform monitoring backends.

Windows x64 and both macOS architectures use the checksum-pinned official OBS
dependencies SDK selected by the extraction builder. SDK binaries are build
inputs only and are never substituted for the installed runtime. Ubuntu 26.04
uses its distribution's `libavcodec-dev`, `libavformat-dev`, `libavutil-dev` and
`libswscale-dev`. See the [extraction ABI contract](../native/media_extract/README.md#build-interface)
for required library versions. The helper checks header and
loaded runtime versions and exports their actual library paths through
`--version`; packaging rejects a mismatched ABI or a library outside the private
runtime.

Successful staging includes `media-extract-manifest.json` beside the helper. The
receipt records protocol, target architecture, compiled/loaded library versions,
relative library paths, SHA-256 hashes, and completed qualification checks. It
contains no build-machine paths. Qualification removes native runtime overrides
so it can only validate the staged dependency graph.

The packaging script qualifies metadata, Unicode titles, covers and decoded BGRA
pixels before accepting the staged runtime. It uses generated WAV/PNG data and the
small repository fixtures under `tests/fixtures/media_extract`, with external
CLI and graphics environment lookup disabled. Use `--qualification-fixtures`
to supply that fixture directory explicitly to `package_libobs_runtime.py`.
FFmpeg executables available on CI are optional fixture-development tools, not
application runtime dependencies.

## Windows

The local Windows build uses Nuitka:

```text
scripts\build_solin.bat
```

The script accepts `SOLIN_PYTHON` when a specific interpreter is required,
otherwise it uses the repository environment when available and then the
`python` command. The installer recipe is
`packaging/windows/installer/setup.iss` and requires Inno Setup 6.

Build and test the DirectShow filters and camera transport for x64 and x86
consumers with CMake and the MSVC C++ tools. Use Release for camera installation
and performance qualification:

```text
python scripts/build_virtual_camera.py --configuration Release
```

The C++ camera source lives in [`native/virtual_camera`](../native/virtual_camera).
Windows builds produce `build/native/virtual-camera-x64/Release/solin-virtual-camera.dll`
and `build/native/virtual-camera-x86/Release/solin-virtual-camera.dll`. The camera
transport is independent of the libobs scene engine; the libobs sidecar publishes
frames for the DirectShow filters. Generated DLLs are not committed.

The local build and Windows workflow stage the pair with
`scripts/package_virtual_camera_windows.py --application-dir build/main.dist`.
The defaults use the Release paths above. Custom builds pass
`--virtual-camera-filter-x64` and `--virtual-camera-filter-x86` explicitly.
The payload contains `native/virtual-camera/{x64,x86}/solin-virtual-camera.dll`,
third-party notices under `native/virtual-camera/share/licenses/solin-virtual-camera`,
and a `runtime-manifest.json` recording architectures, system imports and SHA-256
hashes. Architecture and import audits always run. Verification checks the staged
manifest and file inventory before transactional replacement of an existing pair;
`--skip-verification` skips that final check.

Portable transport tests can also run on Linux or macOS:

```text
cmake -S native/virtual_camera -B build/native/virtual-camera-ci -DCMAKE_BUILD_TYPE=Release -DSOLIN_VIRTUAL_CAMERA_BUILD_TESTS=ON
cmake --build build/native/virtual-camera-ci --config Release --parallel
ctest --test-dir build/native/virtual-camera-ci -C Release --output-on-failure
```

Both filter DLLs are packaged with every Windows build. A current-user install
keeps the immutable filters under the user's local application data and
registers the 64-bit and 32-bit COM views in HKCU without elevation. An
all-users install keeps them under the protected 64-bit Program Files root and
registers both views in HKLM while Setup is elevated. Windows x86 itself is not
a supported host; the x86 DLL exists for 32-bit camera consumers on Windows x64.

Setup stages and verifies the immutable filter pair before installing application
files. A registration failure restores the preceding pair in the same scope.
Uninstall removes the registration immediately; files still loaded by a camera
consumer are retained until a later install can clean them up. Setup does not
schedule their deletion on reboot, so a reinstall cannot lose its filters to an
older uninstall's pending deletion.

For local virtual-camera testing, install the compiled filters from an ordinary
terminal. Registration and removal are explicit so ordinary builds never
modify the developer machine:

```text
.venv\Scripts\python scripts\manage_virtual_camera_directshow.py install
.venv\Scripts\python scripts\manage_virtual_camera_directshow.py status
.venv\Scripts\python scripts\manage_virtual_camera_directshow.py uninstall
```

The install command validates both PE architectures, copies the pair to one
content-addressed immutable version under the user's local application data,
registers x64 and x86 transactionally, and verifies each registry view and
DirectShow enumeration. A failed second architecture restores the previous
pair. Open consumers may retain an older loaded DLL; unreferenced version
directories are removed when Windows releases them. The camera remains
discoverable across Solin restarts and Windows reboots until the explicit
uninstall command removes both registrations.

The Release test suite gates the 8 ms P95 budget for the three important filter
paths (1080p NV12 copy, 720p-to-1080p scale, and 1080p YUY2 conversion). It can
also be run directly:

```text
cmake --build build/native/virtual-camera-x64 --config Release --target solin-virtual-camera-frame-adapter-benchmark
build\native\virtual-camera-x64\Release\solin-virtual-camera-frame-adapter-benchmark.exe
```

CTest fails the Release build if any measured P95 exceeds the budget.

DirectShow graph checks cover standby/live/stale-producer transitions with
normal and deliberately slow consumers. They disable the renderer clock to
verify the filter's own pacing, preserve exact sample timestamps and reject
overproduction. Separate tests use controlled time to verify 30 fps deadlines,
lateness boundaries and recovery without bursts; the graph watchdog bounds a
stalled test rather than requiring a fixed frame count from a busy runner.

The `Build Solin Windows` workflow first creates a Nuitka staging tree and then
the single full installer used for clean installs and upgrades. The staging tree
is an installer input, not a public portable distribution. This is required
because Inno Setup performs the virtual-camera registration and transactional
rollback that a copied directory cannot provide. Release runs resolve and
verify their predecessor automatically; a manual diagnostic run may disable
upgrade smoke testing.

Upgrades remove the installer-owned `backports` directory, retired
`native/media-engine` payload, and legacy bytecode module under
`solin/qml/Solin` before copying the new files. The upgrade smoke seeds these
legacy paths, verifies their removal, and checks HTTP and QML loading through
the upgraded executable. It also checks the packaged and managed camera pair
and preservation of unrelated files and user state.

The DirectShow filters are staged as an immutable x64/x86 pair identified by
their binary hashes, independently of the application version. Reinstalling
the same pair reuses its files; rebuilding the same application version stages
a different pair without overwriting DLLs loaded by camera consumers. Uninstall
removes both scoped camera registrations immediately. Windows keeps a loaded
DLL until its consumer closes; later installation or uninstallation cleans
obsolete unlocked files. Reboot deletion is not scheduled because the same
pair may be reinstalled before reboot. The installer smoke verifies repair,
uninstall and immediate reinstall while an x64 consumer keeps the DLL loaded.
Existing-directory confirmation uses Inno Setup's localized, silent-aware
behavior, so files preserved by uninstall do not block an unattended reinstall.
The Windows smoke waits for the whole installer/uninstaller process tree;
Inno's original uninstaller process can exit before its cleanup phase finishes.
Failures include the Inno log rather than relying only on the launcher exit code.

Windows artifacts are currently unsigned, matching the existing distribution
model. Release integrity is enforced by the exact asset inventory, immutable
GitHub release, recorded size, and SHA-256 verification before installation.
Windows may consequently identify the publisher as unknown when the installer
requests elevation.

## macOS

The `Build Solin macOS` workflow is the maintained delivery recipe. Its native
Intel and Apple Silicon jobs build with Nuitka, apply ad-hoc signatures, create
architecture-specific DMGs, verify the bundle architecture, and validate
packaged startup and application replacement.

OBS requires macOS 13 or newer. The runtime must preserve `libobs.framework`
for Cocoa shader lookup, relocate its dependencies and sign the native graph.

For editable development, use a framework build of Python and install the
Xcode Command Line Tools (`xcode-select --install`). Running `python main.py`
or the editable `solin` command builds an ad-hoc signed `build/dev/SolinDev.app`
host before starting the Cocoa UI. The host retains the active Python
environment and gives development camera/microphone requests their own bundle
identity and usage declarations. It does not alter Python's installed app
bundle. Headless helpers and runtime verification commands bypass this bootstrap.

Cocoa projection windows and their previews receive the independent projection
transition through the binding's bounded
IOSurface/Mach transport. Qt owns the receiving views; only the supervised
sidecar initializes libobs. Native view addresses never cross the process
boundary. A failed receiving presenter falls
back locally without disabling healthy windows. Windows and X11 retain their
direct native displays; native Wayland presentation is unsupported.

macOS virtual-camera output requires an installed and enabled OBS camera extension.
Solin reads the vendor's native camera UID from its installed bundle metadata;
the binding feeds its CoreMediaIO sink from the program mix. The OBS frontend
plugin is not loaded. No Solin camera is installed. Stop other producers for
that camera before enabling the Solin output; the OBS extension does not
arbitrate competing writers. Output readiness requires camera-service frame
consumption, with the normal bounded recovery policy for stalls/disconnection.

The experimental GPU editor preview remains opt-in through
`SOLIN_NATIVE_EDITOR_PREVIEW=1`, including on Cocoa. It follows the selected
editor scene independently of projection and program; otherwise the editor uses
the existing image preview.

Release replacement tests resolve the previous DMG for the same architecture;
targets without a predecessor require clean-install and startup checks. Ad-hoc
signing does not provide a Developer ID or notarization.

### Signed macOS system audio check

Run this opt-in check against the final signed app on macOS 13 through 14.1
(ScreenCaptureKit) and macOS 14.2 or later (Core Audio taps). Both delivery jobs
run macOS 15. Use a dedicated test account in a logged-in desktop session with a
working output device and a shareable display for ScreenCaptureKit. Grant the app
Screen Recording access on the older system and system audio recording access on
the tap system when prompted. The signed bundle provides `NSAudioCaptureUsageDescription` for
the tap prompt. Relaunch and start a fresh recording after granting access. An
app signed with a stable identity and bundle ID makes repeated consent tests
easier. [Apple ScreenCaptureKit sample](https://developer.apple.com/documentation/screencapturekit/capturing-screen-content-in-macos)
and [Apple Core Audio taps sample](https://developer.apple.com/documentation/coreaudio/capturing-system-audio-with-core-audio-taps).

Quit other Solin instances first. With FFmpeg installed for the check, set
`bundle` to the signed `.app` and run:

```bash
codesign --verify --deep --strict "$bundle" && open "$bundle"
work=$(mktemp -d)
ffmpeg -nostdin -v error -f lavfi -i 'sine=frequency=1000:duration=8' "$work/tone.wav"
```

Choose `$work` under **Save recordings to**. Record a silent scene with
Microphone set to **None** and System audio set to **System Default**. Play the tone with
`afplay "$work/tone.wav"`, stop the recording when playback ends, and rename the
file to `captured.mp4`. Check that the app reports no capture warning. Repeat with
System audio set to **None** and rename that recording to `control.mp4`. Check the
mean level near 1 kHz in both files:

```bash
tone_level() (
    set -o pipefail
    ffmpeg -nostdin -hide_banner -i "$1" -map 0:a:0 \
        -af 'bandpass=f=1000:t=h:w=40,volumedetect' -f null - 2>&1 |
        awk '/mean_volume:/ { print $(NF-1); found=1 } END { if (!found) exit 1 }'
)
capture=$(tone_level "$work/captured.mp4") && control=$(tone_level "$work/control.mp4") &&
    awk -v capture="$capture" -v control="$control" 'BEGIN {
        printf "Mean near 1 kHz (dBFS): capture %s, control %s\n", capture, control
        exit !(capture >= -45 && control <= -55 && capture - control >= 20)
    }'
```

Repeat with a recording in progress. On Core Audio, switch the default output,
then repeat with a selected USB output that you unplug and reconnect. Before
each measurement, including after reconnecting, confirm macOS plays the tone
through the USB device selected in Solin. On a test Mac, also restart the Core
Audio service during recording. On ScreenCaptureKit, wake the Mac from sleep.
Test display recovery by disconnecting the only shareable display until Solin
reports the output unavailable, then reconnect it while the Mac stays awake.
Replay the tone after each interruption and confirm it is recorded. If the
stream delivers no samples during recovery, let the retries expire, then play
the tone and confirm the capture recovers when samples return. Record the OS
version, bundle signature and output route with the results.

## Linux development

Ubuntu 26.04 x86_64 is the reference Linux platform for development, CI and
AppImage builds. Ubuntu 24.04 and older are unsupported by this delivery recipe.
The binding runtime comes from the official OBS Ubuntu 26.04 release and requires
glibc 2.43, FFmpeg 8, x264 165 and MbedTLS 3.
Use the project's runtime qualification before advertising support for another
distribution; the wheel tag alone does not establish native dependency or glibc
compatibility.

The embedded SideView browser uses GTK 3, WebKitGTK 4.1, libsoup 3, and
`pkg-config`. The libobs runtime needs the host's graphics and audio support.
Linux virtual-camera output additionally needs a `v4l2loopback` device and the
libobs `virtualcam_output` plugin. Automatic Zoom sharing from source requires
`xdotool` and an X11 session; the automation rejects Wayland sessions.

SideView and its native backend are installed from PyPI through the Python
dependencies. No SideView binary is vendored in this repository.

Install the native dependencies from the Ubuntu 26.04 archive before installing
the Python requirements. The build script supplies the same explicit libobs
package list used by both CI workflows; apt resolves its transitive dependencies:

```bash
mapfile -t libobs_packages < <(bash scripts/build_solin.sh --print-native-packages)
sudo apt-get update
sudo apt-get install --no-install-recommends "${libobs_packages[@]}" \
    binutils build-essential cmake curl dpkg patchelf pkg-config xdotool \
    libgtk-3-dev libwebkit2gtk-4.1-dev libxcb-cursor0 libxkbcommon-x11-0 xauth xvfb
```

On a Wayland desktop, run Solin through XWayland when the embedded native view
is needed:

```text
QT_QPA_PLATFORM=xcb python main.py
```

## Linux standalone and AppImage

Linux builds must run on Ubuntu 26.04 x86_64 or its WSL 2 distribution, with
Python 3.13 or newer and the native dependencies above. The standalone build
entry point is:

```text
python -m pip install -r requirements-build.txt
xvfb-run --auto-servernum bash scripts/build_solin.sh
```

Set `SOLIN_PYTHON` only when the desired interpreter is not discoverable through
the environment or repository-local environment.

The script downloads the official OBS Ubuntu release archive selected in
[`scripts/build_solin.sh`](../scripts/build_solin.sh), checks its SHA-256 against
the pinned GitHub asset digest, and reuses only a verified archive in the build's
dependency cache. It extracts the missing `usr/local/bin/obs-ffmpeg-mux` with
`dpkg-deb` and passes it to runtime
staging. This supplies the wheel's matching recording helper without installing
the OBS application or using a third-party apt repository. The temporary
extraction is removed when the build exits.

The AppImage entry point is:

```text
xvfb-run --auto-servernum bash scripts/package_solin_appimage.sh
```

From Windows, the WSL wrapper can run the complete build:

```text
scripts\build_solin_appimage.bat
```

The wrapper defaults to `Ubuntu-26.04` and runs full builds under Xvfb. Install
that WSL distribution and its dependencies first; `SOLIN_WSL_DISTRO` or
`-Distribution` selects another compatible distribution explicitly.

Pass `--skip-standalone` to the wrapper when `build/linux/main.dist` is already
current. The resulting AppImage and SHA-256 file are written to `dist/`.

The AppImage packages the application and its Python/Qt dependencies while
using the host distribution's security-maintained WebKitGTK stack. Its Zoom
automation requires X11 and rejects Wayland sessions. AppImage packaging does
not lower the native glibc requirements or establish support for older Ubuntu
releases.
Native Linux rendering, decoding and packaging qualification are gated by the
Ubuntu 26.04 workflow; Windows tests do not establish those results.

## Integration capabilities

Scenes use the default libobs engine on all supported platforms. Native
devices, capture sources, and output plugins determine which features are
available on a particular machine.

- On native projection backends, the expanded player and its fullscreen view
  show Solin Content through an internal preview output. Still images use the
  image pill. Fullscreen fits the content to the destination window's aspect. Set
  `SOLIN_MEDIA_PREVIEW_OUTPUT=0` before launching Solin to mirror Media Windows
  in the player again.
- Virtual-camera output on Windows requires registered Solin DirectShow
  filters; the installer supplies them. Linux requires a configured
  `v4l2loopback` device and the libobs `virtualcam_output` plugin. macOS uses
  the camera extension and CoreMediaIO transport described under [macOS](#macos);
  validate extension availability and
  actual camera-source pixels on the target Mac before distributing a build.
- Zoom meeting audio/video automation requires Windows and `comtypes`. A
  supervised, persistent helper uses native UI Automation with bounded requests.
  `scripts/prepare_zoom_bindings.py` generates `comtypes.gen.UIAutomationClient`
  and its type-library module from Windows' `UIAutomationCore.dll` before Nuitka
  bundles them. Installed executables use the bundled interfaces without runtime
  regeneration. The shared Windows Nuitka package configuration disables only
  source-cache timestamp invalidation for these immutable bindings, retaining
  the generator-version check. Both Windows build recipes initialize the packaged
  COM client with `--verify-zoom-runtime` before accepting the artifact; no Zoom
  meeting is required. Meeting automation is enabled by default on Windows and
  respects an explicitly saved preference.
  The Zoom toolbar popup offers opt-in monitoring in the Raised hands tab, with
  individual controls alongside each participant. Enabling it can open
  Participants once. Later reads are passive, and the popup indicates when the
  panel needs to be reopened or the list is incomplete.
  Background-song linking is available whenever background playback is enabled,
  including manual playback without scheduled days. An application controller
  stops playback on manual meeting start, respecting the configured fade and
  suppressing automatic restart for that occurrence. Scheduled song stops
  prepare Zoom without restarting the fade; successful before/after-meeting
  actions start playback.
- Automatic screen sharing on macOS requires Accessibility
  permission; on Linux it requires `xdotool` and an X11 session. The Linux
  automation rejects Wayland sessions.
- On Windows, WASAPI captures the microphone and system audio. On Linux, the
  microphone uses PulseAudio or ALSA, and system audio uses PulseAudio. On macOS,
  Core Audio captures the microphone. For system audio, macOS 13 through 14.1
  uses ScreenCaptureKit with the system default selection. macOS 14.2 or later
  uses Core Audio taps with either the default output or a compatible selected
  output device.
- Scene recordings use H.264/AAC MP4 at 360p, 540p, 720p (default), or 1080p,
  independently of the virtual-camera resolution. Hardware encoders use bounded
  VBR; the x264 fallback uses CRF 23 with a resolution-dependent VBV ceiling.
  AAC audio uses 128 kb/s. Resolution is saved per scene collection and can be
  changed when recording is stopped; file size varies with content and frame rate.
- Office documents and presentations require LibreOffice and are converted
  through PDF to static images. Animations and embedded-media playback are not
  preserved.

For application setup and operation, see the
[user guide](https://solinav.vercel.app/guide/).

## Build workflows

Platform workflows support manual diagnostics and reusable release calls. Only
the tag-driven release orchestrator can gather all four required targets and
publish them. See [Versioning and releases](releases.md).
