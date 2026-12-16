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
QML_STAGE_ROOT="${WORK_ROOT}/qml-runtime"
QML_ARCHIVE="${QML_STAGE_ROOT}/solin-qml.rcc"
QML_QT_DIR="${QML_STAGE_ROOT}/PySide6/qml"
QT_LIBRARY_DIR="${QML_STAGE_ROOT}/qt-libs"
TRANSLATIONS_DIR="${WORK_ROOT}/translations/linux"
DIST_DIR="${WORK_ROOT}/main.dist"
FINAL_DIST_DIR="${OUTPUT_ROOT}/main.dist"

fail() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

# Direct DT_NEEDED providers for the pinned pylibobs Linux wheel and OBS mux.
# Verified against the official OBS 33 Ubuntu 26.04 asset and published wheel.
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

    ldd "${binary}" \
        | awk -v library_name="${library_name}" \
            '$1 == library_name && $2 == "=>" { print $3; exit }'
}

stage_linked_library() {
    local binary="$1"
    local library_name="$2"
    local library_path

    library_path="$(resolve_linked_library "${binary}" "${library_name}")"
    [[ -n "${library_path}" && -f "${library_path}" ]] \
        || fail "Linux runtime dependency was not found: ${library_name}"
    cp -Lf "${library_path}" "${DIST_DIR}/${library_name}"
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

"${PYTHON}" - <<'PY'
import platform
import sys

if sys.version_info < (3, 13):
    raise SystemExit(
        f"Solin requires Python 3.13 or newer; found {sys.version.split()[0]}. "
        "Set SOLIN_PYTHON to a compatible Linux interpreter."
    )
if platform.machine() != "x86_64":
    raise SystemExit("Solin Linux builds require x86_64.")
libc, version = platform.libc_ver()
if libc != "glibc" or tuple(map(int, version.split("."))) < (2, 43):
    raise SystemExit(
        "The Ubuntu 26.04 libobs dependency runtime requires glibc 2.43 or newer. "
        "Use Ubuntu 26.04 x86_64 (including WSL 2). Ubuntu 24.04 and older are unsupported."
    )
PY

for command_name in cmake curl dpkg-deb gcc patchelf pkg-config readelf sha256sum; do
    command -v "${command_name}" >/dev/null || fail \
        "${command_name} is required. Install the native build packages documented in docs/building.md."
done

"${PYTHON}" scripts/build_media_extract.py --build-dir "${WORK_ROOT}/native/media-extract"
"${PYTHON}" scripts/build_media_playback.py --build-dir "${WORK_ROOT}/native/media-playback"

# The Linux runtime excludes usr/local/bin/obs-ffmpeg-mux. Extract the
# matching official release without installing OBS or changing apt sources.
OBS_RUNTIME_VERSION="33.0.0"
OBS_RUNTIME_SHA256="f5844914eadd560314f3a9db020afa7a8afbefb67a26c488f2956dc339704918"
OBS_RUNTIME_NAME="OBS-Studio-${OBS_RUNTIME_VERSION}-Ubuntu-26.04-x86_64.deb"
OBS_RUNTIME_URL="https://github.com/obsproject/obs-studio/releases/download/${OBS_RUNTIME_VERSION}/${OBS_RUNTIME_NAME}"
OBS_CACHE_ROOT="${WORK_ROOT}/dependencies/libobs"
OBS_RUNTIME_ARCHIVE="${OBS_CACHE_ROOT}/${OBS_RUNTIME_NAME}"
mkdir -p "${OBS_CACHE_ROOT}"
if [[ ! -f "${OBS_RUNTIME_ARCHIVE}" ]] || ! printf '%s  %s\n' \
    "${OBS_RUNTIME_SHA256}" "${OBS_RUNTIME_ARCHIVE}" | sha256sum --check --status; then
    OBS_DOWNLOAD="$(mktemp "${OBS_CACHE_ROOT}/.obs-download.XXXXXX")"
    if ! curl --fail --location --retry 3 --retry-delay 2 \
        --output "${OBS_DOWNLOAD}" "${OBS_RUNTIME_URL}"; then
        rm -f -- "${OBS_DOWNLOAD}"
        fail "Failed to download the pinned OBS runtime."
    fi
    if ! printf '%s  %s\n' "${OBS_RUNTIME_SHA256}" "${OBS_DOWNLOAD}" \
        | sha256sum --check --status; then
        rm -f -- "${OBS_DOWNLOAD}"
        fail "Checksum verification failed for ${OBS_RUNTIME_URL}"
    fi
    mv -f -- "${OBS_DOWNLOAD}" "${OBS_RUNTIME_ARCHIVE}"
fi
OBS_EXTRACT_ROOT="$(mktemp -d "${OBS_CACHE_ROOT}/.obs-extract.XXXXXX")"
trap 'rm -rf -- "${OBS_EXTRACT_ROOT}"' EXIT
dpkg-deb --extract "${OBS_RUNTIME_ARCHIVE}" "${OBS_EXTRACT_ROOT}"
LINUX_MUX_HELPER="${OBS_EXTRACT_ROOT}/usr/local/bin/obs-ffmpeg-mux"
[[ -s "${LINUX_MUX_HELPER}" && -x "${LINUX_MUX_HELPER}" ]] || fail \
    "The pinned OBS runtime is missing its executable mux helper."

XDOTOOL_SOURCE="$(command -v xdotool || true)"
[[ -n "${XDOTOOL_SOURCE}" ]] || fail \
    "xdotool is required for packaging. On Ubuntu run: sudo apt install xdotool"

"${PYTHON}" -c "import nuitka, PySide6, sideview" >/dev/null 2>&1 || fail \
    "Nuitka, PySide6 and SideView are required. Install requirements.txt and requirements-build.txt."

SIDEVIEW_PACKAGE_DIR="$(
    "${PYTHON}" -c \
        'from pathlib import Path; import sideview; print(Path(sideview.__file__).resolve().parent)'
)"
SIDEVIEW_NATIVE="${SIDEVIEW_PACKAGE_DIR}/libsideview_native.so"
[[ -f "${SIDEVIEW_NATIVE}" ]] || fail \
    "The installed SideView package is missing its Linux native backend: ${SIDEVIEW_NATIVE}"
