#!/usr/bin/env python3
"""A stand-in for ``solin-galene-bridge publish``: counts framed stdin, reports to a file.

Writes ``{"argv", "video", "pcm", "bytes", "pcm_lag_ms"}`` to ``$FAKE_BRIDGE_REPORT`` every 0.25 s and
prints the bridge's JSON state line once the first frame arrives. ``pcm_lag_ms`` is the
[min, max] of (arrival − pts) over the PCM frames, on CLOCK_MONOTONIC: the real bridge
lines the hall echo reference up with the program by that clock.
"""

import json
import os
import struct
import sys
import time

report_path = os.environ.get("FAKE_BRIDGE_REPORT", "")
counts = {"argv": sys.argv[1:], "video": 0, "pcm": 0, "bytes": 0, "pcm_lag_ms": None}
announced = False
last = 0.0
stream = sys.stdin.buffer
while True:
    header = stream.read(13)
    if len(header) < 13:
        break
    kind, pts, length = struct.unpack(">BqI", header)
    stream.read(length)
    if kind == 2:
        lag = (time.monotonic_ns() - pts) / 1e6
        low, high = counts["pcm_lag_ms"] or (lag, lag)
        counts["pcm_lag_ms"] = (min(low, lag), max(high, lag))
    counts["bytes"] += 13 + length
    counts["video" if kind == 1 else "pcm"] += 1
    if not announced:
        announced = True
        print(json.dumps({"event": "state", "state": "connected"}), flush=True)
    if report_path and time.monotonic() - last > 0.25:
        last = time.monotonic()
        with open(report_path + ".tmp", "w") as handle:
            json.dump(counts, handle)
        os.replace(report_path + ".tmp", report_path)
if report_path:   # atomically: the test may read it while this process is still exiting
    with open(report_path + ".tmp", "w") as handle:
        json.dump(counts, handle)
    os.replace(report_path + ".tmp", report_path)
