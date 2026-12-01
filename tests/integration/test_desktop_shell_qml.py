from __future__ import annotations

import os
import subprocess
import sys

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QColor
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from scripts.package_qml_runtime import (
    DEFAULT_QT_QML_MODULES,
    build_qml_archive,
    find_qt_library_dir,
    stage_linux_qt_quick_libraries,
    stage_qt_qml_runtime,
)
from solin.styles.themes.registry import get_theme
from tests._paths import REPO_ROOT
from tests._qt import wait_until
from tests._quick import window_item as _item


QML_ROOT = REPO_ROOT / "src" / "solin" / "qml"


@pytest.fixture
def shell(qt_object_owner):
    engine = QQmlApplicationEngine(qt_object_owner)
    engine.addImportPath(str(QML_ROOT))
    warnings = []
    engine.warnings.connect(warnings.extend)
    engine.loadData(
        b"""
        import QtQuick
        import QtQuick.Controls.Basic
        import Solin.Desktop

        Main {
            id: shell
            width: 700
            height: 480
            property int headerClicks: 0
            property int bodyClicks: 0
            property int coverOnNavigation: -1
            onDestinationRequested: coverOnNavigation = overlayCoverRequest
            headerComponent: Component {
                Button {
                    text: "Header fixture"
                    onClicked: shell.headerClicks++
                }
            }
            pageComponent: Component {
                Item {
                    Button {
                        anchors.fill: parent
                        onClicked: shell.bodyClicks++
                    }
                    TextInput {
                        objectName: "bodyInput"
                        text: "AB"
                        cursorPosition: 2
                    }
                }
            }
        }
        """,
        QUrl.fromLocalFile(str(QML_ROOT / "shell-fixture.qml")),
    )
    window, = engine.rootObjects()
    assert isinstance(window, QQuickWindow)
    try:
        assert QTest.qWaitForWindowExposed(window, 3000)
        window.requestActivate()
        assert QTest.qWaitForWindowActive(window, 3000)
        yield window
    finally:
        window.close()
    assert not warnings, [warning.toString() for warning in warnings]


def _center(item):
    return item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()


def _click(shell, item):
    QTest.mouseClick(shell, Qt.MouseButton.LeftButton, pos=_center(item))


def _geometry(item):
    return item.x(), item.y(), item.width(), item.height()


