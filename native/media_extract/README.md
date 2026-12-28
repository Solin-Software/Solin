# Media extraction and offline video helper

`solin-media-extract` uses only the public shared FFmpeg libraries (`avformat`,
`avcodec`, `avutil`, `swscale`). It has no Qt, OBS, GPU or FFmpeg command-line
dependency. Public structures and function types come from the builder's SDK;
there are no private symbols or manually reconstructed ABI layouts.

## Build interface

Run `uv run python -m tools.native prepare --skip-surface` to stage and qualify the helper
with the matching libraries under `build/runtime`. For a standalone build,
supply `SOLIN_FFMPEG_ROOT`, containing `include/libavformat/avformat.h` and the
other FFmpeg headers. Linux can omit the root to discover the matching development
headers using `pkg-config`; `/usr` roots also support the architecture-specific
include directory. No import libraries are required: the helper resolves the
shared library APIs dynamically.

```sh
cmake -S native/media_extract -B build/native/media-extract \
  -DSOLIN_FFMPEG_ROOT=/path/to/ffmpeg-sdk -DCMAKE_BUILD_TYPE=Release
cmake --build build/native/media-extract --config Release --parallel
ctest --test-dir build/native/media-extract -C Release --output-on-failure
```

Windows produces `build/native/media-extract/Release/solin-media-extract.exe`;
single-configuration Unix generators produce
`build/native/media-extract/solin-media-extract`. Tests are enabled by default;
set `SOLIN_MEDIA_EXTRACT_BUILD_TESTS=OFF` to omit them. Windows uses a static C++
runtime and a Unicode `wmain`; Unix arguments must be UTF-8.

All targets use the FFmpeg 8 ABI. The minimum public versions are defined in
[`src/ffmpeg_api.hpp`](src/ffmpeg_api.hpp):

| Library | Minimum public version | Required major |
| --- | --- | --- |
| `avformat` | 62.3.100 | 62 |
| `avcodec` | 62.11.100 | 62 |
| `avutil` | 60.8.100 | 60 |
| `swscale` | 9.1.100 | 9 |

Compilation rejects a different major or older SDK. Runtime validation happens
before allocating FFmpeg objects and requires those majors and versions at least
as new as the SDK used to compile. The packaged libraries are loaded using
absolute paths below the executable directory, without searching `PATH` or the
working directory. `SOLIN_FFMPEG_RUNTIME_SUBDIR` is a CMake setting, default `.`;
the builder points it at the platform directory under `pylibobs/_libs`,
including `Frameworks` on macOS.

## Protocol 1

```sh
solin-media-extract --source 'media.mp4' --image-policy frame \
  --width 640 --height 360 --title 1 --duration 1
solin-media-extract --version
```

`--source` is required for extraction. Defaults are image policy `none`, width
640, height 360, title 1 and duration 1. Width and height can be smaller positive
integers, but cannot exceed 640 and 360. Duplicate, unknown and invalid options
are permanent errors. `--version` must be used alone.

`--terminal-silence START_MS,END_MS,TO_EOF,PEAK_DBFS` analyzes local audio with
image policy `none`. The window uses milliseconds from container start.
`TO_EOF` is `1` for the natural end of the file and `0` for a trim boundary.
`PEAK_DBFS` is the integer peak threshold. With `--parent-pipe 1`, the parent
holds the write end of stdin open without writing. The helper exits when the
pipe closes.

Stdout is binary on Windows. Every response begins with exactly one UTF-8 JSON
line terminated by a single LF. Successful extraction returns:

```json
{"protocol":1,"status":"ok","title":"","duration_ms":0,"has_video":false,"has_audio":false,"image":null}
```

When present, `image` contains integer `width`, `height`, `stride`, `bytes` and
`kind` (`cover` or `frame`). Exactly `bytes` raw BGRA bytes follow the newline,
without another delimiter. Stride is `width * 4`, and bytes is `stride * height`.
The image contains its aspect-preserving dimensions rather than letterboxing.
Display matrix rotation and reflection, sample aspect ratio and color range are
applied. Maximum payload is 921,600 bytes. Headers stay below 64 KiB; titles are
normalized to valid UTF-8 and capped at 8,192 UTF-8 bytes before JSON escaping.
Disabled title/duration requests return `""`/0 while preserving both stream flags.
The audio flag indicates the presence of at least one audio stream.

Terminal silence adds a `terminal_silence` field. An object with integer
`start_us` identifies the start in microseconds from container start.
`{"start_us":null}` means audio continues to the end of the window.
A null field means the analysis was inconclusive.

`--version` returns `protocol: 1`, `status: "ok"` and an `abi` object keyed by
library name. Each entry contains `compiled`, `runtime` and `minimum` full packed
version integers, `major`, and the actual loaded `library` path. It has no binary
payload. Errors return `status: "error"` with `error.kind` (`transient`,
`permanent`, `format`), a stable `error.code` and bounded `error.message`, then
exit 2. Successful output exits 0; stdout write failure exits 3. FFmpeg diagnostics
go exclusively to stderr and are capped at 8 KiB per process.

HTTP 401, 403 and 404 return permanent failures. HTTP 429 and FFmpeg's generic
remaining-4XX error return transient failures so the application can apply its
bounded retry policy. That generic error does not retain the exact status, so
responses such as 410 share the transient classification. The helper neither
reopens the source to inspect a status nor adds internal reconnection retries.

## Offline video

Use absolute local paths in a private staging directory. The output must be new.
Only the parent pipe option is optional in this mode. Extraction selectors are
invalid here.

