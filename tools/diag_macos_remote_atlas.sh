#!/usr/bin/env bash
set -euo pipefail

ulimit -c 0
diagnostics="$RUNNER_TEMP/atlas-diagnostics"
mkdir -p "$diagnostics"
export SOLIN_TEST_PROGRESS_LOG="$diagnostics/progress.jsonl"
python_path="$(command -v python)"
tools_path="$(cd "$(dirname "$0")" && pwd)"
atlas="tests/integration/native/test_native_scene_content_pipeline.py::test_remote_scene_atlas_delivers_all_slices_and_detaches_independently[2]"
recording="tests/integration/native/test_native_recording.py::test_native_recording_encoder_scale_does_not_resize_program"
preview="tests/integration/native/test_native_player_preview_geometry.py"

collect_crashes() {
    rc=$?
    if [[ "$rc" != 0 ]]; then
        find "$HOME/Library/Logs/DiagnosticReports" -maxdepth 1 -name '*.ips' \
            -exec cp {} "$diagnostics" \; 2>/dev/null || true
        tail -16 "$SOLIN_TEST_PROGRESS_LOG" || true
    fi
    return "$rc"
}
trap collect_crashes EXIT

live_debugger() {
    lldb --no-lldbinit --batch -o 'settings set target.disable-aslr false' -o 'settings set target.process.stop-on-exec false' -o run \
        -k 'thread backtrace -c 45' -k 'thread backtrace all -c 14' \
        -k 'register read' -- "$python_path" "$@" 2>&1 | tee -a "$diagnostics/lldb.log"
}

if [[ "$SCENARIO" == prefix ]]; then
    live_debugger "$tools_path/diag_macos_remote_atlas_prefix.py"
    test "$(tail -1 "$SOLIN_TEST_PROGRESS_LOG" | python -c 'import sys,json; print(json.load(sys.stdin)["nodeid"])')" = "$atlas"
    test "$(tail -1 "$SOLIN_TEST_PROGRESS_LOG" | python -c 'import sys,json; print(json.load(sys.stdin)["phase"])')" = deferred-destruction
    exit
fi

failed=0
run_probe() {
    mode=$1
    shift
    printf '\nProbe %s\n' "$mode"
    local rc=0
    "$python_path" -m pytest -s -q "$@" || rc=$?
    if ((rc != 0)); then
        printf 'Probe %s exited %d\n' "$mode" "$rc"
        failed=1
        if ((rc == 139)); then
            live_debugger -m pytest -s -q "$@" || true
        fi
    fi
}
for iteration in {1..12}; do
    run_probe "atlas-$iteration" "$atlas"
    run_probe "recording-atlas-$iteration" "$recording" "$atlas"
    run_probe "preview-recording-atlas-$iteration" "$preview" "$recording" "$atlas"
    if ((failed)); then
        break
    fi
done
exit "$failed"
