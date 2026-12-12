# Media playback module

`solin-media-source` registers `solin_media_source`, using the media source and
playback implementation from the [pinned OBS sources](../../scripts/obs_sources.py).
It links the installed pylibobs libobs and matching FFmpeg libraries; it does not
replace upstream modules or libraries.

```text
python scripts/build_media_playback.py
```

The builder requires Git, CMake 3.25+ and a native C compiler: MSVC x64 on Windows,
Apple Clang on macOS, or the Ubuntu 26.04 toolchain on Linux. Supported targets
are Windows/Linux x86_64 and macOS x86_64/arm64. Linux additionally requires
`libavdevice-dev`, `libavfilter-dev`, `libsimde-dev` and the
[media-extraction development packages](../../docs/building.md#linux-development).
Windows/macOS reuse the checksum-pinned OBS dependencies SDK from the extraction
builder. macOS imports and rpaths resolve inside the private `Frameworks` tree.

The module follows the [runtime staging layout](../../scripts/package_libobs_runtime.py):
`core/solin-media-source` on Windows, `obs-modules/core` on Linux, and `obs-plugins`
on macOS. Locale and license data follow the corresponding module data directory.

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

Finite input starvation publishes `BUFFERING` from FFmpeg's interrupt callback.
Read service time shares the remaining presentation interval, bounded below by
decoder cadence rather than gaps between interleaved events; only its excess
suspends the clock. Decode/filter work and late worker wake-ups do not accumulate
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

The builder qualifies a candidate in a separate process before installing the
module and its matching data directory.
`media-playback-manifest.json` records the relative plugin path, plugin SHA-256,
upstream version, source archive SHA-256 and each applied patch with its SHA-256.
Packaging requires the current patch receipts. A failed load or ABI
check does not install the candidate; there is no decoder fallback.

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
wakes. Native integration tests cover local/HTTP transport, output pitch,
audio continuity, A/V synchronization, non-unity EOF drain and finite starvation:

```text
python -m pytest tests/integration/native/test_native_media_startup.py tests/integration/native/test_native_media_rate.py tests/integration/native/test_native_media_buffering.py tests/integration/native/test_native_media_cancellation.py tests/integration/native/test_native_audio_monitoring.py
```
