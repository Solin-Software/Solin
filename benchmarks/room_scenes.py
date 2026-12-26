"""Measure room scene delivery from the current checkout with synthetic loopback RTP inputs."""

import argparse
import json
import math
import os
import platform
import shutil
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

import psutil

COLORS = (0xDC2424, 0x249024, 0x243CDC, 0xD8BB24, 0xA424B2)
ROOT = Path(__file__).resolve().parents[1]


def _make_clips(ffmpeg: str, clips: Path) -> None:
    for slot, color in enumerate(COLORS, start=1):
        size = "1280x720" if slot < len(COLORS) else "1920x1080"
        graph = (
            f"color=c=0x{color:06x}:s={size}:r=30[bg];"
            "testsrc2=s=160x90:r=30[motion];[bg][motion]overlay=0:0,format=yuv420p"
        )
        subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-filter_complex_threads",
                "1",
                "-filter_complex",
                graph,
                "-t",
                "4",
                "-an",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-g",
                "15",
                "-keyint_min",
                "15",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                str(clips / f"{slot}.mp4"),
            ],
            check=True,
            timeout=30,
        )


def _worker(
    args: argparse.Namespace,
    count: int,
    thumbnails: bool,
    clips: Path,
    scratch: Path,
) -> dict:
    scratch.mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    env["SOLIN_RUNTIME"] = str(args.runtime)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    command = [
        sys.executable,
        "-m",
        "benchmarks._room_scenes_worker",
        str(count),
        str(int(thumbnails)),
        str(int(args.part_preview)),
        str(args.cycles),
        str(args.hold),
        args.ffmpeg,
        str(clips),
        str(scratch),
    ]
    log = scratch / "worker.log"
    with (
        log.open("wb") as handle,
        subprocess.Popen(command, cwd=ROOT, env=env, stdout=handle, stderr=subprocess.STDOUT) as worker,
    ):
        try:
            worker.wait(timeout=30 + args.hold + args.cycles * 3 * (args.hold + 9))
        except BaseException:
            with suppress(psutil.NoSuchProcess):
                children = psutil.Process(worker.pid).children(recursive=True)
                for child in children:
                    with suppress(psutil.NoSuchProcess):
                        child.kill()
                psutil.wait_procs(children, timeout=5)
            worker.kill()
            raise
    if worker.returncode:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-50:]
        raise RuntimeError("\n".join(tail))
    report = json.loads((scratch / "report.json").read_text(encoding="utf-8"))
    imported = Path(report.pop("source"))
    if not imported.is_relative_to(ROOT / "src"):
        raise RuntimeError(f"Worker imported Solin from outside the checkout: {imported}")
    return report | dict(participants=count, thumbnails=thumbnails)


def _stats(samples: list[float]) -> dict:
    sorted_values = sorted(samples)
    return dict(n=len(samples), p50=median(samples), p95=sorted_values[math.ceil(len(samples) * 0.95) - 1])


def _summarize(reports: list[dict]) -> dict:
    summary: dict = {
        "prepare_ms": _stats([r["prepare_ms"] for r in reports]),
        "windows": len(reports),
        "elapsed_seconds": sum(r["elapsed_seconds"] for r in reports),
        "obs_lagged": sum(r["obs_lagged"] for r in reports),
        "obs_skipped": sum(r["obs_skipped"] for r in reports),
        "cpu_cores_p50": median(r["cpu_cores"] for r in reports),
        "rss_sampled_peak_mib": max(r["rss_sampled_peak_mib"] for r in reports),
        "rss_cycle_growth_mib": [r["rss_end_cycles_mib"][-1] - r["rss_end_cycles_mib"][0] for r in reports],
        "rss_return_growth_mib": [r["rss_after_return_mib"] - r["rss_before_mib"] for r in reports],
        "capture_opens_max": max(r["capture_opens"] for r in reports),
        "captures_peak": max(r["captures_peak"] for r in reports),
        "captures_after_return": max(r["captures_after_return"] for r in reports),
    }
    for output in ("program", "projection"):
        summary[output] = dict(
            take_ms=_stats([r["take_ms"][output] for r in reports]),
            media_ms=_stats([m[output] for r in reports for m in r["switch_ms"]["media"]]),
            pip_ms=_stats([m[output] for r in reports for m in r["switch_ms"]["pip"]]),
            grid_ms=_stats([m[output] for r in reports for m in r["switch_ms"]["grid"]]),
            release_ms=_stats([r["release_ms"][output] for r in reports]),
            gaps_ms=_stats([gap for r in reports for gap in r[output]["gaps_ms"]]),
            missing=sum(r[output]["missing"] for r in reports),
            delivered=sum(r[output]["delivered"] for r in reports),
        )
    return summary


