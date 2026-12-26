# solin-galene-bridge

Helper process that connects Solin to a [Galene](https://galene.org) SFU (v1.2.x) for
hosted hybrid meetings. It also runs standalone Hub tunnels. Solin supervises the
bridge, which logs to **stderr** and reports status as **JSON lines on stdout**.

## Build and staging

From the repository root run `python -m tools.native room` with the project
environment. This builds Galene 1.2.1, runs the Go tests, and installs both
executables with their notices under `build/runtime/room`. For packaging pass
`--application-dir DIR` to install under `DIR/runtime/room`. Run on the target
platform. Close any active helpers before replacing them.

Install Git, Go (see [go.mod](go.mod)), pkg-config, static libopus, a C/C++17
toolchain, Meson and Ninja. On Windows use MSYS2 MinGW-w64 GCC, pkgconf and
Opus on PATH. On macOS use Xcode command line tools and Homebrew Opus.
The first build fetches Galene, Go modules, WebRTC AudioProcessing 2.1 and
its Abseil subproject. The [builder](../../tools/native/room_audio.py) caches
the static AEC3 archive under `build/webrtc-apm-2.1/<goos>-<goarch>`.
For a trusted local Galene build pass `--galene-dir DIR` containing
`galene[.exe]` and `licenses/galene-LICENCE.txt`. The bridge always rebuilds
from this checkout with AEC enabled.

## Commands

### `publish` — the hall program over WHIP

```
solin-galene-bridge publish --whip https://HOST/group/NAME/.whip --token JWT \
    [--token-file PATH] [--opus-bitrate 64000] [--opus-loss 10] [--no-fec] [--opus-voip] \
    [--echo-ref-port PORT] [--echo-delay-ms 0]
```

Reads framed media from stdin (below) and publishes one H.264 video track
(packetization-mode 1, profile-level-id 42e01f) and one Opus stereo 48 kHz track.

- WHIP: `OPTIONS` for ICE servers (`Link` headers, best effort), then `POST`
  (`Content-Type: application/sdp`, `Authorization: Bearer <token>`), expecting
  `201 Created` + `Location`. The resource is `DELETE`d on shutdown.
- RTP timestamps follow the frames' pts; RTCP sender reports (1/s) map them to the
  capture clock so receivers lip-sync audio and video. NACK responder and TWCC are on.
- PCM input is cut into 20 ms frames by sample-count continuity (framing restarts on a
  pts discontinuity above 5 ms) and encoded with libopus: in-band FEC on (unless
  `--no-fec`), packet-loss hint `--opus-loss`.
- Hall echo cancellation (`--echo-ref-port`, PCM input only): the remote voices that
  `receive --echo-ref-addr` plays into the hall come back in the hall feed (picked up by
  the microphones, or sent back by a desk without a mix-minus). `publish` listens on
  `127.0.0.1:PORT` for what `receive` played, keeps the last 4 s of it on a timeline by
  timestamp, and runs every 10 ms of program audio through WebRTC's AEC3 (no high-pass
  filter, noise suppression or gain control) with the reference taken at the same
  timestamp minus `--echo-delay-ms` (the hall feed's sync offset in Solin): AEC3 only has
  to find the device and acoustic delay. Without reference audio it passes the program
  through unchanged. A build with `-tags noaec` ignores the flag.
- After each (re)connect, video is held back until the next IDR access unit; an IDR
  that arrives without SPS/PPS gets the last ones seen prepended.
- Reconnects: a failed WHIP request, a PeerConnection that fails, or one that stays
  disconnected for more than 5 s is torn down and retried with backoff 1 s → 10 s.
  Stdin keeps being drained meanwhile; media is dropped while not connected.
- Stops cleanly (DELETE, exit 0) on SIGINT, SIGTERM or **stdin EOF** — on Windows,
  close stdin to stop it.

stdout events:

```json
{"event":"state","state":"connecting"}      // also connected | reconnecting | failed
{"event":"stats","video_kbps":2480,"audio_kbps":64}   // every 5 s, payload bitrate
// with --echo-ref-port, also "echo": {"reference":true,"active":true,"delay_ms":16,"erle_db":11.7,"erl_db":8}
// (active: the remotes spoke in the last 5 s; delay/ERLE/ERL from AEC3 once known)
{"event":"keyframe_request"}                // a receiver sent PLI/FIR (at most 1/s)
```

### `receive` — remote participants' audio on a hall output, participant video to local slots

```
solin-galene-bridge receive --ws wss://HOST/ws --group NAME --token JWT \
    [--token-file PATH] [--ignore-user hall-program] [--device ID|NAME] [--gain 1.0] \
    [--channels 2] [--period-ms 10] [--periods 3] [--jitter-ms 40] [--max-delay-ms 200] \
    [--video-ports 47110,47112,47114,47116] [--echo-ref-addr 127.0.0.1:PORT]
```

Joins the group over Galene's WebSocket protocol with the token
(`handshake` v2, `join` with `token`), requests `{"": ["audio"]}`, refuses (`abort`)
offers whose `username` equals `--ignore-user`, and plays every other remote Opus track
on the playback device. PeerConnections use the `rtcConfiguration` (ICE/TURN servers)
from Galene's `joined` message. For a loopback server both commands skip external
ICE servers and restrict candidates to the local host.

- Decoding: libopus at 48 kHz, `--channels` 1 or 2. A single lost packet is recovered
  from the next packet's in-band FEC; up to 5 lost packets are concealed (PLC + FEC);
  late/duplicate packets are dropped.
- Playback: miniaudio, float32, 48 kHz, `--periods` × `--period-ms` device buffer
  (30 ms by default). Each stream has a jitter buffer that starts playing at
  `--jitter-ms`, re-buffers after an underrun and drops its oldest audio above
  `--max-delay-ms`. Concurrent streams are summed and hard-clipped.
- `--echo-ref-addr`: everything played is also sent there as the echo reference for
  `publish --echo-ref-port`: UDP datagrams `"SREF"`, pts int64 big endian (ns, libobs'
  `os_gettime_ns()` clock: CLOCK_MONOTONIC on Linux, QueryPerformanceCounter on Windows,
  CLOCK_UPTIME_RAW on macOS), sample count uint16 big endian, then mono float32 little
  endian samples at 48 kHz (at most 960). Stamps follow the sample count and track the
  clock's drift one sample at a time, as libobs stamps its sources.
- `--device` takes an `id` from `devices` or an exact device name; default is the
  system default device.
- The WebSocket is reconnected with backoff 1 s → 10 s.
- Video requires `--video-ports` with up to four distinct ports. Each H.264
  camera label `participant-N` selects exactly port N (one-based). Missing
  identities, invalid labels and collisions are rejected. RTP goes to IPv4
  loopback with payload type 96, fixed SSRC per slot and continuous sequence
  numbers and timestamps. PLI requests at 0, 0.5, 1.5 and 4 seconds after
  start or resume, then every 10 seconds, help the decoder reacquire a keyframe.
- Video `started` follows the first successful RTP write. It cannot confirm
  decoding, consent or spotlight. Match `source` to the Galene client ID and
  `id` to the stream lifetime. Treat `user` as display text only.

stdout events:

```json
{"event":"state","state":"connected"}       // connecting | connected | reconnecting | failed
{"event":"stream","id":"…","user":"Ana Souza","state":"started"}   // or "stopped"
{"event":"video","slot":1,"id":"…","user":"Ana Souza","state":"started"}   // or "stopped"
```

### `tunnel`

`tunnel --url wss://HUB/api/tunnel --code CODE --target 127.0.0.1:PORT` connects a local
service to the Hub. The bridge passes the route code unchanged in the WebSocket hello.
A room uses a six-character code and remote access uses 32 lowercase hexadecimal characters.
The tunnel reconnects after a network drop and respects the Hub's retry delay after refusal.

Each launch reads one JSON object with `apiKey`, `secret` and `userAgent` from stdin
(up to 1024 bytes, terminated by EOF). Keep credentials out of arguments and the environment.
Stdout carries JSON events with `event` set to `state`, a `state` of `connecting`, `online` or
`refused`, and a `detail` string for the caller. The detail can include private Hub replies.
Log only the state.

### `devices`

Prints the playback devices and exits 0:

```json
[{"id": "616c73615f6f7574…", "name": "Built-in Audio Analog Stereo", "default": true}]
```

The `id` is miniaudio's device ID in hex (PulseAudio/PipeWire sink name, WASAPI endpoint
ID, Core Audio UID), stable across runs.

