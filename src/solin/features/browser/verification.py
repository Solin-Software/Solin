"""Exercise the packaged Qt Quick browser without opening a user profile."""

import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from sideview.quick import register_types

_PROBE = b"""
import QtQuick
import SideView

Window {
    id: root
    required property string directory
    width: 240
    height: 160
    flags: Qt.Tool | Qt.WindowDoesNotAcceptFocus
    visible: true
    SideView {
        id: browser
        anchors.fill: parent
        sessionId: "verification"
        sessionDataRoot: root.directory
        url: "about:blank"
        onInitializationStateChanged: {
            if (initializationState === "ready")
                Qt.exit(0)
            else if (initializationState === "error")
                Qt.exit(1)
        }
    }
    Timer {
        interval: 20000
        running: true
        onTriggered: Qt.exit(1)
    }
    readonly property string diagnostic: browser.initializationState + " " + browser.errorString
        + " visible=" + browser.nativeHostVisible + " host=" + (browser.hostWindow !== null)
}
"""


def main(arguments: Sequence[str]) -> int:
    if len(arguments) != 2 or arguments[0] != "--verify-browser-runtime":
        print("Usage: --verify-browser-runtime <new profile directory>", file=sys.stderr)
        return 2
    # Only the supervisor can outlive the native browser processes and remove the profile.
    directory = Path(arguments[1]).absolute()
    try:
        directory.mkdir(mode=0o700)
    except OSError as error:
        print(f"Cannot create isolated browser profile: {error.strerror}", file=sys.stderr)
        return 2
    app = QGuiApplication(["Solin"])
    register_types()
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"directory": str(directory)})
    engine.loadData(_PROBE, QUrl())
    if not engine.rootObjects():
        return 1
    result = app.exec()
    if result:
        print(engine.rootObjects()[0].property("diagnostic"), file=sys.stderr)
    return result
