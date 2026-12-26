#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
OUTPUT_ROOT="${SOLIN_BUILD_DIR:-${PROJECT_ROOT}/build/linux}"
if [[ -n "${SOLIN_WORK_DIR:-}" ]]; then
    WORK_ROOT="${SOLIN_WORK_DIR}"
elif grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null; then
    WORK_ROOT="${HOME}/.cache/solin/build-linux"
else
    WORK_ROOT="${OUTPUT_ROOT}"
fi
DIST_DIR="${WORK_ROOT}/main.dist"
FINAL_DIST_DIR="${OUTPUT_ROOT}/main.dist"

fail() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

# Direct DT_NEEDED providers for the pinned pylibobs Linux wheel.
# Shared by Quality and the Ubuntu 26.04 AppImage build.
# Apt supplies transitive dependencies; libavfilter also serves Solin playback.
libobs_runtime_packages=(
    libasound2t64
    libavcodec62
    libavdevice62
    libavfilter11
    libavformat62
    libavutil60
    libc6
    libcurl4t64
    libdrm2
    libegl1
    libfontconfig1
    libfreetype6
    libgcc-s1
    libglib2.0-0t64
    libjansson4
    libmbedcrypto16
    libmbedtls21
    libmbedx509-7
    libpci3
    libpipewire-0.3-0t64
    libpulse0
    librist4
    libspeexdsp1
    libsrt1.5-openssl
    libstdc++6
    libswresample6
    libswscale9
    libudev1
    libuuid1
    libv4l-0t64
    libva-drm2
    libva2
    libvpl2
    libwayland-client0
    libwayland-egl1
    libx11-6
    libx11-xcb1
    libx264-165
    libxcb-composite0
    libxcb-randr0
    libxcb-shm0
    libxcb-xfixes0
    libxcb-xinerama0
    libxcb1
    libxkbcommon0
    zlib1g
)
media_build_packages=(
    libavcodec-dev
    libavdevice-dev
    libavfilter-dev
    libavformat-dev
    libavutil-dev
    libswscale-dev
    libsimde-dev
)
if [[ "${1:-}" == "--print-native-packages" && "$#" == 1 ]]; then
    printf '%s\n' "${libobs_runtime_packages[@]}" "${media_build_packages[@]}"
    exit 0
fi
[[ "$#" == 0 ]] || fail "Usage: $0 [--print-native-packages]"

resolve_linked_library() {
    local binary="$1"
    local library_name="$2"

    LC_ALL=C ldd "${binary}" \
        | awk -v library_name="${library_name}" \
            '$1 == library_name && $2 == "=>" { sub(/^[^=]+=> /, ""); sub(/ \(0x[[:xdigit:]]+\)$/, ""); print }'
}

stage_linked_library() {
    local binary="$1"
    local library_name="$2"
    local library_path

    library_path="$(resolve_linked_library "${binary}" "${library_name}")"
    [[ -n "${library_path}" && -f "${library_path}" ]] \
        || fail "Linux runtime dependency was not found: ${library_name}"
    if [[ ! "${library_path}" -ef "${DIST_DIR}/${library_name}" ]]; then
        cp -Lf "${library_path}" "${DIST_DIR}/${library_name}"
    fi
}

resolve_python() {
    local candidate
    for candidate in \
        "${SOLIN_PYTHON:-}" \
        "${PROJECT_ROOT}/.venv/bin/python" \
        "${HOME}/.venvs/solin/bin/python"; do
        if [[ -n "${candidate}" && -x "${candidate}" ]]; then
            printf '%s\n' "${candidate}"
            return
        fi
    done

    command -v python3 || fail \
        "Python 3.13 was not found. Set SOLIN_PYTHON to the Linux environment's interpreter."
}

[[ "$(uname -s)" == "Linux" ]] || fail "This script must run on Linux or WSL 2."

PYTHON="$(resolve_python)"
cd "${PROJECT_ROOT}"
export PYTHONPATH="${PROJECT_ROOT}/src"

"${PYTHON}" - <<'PY'
import platform
import sys

from solin.core.releases.manifest import REQUIRED_ASSETS

if sys.version_info[:2] != (3, 13):
    raise SystemExit(
        f"Solin requires Python 3.13.x. Found {sys.version.split()[0]}. "
        "Set SOLIN_PYTHON to a compatible Linux interpreter."
    )
if platform.machine() != "x86_64":
    raise SystemExit("Solin Linux builds require x86_64.")
libc, version = platform.libc_ver()
floor = REQUIRED_ASSETS[("linux", "x86_64", "appimage")][1]
if libc != "glibc" or tuple(map(int, version.split("."))) < tuple(map(int, floor.split("."))):
    raise SystemExit(
        f"The Ubuntu 26.04 libobs dependency runtime requires glibc {floor} or newer. "
        "Use Ubuntu 26.04 x86_64 (including WSL 2). Ubuntu 24.04 and older are unsupported."
    )
PY

for command_name in cmake dpkg-query gcc g++ git go meson ninja patchelf pkg-config readelf xdotool; do
    command -v "${command_name}" >/dev/null || fail "Missing required command: ${command_name}"
done
XDOTOOL_SOURCE="$(command -v xdotool)"