### `version`

Prints the version (set at build time with `-X main.version=…`).

## Tokens

Galene checks a token only when a client joins, and Solin's join tokens are short-lived.
With `--token`, a refused token is fatal (exit 3) — including on a reconnect after the
token expired — and the supervisor restarts the bridge with a fresh one. With
`--token-file`, the file is re-read on every connection attempt, so the supervisor can
rewrite it instead; `publish` then keeps retrying after a 401/403 (`receive` still exits
3 on a refused join).

## Exit codes

| code | meaning |
|------|---------|
| 0 | clean stop (signal, stdin EOF for `publish`) |
| 1 | fatal error (e.g. corrupt stdin framing) |
| 2 | bad command line |
| 3 | token refused: WHIP 401/403, Galene join failure, WebSocket close 4401/4403 |
| 4 | audio device not found, could not be opened, or stopped (unplugged) |

## stdin framing (`publish`)

A sequence of frames, each a 13-byte header followed by the payload:

| offset | size | field |
|--------|------|-------|
| 0 | 1 | kind |
| 1 | 8 | pts, signed int64 nanoseconds, big endian (capture clock; audio and video share it) |
| 9 | 4 | payload length, uint32 big endian (≤ 32 MiB) |
| 13 | n | payload |

| kind | payload |
|------|---------|
| 0 | one Opus packet (48 kHz), sent as is |
| 1 | one H.264 access unit, Annex-B (start codes), Constrained Baseline/level ≤ 3.1 as negotiated |
| 2 | raw PCM: float32 little endian, interleaved stereo, 48 kHz, any number of frames |