```sh
solin-media-extract --source "$stage/chapter.mp3" --encode-video "$stage/pages.tsv" \
  --video-height 720 --fps 5 --crf 16 --preset fast --audio-kbps 80 \
  --output "$stage/clip.mp4" --parent-pipe 1
```

The manifest is UTF-8 without a BOM or header, one row per opaque 16:9 PNG.
Each tab-separated row gives the inclusive source start and exclusive source end
in milliseconds followed by the absolute image path. Use LF or CRLF. Intervals
must be ordered and nonoverlapping. Gaps are removed. Tabs, CR, LF and NUL are
invalid inside paths. The example uses illustrative Unix staging paths.

```text
1345	2475	/stage/first.png
2475	4045	/stage/second.png
5300	6696	/stage/third.png
```

On success the helper closes the MP4 and returns the standard protocol header
with the sum of the selected durations and no binary payload.

```json
{"protocol":1,"status":"ok","title":"","duration_ms":4096,"has_video":true,"has_audio":true,"image":null}
```

- **Video.** PNGs must match the requested height (360–1080, multiples of 18).
  The frame rate (1–30 fps) controls still repetition. Each page starts with an
  IDR frame. Extra keyframes bound seek distance on long stills. Frame durations
  divide each page evenly, with at least one frame and millisecond-accurate cuts
  at 1130 and 2700 ms in the example. The encoder converts each PNG once to
  limited-range BT.709 YUV 4:2:0. Specify H.264 CRF 1–51 and an x264 preset
  from `ultrafast` through `slow`.
- **Audio.** One sequential MP3 decoder skips omitted intervals. Sample zero
  follows any priming signaled to the decoder. Each range starts at the nearest
  source sample. Contiguous pages share one sample cursor. The cumulative output
  clock rounds to the nearest sample, ties up. One AAC encoder spans all cuts
  (32–192 kb/s per channel), preserving the mono or stereo layout and sample rate.
  MP4 edits account for AAC priming. Use the track duration for playback,
  since a raw AAC decoder can return padding in the last block. An EOF shortfall
  of at most half a millisecond is accepted without filling it. A larger shortfall
  returns `format/audio_too_short`.
- **Limits.** Up to 1024 pages, 1 MiB of manifest, 16 MiB per PNG, 64 MiB of
  cumulative MP3 reads, timestamps up to two hours and a 30-minute job deadline.
  The helper uses one decoder thread per input, two H.264 threads and one AAC
  thread. The muxer interleaves packets incrementally.
- **Lifecycle.** With `--parent-pipe 1`, keep stdin open without writing until
  the helper exits. EOF requests cancellation. Ordinary errors and cooperative
  cancellation remove the incomplete file. Publish only after exit 0 and a valid
  success header. The caller owns cleanup after forced termination or a lost reply.

The runtime must provide the MP3 demuxer, `mp3float` and PNG decoders,
`libx264` and `aac` encoders and MP4 muxer. The
[builder](../../tools/native/extract.py) encodes and reopens a short clip with
the staged libraries to qualify those capabilities on each platform.

## Extraction behavior

One format context opens the source once. Container title, duration and stream
classification are read without opening an explicit extraction decoder. FFmpeg
may internally decode during stream probing; probe codec options request one
thread. Image extraction opens one decoder for the selected stream, with one
CPU thread and software-only pixel format selection.

Terminal silence opens a single-threaded decoder for the selected audio stream.
It seeks near the end and checks peaks across channels under a two-second
deadline, a 64 MiB read budget and a maximum 32-second lookback.

`cover` uses the first attached picture, then the first PNG/MJPEG/BMP/GIF/WebP/
TIFF/PPM stream only when audio or moving video also exists. Missing artwork is a
successful null image. It never substitutes a moving-video thumbnail. This
codec classification preserves the metadata contract, including its treatment
of MJPEG streams. `frame` prefers that same cover; otherwise it selects moving
video or an isolated image/GIF stream. `has_video` describes moving video using
the same classification, so an isolated GIF can return a frame with
`has_video: false`. When a cover cannot be decoded, `frame` can fall back to a
separate moving-video candidate; `cover` still returns the typed format failure.

Frame extraction targets 5% of known duration, or one second when unknown,
relative to container start. Targets within the first second decode forward;
later targets seek and decode forward from a preceding keyframe. Selection uses
presentation timestamps; successful seeks flush the decoder. If the
target is unavailable, it uses a start frame cached before seeking within the same
format context. This also preserves fallback after a destructive failed seek.
Nonseekable sources read forward, retaining that decoded start frame for
fallback. HTTP Range support is provided by libavformat; sources are never
staged as complete downloads.

A monotonic interrupt callback bounds probing to 15 seconds and image extraction
to 20 seconds, with a 35-second total budget. SIGINT/SIGTERM request cancellation.
Deadlines are also checked around decoding and conversion. RAII releases format,
decoder, dictionary, packet, frame and scaler resources on all exits. Decoded
images are limited to 16,384 per axis and 33,554,432 pixels; packets passed to the
extraction decoder are limited to 64 MiB. Invalid dimensions, corrupt/unsupported
images and singular/perspective display matrices return format errors.

The native tests cover strict argument parsing, UTF-8 normalization and JSON
escaping, binary payload invariants, all quarter-turn/reflection permutations,
aspect-preserving containment and deterministic phase/total/cancellation
deadlines. Video tests cover manifest validation, frame cadence and sample rounding.
The builder also exercises audio, video, image and subtitle classification.