if [[ -z "${CMAKE_PREFIX_PATH:-}" ]]; then
    "${PYTHON}" -m tools.native.qt_sdk
    export CMAKE_PREFIX_PATH="${PROJECT_ROOT}/build/qt-sdk"
fi
"${PYTHON}" -m tools.native prepare
"${PYTHON}" -m tools.native room

rm -rf -- "${DIST_DIR}" "${WORK_ROOT}/main.build"
"${PYTHON}" -m scripts.package_runtime build \
    --output-dir="${WORK_ROOT}" \
    --output-filename=Solin.bin \
    --include-qt-plugins=platforms,platformthemes,imageformats,position,xcbglintegrations,tls

[[ -x "${DIST_DIR}/Solin.bin" ]] || fail "Nuitka did not produce ${DIST_DIR}/Solin.bin."
"${PYTHON}" -m scripts.package_runtime stage --dist-dir "${DIST_DIR}"
"${PYTHON}" -m tools.native.linux "${DIST_DIR}"

# Omit the optional TIFF plugin: some PySide6 wheels require libtiff.so.5,
# while Ubuntu 26.04 supplies libtiff.so.6. Never alias incompatible ABIs.
rm -f "${DIST_DIR}/PySide6/qt-plugins/imageformats/libqtiff.so"

# Qt's XCB platform plugin depends on a small set of helper libraries that are
# absent from some minimal desktop installations. Bundle only those stable XCB
# helpers; core X11, OpenGL, libc and graphics-driver libraries remain supplied
# by the host system, as required for cross-distribution compatibility.
QXCB_PLUGIN="${DIST_DIR}/PySide6/qt-plugins/platforms/libqxcb.so"
xcb_helper_libraries=(
    libxkbcommon-x11.so.0
    libxcb-cursor.so.0
    libxcb-icccm.so.4
    libxcb-util.so.1
    libxcb-image.so.0
    libxcb-keysyms.so.1
    libxcb-randr.so.0
    libxcb-render-util.so.0
    libxcb-xfixes.so.0
    libxcb-shape.so.0
    libxcb-xkb.so.1
)
for library_name in "${xcb_helper_libraries[@]}"; do
    stage_linked_library "${QXCB_PLUGIN}" "${library_name}"
done

# Zoom screen-share automation calls xdotool as an external process. Keep the
# executable in the private payload and bundle only its non-core X11 libraries;
# the launcher's private PATH makes it discoverable without modifying the host.
mkdir -p "${DIST_DIR}/bin" "${DIST_DIR}/licenses"
cp -Lf "${XDOTOOL_SOURCE}" "${DIST_DIR}/bin/xdotool"
chmod 755 "${DIST_DIR}/bin/xdotool"

xdotool_libraries=(
    libxdo.so.3
    libXtst.so.6
    libXinerama.so.1
)
for library_name in "${xdotool_libraries[@]}"; do
    stage_linked_library "${XDOTOOL_SOURCE}" "${library_name}"
done

patchelf --set-rpath "\$ORIGIN/.." "${DIST_DIR}/bin/xdotool"
patchelf --set-rpath "\$ORIGIN" "${DIST_DIR}/libxdo.so.3"

license_sources=(
    /usr/share/doc/xdotool/copyright
    /usr/share/doc/libxtst6/copyright
    /usr/share/doc/libxinerama1/copyright
)
for license_source in "${license_sources[@]}"; do
    [[ -f "${license_source}" ]] \
        || fail "Required redistribution notice was not found: ${license_source}"
    cp -f "${license_source}" \
        "${DIST_DIR}/licenses/$(basename "$(dirname "${license_source}")").txt"
done

for library_name in "${xdotool_libraries[@]}"; do
    packaged_library="$(resolve_linked_library "${DIST_DIR}/bin/xdotool" "${library_name}")"
    [[ -n "${packaged_library}" ]] \
        || fail "Bundled xdotool dependency was not resolved: ${library_name}"
    [[ "$(realpath "${packaged_library}")" == "$(realpath "${DIST_DIR}/${library_name}")" ]] \
        || fail "Bundled xdotool resolved ${library_name} outside the private payload."
done

cat > "${DIST_DIR}/run-solin" <<'LAUNCHER'
#!/bin/sh
set -eu
case "$0" in
    */*) APP_PARENT=${0%/*} ;;
    *) APP_PARENT=. ;;
esac
APP_DIR=$(CDPATH= cd -- "${APP_PARENT:-/}" && pwd)
export PATH="$APP_DIR/bin${PATH:+:$PATH}"
export QT_QPA_PLATFORM=${QT_QPA_PLATFORM:-xcb}
exec "$APP_DIR/Solin.bin" "$@"
LAUNCHER
chmod 755 "${DIST_DIR}/run-solin"

"${PYTHON}" -m scripts.package_runtime verify --executable "${DIST_DIR}/Solin.bin"

if [[ "${WORK_ROOT}" != "${OUTPUT_ROOT}" ]]; then
    rm -rf "${FINAL_DIST_DIR}"
    mkdir -p "${OUTPUT_ROOT}"
    cp -a "${DIST_DIR}" "${FINAL_DIST_DIR}"
else
    FINAL_DIST_DIR="${DIST_DIR}"
fi

printf '\nSolin Linux standalone build completed: %s\n' "${FINAL_DIST_DIR}"
printf 'Run it with: %s/run-solin\n' "${FINAL_DIST_DIR}"
