# Media playback module

`solin-media-source` registers `solin_media_source`, using the media source and
playback implementation from the [pinned OBS sources](../../tools/native/obs_sources.py).
It links the staged libobs and matching FFmpeg libraries alongside the upstream modules.

```text
uv run python -m tools.native prepare --skip-surface
```

The builder requires Git, CMake 3.28+ on Windows or 3.25+ elsewhere, and a native
C/C++ toolchain. Use MSVC x64 on Windows,
Apple Clang on macOS, or the Ubuntu 26.04 toolchain on Linux. Supported targets
are Windows/Linux x86_64 and macOS x86_64/arm64. Linux additionally requires
`libavdevice-dev`, `libavfilter-dev`, `libsimde-dev` and the
FFmpeg 8 development headers.
Windows/macOS reuse the checksum-pinned OBS dependencies SDK from the extraction
builder. macOS imports and rpaths resolve inside the private `Frameworks` tree.

The module follows the [runtime staging layout](../../tools/native/common.py):
`core/solin-media-source` on Windows, `obs-modules/core` on Linux, and `obs-plugins`
on macOS. Locale and license data follow the corresponding module data directory.

On Windows the same build installs [solin-window-capture](../window_capture/)
under `core/solin-window-capture`. Its entry point registers only the upstream
`window_capture` source. The [source allowlist](../../tools/native/playback.py)
excludes the stock entry point, game hooks and compatibility database reader.
No compatibility updater or module configuration is needed. BitBlt is available
without WinRT. Windows Graphics Capture requires D3D11, Windows 10 1903 or later
and the bundled WinRT library. Initialize video before loading the module for capture.

On macOS [solin-window-capture](../window_capture/macos.m) registers
`solin_window_capture`. The GUI requests screen recording access on user action.
The module checks access before enumerating windows or restoring a source.
ScreenCaptureKit binds a single window by bundle ID (executable path for
unbundled programs) and exact title. It excludes audio and child windows.
Visible inputs share outstanding scans. Missing or ambiguous targets retry
with backoff. Once connected, stream events signal loss and the video tick
imports the newest IOSurface directly into the graphics backend.

Qualification uses `get_bundled_modules()` to locate the dedicated module,
checks its source registration without a GPU and rejects configuration writes.
Only Windows qualification inspects the string-valued window list. Never
load the stock `win-capture` plugin for this check.

The source archive is SHA-256 verified on every build. Ordered unified diffs in
[`patches/series.json`](patches/series.json) are the source of truth for downstream
changes. Each entry records its purpose, upstream status and prerequisites. Git
rejects context mismatches before the patched source tree is published. Original
upstream license headers and `COPYING` are preserved.

To retire a correction, first adopt and qualify the upstream version containing
it, remove its series entry and diff, and update any dependent patches. Keep the
behavioral regression tests. Once all generic changes are upstream, switch the
application back to `ffmpeg_source` and remove this module, its build/packaging
requirements and receipt checks together. A source identifier change alone does
not establish that a runtime contains the corrections.

Initialization/decode failures report `ERROR` without an end-of-media signal.
Terminal I/O errors and a final packet marked corrupt remain failures when the
demuxer returns EOF. Finite inputs with a known byte length also reject physical
EOF before that length once the input buffer is empty. Explicit stop/destruction
takes precedence over cancellation. Play and Restart rebuild a failed decoder on
the OBS source owner thread.
Non-looping completion retains the decoder and duration without rewinding or
preloading; explicit Play/Restart resets it and rebases the playback clock.
Looping continues to reset immediately.
Explicit Stop cancels pending reconnection and retires the decoder without
rewinding the input. Subsequent Play/Restart opens a fresh decoder on the same
source.

Speed updates keep the input and decoder open. The worker applies the latest
requested speed at an audio boundary, retains queued audio, and uses original
media timestamps with scaled presentation intervals. Non-unity audio passes
through FFmpeg `atempo` at its original sample rate; unity playback bypasses the
filter. Graph creation, lookahead bounds and drain are isolated in `rate_tempo.c`;
the worker schedules its queued output through one native audio path.
Queued output is due at audio sample precision, retaining its original timestamp;
sub-sample rescaling differences do not defer it across video wake-ups.

The native range remains the upstream 1–200%; Solin settings and controls use
50–200%. Video source settings are acknowledged on the next libobs video tick.
The private source rejects `full_decode`, which Solin does not request. Upstream
`ffmpeg_source` remains available for other OBS consumers, including stingers.