"${PYTHON}" -c "from sideview._backend import NativeBackend; NativeBackend()"

if ldd "${SIDEVIEW_NATIVE}" | grep -q 'not found'; then
    ldd "${SIDEVIEW_NATIVE}" >&2
    fail "The installed SideView backend has unresolved shared-library dependencies."
fi

rm -rf "${QML_STAGE_ROOT}" "${DIST_DIR}" "${WORK_ROOT}/main.build"

"${PYTHON}" scripts/package_qml_runtime.py \
    --source-dir src/solin/qml \
    --archive "${QML_ARCHIVE}" \
    --qt-qml-output-dir "${QML_QT_DIR}" \
    --qt-library-output-dir "${QT_LIBRARY_DIR}" \
    --qt-qml-module QtQuick/Controls/impl \
    --qt-qml-module QtQuick/Controls/Basic/impl

qml_binary_args=()
if find "${QML_QT_DIR}" -name '*.so' -print -quit | grep -q .; then
    qml_binary_args+=(
        "--include-data-files=${QML_QT_DIR}=PySide6/qml/=**/*.so"
    )
fi

"${PYTHON}" scripts/compile_translations.py \
    --source-dir src/solin/resources/translations \
    --output-dir "${TRANSLATIONS_DIR}"

"${PYTHON}" -m nuitka \
    --standalone \
    --output-dir="${WORK_ROOT}" \
    --output-filename=Solin.bin \
    --assume-yes-for-downloads \
    --follow-imports \
    --follow-import-to=solin \
    --follow-import-to=solin.core \
    --follow-import-to=solin.styles \
    --follow-import-to=solin.widgets \
    --nofollow-import-to=PySide6.QtTranslations \
    --noinclude-setuptools-mode=nofollow \
    --include-package=solin \
    --include-package=solin.core \
    --include-package=solin.styles \
    --include-package=solin.widgets \
    --include-package=sideview \
    --include-package=pylibobs \
    --include-module=websocket \
    --include-module=websocket._core \
    --include-module=websocket._app \
    --include-package=ephem \
    --include-package=keyring \
    --include-package-data=pyqttoast \
    --include-data-dir=src/solin/resources/assets=solin/resources/assets \
    --include-data-dir=src/solin/resources/remote_control=solin/resources/remote_control \
    --include-data-dir=src/solin/resources/hosted_meeting_web=solin/resources/hosted_meeting_web \
    --include-data-dir=src/solin/resources/translations/locales=solin/resources/translations/locales \
    --include-data-files="${QML_ARCHIVE}=solin/qml/solin-qml.rcc" \
    --include-data-dir="${QML_QT_DIR}=PySide6/qml" \
    "${qml_binary_args[@]}" \
    --include-data-files="${TRANSLATIONS_DIR}/*.qm=solin/resources/translations/" \
    --enable-plugin=pyside6 \
    --include-qt-plugins=platforms,platformthemes,imageformats,position,xcbglintegrations \
    main.py