Unknown kinds are ignored (logged once). Send either kind 0 or kind 2 for audio, not both.

## Tests

```
go test -tags nolibopusfile ./...                                  # unit tests
go test -tags "nolibopusfile noaec" ./...                          # without the echo canceller
SOLIN_BRIDGE_SMOKE=1 go test -count=1 -tags nolibopusfile -run Smoke -v ./...  # end to end
```

Build once and set `PKG_CONFIG_PATH` to the absolute path of the
`pkgconfig` directory next to the cached APM library directory.
`echo_test.go` checks AEC3 on
simulated hall echo (delays, a hall-feed offset, double talk, no reference);
`echo_loopback_test.go` plays through `receive`'s player and records it back on real
devices when `SOLIN_AEC_PLAYBACK` and `SOLIN_AEC_CAPTURE` name a playback device and a
capture device that hears it (e.g. a PipeWire null sink and its monitor).

Run Go commands from this directory with the APM pkg-config path set.
The smoke test uses the staged bridge (or `$SOLIN_GALENE_BRIDGE`) and starts
`build/runtime/room/galene` (or `$SOLIN_GALENE`) with a token-only group,
publishes an ffmpeg-generated H.264 stream plus a PCM sine, checks a browser-like Pion
client receives both tracks (and that the audio decodes to the sine), runs `receive`
with `--ignore-user` against an audio-only publisher, checks the echo reference,
and verifies four simultaneous labeled camera feeds on separate loopback ports.
It also tests reconnect after a server restart and token refusal. It needs ffmpeg
with libx264 and a playback device (it plays at `--gain 0`).
