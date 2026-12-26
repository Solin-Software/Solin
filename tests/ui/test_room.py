"""Exercise the desktop room using a disposable profile and no network or devices."""

from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, QSize, Qt
from PySide6.QtQuick import QQuickItem

from solin.core.hosted_meeting.service import HostedMeetingService, MeetingState
from solin.core.media import microphone
from solin.core.media.protocol import MeetingOutputSettings
from solin.features.room.groups import Groups
from solin.features.room.presenter import Room
from solin.features.scenes.presenter import SceneEditor, Scenes
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import ShellCase


class OnlineRoomTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        self.enterContext(patch("solin.features.scenes.devices.subscribe"))
        self.enterContext(patch("solin.core.hosted_meeting.service.resolve_hub", return_value=None))
        self.enterContext(patch("solin.features.room.presenter.playback_devices", return_value=[]))
        super().setUp()
        self.resize_window(self.window, QSize(1280, 800))
        self.open_section("room")
        self.page = self.item("roomPage")
        self.room = require_type(self.workspace.property("session").property("room"), Room)
        self.transport = require_type(self.profiles.findChild(Transport), Transport)
        self.scene_serial = 0

    def item(self, name: str) -> QQuickItem:
        self.engine.incubationController().incubateFor(1000)
        self.app.processEvents()
        return next(
            i
            for i in self.visual_items(self.window.contentItem())
            if i.objectName() == name and i.isVisible()
        )

    def start_video_room(self) -> tuple[HostedMeetingService, Groups, Scenes]:
        self.room.configure(self.room.property("config") | {"enabled": True})
        service = require_type(self.room.findChild(HostedMeetingService), HostedMeetingService)
        service._update(state=MeetingState.LIVE, output="live")
        self.addCleanup(service._update, state=MeetingState.IDLE)
        editor = require_type(self.workspace.property("session").property("scenes"), Scenes)
        self.assertTrue(wait_until(editor.documentChanged, lambda: bool(editor.ready)))
        return service, require_type(self.room.property("groups"), Groups), editor

    def confirm_scenes(self):
        # One acknowledgement can submit a newer configuration queued by a feed or route change.
        for command in self.transport.commands:
            if command["action"] != "scenes" or command["serial"] <= self.scene_serial:
                continue
            self.scene_serial = command["serial"]
            self.transport.sceneEvent.emit(
                dict(
                    type="scene_result",
                    serial=self.scene_serial,
                    liveId=command["liveId"],
                    programId=command["programId"],
                    roomId=command["roomId"],
                    roomReady=bool(command["roomId"]),
                )
            )

    def prepare_part(self) -> tuple[Groups, Scenes, Mock]:
        service, groups, editor = self.start_video_room()
        self.confirm_scenes()
        stage = self.enterContext(patch.object(service, "set_stage_slots", return_value=True))
        member = dict(device="a", name="Ada", connected=True, nextSlot=2, cameraState="off")
        service.snapshot_changed.emit(dict(attendees=[member], next=[member]))
        groups.review()
        self.confirm_scenes()
        self.assertTrue(editor.roomReady)
        return groups, editor, stage

    def spotlight(self) -> tuple[Groups, Scenes, Mock]:
        groups, editor, stage = self.prepare_part()
        groups.take()
        self.assertFalse(groups.live)
        stage.assert_not_called()
        self.confirm_scenes()
        self.assertTrue(groups.live)
        self.assertFalse(self.room.groupsTab)
        return groups, editor, stage

    def test_ptz_rejection_keeps_preview_or_live_part_available_for_retry(self):
        groups, editor, stage = self.prepare_part()
        session = editor.roomPreviewId
        self.room.setGroupsTab(True)
        qml(self.item("takeGroup")).click()
        self.assertTrue(editor.routesLocked)
        editor._gate.rejected.emit()
        self.assertFalse(editor.routesLocked)
        self.assertFalse(groups.live)
        self.assertEqual(editor.roomPreviewId, session)
        self.assertTrue(self.item("partIssue").property("text"))
        stage.assert_not_called()
        qml(self.item("takeGroup")).click()
        self.confirm_scenes()
        self.assertTrue(groups.live)
        self.assertFalse(groups.issue)

        editor.roomTakeRejected.emit()
        self.assertTrue(groups.issue)
        self.assertTrue(groups.live)
        room = require_type(editor.property("roomEditor"), SceneEditor)
        media = room.property("document")["mediaId"]
        self.assertTrue(room.take("program", media))
        if room.busy:
            wait_for_signal(room.saved)
        self.confirm_scenes()
        self.assertFalse(groups.issue)
        self.assertEqual(room.programId, media)

        groups.stop()
        self.assertTrue(room.routesLocked)
        editor._gate.rejected.emit()
        self.assertTrue(groups.issue)
        self.assertEqual(editor.roomPreviewId, session)
        self.assertFalse(room.routesLocked)
        self.assertTrue(groups.live)
        groups.stop()
        self.assertTrue(room.routesLocked)
        self.confirm_scenes()
        self.assertFalse(groups.active)
        self.assertFalse(groups.issue)
        stage.assert_called_once_with((2,), {2: "a"})
        editor.roomTakeRejected.emit()
        self.assertFalse(groups.issue)

    def test_private_preview_recovers_on_spotlight_after_feed_failure(self):
        from solin.core.media.paths import runtime_root

        if not (runtime_root() / "qml").is_dir():
            self.skipTest("Requires the prepared video surface plugin")
        self.window.show()
        groups, editor, _ = self.prepare_part()
        self.room.setGroupsTab(True)
        self.window.grabWindow()
        preview = self.item("partPreview")
        changed = qml(preview).targetIdChanged
        self.assertTrue(wait_until(changed, lambda: bool(preview.property("targetId"))))
        original = preview.property("targetId")
        self.transport.sceneEvent.emit(dict(type="feed_failed", target=original))
        self.assertTrue(preview.property("failed"))
        self.assertFalse(preview.property("targetId"))

        groups.take()
        self.confirm_scenes()
        self.assertTrue(groups.live)
        self.assertTrue(wait_until(changed, lambda: preview.property("targetId") not in ("", original)))
        self.confirm_scenes()
        latest = next(c for c in reversed(self.transport.commands) if c["action"] == "scenes")
        self.assertEqual(latest["feeds"][preview.property("targetId")], editor.roomPreviewId)
        self.assertNotIn(original, latest["feeds"])
        self.transport.sceneEvent.emit(dict(type="feed_failed", target=original))
        self.assertFalse(preview.property("failed"))
        groups.stop()
        self.confirm_scenes()

    def test_compact_part_and_app_grids_remain_operable_together(self):
        self.show_wide_workspace()
        groups, editor, stage = self.spotlight()
        room = require_type(editor.property("roomEditor"), SceneEditor)
        editor.property("operator").setDock(2)
        self.resize_window(self.window, QSize(680, 530))
        self.window.grabWindow()
        qml(self.item("viewPart")).click()
        self.window.grabWindow()
        self.assertTrue(self.item("partPreview").property("streaming"))
        self.assertTrue(self.item("preview_" + editor.property("sceneId")).property("streaming"))
        self.assertTrue(self.item("preview_" + room.property("programId")).property("streaming"))
        grid = self.item("roomSceneCards")
        self.assertGreater(grid.height(), 0)
        target = room.property("document")["mediaId"]
        button = self.item("program_" + target)
        point = button.mapToScene(button.boundingRect().center()).toPoint()
        self.click(point)
        if room.busy:
            wait_for_signal(room.saved)
        self.confirm_scenes()
        self.assertEqual(room.programId, target)
        stage.assert_called_once_with((2,), {2: "a"})
        stop = self.item("stopGroup")
        self.click(stop.mapToScene(stop.boundingRect().center()).toPoint())
        self.confirm_scenes()
        self.assertFalse(groups.active)

    def test_part_dialog_reserves_all_four_places_for_participants(self):
        service, groups, _ = self.start_video_room()
        attendees = [dict(device=d, name=d, connected=True) for d in "abcde"]
        self.room.setGroupsTab(True)
        service.snapshot_changed.emit(dict(attendees=attendees))
        qml(self.item("newGroup")).click()
        dialog = qml(require_type(self.page.findChild(QObject, "partDialog"), QObject))
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        self.item("partName").setProperty("text", "Quartet")
        self.assertFalse(dialog.property("canSave"))
        for device in "abcd":
            qml(self.item("partMember_" + device)).click()
        self.assertFalse(self.item("partMember_e").isEnabled())
        self.assertTrue(dialog.property("canSave"))
        dialog.accept()
        self.assertTrue(wait_until(dialog.closed, lambda: not dialog.property("visible")))
        (part,) = groups.property("items")
        self.assertEqual(part["members"], list("abcd"))
        self.window.grabWindow()
        qml(self.item("editGroup_" + part["key"])).click()
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        qml(self.item("partMember_b")).click()
        self.assertTrue(self.item("partMember_e").isEnabled())
        qml(self.item("partMember_e")).click()
        dialog.accept()
        (edited,) = groups.property("items")
        self.assertEqual(edited["members"], list("acde"))

    def test_live_grid_follows_confirmed_program_without_virtual_camera(self):
        groups, editor, stage = self.spotlight()
        room = require_type(editor.property("roomEditor"), SceneEditor)
        before = room.property("programId")
        media = room.property("document")["mediaId"]
        self.assertFalse(editor.programEnabled)
        self.room.setGroupsTab(True)
        self.window.grabWindow()
        grid = self.item("roomSceneCards")
        self.assertGreater(grid.height(), 0)
        self.assertEqual(self.item("partPreview").property("sceneId"), editor.roomPreviewId)
        self.assertTrue(self.item("program_" + before).property("live"))
        button = self.item("program_" + media)
        button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        if room.busy:
            wait_for_signal(room.saved)
        self.assertEqual(room.desiredProgram, media)
        self.assertTrue(button.property("pending"))
        self.assertTrue(self.item("program_" + before).property("live"))
        self.confirm_scenes()
        self.assertTrue(button.property("live"))
        tabs = qml(self.item("roomTabs"))
        tabs.activated.emit(0)
        self.assertFalse(self.room.groupsTab)
        self.assertFalse(any(i.objectName() == "roomSceneCards" for i in self.visual_items(self.page)))
        tabs.activated.emit(1)
        self.window.grabWindow()
        self.assertTrue(self.item("program_" + media).property("live"))
        self.assertIn(
            room.property("document")["scenes"][self.item("roomSceneCards").property("currentIndex")]["name"],
            self.item("partStatus").property("text"),
        )
        stage.assert_called_once_with((2,), {2: "a"})
        qml(self.item("stopGroup")).click()
        self.assertFalse(self.item("program_" + media).isEnabled())
        self.confirm_scenes()
        self.assertFalse(groups.active)
        self.assertFalse(editor.routesLocked)

    def test_view_part_reveals_embedded_pinned_and_temporary_panels(self):
        self.show_wide_workspace()
        groups, editor, _ = self.spotlight()
        preferences = self.workspace.property("session").preferences
        for layout in ("embedded", "pinned", "temporary"):
            with self.subTest(layout=layout):
                self.room.setGroupsTab(False)
                if layout == "pinned":
                    qml(self.item("roomPin")).click()
                    self.open_section("library")
                elif layout == "temporary":
                    self.room.setPinned(False)
                order = preferences.panelOrder
                self.item("quick_scenes").forceActiveFocus(Qt.FocusReason.TabFocusReason)
                self.key(Qt.Key.Key_Return)
                self.window.grabWindow()
                self.assertFalse(self.room.groupsTab)
                scene = editor.property("sceneId")
                self.assertFalse(self.item("program_" + scene).isEnabled())
                self.assertFalse(self.item("enableProgram").isEnabled())
                self.assertTrue(self.item("preview_" + scene).property("streaming"))
                self.assertTrue(self.item("viewPart").hasActiveFocus())
                self.key(Qt.Key.Key_Return)
                if layout != "temporary" and self.window.property("popupBlocking"):
                    wait_for_signal(qml(self.window).popupBlockingChanged)
                self.window.grabWindow()
                self.item("roomEmbedded" if layout == "embedded" else "roomQuick")
                self.assertTrue(self.item("roomTabs").hasActiveFocus())
                self.assertEqual(self.item("roomTabs").property("currentIndex"), 1)
                current = editor.property("roomEditor").property("programId")
                self.assertTrue(self.item("program_" + current).property("live"))
                self.assertEqual(preferences.panelOrder, order)
                self.assertEqual(self.room.pinned, layout == "pinned")
        groups.stop()
        self.confirm_scenes()
        qml(self.item("quick_scenes")).click()
        self.window.grabWindow()
        self.assertTrue(self.item("program_" + scene).isEnabled())
        self.assertFalse(
            any(
                i.isVisible() and i.objectName() == "viewPart"
                for i in self.visual_items(self.window.contentItem())
            )
        )

    def test_part_membership_and_private_preview(self):
        service, groups, editor = self.start_video_room()
        attendees = [dict(device=d, name=d, connected=True) for d in "abcde"]
        service.snapshot_changed.emit(dict(attendees=attendees))
        members = list("abcd")
        with (
            patch.object(service, "prepare_group", return_value=True) as prepare,
            patch.object(editor, "preview_room", return_value=True) as preview,
        ):
            self.assertTrue(groups.save("", "Solo", members[:1]))
            (part,) = groups.property("items")
            key = part["key"]
            for invalid in ([], ["a", "a"], ["unknown"], [*members, "e"]):
                self.assertFalse(groups.save(key, "Invalid", invalid))
            self.assertEqual(groups.property("items"), [part])
            self.assertTrue(groups.save(key, "Quartet", members))
            prepare.assert_not_called()
            groups.prepare(key)
            prepare.assert_called_once_with(members)
            self.assertFalse(groups.save(key, "Replacement", ["e"]))
            slots = [dict(p, nextSlot=i) for i, p in enumerate(attendees[:4], 1)]
            service.snapshot_changed.emit(dict(attendees=attendees, next=slots))
            preview.assert_called_once_with((1, 2, 3, 4), video_slots=frozenset())
            self.assertFalse(groups.live)
            self.assertFalse(self.room.groupsTab)
            groups.stop()
            self.assertFalse(groups.active)

    def test_live_audio_adjustments_preserve_room_and_routes(self):
        service, _, _ = self.start_video_room()
        initial = self.room.property("config")
        qml(self.item("roomSettings")).click()
        dialog = require_type(self.page.findChild(QObject, "roomSettingsDialog"), QObject)
        self.assertFalse(require_type(dialog.findChild(QQuickItem, "roomHosting"), QQuickItem).isEnabled())
        self.assertFalse(self.item("roomParticipantOutput").isEnabled())
        self.assertTrue(self.item("roomHallInput").isEnabled())
        delay = self.item("roomHallDelay")
        gain = self.item("roomHallGain")
        self.assertTrue(delay.isEnabled() and gain.isEnabled())
        delay.setProperty("value", 230)
        gain.setProperty("currentIndex", qml(gain).indexOfValue("12"))
        with patch.object(service, "refresh_links") as refresh:
            qml(dialog).accept()
            refresh.assert_not_called()
        adjusted = initial | {"delay": 230, "level": "12"}
        self.assertEqual(self.room.property("config"), adjusted)
        self.assertTrue(self.room.live)
        commands = [c for c in self.transport.commands if c["action"] == "meeting"]
        self.assertEqual([c["operation"] for c in commands], ["audio"])
        self.assertEqual(commands[0]["audio"].delay_ms, 230)
        self.assertEqual(commands[0]["audio"].level, "12")
        self.room.configure(initial | {"port": initial["port"] + 1})
        self.assertEqual(self.room.property("config"), adjusted)
        self.room.configure(adjusted | {"feed": "none"})
        self.assertEqual(self.room.property("config"), adjusted)
        qml(self.item("roomSettings")).click()
        delay.setProperty("value", 340)
        qml(dialog).reject()
        qml(self.item("roomSettings")).click()
        self.assertEqual(delay.property("value"), 230)
        qml(dialog).reject()
        self.room.configure(adjusted | {"feed": "device", "input": "desk", "inputName": "Mixer"})
        self.assertEqual(self.transport.commands[-1]["audio"].device, "desk")
        service._update(output="reconnecting")
        self.room.configure(initial)
        self.assertEqual(self.room.property("config")["input"], "desk")

    def test_settings_and_invitations(self):
        original = self.room.property("config")
        qml(self.item("roomOpen")).click()
        dialog = require_type(self.page.findChild(QObject, "roomSettingsDialog"), QObject)
        self.assertTrue(self.item("roomHosting").property("checked"))
        qml(dialog).accept()
        self.assertEqual(self.room.property("config"), original | {"enabled": True})
        self.assertFalse(self.room.property("error"))
        self.assertTrue(self.room.property("info")["invitationUrl"])
        qml(self.item("roomInvites")).click()
        links = require_type(self.page.findChild(QObject, "roomLinks"), QObject)
        self.assertTrue(links.property("visible"))
        with patch("solin.features.room.presenter.copy_text", side_effect=[True, False]) as copy:
            link = self.item("roomCopyLink")
            label, width = link.property("text"), link.width()
            qml(link).click()
            copy.assert_called_once()
            confirmation = link.property("text")
            self.assertNotEqual(label, confirmation)
            qml(link).click()
            self.assertNotIn(link.property("text"), (label, confirmation))
            self.assertEqual(link.width(), width)
            qml(links).close()
            self.assertTrue(wait_until(qml(links).closed, lambda: not links.property("visible")))
            self.assertEqual(link.property("text"), label)

    def test_room_tool_is_available_before_hosting_is_configured(self):
        self.open_section("library")
        qml(self.item("quick_room")).click()
        self.item("roomQuick")
        qml(self.item("roomQuickStart")).click()
        self.assertTrue(self.item("roomHosting").property("checked"))
        self.assertFalse(self.room.active)
        self.assertFalse(self.room.enabled)

    def test_raised_hand_and_microphone_are_separate_actions(self):
        self.room.configure(self.room.property("config") | {"enabled": True})
        service = require_type(self.room.findChild(HostedMeetingService), HostedMeetingService)
        service._update(state=MeetingState.LIVE, output="live")
        person = dict(
            device="a",
            name="Ada",
            connected=True,
            canCall=True,
            live=False,
            hand=True,
            nextSlot=0,
            onStage=False,
        )
        service.snapshot_changed.emit(dict(attendees=[person], hands=[person]))
        # Lay out the new viewport before asking the virtualized lists for delegates.
        self.window.grabWindow()
        with (
            patch.object(service, "lower_hand") as lower,
            patch.object(service, "call_on") as unmute,
            patch.object(service, "done") as mute,
        ):
            qml(self.item("roomLowerHand")).click()
            lower.assert_called_once_with("a")
            unmute.assert_not_called()
            unavailable = person | {"canCall": False}
            service.snapshot_changed.emit(dict(attendees=[unavailable], hands=[unavailable]))
            self.assertFalse(self.item("roomMic").isEnabled())
            service.snapshot_changed.emit(dict(attendees=[person], hands=[person]))
            qml(self.item("roomMic")).click()
            unmute.assert_called_once_with("a")
            mute.assert_not_called()
            service.snapshot_changed.emit(dict(attendees=[unavailable | {"hand": False, "live": True}]))
            self.window.grabWindow()
            qml(self.item("roomMic")).click()
            mute.assert_called_once_with("a")
        service._update(state=MeetingState.IDLE)

    def test_schedule_local_date_round_trip(self):
        self.room.configure(self.room.property("config") | {"enabled": True})
        qml(self.item("roomAddMeeting")).click()
        day = self.item("roomScheduleDate")
        original = day.property("text")
        day.setProperty("text", "invalid")
        qml(self.item("roomScheduleSave")).click()
        self.assertFalse(self.room.property("info")["upcoming"])
        day.setProperty("text", original)
        qml(self.item("roomScheduleSave")).click()
        self.assertEqual(len(self.room.property("info")["upcoming"]), 1)

    def test_audio_only_and_late_microphone_decision(self):
        self.room.configure(self.room.property("config") | {"enabled": True, "quality": "audio"})
        service = require_type(self.room.findChild(HostedMeetingService), HostedMeetingService)
        service._update(state=MeetingState.LIVE, output="starting")
        self.item("roomAudioOnly")
        self.assertFalse(any(i.objectName() == "roomProgram" for i in self.visual_items(self.workspace)))
        request = MeetingOutputSettings("bridge", "http://127.0.0.1/", "test", audio_only=True)
        with (
            patch.object(microphone, "request", return_value=Qt.PermissionStatus.Undetermined) as permission,
            patch.object(self.room._engine, "start_meeting_output") as start,
        ):
            service.output_requested.emit(request)
            start.assert_not_called()
            service.output_stop_requested.emit()
            result = Mock()
            result.status.return_value = Qt.PermissionStatus.Granted
            permission.call_args.args[-1](result)
            start.assert_not_called()
            permission.return_value = Qt.PermissionStatus.Denied
            service.output_requested.emit(request)
            self.assertEqual(start.call_args.args[0].hall_feed_mode, "none")
            self.assertTrue(self.room.property("error"))
        service._update(state=MeetingState.IDLE)

    def test_one_participant_surface_follows_the_operator(self):
        self.room.configure(self.room.property("config") | {"enabled": True})
        service = require_type(self.room.findChild(HostedMeetingService), HostedMeetingService)
        service._update(state=MeetingState.LIVE, output="live")
        service.snapshot_changed.emit(
            dict(
                attendees=[
                    dict(
                        device="a",
                        name="Ada",
                        connected=True,
                        live=False,
                        hand=False,
                        canCall=True,
                        nextSlot=0,
                        onStage=False,
                    )
                ]
            )
        )
        self.item("roomEmbedded")
        self.assertEqual(self.item("roomProgram").property("sceneId"), self.room.property("programFeed"))
        qml(self.item("roomPin")).click()
        self.assertTrue(self.room.pinned)
        self.assertEqual(self.workspace.property("session").preferences.panelOrder[-1], "room")
        self.room.setGroupsTab(True)
        self.assertTrue(self.item("newGroup").isEnabled())
        self.open_section("library")
        self.item("roomQuick")
        self.open_section("room")
        self.item("roomEmbedded")
        self.assertEqual(self.item("roomTabs").property("currentIndex"), 1)
        self.assertFalse(
            any(i.isVisible() and i.objectName() == "roomQuick" for i in self.visual_items(self.workspace))
        )
        self.resize_window(self.window, QSize(760, 640))
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        switcher = self.item("roomSwitcher")
        rail = self.item("quick_room")
        self.assertFalse(self.expanded(rail))
        rail.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.expanded(rail))
        self.assertEqual(switcher.property("currentIndex"), 1)
        self.assertTrue(self.item("roomTabs").hasActiveFocus())
        self.item("roomEmbedded")
        self.assertEqual(self.item("roomTabs").property("currentIndex"), 1)
        service._update(state=MeetingState.IDLE)
