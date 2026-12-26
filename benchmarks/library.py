"""Measure Download all submission and GUI event delivery with a private loopback origin."""

import math
import statistics
import unittest
from itertools import pairwise
from time import perf_counter
from unittest.mock import patch

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QSignalSpy

from solin.core.jw import languages, music, transport
from solin.core.jw.music import MusicCollection, MusicKey, MusicTrack, MusicVariant
from solin.features.profiles.session import ProfileSession
from tests.support.media_http import Resource, origin
from tests.support.playback import simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

_TRACKS = 164
_LANGUAGES = 1200


class DownloadAll(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        files = {f"/{n}.mp4": Resource(b"test" * 2048) for n in range(1, _TRACKS + 1)}
        self.host = self.enterContext(origin(files))
        entries = [
            dict(
                code=f"L{n}", vernacular=f"Language {n}", name=f"Name {n}", locale="en", isSignLanguage=False
            )
            for n in range(_LANGUAGES)
        ]
        self.enterContext(patch.object(transport, "open_resource", side_effect=OSError))
        self.enterContext(
            patch.object(languages, "load", return_value=languages.Catalog(entries, frozenset()))
        )
        self.enterContext(patch.object(music, "fetch_music", side_effect=self.collection))
        super().setUp()

    def collection(self, key: MusicKey) -> MusicCollection:
        return MusicCollection(
            key,
            "Music",
            tuple(
                MusicTrack(
                    str(n),
                    f"Title {n}",
                    142000,
                    n if key.kind == "songs" else None,
                    "",
                    (MusicVariant(720 if key.video else 0, self.host + f"/{n}.mp4"),),
                )
                for n in range(1, _TRACKS + 1)
            ),
        )

    def test_batch(self) -> None:
        session = require_type(self.workspace.property("session"), ProfileSession)
        lookup = session.language_catalog
        lookup.loadLanguages()
        self.assertTrue(wait_until(lookup.loaded, lambda: not lookup.loading))
        self.assertEqual(len(lookup.property("languages")), _LANGUAGES)
        self.open_section("library")
        catalog = qml(session.property("library"))
        self.assertTrue(
            wait_until(catalog.changed, lambda: catalog.count == _TRACKS and not catalog.checking)
        )
        self.app.processEvents()
        confirmation = QSignalSpy(catalog.batchConfirmation)
        catalog.requestBatch()
        token, _, _, total = confirmation.at(0)
        self.assertEqual(total, _TRACKS)
        # Measure event-loop intervals independently of the synchronous confirmation call.
        samples: list[float] = []
        timer = QTimer(timerType=Qt.TimerType.PreciseTimer)
        timer.timeout.connect(lambda: samples.append(perf_counter()))
        start = perf_counter()
        catalog.confirmBatch(token)
        samples.append(perf_counter())
        timer.start(5)
        try:
            self.assertTrue(
                wait_until(session.downloads.idle, lambda: not session.downloads.running, timeout_ms=30000)
            )
        finally:
            timer.stop()
        samples.append(perf_counter())
        self.assertEqual(catalog.pendingCount, 0)
        gaps = sorted((b - a) * 1000 for a, b in pairwise(samples))
        print(
            f"{total} tracks, {_LANGUAGES} languages, submit={(samples[0] - start) * 1000:.2f} ms, "
            f"elapsed={samples[-1] - start:.2f} s, GUI timer (5 ms) n={len(gaps)} "
            f"P50={statistics.median(gaps):.2f} P95={gaps[math.ceil(0.95 * len(gaps)) - 1]:.2f} max={max(gaps):.2f} ms"
        )


if __name__ == "__main__":
    unittest.main()
