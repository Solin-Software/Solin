from contextlib import AbstractContextManager
from dataclasses import replace
from unittest.mock import patch

from PySide6.QtCore import QObject, QPointF, QSize, Qt
from PySide6.QtGui import QImage, QShortcut
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest

from solin.features.playback.presenter import Playback
from solin.features.playback.queue import Order
from solin.features.profiles.session import ProfileSession
from tests.support.gamepad import FakeGamepad
from tests.support.playback import Transport, simulate_playback, start_playback, tracks
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import ShellCase


class PlayerTests(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        super().setUp()
        self.player = require_type(self.engine.findChild(Playback), Playback)
        self.transport = require_type(self.player.findChild(Transport), Transport)
        start_playback(self.player, 3, 0)
        self.engine.incubationController().incubateFor(1000)
        self.transport.report("paused")

    def player_bar(self) -> QQuickItem:
        return next(i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "togglePreview"))

    def volume_button(self) -> QQuickItem:
        return next(
            i
            for i in self.visual_items(self.player_bar())
            if i.property("glyph") in ("volume", "volume-low", "mute")
        )

    def open_image(self, *, single: bool = False) -> None:
        first, second, third = tracks(3)
        path = self.database.with_name("still.png")
        image = QImage(64, 32, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.blue)
        self.assertTrue(image.save(str(path)))
        still = replace(second, path=str(path), media_type="image", duration=0)
        queue = (still,) if single else (first, still, replace(third, media_type="video"))
        self.player.request(queue, still.key)
        wait_for_signal(self.player.trackChanged)

    def test_center_of_ready_image_has_the_same_drag_cursor_as_its_edges(self):
        self.open_image()
        editor = self.player.editor
        if editor.property("source").isEmpty():
            wait_for_signal(editor.sourceChanged)
        self.transport.report("playing", video=True)
        qml(self.player_bar()).togglePreview.emit()
        stage = next(
            i
            for i in self.visual_items(self.stack().property("currentItem"))
            if i.property("editor") is editor
        )
        for fraction in (0.25, 0.5):
            point = stage.mapToScene(QPointF(stage.width() * fraction, stage.height() / 2)).toPoint()
            QTest.mouseMove(self.window, point)
            self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.OpenHandCursor)
            QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=point)
            try:
                self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.ClosedHandCursor)
            finally:
                QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.OpenHandCursor)

    def test_order_menu_and_repeat_follow_the_queue_and_commit_manual_choices(self):
        bar = self.player_bar()
        settings = bar.property("preferences")
        self.player.request(tracks(3), "1", order=Order.OFF)
        wait_for_signal(self.player.trackChanged)
        choice = self.icon("stop-after")
        repeat = self.icon("repeat-one")
        self.assertEqual(settings.property("order"), Order.NEXT)
        for order in (Order.NEXT, Order.RANDOM):
            self.icon("previous").forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.assertIs(self.key(Qt.Key.Key_Left), choice)
            self.key(Qt.Key.Key_Return)
            self.key(Qt.Key.Key_Down)
            self.key(Qt.Key.Key_Return)
            self.assertEqual(choice.property("currentValue"), order)
            self.assertEqual(settings.property("order"), order)
            self.assertEqual(repeat.property("glyph"), "repeat")
        self.assertTrue(choice.property("emphasized"))

    def test_transport_stays_in_place_across_presentations(self):
        bar = self.player_bar()
        previous = self.icon("previous")
        previous.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        play = self.key(Qt.Key.Key_Right)
        controls = [previous, play, self.icon("next"), self.volume_button(), self.icon("close")]
        controls.extend(i for i in self.visual_items(bar) if hasattr(i, "chosen"))

        def positions():
            for item in self.visual_items(bar):
                item.ensurePolished()
            return [item.mapToScene(QPointF(item.width() / 2, item.height() / 2)) for item in controls]

        for width in (self.window.width(), self.window.minimumWidth()):
            with self.subTest(width=width):
                self.resize_window(self.window, QSize(width, self.window.height()))
                self.open_image()
                initial = positions()
                short_height = bar.height()
                available = self.stack().height()
                self.assertTrue(play.isVisible())
                self.assertFalse(play.isEnabled())
                QTest.mouseClick(
                    self.window,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                    play.mapToScene(play.boundingRect().center()).toPoint(),
                )
                self.assertFalse(bar.property("expanded"))
                self.player.skip(1)
                self.assertTrue(play.isEnabled())
                self.assertEqual(positions(), initial)
                self.assertGreater(bar.height(), short_height)
                self.assertEqual(self.stack().height() + bar.height(), available + short_height)
                image = QImage(32, 32, QImage.Format.Format_RGB32)
                image.fill(Qt.GlobalColor.blue)
                self.player.present("Page", image, source="browser")
                self.assertEqual(positions(), initial)
                self.assertEqual(bar.height(), short_height)
                self.assertEqual(self.stack().height(), available)

    def test_mixed_queue_exposes_only_available_actions_and_preserves_the_dock(self) -> None:
        bar = self.player_bar()
        height = bar.height()
        seek = next(item for item in self.visual_items(bar) if item.property("seekEpoch") is not None)
        choices = [item for item in self.visual_items(bar) if hasattr(item, "chosen")]
        self.assertTrue(choices)
        self.open_image()
        self.assertIs(self.player_bar(), bar)
        self.assertLess(bar.height(), height)
        self.assertFalse(seek.isVisible())
        volume = self.volume_button()
        for item in [*choices, volume]:
            self.assertTrue(item.isVisible())
            self.assertFalse(item.isEnabled())
        previous = self.icon("previous")
        previous.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.assertIs(self.key(Qt.Key.Key_Right), self.icon("next"))
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.player.index, 2)
        self.assertTrue(seek.isVisible())
        self.assertEqual(bar.height(), height)
        self.assertTrue(all(item.isEnabled() for item in [*choices, volume]))
        qml(previous).click()
        self.assertEqual(self.player.index, 1)
        self.assertFalse(seek.isVisible())

    def test_browser_subtitle_tracks_the_section_language_without_restarting_the_stream(self):
        bar = self.player_bar()
        summary = next(i for i in self.visual_items(bar) if i.property("prominent"))
        sections = QQmlListReference(self.workspace, "sections")
        browser = next(
            sections.at(i) for i in range(sections.count()) if sections.at(i).property("glyph") == "browser"
        )
        image = QImage(32, 32, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.blue)
        epoch = self.player.present("Page title", image, source="browser")
        for language in ("en_US", "pt_BR", "en_US"):
            qml(self.workspace).languageChosen.emit(language)
            self.assertEqual(summary.property("subtitle"), browser.property("title"))
            self.assertEqual(self.player.epoch, epoch)
        self.open_image()
        self.assertEqual(summary.property("subtitle"), self.player.property("current")["format"])

    def test_browser_reuses_the_bar_and_keeps_preview_and_close_accessible(self) -> None:
        bar = self.player_bar()
        image = QImage(32, 32, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.blue)
        self.player.present("Page title", image, source="browser")
        self.engine.incubationController().incubateFor(1000)
        self.assertIs(self.player_bar(), bar)
        self.assertTrue(
            any(i.property("glyph") == "browser" and i.isVisible() for i in self.visual_items(bar))
        )
        self.assertTrue(
            any(i.property("text") == "Page title" and i.isVisible() for i in self.visual_items(bar))
        )
        for button in (self.icon("previous"), self.icon("next")):
            self.assertTrue(button.isVisible())
            self.assertFalse(button.isEnabled())
        preview = next(
            i for i in self.visual_items(bar) if hasattr(i, "click") and i.isEnabled() and i.isVisible()
        )
        preview.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(bar.property("expanded"))
        close = next(i for i in self.visual_items(bar) if i.property("glyph") == "close")
        close.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertFalse(self.player.hasSession)

    @property
    def session(self) -> ProfileSession:
        return require_type(self.profiles.property("session"), ProfileSession)

    def playback_shortcuts(self, bindings: dict[str, str]) -> dict[str, QShortcut]:
        editor = qml(self.session).automation
        editor.setBackground(False)
        for sequence, action in bindings.items():
            self.assertTrue(editor.saveBinding("", action, sequence, True))
        # Invoke Qt's registered shortcuts in the hidden shell without desktop input.
        return {
            item.key().toString(): item
            for item in self.window.findChildren(QShortcut)
            if item.isEnabled() and item.key().toString() in bindings
        }

    def test_profile_sends_actions_without_an_open_settings_page(self) -> None:
        send = self.enterContext(patch("solin.platform.shortcut_output.send", return_value=""))
        automation = qml(self.session).automation
        chord = "Ctrl+Alt+K"
        self.assertTrue(automation.saveRule("", "media_started", "shortcut", chord, False, "", True))
        self.assertTrue(automation.saveRule("", "media_started", "shortcut", "Ctrl+Alt+J", False, "", False))
        automation.setEnabled(True)
        self.open_image()
        output = automation.output
        self.assertTrue(wait_until(output.tasks.idle, lambda: not output.tasks.running))
        self.assertEqual([call.args[0] for call in send.call_args_list], [chord])
        automation.setEnabled(False)

    def test_untimed_shortcuts_skip_only_in_a_queue_and_leave_volume_unchanged(self) -> None:
        shortcuts = self.playback_shortcuts({"F8": "media.mute", "F9": "media.next"})
        mute, skip = shortcuts["F8"], shortcuts["F9"]
        self.open_image(single=True)
        self.assertFalse(self.icon("next").isEnabled())
        unchanged = self.transport.commands.copy()
        skip.activated.emit()
        mute.activated.emit()
        self.assertEqual(self.transport.commands, unchanged)
        self.assertEqual(self.player.index, 0)

        self.open_image()
        unchanged = self.transport.commands.copy()
        mute.activated.emit()
        self.assertEqual(self.transport.commands, unchanged)
        self.assertTrue(self.icon("next").isEnabled())
        skip.activated.emit()
        self.assertEqual(self.player.index, 2)
        mute.activated.emit()
        self.assertEqual(self.transport.commands[-1]["volume"], 0)
        self.assertTrue(self.player.silent)

    def test_song_lead_in_gates_play_shortcut_and_timeline_until_replay(self):
        bar = self.player_bar()
        settings = qml(bar.property("preferences"))
        settings.setAnnounceSongs(True)
        settings.setPlaybackProtection(False)
        shortcut = self.playback_shortcuts({"F8": "media.toggle"})["F8"]
        play = next(i for i in self.visual_items(bar) if i.property("pausable") is not None)
        seek = next(i for i in self.visual_items(bar) if i.property("seekEpoch") is not None)
        song = replace(tracks(1)[0], media_type="video", path="song.mp4", song=True)
        self.player.request((song,), song.key, start_paused=True)
        wait_for_signal(self.player.trackChanged)
        self.transport.report("paused", video=True)
        self.assertTrue(play.isEnabled())
        self.assertFalse(seek.isEnabled())
        self.assertTrue(self.volume_button().isEnabled())
        qml(play).click()
        self.transport.report("playing", video=True, position=3499)
        self.assertFalse(play.isEnabled())
        unchanged = self.transport.commands.copy()
        shortcut.activated.emit()
        self.assertEqual(self.transport.commands, unchanged)
        self.transport.report("playing", video=True, position=3500)
        self.transport.report("paused", video=True, position=3500)
        self.assertTrue(play.isEnabled())
        self.assertFalse(seek.isEnabled())
        shortcut.activated.emit()
        self.assertEqual(self.transport.commands[-1]["action"], "play")
        self.assertTrue(seek.isEnabled())

    def test_gamepad_button_obeys_media_command_availability(self):
        editor = qml(self.session).automation
        pad = FakeGamepad(editor.controls)
        self.enterContext(patch("solin.features.automations.input.create_gamepad", return_value=pad))
        editor.setBackground(False)
        trigger = "gamepad:button:1"
        self.assertTrue(editor.saveBinding("", "media.mute", trigger, True))
        dispatched = QSignalSpy(editor.controls.triggered)

        def press() -> None:
            epoch = pad.epoch
            assert epoch is not None
            pad.pressed.emit(epoch, trigger)

        press()
        self.assertTrue(self.player.silent)
        self.assertEqual(self.transport.commands[-1]["volume"], 0)
        self.open_image(single=True)
        unchanged = self.transport.commands.copy()
        press()
        self.assertEqual(dispatched.count(), 2)
        self.assertEqual(self.transport.commands, unchanged)
        self.assertTrue(self.player.silent)

    def test_zero_volume_and_explicit_mute_can_both_be_reversed(self) -> None:
        slider = require_type(self.window.findChild(QObject, "playbackVolume"), QQuickItem)

        def adjust(value: float):
            slider.setProperty("value", value)
            qml(slider).moved.emit()

        adjust(0)
        self.assertEqual(self.transport.commands[-1]["volume"], 0)
        qml(self.icon("mute")).click()
        self.assertGreater(self.transport.commands[-1]["volume"], 0)
        adjust(0.8)
        qml(self.icon("volume")).click()
        self.assertEqual(self.transport.commands[-1]["volume"], 0)
        adjust(0.2)
        self.assertEqual(self.transport.commands[-1]["volume"], 0.2)
        self.assertTrue(self.icon("volume-low").isVisible())

    def test_stopped_track_retains_the_bar_but_disables_seeking_until_reopened(self) -> None:
        bar = self.player_bar()
        seek = next(item for item in self.visual_items(bar) if item.property("seekEpoch") is not None)
        self.assertTrue(seek.isEnabled())
        self.player.stop()
        self.assertTrue(bar.isVisible())
        self.assertFalse(seek.isEnabled())
        self.player.toggle(0)
        self.transport.report("paused")
        self.assertTrue(seek.isEnabled())

    def test_protection_disables_navigation_and_seek_but_keeps_pause_and_volume(self):
        bar = self.player_bar()
        seek = next(item for item in self.visual_items(bar) if item.property("seekEpoch") is not None)
        guarded = (seek, self.icon("previous"), self.icon("next"))
        thumb = require_type(seek.property("handle"), QQuickItem)
        self.assertTrue(thumb.isVisible())
        self.transport.report("playing")
        self.assertFalse(thumb.isVisible())
        self.assertTrue(all(not control.isEnabled() for control in guarded))
        self.assertTrue(self.volume_button().isEnabled())
        pause = next(item for item in self.visual_items(bar) if item.property("pausable"))
        qml(pause).click()
        self.assertEqual(self.transport.commands[-1]["action"], "pause")
        qml(bar.property("preferences")).setPlaybackProtection(False)
        self.assertTrue(all(control.isEnabled() for control in guarded))
        self.assertTrue(thumb.isVisible())
        qml(bar.property("preferences")).setPlaybackProtection(True)
        self.assertTrue(all(not control.isEnabled() for control in guarded))
        self.transport.report("paused")
        self.assertTrue(all(control.isEnabled() for control in guarded))
        self.assertTrue(thumb.isVisible())

    def test_preview_preserves_the_underlying_detail_and_paused_session(self) -> None:
        self.open_automations()
        stack = self.stack()
        detail = stack.property("currentItem")
        commands = self.transport.commands.copy()
        bar = self.player_bar()
        transitions = QSignalSpy(qml(stack).busyChanged)
        qml(bar).togglePreview.emit()
        self.assertTrue(bar.property("expanded"))
        self.assertIsNot(stack.property("currentItem"), detail)
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.assertEqual(transitions.count(), 0)
        self.assertIs(stack.property("currentItem"), detail)
        self.assertFalse(bar.property("expanded"))
        self.assertEqual(self.transport.commands, commands)
        self.assertFalse(self.player.playing)

    def test_back_dismisses_queue_panel_before_preview(self) -> None:
        bar = self.player_bar()
        qml(bar).togglePreview.emit()
        preview = self.stack().property("currentItem")
        toggle = next(i for i in self.visual_items(preview) if i.property("checkable"))
        toggle.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(toggle.property("checked"))
        self.key(Qt.Key.Key_Down)
        self.assertEqual(self.player.property("index"), 0)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.player.property("index"), 1)
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.assertTrue(bar.property("expanded"))
        self.assertFalse(toggle.property("checked"))
        self.assertTrue(toggle.hasActiveFocus())
        self.back(Qt.FocusReason.MouseFocusReason)
        self.assertFalse(bar.property("expanded"))
        self.assertFalse(self.stack().property("busy"))

    def test_generated_pages_update_the_bar_and_queue_without_reselecting_the_track(self):
        class Pages:
            count = 3

            def title(self, index: int) -> str:
                return str(index)

            def render(self, index: int) -> QImage:
                image = QImage(192, 108, QImage.Format.Format_RGB32)
                image.fill(0xFF001100 + index)
                return image

        def loaded(root: QQuickItem) -> int:
            return sum(
                1 for item in self.visual_items(root) if item.property("loaded") and item.property("source")
            )

        self.window.show()
        changes = QSignalSpy(self.player.trackChanged)
        self.player.request_images(Pages(), 1)
        wait_for_signal(self.transport.frameSubmitted)
        self.transport.report("playing", video=True)
        bar = self.player_bar()
        self.assertTrue(wait_until(self.window.afterAnimating, lambda: loaded(bar) == 1))
        qml(bar).togglePreview.emit()
        preview = self.stack().property("currentItem")
        (toggle,) = (
            i for i in self.visual_items(preview) if i.property("checkable") and not i.property("glyph")
        )
        toggle.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(wait_until(self.window.afterAnimating, lambda: loaded(preview) == Pages.count))
        self.assertEqual(changes.count(), 1)
        self.key(Qt.Key.Key_Down)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.player.index, 2)
        self.assertEqual(changes.count(), 2)

    def test_image_preview_keeps_drafts_private_and_applies_only_to_the_current_occurrence(self):
        self.open_image()
        editor = self.player.editor
        if editor.property("source").isEmpty():
            wait_for_signal(editor.sourceChanged)
        self.transport.report("playing", video=True)
        bar = qml(self.player_bar())
        bar.togglePreview.emit()
        preview = self.stack().property("currentItem")
        self.assertTrue(
            any(i.property("source") == editor.property("source") for i in self.visual_items(preview))
        )
        before = self.transport.commands.copy()
        zoom_in = next(i for i in self.visual_items(preview) if i.property("glyph") == "add")
        qml(zoom_in).click()
        self.assertGreater(editor.property("zoom"), 1)
        editor.pan(0.2, 0.1)
        self.assertTrue(editor.dirty)
        self.assertEqual(self.transport.commands, before)
        bar.togglePreview.emit()
        bar.togglePreview.emit()
        self.assertAlmostEqual(editor.property("offset").x(), 0.2)
        editor.apply(False)
        applied = self.transport.commands[-1]
        self.assertEqual(applied["action"], "framing")
        self.assertAlmostEqual(applied["x"], 0.2)
        self.assertFalse(editor.dirty)
        qml(self.icon("reset")).click()
        self.assertEqual(self.transport.commands[-1]["zoom"], 1)
        self.assertFalse(editor.canReset)
        self.player.skip(1)
        self.assertTrue(editor.property("source").isEmpty())
        editor.apply(True)
        self.assertEqual(self.transport.commands[-1]["action"], "open")

    def test_natural_end_releases_session_when_queue_is_exhausted(self) -> None:
        stack = self.stack()
        page = stack.property("currentItem")
        self.player.skip(-1)
        qml(self.player_bar()).togglePreview.emit()
        self.transport.report("ended")
        self.assertFalse(self.player.hasSession)
        self.assertIs(stack.property("currentItem"), page)

    def test_preview_detaches_on_navigation_without_stopping_playback(self) -> None:
        self.open_automations()
        detail = self.stack().property("currentItem")
        bar = self.player_bar()
        qml(bar).togglePreview.emit()
        self.transport.report("playing", video=True)
        self.player.preview("test", 640, 360)
        self.open_section("library")
        self.assertFalse(bar.property("expanded"))
        self.assertTrue(self.player.playing)
        self.assertEqual(self.transport.commands[-1]["endpoint"], "")
        self.open_section("settings")
        self.assertIs(self.stack().property("currentItem"), detail)
        self.assertFalse(bar.property("expanded"))


