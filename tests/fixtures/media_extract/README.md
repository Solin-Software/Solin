# Media extraction fixtures

These small, synthetic files test the bundled decoder without requiring FFmpeg
command-line tools during test execution. They contain generated colors and
tones, with no third-party media.

- `video.mp4`: two-second red MPEG-4 video, 32 × 24, with a Unicode title.
- `video-cover.mp4`: the same video with an attached green JPEG cover.
- `video-rotated.mp4`: the same video with a 90-degree display matrix.
- `video-sar.mp4`: blue video with a 2:1 sample aspect ratio.
- `video-short.mp4`: a single blue video frame.
- `audio.mp3`: half-second MP3 with a title and no cover.
- `audio-cover.mp3`: the same tone with an attached green JPEG cover.
- `audio-seek-cover.mp3`: an eight-second MP3 with the same cover, for native
  transport tests. Repeated synthetic audio frames omit the short fixture's
  duration index so FFmpeg derives the extended duration from its bitrate.
- `audio-offset-silence.m4a`: AAC with two seconds of tone followed by two
  seconds of silence, with a container start near five seconds. Generated with
  `ffmpeg -f lavfi -i sine=frequency=400:sample_rate=48000:duration=2 -af apad=pad_dur=2 -c:a aac -output_ts_offset 5 audio-offset-silence.m4a`.

Test assertions check content, metadata and display geometry rather than
depending on a particular encoder's exact compressed bytes.