def _print(key: str, result: dict) -> None:
    def pair(stats: dict) -> str:
        return f"{stats['p50']:.1f}/{stats['p95']:.1f}"

    print(f"{key} | {result['windows']} trials, {result['elapsed_seconds']:.1f}s measured")
    print(
        f"  Prepare {pair(result['prepare_ms'])} ms | RSS peak {result['rss_sampled_peak_mib']:.1f} MiB | "
        f"cycle RSS growth {', '.join(f'{x:+.1f}' for x in result['rss_cycle_growth_mib'])} MiB | "
        f"return RSS change {', '.join(f'{x:+.1f}' for x in result['rss_return_growth_mib'])} MiB | "
        f"CPU {result['cpu_cores_p50']:.2f} cores"
    )
    print(
        f"  OBS lagged/skipped {result['obs_lagged']}/{result['obs_skipped']} | "
        f"participant captures open/peak/after return "
        f"{result['capture_opens_max']}/{result['captures_peak']}/{result['captures_after_return']}"
    )
    for output in ("program", "projection"):
        row = result[output]
        print(
            f"  {output:10} P50/P95 ms | take {pair(row['take_ms'])} | grid->media {pair(row['media_ms'])} | "
            f"media->PiP {pair(row['pip_ms'])} | PiP->grid {pair(row['grid_ms'])} | return {pair(row['release_ms'])} | "
            f"gap {pair(row['gaps_ms'])} | missing/delivered {row['missing']}/{row['delivered']}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runtime", type=Path, default=ROOT / "build/runtime", help="prepared native runtime"
    )
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg"), help="FFmpeg executable with libx264")
    parser.add_argument("--cycles", type=int, default=8, help="grid->media->PiP->grid cycles per trial")
    parser.add_argument("--hold", type=float, default=0.65, help="seconds per hold (minimum 0.5)")
    parser.add_argument("--repeats", type=int, default=3, help="fresh processes per case")
    parser.add_argument(
        "--participants", type=int, choices=[1, 4], nargs="+", default=[1, 4], help="input counts to run"
    )
    parser.add_argument(
        "--thumbnails", choices=["both", "off", "on"], default="both", help="render private scene thumbnails"
    )
    parser.add_argument("--part-preview", action="store_true", help="also render a 960x540 private grid feed")
    parser.add_argument("--json", type=Path, help="optional location for per-trial samples and the summary")
    args = parser.parse_args()
    args.runtime = args.runtime.resolve()
    ffmpeg = shutil.which(args.ffmpeg) if args.ffmpeg else None
    if not ffmpeg or not (args.runtime / "pylibobs").is_dir():
        parser.error("Supply --ffmpeg with libx264 and a prepared --runtime")
    args.ffmpeg = str(Path(ffmpeg).resolve())
    if args.cycles < 1 or args.repeats < 1 or not math.isfinite(args.hold) or args.hold < 0.5:
        parser.error("Use positive cycles/repeats and a hold of at least 0.5 s")
    if len(set(args.participants)) != len(args.participants):
        parser.error("Supply each participant count once")

    modes = [False, True] if args.thumbnails == "both" else [args.thumbnails == "on"]
    print(
        f"{platform.platform()} | Python {platform.python_version()} | "
        f"{args.cycles} cycles | hold {args.hold:g}s | "
        f"private operator preview {'on' if args.part_preview else 'off'}",
        flush=True,
    )
    reports: list[dict] = []
    with TemporaryDirectory(prefix="solin-room-scenes-") as directory:
        temp = Path(directory).resolve()
        clips = temp / "clips"
        clips.mkdir()
        _make_clips(args.ffmpeg, clips)
        for trial in range(1, args.repeats + 1):
            for count in args.participants:
                for thumbnails in modes:
                    key = f"{count}p thumbnails={'on' if thumbnails else 'off'}"
                    print(f"Trial {trial}/{args.repeats} | {key}", flush=True)
                    scratch = temp / f"trial-{len(reports)}"
                    report = _worker(args, count, thumbnails, clips, scratch)
                    reports.append(report | dict(trial=trial, case=key))

    summary = {}
    for key in sorted({r["case"] for r in reports}):
        summary[key] = _summarize([r for r in reports if r["case"] == key])
    if args.json:
        payload = dict(
            schema=2,
            platform=platform.platform(),
            processor=platform.processor(),
            python=platform.python_version(),
            ffmpeg=subprocess.check_output([args.ffmpeg, "-version"], text=True).splitlines()[0],
            libobs_versions=sorted({r["libobs_version"] for r in reports}),
            participants=args.participants,
            thumbnails=args.thumbnails,
            repeats=args.repeats,
            cycles=args.cycles,
            hold_seconds=args.hold,
            part_preview=args.part_preview,
            trials=reports,
            summary=summary,
        )
        args.json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    for key, result in summary.items():
        _print(key, result)


if __name__ == "__main__":
    main()
