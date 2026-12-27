"""The color button and its flyout, independently of the feature that stores the color."""

from PySide6.QtCore import QObject, QPointF, Qt
from PySide6.QtGui import QColor
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

Key = Qt.Key
LEFT = Qt.MouseButton.LeftButton


class ColorPickerTests(ShellCase):
    def setUp(self) -> None:
        super().setUp()
        self.activate_window()
        (self.button,) = self.enterContext(
            self.controls(b"""
                ColorButton {
                    property int choices: 0
                    label: "Color"
                    value: "#3a4e42"
                    onChosen: color => { choices++; value = color }
                }
            """)
        )

    def start(self, value: str = "#3a4e42", alpha: bool = False) -> None:
        self.button.setProperty("alphaEnabled", alpha)
        self.button.setProperty("value", QColor(value))
        self.button.setProperty("choices", 0)
        qml(self.button).click()
        self.wait_for_open()
        self.assertTrue(self.item("colorArea").hasActiveFocus())

    def item(self, name: str) -> QQuickItem:
        items = self.visual_items(self.window.contentItem())
        return next(item for item in items if item.objectName() == name and item.isVisible())

    def write(self, name: str, text: str) -> None:
        self.item(name).forceActiveFocus()
        qml(self.item(name)).selectAll()
        for character in text:
            self.key(Key(ord(character.upper())))

    def press(self, name: str) -> None:
        qml(require_type(self.item(name), QQuickItem)).click()

    def wait_for_open(self) -> None:
        flyout = require_type(self.button.findChild(QObject, "colorPickerFlyout"), QObject)
        self.assertTrue(wait_until(qml(flyout).opened, lambda: bool(flyout.property("opened"))))

    def wait_for_close(self) -> None:
        changed = qml(self.window).popupBlockingChanged
        self.assertTrue(wait_until(changed, lambda: not self.window.property("popupBlocking")))

    @property
    def value(self) -> QColor:
        return self.button.property("value")

    def test_only_a_confirmed_change_reaches_the_owner(self) -> None:
        def outside() -> None:
            QTest.mouseClick(
                self.window, LEFT, pos=QPointF(self.window.width() - 4, self.window.height() - 4).toPoint()
            )

        for dismiss in (lambda: self.key(Key.Key_Escape), lambda: self.press("flyoutCancel"), outside):
            self.start()
            self.key(Key.Key_PageUp)
            dismiss()
            self.wait_for_close()
            self.assertEqual(self.button.property("choices"), 0)
            self.assertTrue(self.button.hasActiveFocus())
        for confirm in (lambda: self.key(Key.Key_Return), lambda: self.press("flyoutAccept")):
            self.start()
            self.write("colorCode", "#102030")
            confirm()
            self.key(Key.Key_Return)
            self.assertEqual((self.button.property("choices"), self.value), (1, QColor("#102030")))
            self.wait_for_close()

    def test_finishing_the_open_transition_preserves_an_edit_in_progress(self) -> None:
        self.start()
        self.key(Key.Key_Escape)
        self.wait_for_close()

        # Reopening can restore focus before the enter transition finishes.
        qml(self.button).click()
        self.write("colorCode", "#10")
        self.wait_for_open()
        self.assertTrue(self.item("colorCode").hasActiveFocus())
        for digit in "2030":
            self.key(Key(ord(digit)))
        self.key(Key.Key_Return)
        self.assertEqual((self.button.property("choices"), self.value), (1, QColor("#102030")))
        self.wait_for_close()

    def test_an_unchanged_color_is_not_reported(self) -> None:
        for color in ("#3a4e42", "#d2ffe6c9", "#000000", "#ffffff", "#010203", "#fefdfe"):
            self.start(color, alpha=True)
            self.key(Key.Key_Return)
            with self.subTest(color):
                self.assertEqual(self.button.property("choices"), 0)
                self.wait_for_close()

    def test_every_input_describes_the_same_color(self) -> None:
        self.start("#ff8000")

        def fields() -> list[str]:
            return [
                self.item(name).property("text")
                for name in ("colorCode", "colorChannelR", "colorChannelG", "colorChannelB")
            ]

        self.assertEqual(fields(), ["#FF8000", "255", "128", "0"])
        self.write("colorChannelB", "255")
        self.assertEqual(fields(), ["#FF80FF", "255", "128", "255"])
        self.write("colorCode", "0f0")
        self.key(Key.Key_Tab)
        self.assertEqual(fields(), ["#00FF00", "0", "255", "0"])
        self.assertAlmostEqual(self.item("colorHue").property("value"), 120, 3)
        self.item("colorHue").forceActiveFocus()
        self.key(Key.Key_Home)
        self.assertEqual(fields(), ["#FF0000", "255", "0", "0"])

    def test_an_incomplete_code_cannot_be_confirmed(self) -> None:
        self.start()
        self.write("colorCode", "#12")
        self.assertFalse(self.item("flyoutAccept").isEnabled())
        self.key(Key.Key_Return)
        self.assertEqual(self.button.property("choices"), 0)
        # Leaving the field restores the last complete color.
        self.key(Key.Key_Tab)
        self.assertEqual(self.item("colorCode").property("text"), "#3A4E42")
        self.assertTrue(self.item("flyoutAccept").isEnabled())

    def test_numbers_stay_inside_the_channel(self) -> None:
        self.start("#000000")
        self.write("colorChannelR", "999")
        self.assertEqual(self.item("colorChannelR").property("text"), "255")
        self.write("colorChannelR", "254")
        for _ in range(3):
            self.key(Key.Key_Up)
        self.key(Key.Key_Return)
        self.assertEqual(self.value, QColor("#ff0000"))

    def test_black_and_grays_keep_the_hue(self) -> None:
        self.start("#0000ff")
        self.key(Key.Key_Home)
        for _ in range(10):
            self.key(Key.Key_PageDown)
        self.assertEqual(self.item("colorCode").property("text"), "#000000")
        self.assertAlmostEqual(self.item("colorHue").property("value"), 240, 3)
        for _ in range(10):
            self.key(Key.Key_PageUp)
        self.key(Key.Key_End)
        self.key(Key.Key_Return)
        self.assertEqual(self.value, QColor("#0000ff"))

    def test_the_pointer_reaches_every_corner_and_stays_inside(self) -> None:
        self.start("#ff0000")
        area = self.item("colorArea")

        def at(x: float, y: float):
            return area.mapToScene(QPointF(x * area.width(), y * area.height())).toPoint()

        QTest.mousePress(self.window, LEFT, pos=at(0.5, 0.5))
        for x, y, code in ((1.2, -0.1, "#FF0000"), (-0.1, -0.1, "#FFFFFF"), (-0.1, 1.2, "#000000")):
            QTest.mouseMove(self.window, at(x, y))
            self.assertEqual(self.item("colorCode").property("text"), code)
        QTest.mouseRelease(self.window, LEFT, pos=at(-0.1, 1.2))
        self.assertEqual(self.button.property("choices"), 0)

    def test_opacity_is_offered_and_kept_only_where_it_applies(self) -> None:
        self.start("#80ff0000", alpha=True)
        self.assertEqual(self.item("colorOpacityField").property("text"), "50")
        self.write("colorCode", "#00ff00")
        self.key(Key.Key_Return)
        self.assertEqual(self.value, QColor("#8000ff00"))
        self.wait_for_close()
        self.start("#80ff0000", alpha=True)
        self.item("colorOpacity").forceActiveFocus()
        self.key(Key.Key_End)
        self.key(Key.Key_Return)
        self.assertEqual(self.value, QColor("#ff0000"))
        self.wait_for_close()
        self.start("#80ff0000")
        with self.assertRaises(StopIteration):
            self.item("colorOpacity")
        self.write("colorCode", "#0000ff")
        self.key(Key.Key_Return)
        self.assertEqual(self.value, QColor("#0000ff"))

    def test_disabling_or_hiding_the_owner_discards_the_choice(self) -> None:
        for name in ("enabled", "visible"):
            self.start()
            self.key(Key.Key_PageUp)
            self.button.setProperty(name, False)
            self.wait_for_close()
            self.button.setProperty(name, True)
            self.assertEqual(self.button.property("choices"), 0)

    def test_the_flyout_fits_a_short_window(self) -> None:
        self.window.setHeight(self.window.minimumHeight())
        self.start(alpha=True)
        for name in ("colorArea", "flyoutAccept"):
            item = self.item(name)
            top = item.mapToScene(QPointF()).y()
            self.assertGreaterEqual(top, 0)
            self.assertLessEqual(top + item.height(), self.window.height())
