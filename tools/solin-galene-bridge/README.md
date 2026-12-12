# solin-galene-bridge

Helper process that connects Solin to a [Galene](https://galene.org) SFU (v1.2.x) for
hosted hybrid meetings. Solin supervises it; it logs to **stderr** and reports status as
**JSON lines on stdout**.

Build with `python scripts/build_galene_bridge.py` (see that script's docstring for the
per-OS requirements: cgo, libopus, pkg-config). The binary lands in
`build/hosted-meeting/<platform>/`, where `solin.core.hosted_meeting.binaries` finds it.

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

### `receive` — remote participants' audio on a hall output, part-holders' video to local slots

```
solin-galene-bridge receive --ws wss://HOST/ws --group NAME --token JWT \
    [--token-file PATH] [--ignore-user hall-program] [--device ID|NAME] [--gain 1.0] \
    [--channels 2] [--period-ms 10] [--periods 3] [--jitter-ms 40] [--max-delay-ms 200] \
    [--video-ports 47110,47112] [--echo-ref-addr 127.0.0.1:PORT]
```

Joins the group over Galene's WebSocket protocol with the token
(`handshake` v2, `join` with `token`), requests `{"": ["audio"]}`, refuses (`abort`)
offers whose `username` equals `--ignore-user`, and plays every other remote Opus track
on the playback device. PeerConnections use the `rtcConfiguration` (ICE/TURN servers)
from Galene's `joined` message; local ICE candidates are trickled.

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
- Video (only with `--video-ports`): the request becomes `{"": ["audio", "video"]}` and
  each remote H.264 track takes a free *slot*, one per port, in order. Its RTP is
  forwarded undecoded to `127.0.0.1:<port>`, rewritten to payload type 96, one fixed
  SSRC per slot and continuous sequence numbers and timestamps, so a new part-holder in
  a slot is just a new keyframe for the reader (Solin's libobs `ffmpeg_source` on an SDP
  file, see `solin.core.hosted_meeting.participant_video`). A user who comes back gets
  their previous slot when it is free. Keyframes (PLI) are requested at 0, 0.5, 1.5 and
  4 s after a slot starts or resumes from a 2 s pause, because `ffmpeg_source` drops the
  first keyframe after it opens, and then every 10 s, for a reader that reopens. Tracks
  beyond the last slot are not forwarded.

stdout events:

```json
{"event":"state","state":"connected"}       // connecting | connected | reconnecting | failed
{"event":"stream","id":"…","user":"Ana Souza","state":"started"}   // or "stopped"
{"event":"video","slot":1,"id":"…","user":"Ana Souza","state":"started"}   // or "stopped"
```

### `tunnel` — the meeting's link to the hub (replaces frpc)

```
SOLIN_TUNNEL_SECRET=<the code's secret> solin-galene-bridge tunnel \
    --url wss://meet.solin.run/api/tunnel --code k7m4p2 --target 127.0.0.1:8780
```

Connects out to the hub over HTTPS (port 443), proves it owns the meeting code with its secret
(taken from the environment, never the command line), and serves every visitor connection the
hub sends from the meeting web server at `--target`. Reconnects by itself after a drop (1 s,
doubling to 30 s); after a refusal it waits as long as the hub says (at least 10 s). The hub
is verified against the system's trusted authorities, or only `--ca-file` (a development hub).
`--connect HOST:PORT` dials that address instead of the URL's host (development).

On the wire: a WebSocket whose first text message is `{"code", "secret", "version"}`; the hub
answers `{"ok": true}` or `{"error", "retryAfter"}`, then binary messages carry a
[yamux](https://github.com/hashicorp/yamux) session in which the hub opens one stream per
visitor connection. The hub's end is `relay/` in the solin-hub repository.

stdout: `{"event": "state", "state": "connecting" | "online" | "refused", "detail": "..."}` on
every change (`refused` carries the hub's reason, such as a daily limit).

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
SOLIN_BRIDGE_SMOKE=1 go test -tags nolibopusfile -run Smoke -v ./...  # end to end
```

The echo canceller links the `solin-webrtc-apm` pkg-config package that
`scripts/build_galene_bridge.py` builds: run that script once, then test with
`PKG_CONFIG_PATH=build/webrtc-apm-2.1/<platform>/pkgconfig`. `echo_test.go` checks AEC3 on
simulated hall echo (delays, a hall-feed offset, double talk, no reference);
`echo_loopback_test.go` plays through `receive`'s player and records it back on real
devices when `SOLIN_AEC_PLAYBACK` and `SOLIN_AEC_CAPTURE` name a playback device and a
capture device that hears it (e.g. a PipeWire null sink and its monitor).

The smoke test (`smoke_test.go`) starts the Galene in
`build/hosted-meeting/<platform>/galene` (or `$SOLIN_GALENE`) with a token-only group,
publishes an ffmpeg-generated H.264 stream plus a PCM sine, checks a browser-like Pion
client receives both tracks (and that the audio decodes to the sine), runs `receive`
with `--ignore-user` against a second, audio-only publisher, restarts Galene to check
both bridges reconnect, and checks that bad tokens exit with code 3. It needs ffmpeg
with libx264 and a playback device (it plays at `--gain 0`).
