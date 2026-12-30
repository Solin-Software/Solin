#!/usr/bin/env bash
# Xvfb's separate X screens do not share one RandR desktop.
set -euo pipefail
export DISPLAY=:97 XAUTHORITY="$RUNNER_TEMP/projection.auth"
xauth add "$DISPLAY" . "$(mcookie)"
coproc XSERVER {
    exec sudo /usr/lib/xorg/Xorg "$DISPLAY" -config "$PWD/tests/support/extended-desktop.conf" \
        -auth "$XAUTHORITY" -noreset -nolisten tcp -displayfd 1
}
server=$XSERVER_PID
trap 'sudo kill "$server" 2>/dev/null || true' EXIT
read -r -t 30 -u "${XSERVER[0]}" number
[[ ":$number" == "$DISPLAY" ]]
xrandr --addmode DUMMY1 1280x720
xrandr --output DUMMY0 --mode 1920x1080 --primary --output DUMMY1 --mode 1280x720 --right-of DUMMY0
xrandr --listactivemonitors
openbox &
QT_QPA_PLATFORM=xcb QT_QUICK_BACKEND=software SOLIN_TEST_SECONDARIES=1 "$@"
