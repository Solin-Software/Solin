"""Gate a pending native seek to diagnose cover-art startup on macOS Intel."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time


_GATE_PATCH = (
    "--- a/shared/media-playback/media-playback/media.c\n"
    "+++ b/shared/media-playback/media-playback/media.c\n"
    "@@ -17,4 +17,5 @@\n"
    " #include <util/platform.h>\n"
    " \n"
    " #include <assert.h>\n"
    "+#include <stdlib.h>\n"
    " \n"
    "@@ -1181,4 +1181,18 @@\n"
    " \t\t}\n"
    " \n"
    " \t\tif (seek) {\n"
    "+\t\t\tconst char *waiting = getenv(\"SOLIN_DIAG_SEEK_WAITING\");\n"
    "+\t\t\tconst char *release = getenv(\"SOLIN_DIAG_SEEK_RELEASE\");\n"
    "+\t\t\tif (waiting && release && m->has_audio && !m->has_video) {\n"
    "+\t\t\t\tFILE *marker = os_fopen(waiting, \"w\");\n"
    "+\t\t\t\tif (!marker)\n"
    "+\t\t\t\t\treturn false;\n"
    "+\t\t\t\tfclose(marker);\n"
    "+\t\t\t\tconst uint64_t deadline = os_gettime_ns() + UINT64_C(5000000000);\n"
    "+\t\t\t\twhile (!os_file_exists(release) && os_gettime_ns() < deadline)\n"
    "+\t\t\t\t\tos_sleep_ms(1);\n"
    "+\t\t\t\tif (!os_file_exists(release))\n"
    "+\t\t\t\t\treturn false;\n"
    "+\t\t\t}\n"
    "+\n"
    " \t\t\tm->seek_next_ts = true;\n"
)


def install_gate() -> None:
    patches = Path("native/media_playback/patches")
    manifest = patches / "series.json"
    series = json.loads(manifest.read_text(encoding="utf-8"))
    filename = "999-cover-art-seek-diagnostic.patch"
    (patches / filename).write_text(_GATE_PATCH, encoding="utf-8")
    series.append({"file": filename, "purpose": "Gate audio-only seek in the diagnostic", "upstream": "private"})
    manifest.write_text(json.dumps(series, indent=2) + "\n", encoding="utf-8")


def reproduce() -> None:
    from solin.core.media.obs_runtime import MediaTrackSelection
    from solin.core.scenes.libobs_media_source import STATE_PAUSED, STATE_PLAYING
    from tests._paths import MEDIA_EXTRACT_FIXTURES
    from tests.integration.native.test_native_media_startup import _native_media, _observation, _wait_for

    with TemporaryDirectory() as directory, _native_media() as (_runtime, media, _path):
        waiting = Path(directory) / "waiting"
        release = Path(directory) / "release"
        os.environ["SOLIN_DIAG_SEEK_WAITING"] = str(waiting)
        os.environ["SOLIN_DIAG_SEEK_RELEASE"] = str(release)
        try:
            path = MEDIA_EXTRACT_FIXTURES / "audio-seek-cover.mp3"
            assert media.open(str(path), autoplay=False, volume_percent=63)
            media.require_video_frame()

            # Wait for the real audio clock to pass the historical cutoff while
            # startup is muted and before the first application transport poll.
            assert _wait_for(lambda: media.position_ms > 100), _observation(media)
            assert media.source.volume == 0, _observation(media)
            media.apply_startup_transport()
            assert _wait_for(waiting.exists, timeout=2), "Worker did not reach the native seek gate"

            def pause_acknowledged() -> bool:
                media.apply_startup_transport()
                return media.source.media_state == STATE_PAUSED and media.source.volume > 0

            assert _wait_for(pause_acknowledged, timeout=2), _observation(media)
            before_seek = _observation(media)
            print("Paused while decoder seek is blocked:", before_seek, flush=True)
            assert before_seek["position_ms"] > 100, before_seek
            assert media.presentation_status == (MediaTrackSelection.AUDIO_ONLY, True)
            assert not media.video_frame_ready
        finally:
            release.touch()

        assert _wait_for(lambda: media.position_ms == 0, timeout=2), _observation(media)
        print("After decoder seek completed:", _observation(media), flush=True)
        assert media.source.media_state == STATE_PAUSED
        assert not media.wait_for_video_frame(deadline=time.monotonic() + 0.5)

        media.play()
        assert _wait_for(lambda: media.source.media_state == STATE_PLAYING and media.position_ms > 200)
        assert not media.video_frame_ready


if __name__ == "__main__":
    {"install-gate": install_gate, "reproduce": reproduce}[sys.argv[1]]()
