import ctypes as ct
import sys
from ctypes import wintypes as win
from importlib import import_module
from unittest import SkipTest
from unittest.mock import patch

from PySide6.QtCore import QMarginsF, QObject, QPointF, Qt
from PySide6.QtQml import QQmlEngine, QQmlProperty
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from solin.platform.window_frame import WindowFrame
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class FrameCase(WindowTestCase):
    @property
    def frame(self) -> WindowFrame:
        return require_type(self.engine.findChild(WindowFrame), WindowFrame)


class PresentationTests(WindowTestCase):
    def test_menu_tooltip_respects_the_window_safe_area(self) -> None:
        self.create_window()
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        menu = self.icon("menu")
        context = QQmlEngine.contextForObject(menu)
        tip = require_type(QQmlProperty(menu, "ToolTip.toolTip", context).read(), QObject)
        visible = QQmlProperty(menu, "ToolTip.visible", context)
        additional_margins = QQmlProperty(self.window, "SafeArea.additionalMargins", context)
        effective_margins = QQmlProperty(self.window, "SafeArea.margins", context)

        # Simulate a title bar on every backend, then restore the window's native insets.
        for extra in (54, 0):
            with self.subTest(extra_top=extra):
                self.assertTrue(additional_margins.write(QMarginsF(0, extra, 0, 0)))
                self.assertTrue(visible.write(True))
                self.assertTrue(wait_until(qml(tip).opened, lambda: tip.property("opened")))
                owner = tip.property("parent")
                label = require_type(tip.property("contentItem"), QQuickItem)
                bounds = label.mapRectToScene(label.boundingRect())
                inset = require_type(effective_margins.read(), QMarginsF).top()
                self.assertTrue(visible.write(False))
                self.assertTrue(wait_until(qml(tip).closed, lambda: not tip.property("visible")))

                self.assertIs(owner, menu)
                self.assertGreaterEqual(bounds.top(), inset)
                if not inset:
                    self.assertLessEqual(bounds.bottom(), menu.mapToScene(QPointF()).y())

    def test_mode_selection_and_forced_system_frame(self) -> None:
        mode = WindowFrame.Presentation
        for backend, expected in (
            ("windows", mode.ClientTitle),
            ("cocoa", mode.NativeToolbar),
            ("wayland", mode.SystemTitle),
            ("xcb", mode.SystemTitle),
            ("offscreen", mode.SystemTitle),
        ):
            with self.subTest(backend=backend):
                self.assertEqual(WindowFrame(backend, False).presentation, expected.value)
                self.assertEqual(WindowFrame(backend, True).presentation, mode.SystemTitle.value)
        self.create_window(native_frame=True)
        self.assert_system_back()


class CocoaTests(FrameCase):
    def setUp(self) -> None:
        if self.app.platformName() != "cocoa":
            self.skipTest("Requires Cocoa")

    def cocoa_window(self):
        objc = import_module("objc")
        return objc.objc_object(c_void_p=int(self.window.winId())).window()

    def test_cocoa_rolls_back_partial_installation_once(self) -> None:
        cocoa = import_module("solin.platform.window_frame.cocoa")

        with (
            patch.object(cocoa.CocoaFrame, "_update_label", side_effect=RuntimeError("symbol unavailable")),
            self.assertWarnsRegex(RuntimeWarning, "symbol unavailable") as warnings,
        ):
            self.create_window()
            self.frame.install(self.window)
            self.assert_system_back()
        self.assertEqual(len(warnings.warnings), 1)
        self.assertIsNone(self.cocoa_window().toolbar())
        self.assertFalse(self.window.flags() & Qt.WindowType.ExpandedClientAreaHint)

    def test_cocoa_toolbar_follows_history_language_and_surface(self) -> None:
        self.create_window()
        self.frame.install(self.window)
        self.assertFalse(
            any(i.property("glyph") == "back" for i in self.visual_items(self.window.contentItem()))
        )
        toolbar = self.cocoa_window().toolbar()
        (button,) = toolbar.items()
        self.assertTrue(button.isNavigational())
        self.assertFalse(button.isEnabled())
        self.open_automations()
        toolbar.validateVisibleItems()
        self.assertTrue(button.isEnabled())
        settings = next(
            i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "languageChosen")
        )
        for language in ("en_US", "pt_BR"):
            qml(settings).languageChosen.emit(language)
            self.assertEqual(button.toolTip(), self.window.property("backLabel"))
            self.assertEqual(button.view().accessibilityLabel(), button.toolTip())

        button.view().performClick_(None)
        self.wait_for_stack(self.stack())
        self.assertFalse(button.isEnabled())
        self.window.destroy()
        self.assertIsNone(button.target())
        self.window.create()
        (replacement,) = self.cocoa_window().toolbar().items()
        self.assertIsNotNone(replacement.target())
        self.assertFalse(replacement.isEnabled())

    def test_cocoa_first_frame_and_command_bracket_in_text_field(self) -> None:
        self.create_window()
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        native = self.cocoa_window()
        (item,) = native.toolbar().items()
        back = item.view()
        size = back.alignmentRectForFrame_(back.frame()).size
        self.assertEqual(size.width, size.height)
        self.assertEqual(size.height, back.intrinsicContentSize().height)
        inset = native.frame().size.height - native.contentLayoutRect().size.height
        self.assertGreater(inset, 0)
        self.assertEqual(self.icon("menu").mapToScene(QPointF()).y(), inset)
        self.open_section("playlists")
        stack = self.stack()
        page = self.open_two_levels(stack)
        field = next(i for i in self.visual_items(page) if i.property("placeholderText"))
        self.activate_window()
        field.forceActiveFocus()
        self.key(Qt.Key.Key_A)
        self.assertTrue(field.property("text"))
        self.key(Qt.Key.Key_Backspace)
        self.assertFalse(field.property("text"))
        self.assertIs(stack.property("currentItem"), page)
        # QTest processes native events between keys. Cocoa can change the key window.
        if not self.window.isActive():
            self.activate_window()
        self.assertTrue(field.hasActiveFocus())
        self.key(Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.ControlModifier)
        self.wait_for_stack(stack)
        self.assertEqual(stack.property("depth"), 2)


