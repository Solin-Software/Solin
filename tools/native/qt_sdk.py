"""Unpack the pinned Qt development components for the Quality runners."""

import subprocess
import sys

from tools.native.common import BUILD, CACHE
from tools.native.inputs import download

# Each platform's official qtbase, qtdeclarative and qtsvg archives, in that order.
ARCHIVES = {
    "win32": (
        "windows_x86/desktop/qt6_6121/qt6_6121_msvc2022_64/qt.qt6.6121.win64_msvc2022_64",
        "6.12.1-0-202611180427{}-Windows-Windows_11_24H2-MSVC2022-Windows-Windows_11_24H2-X86_64.7z",
        "7e96dac9569f350c4e328be9f4a53ed18175ebfeec3e997cdd16832582ceb71e",
        "00e0c3b59893fdb19379a50d695a795ba0264c5038c99b6f291f5b42752ebbe1",
        "a45551f4e5876ad1b2cd8d969967f78f5040f3c31cf9991892a3da130b8ee739",
    ),
    "linux": (
        "linux_x64/desktop/qt6_6121/qt6_6121/qt.qt6.6121.linux_gcc_64",
        "6.12.1-0-202611180427{}-Linux-RHEL_9_6-GCC-Linux-RHEL_9_6-X86_64.7z",
        "4d788ab11c38af56f0d6fead23cf6e133e5fb9c8c31ffe41bfc1df2a21c1dc39",
        "f1099a9debf5c610ea4d59504dda85b62536febc62e68f47e47cb65c870f08d5",
        "7f1be015cf4adb403e671410931605da3ec4d446cd18407fdac16199dab2e75e",
    ),
    "darwin": (
        "mac_x64/desktop/qt6_6121/qt6_6121/qt.qt6.6121.clang_64",
        "6.12.1-0-202611180803{}-MacOS-MacOS_26-Clang-MacOS-MacOS_26-X86_64-ARM64.7z",
        "e62976c77ce878b1aa04eac204a5e77eafe08cba7aae7fbf545f00b7df12978c",
        "08f53c1a370e2f86f9bc5f7c6b4987b385069f1573fc20555208b54040415106",
        "ea786535052c13deea2a54124572df363a5c29d4de0908995f13ce2130df3860",
    ),
}


def main() -> None:
    sdk = BUILD / "qt-sdk"
    sdk.mkdir(parents=True, exist_ok=True)
    folder, template, *hashes = ARCHIVES[sys.platform]
    for module, digest in zip(("qtbase", "qtdeclarative", "qtsvg"), hashes, strict=True):
        name = template.format(module)
        url = f"https://download.qt.io/online/qtsdkrepository/{folder}/{name}"
        archive = download(CACHE / "qt" / name, url, digest)
        subprocess.run(["cmake", "-E", "tar", "xf", str(archive)], cwd=sdk, check=True)
    if not (sdk / "lib/cmake/Qt6/Qt6Config.cmake").is_file():
        raise RuntimeError(f"Missing Qt SDK under {sdk}")


if __name__ == "__main__":
    main()
