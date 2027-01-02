import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QDeadlineTimer, QEvent, QObject, QPoint, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QAccessible, QGuiApplication, QResizeEvent, QWindow
from PySide6.QtQml import QJSValue, QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap import UI, configure_controls, create_engine
from solin.features.profiles.controller import ProfileController
from solin.features.profiles.legacy import LegacySource
from solin.features.profiles.repository import ProfileRepository
from solin.platform.file_open import FileOpen
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.qt import dispose
from tests.support.signals import wait_for_signal, wait_until


def _dispose_window(window: QQuickWindow) -> None:
    window.hide()
    # Removed menu delegates must die before the actions they reference.
    QGuiApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    dispose(window)


def create_component_window(
    case: unittest.TestCase, component: QQmlComponent, **properties: object
) -> QQuickWindow:
    """Register standalone windows that the engine does not track in rootObjects()."""
    case.assertTrue(component.isReady(), component.errorString())
    root = component.createWithInitialProperties(properties)
    case.assertIsNotNone(root, component.errorString())
    window = require_type(root, QQuickWindow)
    case.addCleanup(_dispose_window, window)
    return window


class _NativeWindowState(QObject):
    changed = Signal()
    state: Qt.WindowState | None = None

    def eventFilter(self, watched: QObject, event: QEvent, /) -> bool:
        if (
            event.type() == QEvent.Type.WindowStateChange
            and event.spontaneous()
            and isinstance(watched, QWindow)
        ):
            self.state = watched.windowState()
            self.changed.emit()
        return False


class WindowTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = require_type(QGuiApplication.instance() or QGuiApplication([]), QGuiApplication)
        configure_controls()
        # These tests exercise full keyboard navigation regardless of macOS preferences.
        hints = cls.app.styleHints()
        cls.addClassCleanup(hints.setTabFocusBehavior, hints.tabFocusBehavior())
        hints.setTabFocusBehavior(Qt.TabFocusBehavior.TabFocusAllControls)

    def create_window(
        self,
        *,
        native_frame: bool = False,
        names: tuple[str, ...] = ("First",),
        database: Path | None = None,
        legacy: LegacySource | None = None,
        file_open: FileOpen | None = None,
    ) -> None:
        if database is None:
            database = Path(self.enterContext(tempfile.TemporaryDirectory())) / "solin.sqlite3"
            store = ProfileRepository(database)
            try:
                for name in names:
                    store.create(name)
            finally:
                store.close()
        self.enterContext(patch("solin.features.profiles.session.YearText.start"))
        self.enterContext(patch("solin.features.zoom.service.ZoomService._launch"))
        self.database = database
        self.engine = create_engine(
            self.app, native_frame=native_frame, database=database, legacy=legacy, file_open=file_open
        )
        self.addCleanup(self.dispose_engine, self.engine)
        (root,) = self.engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        self.resize_window(self.window, QSize(1080, 760))
        self.profiles = require_type(self.engine.findChild(ProfileController), ProfileController)
        self.wait_for_profiles()

    def wait_for_profiles(self) -> None:
        if self.profiles.busy:
            wait_for_signal(self.profiles.busyChanged)
        self.assertFalse(self.profiles.busy)

    def activate_window(self) -> None:
        """Wait for native presentation before exercising keyboard or pointer input."""
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        if self.app.platformName() == "cocoa":
            # Cocoa's requestActivate sets the key window within the app. Raise
            # the test process first so that the window can receive focus.
            self.window.raise_()
        self.window.requestActivate()
        self.assertTrue(
            QTest.qWaitForWindowActive(self.window),
            f"Application state: {self.app.applicationState()}, focus: {self.app.focusWindow()}",
        )

    @contextmanager
    def window_transition(self, window: QQuickWindow, state: Qt.WindowState) -> Iterator[None]:
        """Cocoa reports visibility on request and native state after the Space transition."""
        if self.app.platformName() != "cocoa":
            yield
            return
        if state == Qt.WindowState.WindowFullScreen:
            # AppKit can report normal geometry before Qt has presented the
            # resize or completed the preceding fullscreen exit.
            self.assertTrue(QTest.qWaitForWindowExposed(window))
            window.update()
            self.assertTrue(wait_until(window.frameSwapped, None))
        observer = _NativeWindowState()
        window.installEventFilter(observer)
        try:
            yield
            self.assertEqual(window.windowState(), state, "Qt did not request the expected window state")
            # Switching macOS Spaces can outlast the usual five-second signal
            # deadline on virtual desktops. Only a spontaneous event confirms it.
            self.assertTrue(
                wait_until(observer.changed, lambda: observer.state == state, timeout_ms=15000),
                f"Cocoa did not confirm {state}, received {observer.state}, current {window.windowState()}",
            )
            if state == Qt.WindowState.WindowFullScreen:
                self.assertTrue(QTest.qWaitForWindowFocused(window))
        finally:
            window.removeEventFilter(observer)

    def show_wide_workspace(self) -> None:
        """Set the requested dock layout after the OS fits the initial window to its screen."""
        self.activate_window()
        self.resize_window(self.window, QSize(1280, 800))
        self.assertEqual(self.window.width(), 1280)

    @property
    def workspace(self) -> QQuickItem:
        return require_type(self.window.property("navigation"), QQuickItem)

    @staticmethod
    def dispose_engine(engine: QQmlApplicationEngine) -> None:
        for root in engine.rootObjects():
            _dispose_window(require_type(root, QQuickWindow))
        dispose(engine)

    @staticmethod
    def resize_window(window: QQuickWindow, size: QSize) -> None:
        # Hidden windows do not receive a resize event on every platform.
        previous_size = window.size()
        window.resize(size)
        QGuiApplication.sendEvent(window, QResizeEvent(size, previous_size))

    @staticmethod
    def visual_items(root: QQuickItem) -> Iterator[QQuickItem]:
        yield root
        for child in root.childItems():
            yield from WindowTestCase.visual_items(child)

    def icon(self, name: str) -> QQuickItem:
        return next(
            item for item in self.visual_items(self.window.contentItem()) if item.property("glyph") == name
        )

    def key(self, key: Qt.Key, modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> QQuickItem:
        QTest.keyClick(self.window, key, modifiers)
        return self.window.activeFocusItem()

    @staticmethod
    def expanded(button: QQuickItem) -> bool:
        """Whether assistive technology finds the panel of this button on screen."""
        return bool(QAccessible.queryAccessibleInterface(button).state().expanded)

    def close_window_without_confirmation(self) -> None:
        # Some platforms do not deliver a close event to a hidden window. Without it,
        # nothing waits for pending changes and a reopened profile can miss them.
        if not self.window.isVisible():
            self.window.show()
        self.window.close()
        self.assertFalse(self.window.property("popupBlocking"))
        self.assertTrue(wait_until(self.window.visibleChanged, lambda: not self.window.isVisible()))

    def confirm_window_close(self) -> None:
        self.assertFalse(self.window.close())
        dialog = require_type(self.window.findChild(QObject, "sessionConfirmation"), QObject)
        self.assertTrue(dialog.property("visible"))
        qml(dialog).accept()
        self.assertTrue(wait_until(self.window.visibleChanged, lambda: not self.window.isVisible()))

    def hold_for_popup(self, point: QPoint) -> None:
        self.assertFalse(self.window.property("popupBlocking"))
        touch = QTest.touchEvent(self.window, QTest.createTouchDevice(), False)
        appeared = QSignalSpy(qml(self.window).popupBlockingChanged)
        touch.press(0, point, self.window).commit()
        try:
            self.assertTrue(appeared.wait(self.app.styleHints().mousePressAndHoldInterval() + 1500))
        finally:
            touch.release(0, point, self.window).commit()
        self.assertTrue(self.window.property("popupBlocking"))

    def back(self, reason: Qt.FocusReason) -> None:
        qml(self.window).back(reason.value)

    def open_section(self, glyph: str, *, incremental: bool = False) -> QQuickItem:
        sections = QQmlListReference(self.workspace, "sections")
        index = next(i for i in range(sections.count()) if sections.at(i).property("glyph") == glyph)
        qml(self.workspace).selectSection(index, False)
        # Hidden windows have no render loop. A time slice can end before Component.onCompleted.
        controller = self.engine.incubationController()
        deadline = QDeadlineTimer(5000)
        while controller.incubatingObjectCount():
            remaining = deadline.remainingTime()
            self.assertGreater(remaining, 0, f"QML incubation did not finish for {glyph}")
            # A zero budget advances one incubation step, exposing partial delegate completion.
            controller.incubateFor(0 if incremental else remaining)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        return self.icon(glyph)

    def stack(self) -> QQuickItem:
        return next(
            item
            for item in self.visual_items(self.workspace)
            if item.isVisible() and hasattr(item, "popCurrentItem")
        )

    def open_automations(self) -> None:
        self.open_section("settings")
        page = next(
            item for item in self.visual_items(self.window.contentItem()) if hasattr(item, "openShortcuts")
        )
        qml(page).openShortcuts.emit()
        self.wait_for_stack(self.stack())

    def open_two_levels(self, stack: QQuickItem) -> QQuickItem:
        detail = QQmlComponent(self.engine, self.engine)
        detail.setData(
            b"""
            import QtQuick
            import "shell"
            import "design"
            AppPage { AppTextField { placeholderText: "Input" } }
            """,
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        self.assertTrue(detail.isReady(), detail.errors())
        for _ in range(2):
            qml(self.workspace).push(detail, {}, QJSValue())
            self.wait_for_stack(stack)
        return stack.property("currentItem")

    def wait_for_stack(self, stack: QQuickItem) -> None:
        if stack.property("busy"):
            self.assertTrue(QSignalSpy(qml(stack).busyChanged).wait(1500))

    def assert_system_back(self) -> None:
        buttons = [
            item for item in self.visual_items(self.window.contentItem()) if item.property("glyph") == "back"
        ]
        (button,) = buttons
        if not button.isVisible():
            self.assertTrue(QSignalSpy(button.visibleChanged).wait(1500))
        self.assertTrue(button.isVisible())
        self.assertFalse(button.isEnabled())
        self.open_automations()
        self.assertTrue(button.isEnabled())
        qml(button).click()
        self.wait_for_stack(self.stack())
        self.assertFalse(self.window.property("canGoBack"))


class ShellCase(WindowTestCase):
    def setUp(self) -> None:
        self.create_window()

    def wait_for_panel_destination(self) -> None:
        # A page can be visible while its Loader is still creating controls.
        workspace = self.workspace
        self.assertTrue(
            wait_until(
                qml(workspace).pendingDestinationChanged,
                lambda: not workspace.property("pendingDestination"),
            ),
            "Panel navigation did not finish",
        )

    @contextmanager
    def controls(self, declarations: bytes) -> Iterator[list[QQuickItem]]:
        component = QQmlComponent(self.engine)
        component.setData(
            b"""
            import QtQuick
            import QtQuick.Controls
            import "design"
            import "playback"
            import "settings"
            import "meetings"
            MouseArea {
                anchors.fill: parent
                Column {
                    x: 120
                    y: 80
        """
            + declarations
            + b"}}",
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        self.assertTrue(component.isReady(), component.errors())
        # Attach before completion so popups can resolve the window overlay.
        root = component.createWithInitialProperties({"parent": self.window.property("contentItem")})
        try:
            (column,) = require_type(root, QQuickItem).childItems()
            column.ensurePolished()
            yield column.childItems()
        finally:
            dispose(root)

    def click(self, point: QPoint) -> None:
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