class PlaybackChoiceTests(ShellCase):
    def choices(self) -> AbstractContextManager[list[QQuickItem]]:
        return self.controls(b"""
            PlaybackChoice {
                title: "Speed"
                options: [0.5, 1, 1.5, 2].map(value => ({value, label: String(value)}))
                currentValue: 1
                emphasized: false
                onChosen: value => currentValue = value
            }
            Button { x: 340; checkable: true; hoverEnabled: true }
        """)

    def test_outside_press_dismisses_without_hover_or_click_through(self) -> None:
        with self.choices() as (choice, other):
            target = other.mapToScene(other.boundingRect().center()).toPoint()
            self.click(choice.mapToScene(choice.boundingRect().center()).toPoint())
            self.assertTrue(self.window.property("popupBlocking"))
            QTest.mouseMove(self.window, target)
            with self.subTest("hover"):
                self.assertFalse(other.property("hovered"))
            self.click(target)
            self.assertFalse(self.window.property("popupBlocking"))
            self.assertFalse(other.property("checked"))
            self.assertEqual(choice.property("currentValue"), 1)
            self.click(target)
            self.assertTrue(other.property("checked"))

    def test_focus_leaving_menu_cancels_preview(self) -> None:
        with self.choices() as (choice, other):
            choice.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Return)
            self.key(Qt.Key.Key_Down)
            self.assertTrue(self.window.property("popupBlocking"))
            other.forceActiveFocus(Qt.FocusReason.OtherFocusReason)
            self.assertFalse(self.window.property("popupBlocking"))
            self.assertEqual(choice.property("currentValue"), 1)
            self.assertTrue(other.hasActiveFocus())

    def test_reopening_after_escape_keeps_trigger_clear_of_choices(self) -> None:
        with self.choices() as (choice, _):
            choice.parentItem().setY(400)
            choice.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Return)
            self.key(Qt.Key.Key_Escape)
            self.assertTrue(choice.hasActiveFocus())
            point = choice.mapToScene(choice.boundingRect().center()).toPoint()
            self.click(point)
            (menu,) = (item for item in choice.findChildren(QObject) if hasattr(item, "dismiss"))
            if not menu.property("opened"):
                self.assertTrue(QSignalSpy(qml(menu).opened).wait(1500))
            content = menu.property("contentItem")
            bounds = content.mapRectToItem(choice, content.boundingRect())
            self.assertFalse(bounds.intersects(choice.boundingRect()))
            self.click(point)
            self.assertFalse(self.window.property("popupBlocking"))
            self.assertEqual(choice.property("currentValue"), 1)

    def test_keyboard_previews_choices_before_committing(self) -> None:
        with self.choices() as (choice, _):
            choice.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Return)
            self.assertTrue(self.window.property("popupBlocking"))
            self.key(Qt.Key.Key_Down)
            self.assertEqual(choice.property("currentValue"), 1)
            self.key(Qt.Key.Key_Return)
            self.assertGreater(choice.property("currentValue"), 1)
