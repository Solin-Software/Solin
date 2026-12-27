"""Measure synthetic Bible projection from selection through on-demand QImage rendering.

Each fresh process runs the same passage twice, excluding startup and fixture creation.
The OS font cache is shared across cold and warm passes.
"""

import argparse
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from statistics import median
from threading import Event
from time import perf_counter_ns

import psutil
from PySide6.QtCore import QSize, qVersion
from PySide6.QtGui import QFont, QGuiApplication, QRawFont

from solin.features.bible.epub_text import Verse
from solin.features.bible.projection.layout import Style, paginate
from solin.features.bible.selection import VerseSelection, range_label

_READING = Style("reading", "", 100, False)
_BLUE = replace(_READING, theme="blue")


def _application() -> QGuiApplication:
    # Offscreen Qt can substitute missing glyphs and change the page count.
    platform = {"win32": "windows", "darwin": "cocoa"}.get(sys.platform)
    args = ["bible_projection"]
    if platform:
        args.extend(["-platform", platform])
    return QGuiApplication(args)


def _chapter() -> tuple[Verse, ...]:
    lines = (
        "Daylight filled the valley.",
        "They walked along the river and followed the narrow path toward the distant hills.",
        "At noon they rested beside a spring.",
        "Beyond the trees they saw the city, its gates open and its streets full of people.",
    )
    return tuple(Verse(number, (lines[(number - 1) % len(lines)],)) for number in range(1, 177))


@dataclass
class Sample:
    timings: dict[str, float]
    rss: dict[str, float]
    pages: list[float]
    themed_count: int


def _measure(chapter: tuple[Verse, ...], whole: bool, size: QSize) -> Sample:
    process = psutil.Process()

    def memory() -> float:
        return process.memory_info().rss / 2**20

    cancelled = Event().is_set
    rss = {"start": memory()}
    start = perf_counter_ns()
    selection = VerseSelection(verses=tuple(v.number for v in chapter))
    if whole:
        selection.reset(True)
    else:
        selection.choose(16)
        selection.choose(18)
    selected = set(selection.selected)
    passage = tuple(v for v in chapter if v.number in selected)
    reference = "Sample 119" if whole else f"Sample 119:{range_label(*selection.intervals[0])}"
    timings = {"selection": (perf_counter_ns() - start) / 1e6}
    rss["selection"] = memory()
    if len(passage) != (176 if whole else 3):
        raise RuntimeError("Unexpected projection selection")

    start = perf_counter_ns()
    document = paginate(passage, reference, _READING, size, cancelled)
    timings["pagination"] = (perf_counter_ns() - start) / 1e6
    rss["pagination"] = memory()
    if document.first_verse(0) != passage[0].number:
        raise RuntimeError("Missing first verse")

    start = perf_counter_ns()
    preview = document.render(0)
    timings["preview"] = (perf_counter_ns() - start) / 1e6
    rss["preview"] = memory()
    if preview.size() != size:
        raise RuntimeError("Invalid preview frame")

    # The visible preview survives until the replacement is ready.
    start = perf_counter_ns()
    themed = paginate(passage, reference, _BLUE, size, cancelled)
    replacement = themed.render(0)
    timings["theme"] = (perf_counter_ns() - start) / 1e6
    rss["theme"] = memory()
    if replacement.size() != size or themed.first_verse(0) != passage[0].number:
        raise RuntimeError("Invalid themed preview")
    themed_count = themed.count
    del preview, replacement, themed

    # Sample with one live frame. Keep RSS reads and checks outside each render timer.
    pages = []
    peak = 0.0
    for index in range(document.count):
        start = perf_counter_ns()
        image = document.render(index)
        pages.append((perf_counter_ns() - start) / 1e6)
        peak = max(peak, memory())
        if image.size() != size:
            raise RuntimeError("Invalid projection frame")
        del image
    timings["sequence"] = sum(pages)
    rss["sequence"] = peak

    del document
    rss["end"] = memory()
    return Sample(timings, rss, pages, themed_count)


def _pair(height: int, whole: bool) -> tuple[Sample, Sample]:
    app = _application()
    chapter = _chapter()
    size = QSize(height * 16 // 9, height)
    cold = _measure(chapter, whole, size)
    warm = _measure(chapter, whole, size)
    app.quit()
    return cold, warm


def _stats(values: list[float]) -> str:
    p95 = sorted(values)[math.ceil(len(values) * 0.95) - 1]
    return f"{median(values):.3f}/{p95:.3f}"


def _report(stage: str, samples: list[Sample]) -> None:
    counts = {(len(s.pages), s.themed_count) for s in samples}
    if len(counts) != 1:
        raise RuntimeError(f"Inconsistent reading/blue page counts: {counts}")
    reading, blue = counts.pop()
    print(f"  {stage}, n={len(samples)}, reading/blue pages {reading}/{blue}")
    for metric in samples[0].timings:
        time = _stats([s.timings[metric] for s in samples])
        rss = _stats([s.rss[metric] for s in samples])
        print(f"    {metric:12} {time} ms, RSS {rss} MiB")
    pages = [value for s in samples for value in s.pages]
    print(f"    per page     {_stats(pages)} ms, n={len(pages)}")
    before = _stats([s.rss["start"] for s in samples])
    after = _stats([s.rss["end"] for s in samples])
    peak = max(max(s.rss.values()) for s in samples)
    print(f"    RSS start {before}, end {after}, sampled peak {peak:.1f} MiB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=20, help="Fresh processes per case")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("Runs must be positive")
    app = _application()
    font = QRawFont.fromFont(QFont())
    text = "Sample 0123456789:–" + "".join(p for v in _chapter() for p in v.paragraphs)
    if not font.isValid() or not all(font.supportsCharacter(ord(c)) for c in set(text)):
        raise RuntimeError("The system font cannot display the synthetic passage")
    print(f"{sys.platform}, Qt {qVersion()} {app.platformName()}, system font {font.familyName()}")
    print("P50/P95, cold/warm passes per process")
    print("Reading preview, blue layout + preview, full reading sequence (sum of renders, peak RSS)")
    with ProcessPoolExecutor(max_workers=1, max_tasks_per_child=1) as pool:
        for height in (1080, 2160):
            for whole in (False, True):
                print(f"{height * 16 // 9}x{height}, {176 if whole else 3} verses", flush=True)
                pairs = [pool.submit(_pair, height, whole).result() for _ in range(args.runs)]
                _report("cold", [cold for cold, _ in pairs])
                _report("warm", [warm for _, warm in pairs])


if __name__ == "__main__":
    main()
