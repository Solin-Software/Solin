"""Everything in the window follows the interface language, even on a system in another language."""

from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QLocale

from solin.core.languages import LANGUAGES, SOURCE_LANGUAGE
from solin.features.compositions.presets import builtins
from solin.features.profiles.session import ProfileSession
from solin.features.timer.rows import describe
from solin.features.timer.workbook import WorkbookLookup
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

translate = QCoreApplication.translate


class InterfaceLanguageTests(ShellCase):
    def setUp(self) -> None:
        # Qt loads its own texts in the default locale when the engine starts.
        self.addCleanup(QLocale.setDefault, QLocale())
        QLocale.setDefault(QLocale("pt_BR"))
        super().setUp()

    def test_loaded_templates_and_schedule_follow_the_first_language_switch(self) -> None:
        self.enterContext(patch.object(WorkbookLookup, "request"))
        workspace = qml(self.workspace)
        workspace.languageChosen.emit(SOURCE_LANGUAGE)
        session = require_type(self.workspace.property("session"), ProfileSession)
        editor = qml(session).compositions
        timers = session.timers
        self.open_section("compositions")
        self.assertTrue(wait_until(editor.readyChanged, lambda: editor.ready))
        self.open_section("timer")
        self.assertTrue(wait_until(timers.saved, lambda: not timers.busy))
        parts = qml(session).timer.parts
        for code in ("pt_BR", SOURCE_LANGUAGE):
            workspace.languageChosen.emit(code)
            self.assertTrue(wait_until(timers.saved, lambda: not timers.busy))
            plan = timers.plan
            assert plan is not None
            with self.subTest(language=code, feature="compositions"):
                self.assertEqual([item["name"] for item in editor.templates], [p.name for p in builtins()])
            with self.subTest(language=code, feature="timer"):
                self.assertEqual(
                    [row["title"] for row in parts.rows.entries], [row["title"] for row in describe(plan)]
                )

    def test_dialogs_and_text_menus_change_language_while_closed(self) -> None:
        with self.controls(b"""
            Item {
                property string button: dialog.footer.contentChildren[0].text
                property string menu: Array.from({length: field.menu.count}, (_, i) => field.menu.actionAt(i))
                    .filter(Boolean).map(action => action.text).join()
                AppDialog { id: dialog; footer: DialogFooter { text: qsTranslate("EditDialog", "Cancel") } }
                AppTextField { id: field; readonly property var menu: ContextMenu.menu }
            }
        """) as (item,):
            menus = {}
            for code in (SOURCE_LANGUAGE, *LANGUAGES):
                qml(self.window).applyLanguage(code)
                with self.subTest(code):
                    self.assertEqual(item.property("button"), translate("EditDialog", "Cancel"))
                    self.assertIn(translate("DownloadsPanel", "Delete") or "Delete", item.property("menu"))
                    self.assertEqual(menus.setdefault(code, item.property("menu")), item.property("menu"))
            self.assertEqual(len(set(menus.values())), len(LANGUAGES))

    def test_key_names_do_not_keep_the_system_language(self) -> None:
        def key_name(code: str) -> str:
            qml(self.window).applyLanguage(code)
            return translate("QShortcut", "Space")

        portuguese = key_name("pt_BR")
        self.assertNotIn(key_name("de_DE"), (portuguese, "Space"))
        # Qt has no texts of its own in some languages. They must not fall back to the system's.
        for code in (SOURCE_LANGUAGE, "sw_TZ"):
            self.assertEqual(key_name(code), "Space")
        self.assertEqual(key_name("pt_BR"), portuguese)

    def test_shortcut_labels_follow_a_language_change(self) -> None:
        with self.controls(b"""
            Loader {
                Component.onCompleted: setSource("automations/ShortcutRecorder.qml", {
                    keys: Window.window.shortcutKeys, sequence: "Ctrl+Space", acceptable: true
                })
            }
        """) as (loader,):
            keys = qml(self.window.property("shortcutKeys"))
            for code in ("pt_BR", "de_DE", SOURCE_LANGUAGE):
                qml(self.window).applyLanguage(code)
                label = loader.property("item").property("valueLabel")
                with self.subTest(code):
                    self.assertEqual(label, keys.display("Ctrl+Space"))

    def test_a_week_across_two_years_uses_the_separator_of_the_language(self) -> None:
        with self.controls(b"""
            Item {
                readonly property string months: MeetingDates.weekRange(MeetingDates.civilDate("2026-06-29"), false)
                readonly property string years: MeetingDates.weekRange(MeetingDates.civilDate("2026-12-28"), false)
            }
        """) as (item,):
            for code in LANGUAGES:
                qml(self.window).applyLanguage(code)
                months, years = item.property("months"), item.property("years")
                (separator,) = set(months) & set("–—~～")
                with self.subTest(code):
                    start, end = years.split(separator)
                    self.assertTrue("2026" in start and "28" in start and "2027" in end and "3" in end)
