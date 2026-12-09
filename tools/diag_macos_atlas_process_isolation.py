"""Compare in-process and isolated native recording before the atlas test."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

_RECORDING = (
    "tests/integration/native/test_native_recording.py"
    "::test_native_recording_encoder_scale_does_not_resize_program"
)
_ATLAS = (
    "tests/integration/native/test_native_scene_content_pipeline.py"
    "::test_remote_scene_atlas_delivers_all_slices_and_detaches_independently[2]"
)
_TRIALS = 16


def run_trial(directory: Path, mode: str, number: int) -> tuple[str, int | None]:
    prefix = directory / f"{number:02d}-{mode}"
    env = os.environ | {"SOLIN_TEST_PROGRESS_LOG": str(prefix.with_suffix(".jsonl"))}
    groups = (("shared", (_RECORDING, _ATLAS)),) if mode == "shared" else (
        ("recording", (_RECORDING,)),
        ("atlas", (_ATLAS,)),
    )
    with prefix.with_suffix(".log").open("wb") as log:
        for phase, tests in groups:
            log.write(f"Starting {phase}\n".encode())
            log.flush()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "pytest", "-q", "-s", *tests],
                    stdout=log, stderr=subprocess.STDOUT, env=env, check=False, timeout=90,
                )
            except subprocess.TimeoutExpired:
                return phase, None
            if result.returncode:
                return phase, result.returncode
    return "complete", 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", choices=("shared", "isolated"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    modes = (args.first, "isolated" if args.first == "shared" else "shared")
    counts: Counter[tuple[str, str]] = Counter()
    with (args.directory / "trials.jsonl").open("w", encoding="utf-8", buffering=1) as results:
        for number in range(1, _TRIALS + 1):
            for mode in modes:
                phase, code = run_trial(args.directory, mode, number)
                category = {0: "pass", -signal.SIGSEGV: "segfault", None: "timeout"}.get(code, "fail")
                counts[mode, category] += 1
                record = json.dumps(dict(trial=number, mode=mode, phase=phase, code=code, result=category))
                print(record, flush=True)
                results.write(record + "\n")
    for (mode, result), count in sorted(counts.items()):
        print(f"{mode}: {count} {result}")
    if any(result != "pass" for _, result in counts):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