[[ -x "${DIST_DIR}/Solin.bin" ]] || fail "Nuitka did not produce ${DIST_DIR}/Solin.bin."
[[ -f "${DIST_DIR}/sideview/libsideview_native.so" ]] || fail \
    "The SideView Linux backend was not packaged."
[[ -f "${DIST_DIR}/solin/qml/solin-qml.rcc" ]] || fail \
    "The Solin QML resource archive was not packaged."
if find "${DIST_DIR}/solin/qml" -type f ! -name 'solin-qml.rcc' -print -quit | grep -q .; then
    fail "Unexpected loose Solin QML files in the standalone distribution."
fi

# Omit the optional TIFF plugin: some PySide6 wheels require libtiff.so.5,
# while Ubuntu 26.04 supplies libtiff.so.6. Never alias incompatible ABIs.
rm -f "${DIST_DIR}/PySide6/qt-plugins/imageformats/libqtiff.so"

[[ -f "${DIST_DIR}/PySide6/qml/QtQuick/qmldir" ]] || fail "QtQuick QML runtime is missing."
[[ -f "${DIST_DIR}/PySide6/qml/QtQml/qmldir" ]] || fail "QtQml QML runtime is missing."
[[ -f "${DIST_DIR}/PySide6/qml/QtQuick/Controls/libqtquickcontrols2plugin.so" ]] || fail \
    "QtQuick Controls QML plugin is missing."

find "${QT_LIBRARY_DIR}" -maxdepth 1 -type f -name 'libQt6*.so*' \
    -exec cp -f {} "${DIST_DIR}/" \;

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

while IFS= read -r plugin; do
    relative_root="$(realpath --relative-to="$(dirname "${plugin}")" "${DIST_DIR}")"
    patchelf --add-rpath "\$ORIGIN/${relative_root}" "${plugin}"
    unresolved="$(ldd "${plugin}" | grep 'not found' || true)"
    if [[ -n "${unresolved}" ]]; then
        printf '%s\n' "${unresolved}" >&2
        fail "Packaged QML plugin has unresolved shared-library dependencies: ${plugin}"
    fi
done < <(find "${DIST_DIR}/PySide6/qml" -type f -name '*.so' | sort)

for library_name in "${xcb_helper_libraries[@]}"; do
    [[ -f "${DIST_DIR}/${library_name}" ]] \
        || fail "Qt XCB helper was not packaged: ${library_name}"
done

for library_name in "${xdotool_libraries[@]}"; do
    packaged_library="$(resolve_linked_library "${DIST_DIR}/bin/xdotool" "${library_name}")"
    [[ -n "${packaged_library}" ]] \
        || fail "Bundled xdotool dependency was not resolved: ${library_name}"
    [[ "$(realpath "${packaged_library}")" == "$(realpath "${DIST_DIR}/${library_name}")" ]] \
        || fail "Bundled xdotool resolved ${library_name} outside the private payload."
done

# Hosted meetings: Galene (media server) and solin-galene-bridge (program publisher,
# commenter audio and the hub tunnel), found in "$APP_DIR/bin" by binaries.py.
"${PYTHON}" scripts/stage_hosted_meeting_helpers.py --application-dir "${DIST_DIR}"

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

if ldd "${DIST_DIR}/sideview/libsideview_native.so" | grep -q 'not found'; then
    ldd "${DIST_DIR}/sideview/libsideview_native.so" >&2
    fail "The packaged SideView backend has unresolved shared-library dependencies."
fi

"${PYTHON}" scripts/package_libobs_runtime.py \
    --application-dir "${DIST_DIR}" \
    --executable "${DIST_DIR}/Solin.bin" \
    --linux-mux-helper "${LINUX_MUX_HELPER}"

if [[ "${WORK_ROOT}" != "${OUTPUT_ROOT}" ]]; then
    rm -rf "${FINAL_DIST_DIR}"
    mkdir -p "${OUTPUT_ROOT}"
    cp -a "${DIST_DIR}" "${FINAL_DIST_DIR}"
else
    FINAL_DIST_DIR="${DIST_DIR}"
fi

printf '\nSolin Linux standalone build completed: %s\n' "${FINAL_DIST_DIR}"
printf 'Run it with: %s/run-solin\n' "${FINAL_DIST_DIR}"