`get_track_selection` reports the active decoder's selection (pending, audio-only,
or video). Attached artwork is excluded by the decoder's stream selection.
Selecting a video track still requires a decoded frame for visual readiness.

Finite playback runs in three threads, so a slow read no longer delays decoding
and neither delays audio already decoded. [`read_ahead.c`](read_ahead.c) bounds
both queues per track; the first limit reached applies, and an empty track is
always served.

| Queue | Time | Memory | Outlasts |
|---|---|---|---|
| Compressed packets | 2 s from a file, 10 s from a network | 162 MiB per input | slow disk or network |
| Decoded frames | 250 ms, up to 64 frames | 64 MiB per track | scheduling, decoder or GPU transfer stall |

The demuxer and decoders have one owner at a time. The media thread lends them
during playback and reclaims them, waiting for the operations in progress, before
a seek, reset or trim. An accepted seek discards the queues, a rejected one keeps
them. The clock starts, or restarts after a seek or pause, once the frame queues
are full; the packet queue fills meanwhile and never delays a start. Running out of
frames refills them before resuming. An input or decoder failure is reported after
the frames already decoded. Live inputs read and decode on arrival instead.

```mermaid
flowchart LR
  Input[Demuxer] --> Reader[Read worker]
  Reader -->|packets| Decoder[Decode worker]
  Decoder -->|frames| Media[Media thread]
  Media -->|tempo and deadlines| OBS[libobs source]
  Media -.->|lend or reclaim| Reader & Decoder
```

Finite input starvation publishes `BUFFERING` when the media thread runs out of
decoded frames, or from FFmpeg's interrupt callback while it reads by itself.
The wait shares the remaining presentation interval, bounded below by
decoder cadence rather than gaps between interleaved events; only its excess
suspends the clock. Filter work and late worker wake-ups do not accumulate
gaps in audio timestamps. Internal filter-feed events do not set the read budget.
The UI notification debounce is independent of clock accounting. Accepted seeks
and clock resets discard pending read accounting. Pause/stop/error/completion take
precedence over buffering callbacks. Live inputs do not use this starvation clock.

Live video (IP cameras) decodes with `AV_CODEC_FLAG_LOW_DELAY`, which leaves slice
threads but no frame threads. Each frame thread holds one frame back, so upstream's
automatic threading kept a camera ~500 ms behind on a 24-core machine. Finite media
and audio keep the upstream codec configuration.

RTSP camera layers opt into `live_video_only`. For non-seekable live inputs this
skips audio decoding, including audio multiplexed into a video stream. Blocking
input reads pace the worker. Each decoded frame after keyframe acquisition is
timestamped on the local clock and submitted immediately. The unbuffered libobs
source selects the newest available frame at each render tick. An initial burst
or a jump in sender timestamps therefore does not create a playback backlog.
Other media retain timestamp scheduling for playback and A/V synchronization.

For live video, [the diagnostics patch](patches/090-camera-diagnostics.patch)
suppresses the source settings dump and substitutes `[live video]` for the
address in media error messages. The sidecar checks the decoder's
`private_live_input` marker before resolving credentials for an authenticated
stream. Verify redaction with the synthetic loopback failure in
[`test_camera_backend.py`](../../tests/integration/test_camera_backend.py).

The builder qualifies a candidate in a separate process before installing the
module and its matching data directory.
`media-playback-manifest.json` records the relative plugin path, plugin SHA-256,
upstream version, source archive SHA-256 and each applied patch with its SHA-256.
A failed load or ABI check prevents publication of the staged runtime.

CTest exercises the patched upstream seek function with controlled decoder and
FFmpeg boundaries, including rejected seeks, EOF reset and nonzero stream indices.
The tempo contract runs the real FFmpeg graph with short packed/planar audio,
unspecified channel ordering, repeated drains and rate changes from 1% to 200%.
It also exercises the upstream format initialization and interrupt callback to
verify finite/live input cancellation while retaining remote-only timeout options.
Terminal contracts cover failure/EOF mapping, masked I/O errors, corrupt final
packets, cancellation, state-transition races and immediate Play/Restart after
failure. The rate contract runs the decoder worker with a controlled clock to
verify position continuity and frame deadlines across both timely and late
wakes. The read-ahead contract holds presentation or input to verify independent
decoding, queue bounds, complete recovery, failure order, seek and teardown.