@pytest.mark.parametrize("packaged", [False, True], ids=["source", "resource"])
def test_main_starts_without_a_composer_or_widgets(tmp_path, packaged):
    dist = tmp_path / "main.dist"
    artifact = dist / "solin" / "qml" / "solin-qml.rcc" if packaged else QML_ROOT
    qml_runtime = dist / "PySide6" / "qml"
    if packaged:
        build_qml_archive(QML_ROOT, artifact)
        stage_qt_qml_runtime(qml_runtime, DEFAULT_QT_QML_MODULES)
        if sys.platform == "linux":
            stage_linux_qt_quick_libraries(dist, qml_runtime)
        elif sys.platform == "darwin":
            # The smoke runs in Python, so keep the wheel's framework paths here.
            (qml_runtime.parent / "lib").symlink_to(
                find_qt_library_dir(["QtCore.framework"]), target_is_directory=True,
            )
    result = subprocess.run(
        [
            sys.executable, "-c", """
import sys
from pathlib import Path
from time import monotonic
from PySide6.QtCore import QMetaObject, QResource, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest

sys.modules["PySide6.QtWidgets"] = None
sys.modules["PySide6.QtQuickWidgets"] = None
app = QGuiApplication([])
engine = QQmlApplicationEngine()
warnings = []
engine.warnings.connect(warnings.extend)
artifact = Path(sys.argv[1])
if artifact.is_file():
    assert QResource.registerResource(str(artifact))
    engine.setImportPathList([
        "qrc:/qt/qml", sys.argv[2], "qrc:/qt-project.org/imports",
    ])
    workspace = QQmlComponent(engine)
    workspace.loadFromModule("Solin.Desktop", "Workspace")
    assert workspace.isReady(), [error.toString() for error in workspace.errors()]
else:
    engine.addImportPath(str(artifact))
engine.loadFromModule("Solin.Desktop", "Main")
window, = engine.rootObjects()
assert isinstance(window, QQuickWindow)
assert QTest.qWaitForWindowExposed(window, 3000)
assert window.property("selectedDestination") == "meetings"
items = [window.contentItem()]
icons = []
while items:
    item = items.pop()
    items.extend(item.childItems())
    if item.objectName().startswith("desktopDestination_"):
        icon, = [child for child in item.property("contentItem").childItems()
                 if child.metaObject().indexOfProperty("source") >= 0]
        icons.append(icon)
assert len(icons) == 9
deadline = monotonic() + 3
while any(icon.implicitWidth() <= 0 for icon in icons) and monotonic() < deadline:
    QTest.qWait(5)
assert all(icon.implicitWidth() > 0 and icon.width() == 18 for icon in icons)
if artifact.is_file():
    # Open the Qt Quick implementations used when platform dialogs are unavailable.
    dialogs = QQmlComponent(engine)
    dialogs.setData(b'''
import QtQuick
import QtQuick.Dialogs

Item {
    readonly property bool fileVisible: fileDialog.visible
    readonly property bool colorVisible: colorDialog.visible
    function openFile() { fileDialog.open() }
    function openColor() { colorDialog.open() }
    function closeDialogs() { fileDialog.close(); colorDialog.close() }

    FileDialog { id: fileDialog; options: FileDialog.DontUseNativeDialog }
    ColorDialog { id: colorDialog; options: ColorDialog.DontUseNativeDialog }
}
''', QUrl())
    assert dialogs.isReady(), [error.toString() for error in dialogs.errors()]
    item = dialogs.createWithInitialProperties({"parent": window.contentItem()})
    assert item is not None, [error.toString() for error in dialogs.errors()]
    for method, visibility in (("openFile", "fileVisible"), ("openColor", "colorVisible")):
        assert QMetaObject.invokeMethod(item, method)
        app.processEvents()
        assert item.property(visibility), method
        assert QMetaObject.invokeMethod(item, "closeDialogs")
assert not warnings, [warning.toString() for warning in warnings]
window.close()
""",
            str(artifact),
            qml_runtime.as_posix(),
        ],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_sidebar_preserves_header_and_page_geometry_and_blocks_click_through(shell):
    sidebar = _item(shell, "desktopSidebar")
    menu = _item(shell, "desktopMenu")
    header = _item(shell, "desktopHeader")
    page = _item(shell, "desktopPage")
    meetings = _item(shell, "desktopDestination_meetings")
    profile = _item(shell, "desktopProfile")
    assert sidebar.width() == header.x() == page.x() == 52
    assert meetings.height() == profile.height() == 40
    assert _item(shell, "desktopBack").y() < menu.y() < sidebar.y()
    before = tuple(map(_geometry, (menu, header, page)))

    _click(shell, menu)
    wait_until(lambda: 52 < sidebar.width() < 208, description="drawer expansion to start")
    assert tuple(map(_geometry, (menu, header, page))) == before
    wait_until(lambda: sidebar.width() == 208, description="drawer expansion to finish")
    assert meetings.width() == profile.width() == 208
    assert tuple(map(_geometry, (menu, header, page))) == before

    point = _center(page)
    QTest.mousePress(shell, Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseMove(shell, point + QPoint(40, 20))
    QTest.mouseRelease(shell, Qt.MouseButton.LeftButton, pos=point + QPoint(40, 20))
    assert shell.property("sidebarOpen")
    assert shell.property("bodyClicks") == 0

    _click(shell, header)
    assert not shell.property("sidebarOpen")
    assert shell.property("headerClicks") == 0
    wait_until(lambda: not shell.property("sidebarActive"), description="drawer to close")
    assert sidebar.width() == 52
    assert tuple(map(_geometry, (menu, header, page))) == before
    _click(shell, header)
    _click(shell, page)
    assert shell.property("headerClicks") == shell.property("bodyClicks") == 1


def test_sidebar_focus_navigation_back_priority_and_text_input(shell):
    sidebar = _item(shell, "desktopSidebar")
    menu = _item(shell, "desktopMenu")
    meetings = _item(shell, "desktopDestination_meetings")
    browser = _item(shell, "desktopDestination_browser")
    back = _item(shell, "desktopBack")
    profile = _item(shell, "desktopProfile")
    text_input = _item(shell, "bodyInput")
    back_requests = QSignalSpy(shell.backRequested)
    destinations = QSignalSpy(shell.destinationRequested)
    shell.setProperty("reduceMotion", True)
    shell.setProperty("pageCanGoBack", True)
    shell.setProperty("backShortcuts", ["Alt+Left"])

    _click(shell, menu)
    assert sidebar.width() == 208
    assert meetings.hasActiveFocus()
    QTest.keyClick(shell, Qt.Key.Key_Tab)
    assert browser.hasActiveFocus()
    QTest.keyClick(shell, Qt.Key.Key_Return)
    wait_until(lambda: destinations.count() == 1, description="selected route dispatch")
    assert destinations.at(0) == ["browser"]
    assert shell.property("selectedDestination") == "browser"
    assert menu.hasActiveFocus()

    _click(shell, menu)
    assert browser.hasActiveFocus()
    for item in (meetings, menu, profile):
        QTest.keyClick(shell, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        assert item.hasActiveFocus()
    QTest.keyClick(shell, Qt.Key.Key_Tab)
    assert menu.hasActiveFocus()

    QTest.keyClick(shell, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    assert not shell.property("sidebarActive")
    assert back_requests.count() == 0
    assert menu.hasActiveFocus()

    text_input.forceActiveFocus()
    QTest.keyClick(shell, Qt.Key.Key_Backspace)
    assert text_input.property("text") == "A"
    assert back_requests.count() == 0
    _click(shell, back)
    assert back_requests.count() == 1
    shell.setProperty("navigationEnabled", False)
    assert not back.isEnabled()


def test_native_cover_waits_for_current_ack_and_survives_the_close_animation(shell):
    menu = _item(shell, "desktopMenu")
    sidebar = _item(shell, "desktopSidebar")
    destinations = QSignalSpy(shell.destinationRequested)
    shell.setProperty("overlayCoverRequired", True)

    _click(shell, menu)
    cancelled = shell.property("overlayCoverRequest")
    assert cancelled > 0
    assert sidebar.width() == 52
    QTest.keyClick(shell, Qt.Key.Key_Escape)
    assert shell.property("overlayCoverRequest") == 0

    _click(shell, menu)
    request = shell.property("overlayCoverRequest")
    assert request > cancelled
    shell.acknowledgeOverlayCover(cancelled)
    assert sidebar.width() == 52
    shell.acknowledgeOverlayCover(request)
    wait_until(lambda: sidebar.width() == 208, description="drawer expansion after coverage")

    _click(shell, _item(shell, "desktopDestination_browser"))
    assert shell.property("overlayCoverRequest") == request
    assert destinations.count() == 0
    shell.goBack()
    wait_until(lambda: destinations.count() == 1, description="route dispatch after closing")
    assert shell.property("overlayCoverRequest") == shell.property("coverOnNavigation") == 0
    assert sidebar.width() == 52


def test_composition_can_limit_navigation_to_browser(shell):
    shell.setProperty("reduceMotion", True)
    shell.setProperty("selectedDestination", "browser")
    shell.setProperty("enabledDestinations", ["browser"])
    shell.setProperty("profileEnabled", False)
    menu = _item(shell, "desktopMenu")
    browser = _item(shell, "desktopDestination_browser")
    meetings = _item(shell, "desktopDestination_meetings")
    profile = _item(shell, "desktopProfile")
    destinations = QSignalSpy(shell.destinationRequested)
    profiles = QSignalSpy(shell.profileRequested)

    assert meetings.isVisible() and not meetings.isEnabled()
    assert profile.isVisible() and not profile.isEnabled()
    _click(shell, meetings)
    _click(shell, profile)
    assert destinations.count() == profiles.count() == 0

    _click(shell, menu)
    assert browser.hasActiveFocus()
    QTest.keyClick(shell, Qt.Key.Key_Tab)
    assert menu.hasActiveFocus()
    QTest.keyClick(shell, Qt.Key.Key_Tab)
    assert browser.hasActiveFocus()
    _click(shell, browser)
    wait_until(lambda: destinations.count() == 1, description="Browser route dispatch")
    assert destinations.at(0) == ["browser"]


@pytest.mark.parametrize("theme_id", ["dark", "light"])
def test_titlebar_renders_the_real_solin_palette(shell, theme_id):
    theme = get_theme(theme_id)
    shell.setProperty("theme", theme.qml_palette())
    titlebar = _item(shell, "desktopBack").parentItem()
    assert titlebar.property("color") == QColor(theme.palette.titlebar)
    frame = shell.grabWindow()
    assert not frame.isNull()
    point = titlebar.mapToScene(QPointF(250, titlebar.height() / 2)).toPoint()
    assert frame.pixelColor(point * frame.devicePixelRatio()) == QColor(theme.palette.titlebar)