class WindowsTests(FrameCase):
    def setUp(self) -> None:
        if self.app.platformName() != "windows":
            self.skipTest("Requires the Windows QPA plugin")
        self.create_window()

    @property
    def native(self):
        if sys.platform != "win32":
            raise SkipTest("Requires Windows")
        from solin.platform.window_frame import windows

        return windows

    @staticmethod
    def user32():
        if sys.platform != "win32":
            raise SkipTest("Requires Windows")
        return ct.WinDLL("user32")

    def _dispatch(self, message: int, zone: int = 0, position: int = 0) -> None:
        msg = win.MSG(hWnd=self.window.winId(), message=message, wParam=zone, lParam=position)
        adapter = require_type(self.frame.adapter, self.native.CaptionFilter)
        adapter.nativeEventFilter(b"windows_generic_MSG", ct.addressof(msg))

    def test_caption_hit_testing_survives_surface_recreation(self) -> None:
        user = self.user32()
        user.SendMessageW.argtypes = (win.HWND, win.UINT, win.WPARAM, win.LPARAM)

        def check_caption() -> None:
            hwnd = win.HWND(self.window.winId())
            rect = win.RECT()
            self.assertTrue(user.GetClientRect(hwnd, ct.byref(rect)))
            origin = win.POINT()
            self.assertTrue(user.ClientToScreen(hwnd, ct.byref(origin)))
            scale = self.window.devicePixelRatio()
            self.assertAlmostEqual(rect.right, self.window.width() * scale, delta=1)
            y = origin.y + round(16 * scale)

            def hit(offset: float) -> int:
                x = origin.x + rect.right - round(offset * scale)
                point = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
                return user.SendMessageW(hwnd, self.native.WM_NCHITTEST, 0, point)

            width = self.window.property("captionButtonWidth")
            for index, zone in enumerate(
                (self.native.HTCLOSE, self.native.HTMAXBUTTON, self.native.HTMINBUTTON)
            ):
                for offset in (2, width / 2, width - 2):
                    self.assertEqual(hit(index * width + offset), zone)
            self.assertEqual(hit(3 * width + 2), self.native.HTCAPTION)

        check_caption()
        self.window.destroy()
        self.window.create()
        check_caption()

    def test_recreation_failure_restores_the_system_frame_once(self) -> None:
        self.window.destroy()
        with patch.object(self.native._user, "SetWindowPos", return_value=False) as resize:
            with self.assertWarns(RuntimeWarning):
                self.window.create()
            self.window.destroy()
            self.window.create()
        resize.assert_called_once()
        self.assertEqual(self.frame.presentation, WindowFrame.Presentation.SystemTitle.value)
        self.assert_system_back()

    def test_hover_follows_adjacent_buttons_and_clears_on_exit(self) -> None:
        def dispatch(message: int, zone: int = 0) -> int:
            self._dispatch(message, zone)
            return self.window.property("captionHover")

        try:
            zones = [
                self.native.HTMINBUTTON,
                self.native.HTMAXBUTTON,
                self.native.HTCLOSE,
                self.native.HTMAXBUTTON,
                self.native.HTMINBUTTON,
            ]
            self.assertEqual([dispatch(self.native.WM_NCMOUSEMOVE, zone) for zone in zones], [2, 1, 0, 1, 2])
        finally:
            self.assertEqual(dispatch(self.native.WM_NCMOUSELEAVE), -1)

    def test_caption_press_captures_until_release_outside_button(self) -> None:
        user = self.user32()
        hwnd = win.HWND(self.window.winId())
        scale = self.window.devicePixelRatio()
        center = win.POINT(
            round((self.window.width() - 1.5 * self.window.property("captionButtonWidth")) * scale),
            round(self.window.property("captionHeight") * scale / 2),
        )
        self.assertTrue(user.ClientToScreen(hwnd, ct.byref(center)))
        position = ((center.y & 0xFFFF) << 16) | (center.x & 0xFFFF)
        try:
            self._dispatch(self.native.WM_NCLBUTTONDOWN, self.native.HTMAXBUTTON, position)
            self.app.processEvents()
            self.assertIsNotNone(self.window.mouseGrabberItem())
        finally:
            user.SendMessageW(hwnd, 0x0202, 0, (120 << 16) | 120)  # WM_LBUTTONUP in the content
            self.app.processEvents()
        self.assertIsNone(self.window.mouseGrabberItem())
        self.assertFalse(self.window.isVisible())
