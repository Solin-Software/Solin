from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest

from tests.support.qml import qml
from tests.support.window_case import ShellCase


class FocusTests(ShellCase):
    def test_nested_list_action_releases_focus_with_its_list(self) -> None:
        with self.controls(b"""
            ListView {
                width: 180
                height: 100
                model: 2
                activeFocusOnTab: true
                delegate: Item {
                    width: 180
                    height: 44
                    Button { width: 60; focusPolicy: Qt.NoFocus }
                }
            }
        """) as (view,):
            view.ensurePolished()
            (action,) = view.property("currentItem").childItems()
            action.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.assertTrue(view.hasActiveFocus())
            self.click(QPoint(400, 60))
            self.assertFalse(view.hasActiveFocus())
            view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.assertTrue(action.hasActiveFocus())

    def test_modal_blank_press_blurs_editors_and_keeps_the_dialog_open(self) -> None:
        with self.controls(b"""
            Item {
                readonly property Item search: searchBox
                readonly property Item timeField: timeBox
                property bool opened: dialog.opened
                function start() { dialog.open() }
                function cancel() { dialog.reject() }
                Dialog {
                    id: dialog
                    parent: Overlay.overlay
                    x: 100; y: 100; width: 420; height: 240
                    modal: true
                    focus: true
                    enter: null
                    exit: null
                    AppSearchField { id: searchBox; width: 200 }
                    AppTextField { id: timeBox; y: 60; width: 120 }
                }
            }
        """) as (host,):
            qml(host).start()
            try:
                for name in ("search", "timeField"):
                    with self.subTest(editor=name):
                        field = host.property(name)
                        field.forceActiveFocus(Qt.FocusReason.TabFocusReason)
                        self.key(Qt.Key.Key_A)
                        value = field.property("text")
                        self.assertTrue(value)
                        self.click(field.mapToScene(QPointF(280, 12)).toPoint())
                        self.assertTrue(host.property("opened"))
                        self.assertFalse(field.hasActiveFocus())
                        self.assertEqual(field.property("text"), value)
            finally:
                qml(host).cancel()

    def test_tapping_outside_blurs_editors_without_clearing_text(self) -> None:
        with self.controls(b"""
            AppSearchField { width: 200 }
            AppTextField { width: 200 }
            AppTextArea { width: 200 }
        """) as fields:
            for field in fields:
                with self.subTest(editor=field.metaObject().className()):
                    field.setProperty("text", "123")
                    bounds = field.boundingRect()
                    field.forceActiveFocus()
                    self.click(field.mapToScene(QPointF(20, 12)).toPoint())
                    self.assertTrue(field.hasActiveFocus())
                    self.assertEqual(field.boundingRect(), bounds)
                    self.click(QPoint(400, 60))
                    self.assertFalse(field.hasActiveFocus())
                    self.assertEqual(field.property("text"), "123")

    def test_combo_popup_click_outside_the_field_reaches_the_option(self) -> None:
        with self.controls(b"""
            ComboBox {
                width: 230
                model: [1, 2, 3, 4]
                popup.enter: null
                popup.exit: null
                readonly property Item options: popup.contentItem
            }
        """) as (combo,):
            self.click(combo.mapToScene(combo.boundingRect().center()).toPoint())
            options = combo.property("options")
            options.ensurePolished()
            self.assertTrue(options.isVisible())
            last = QPointF(options.width() / 2, options.height() * 0.875)
            self.click(options.mapToScene(last).toPoint())
            self.assertEqual(combo.property("currentIndex"), 3)

    def test_suggestion_press_reaches_the_search_field_before_blur(self) -> None:
        with self.controls(b"""
            AppSearchField {
                width: 240
                live: true
                suggestionModel: text.length ? ["Alpha", "Alpine"] : []
                popup.enter: null
                popup.exit: null
                readonly property Item results: popup.contentItem
                property int chosen: -1
                onActivated: index => chosen = index
            }
        """) as (field,):
            field.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_A)
            results = field.property("results")
            results.ensurePolished()
            self.assertTrue(results.isVisible())
            second = QPointF(results.width() / 2, results.height() * 0.75)
            self.click(results.mapToScene(second).toPoint())
            self.assertEqual(field.property("chosen"), 1)

    def test_search_field_edges_accept_typing_and_blur_outside(self) -> None:
        for edge in ("top", "bottom"):
            with self.subTest(edge=edge), self.controls(b"AppSearchField { width: 240 }") as fields:
                (field,) = fields
                y = 1 if edge == "top" else field.height() - 1
                self.click(field.mapToScene(QPointF(60, y)).toPoint())
                QTest.keyClick(self.window, Qt.Key.Key_A)
                self.assertTrue(field.property("text"))
                self.click(QPoint(400, 60))
                self.assertFalse(field.hasActiveFocus())

    def test_outside_press_releases_tab_focus_and_preserves_button_clicks(self) -> None:
        with self.controls(b"""
            Button { width: 160 }
            Button { width: 160; checkable: true }
        """) as (first, second):
            first.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.assertTrue(first.property("visualFocus"))
            self.click(QPoint(400, 60))
            self.assertFalse(first.hasActiveFocus())
            first.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.click(second.mapToScene(QPointF(20, 12)).toPoint())
            self.assertFalse(first.property("visualFocus"))
            self.assertTrue(second.property("checked"))

    def test_outside_click_stops_list_navigation_and_keeps_selection(self) -> None:
        with self.controls(b"""
            ListView {
                width: 160
                height: 120
                model: 3
                activeFocusOnTab: true
                delegate: ItemDelegate { width: 160; height: 40; focusPolicy: Qt.NoFocus }
            }
        """) as (view,):
            view.ensurePolished()
            view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            QTest.keyClick(self.window, Qt.Key.Key_Down)
            selected = view.property("currentIndex")
            self.assertEqual(selected, 1)
            self.click(QPoint(400, 60))
            QTest.keyClick(self.window, Qt.Key.Key_Down)
            self.assertFalse(view.hasActiveFocus())
            self.assertEqual(view.property("currentIndex"), selected)
