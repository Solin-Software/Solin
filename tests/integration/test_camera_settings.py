"""Camera discovery, submission and credential lifetimes with real worker delivery."""

import json
import unittest
from threading import Event, get_ident
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication

from solin.core.cameras import vault
from solin.core.cameras.identity import device_key
from solin.core.cameras.modes import automatic
from solin.core.tasks import Tasks
from solin.features.scenes.camera import CameraSettings
from solin.features.scenes.capture import CaptureModes
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal

MODE = dict(
    width=1280,
    height=720,
    fpsNumerator=30000,
    fpsDenominator=1001,
    pixelFormat="NV12",
    nativeFormat="opaque",
    mediaType="video/x-raw",
)
DEVICE = dict(id="dev", name="USB", modes=[MODE, MODE | {"nativeFormat": "other"}])
LOCAL = dict(id="", kind="local", name="Stage")
NETWORK = dict(
    id="",
    kind="rtsp",
    name="Entrance",
    uri="rtsp://[::1]:554/live",
    transport="udp",
    latency=0,
    removeLogin=False,
)
CAMERA: dict = {key: value for key, value in NETWORK.items() if key != "removeLogin"}
CAMERA.update(id="existing", mode={}, deviceId="", credentialRef="")
LOCAL_CAMERA: dict = CAMERA | dict(kind="local", deviceId="dev", uri="", mode=MODE)


class Keyring:
    def __init__(self):
        self.entries = {}
        self.writer = None

    def set_password(self, service, key, value):
        self.writer = get_ident()
        self.entries[service, key] = value

    def get_password(self, service, key):
        return self.entries.get((service, key))

    def delete_password(self, service, key):
        del self.entries[service, key]


class CameraSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.ring = Keyring()
        self.enterContext(patch.object(vault, "_backend", return_value=self.ring))
        self.discover = self.enterContext(
            patch("solin.features.scenes.camera.discover", return_value=[DEVICE])
        )
        self.owner = owned(self, QObject())
        self.tasks = Tasks(self.owner)
        self.addCleanup(self.tasks.shutdown)
        self.settings = CameraSettings("test", self.tasks, self.owner)
        self.addCleanup(self.settings.shutdown)
        self.capture = require_type(self.settings.property("capture"), CaptureModes)
        self.requests: list[dict] = []
        self.settings.saved.connect(self.requests.append)
        # Avoid permission prompts on macOS. Exercise native admission separately.
        self.enterContext(patch.object(self.settings, "_request_permission", self.settings._submit))
        self.begin()

    def begin(self, *cameras, key="", adding=True):
        catalog = dict(
            collections=[dict(id="show", name="Show")],
            collectionId="show",
            automatic=True,
            cameras=list(cameras),
        )
        self.assertTrue(self.settings.begin(catalog, "stage", key, adding))

    def test_automatic_modes_are_selected_once_per_scan_and_never_persisted(self):
        identifier = "USB:Camera-A"
        self.discover.return_value = [
            DEVICE | {"id": identifier},
            DEVICE | {"id": "other", "modes": []},
        ]
        workers = []

        def select(modes):
            workers.append(get_ident())
            return automatic(modes)

        self.assertEqual(self.settings.automatic_modes(), {})
        with patch("solin.features.scenes.camera.automatic", select):
            self.settings.watch(True)
            wait_for_signal(self.tasks.idle)
            self.settings.watch(False)
            key = device_key(identifier)
            selected = self.settings.automatic_modes()
            self.assertEqual(selected, {key: MODE})
            selected[key].clear()
            self.assertEqual(self.settings.automatic_modes(), {key: MODE})
            self.assertEqual(len(workers), 2)
            self.assertNotIn(get_ident(), workers)
            self.settings.save(LOCAL, "", "")
            self.assertEqual(self.requests[-1]["camera"]["mode"], {})
            self.settings.completed(True)
            self.settings.invalidate()
            self.assertEqual(self.settings.automatic_modes(), {})
            self.assertFalse(self.tasks.running)
            self.discover.side_effect = RuntimeError
            self.settings.watch(True)
            wait_for_signal(self.tasks.idle)
            self.assertEqual(self.settings.automatic_modes(), {})

    def test_local_alias_never_replaces_device_name_or_registered_settings(self):
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        self.settings.save(LOCAL, "", "")
        (first,) = self.requests
        self.assertEqual(first["name"], "Stage")
        self.assertEqual(first["camera"]["name"], DEVICE["name"])
        self.settings.completed(True)

        registered = first["camera"] | {"name": "Main", "mode": MODE}
        self.begin(registered)
        self.settings.save(LOCAL | {"name": "Inset"}, "", "")
        self.assertEqual(self.requests[-1]["name"], "Inset")
        self.assertEqual(self.requests[-1]["camera"], registered)
        self.settings.completed(True)

        self.begin(registered, key=registered["id"], adding=False)
        self.settings.save(LOCAL | {"id": registered["id"], "name": "Wide"}, "", "")
        self.assertEqual(self.requests[-1]["camera"], registered | {"name": "Wide"})

    def test_long_device_name_leaves_room_for_a_scene_suffix(self):
        label = "A" * 115 + "📷" + " Wide"
        self.discover.return_value = [DEVICE | {"name": label}]
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        original = self.settings.suggestName(label)
        self.settings.begin(dict(cameras=[], collectionId="show", layerNames=[original]), "stage", "", True)
        self.settings.save(LOCAL | {"name": original}, "", "")
        self.assertFalse(self.requests)
        suggestion = self.settings.suggestName(label)
        self.assertTrue(suggestion.endswith(" (2)"))
        self.assertLessEqual(len(suggestion.encode("utf-16-le")), 240)
        self.settings.save(LOCAL | {"name": suggestion}, "", "")
        (args,) = self.requests
        self.assertEqual(args["name"], suggestion)
        self.assertEqual(args["camera"]["name"], original)

    def test_invalid_device_label_does_not_block_a_typed_name(self):
        self.discover.return_value = [DEVICE | {"name": "USB\x1fcamera"}]
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        self.settings.save(LOCAL, "", "")
        (args,) = self.requests
        self.assertEqual(args["camera"]["name"], LOCAL["name"])

    def test_exact_mode_survives_reorder_but_cannot_be_saved_after_removal(self):
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        self.capture.choose(1)
        self.discover.return_value = [DEVICE | {"modes": list(reversed(DEVICE["modes"]))}]
        self.settings.invalidate()
        wait_for_signal(self.tasks.idle)
        self.settings.save(LOCAL, "", "")
        (request,) = self.requests
        self.assertEqual(request["camera"]["mode"], MODE)
        self.assertEqual(request["camera"]["deviceId"], "dev")
        self.settings.completed(False)
        self.discover.return_value = [DEVICE | {"modes": []}]
        self.settings.invalidate()
        wait_for_signal(self.tasks.idle)
        self.settings.save(LOCAL, "", "")
        self.assertEqual(len(self.requests), 1)
        self.capture.choose(0)
        self.settings.save(LOCAL, "", "")
        self.assertEqual(self.requests[-1]["camera"]["mode"], {})

    def test_custom_size_and_rate_revalidate_on_reopen_without_changing_automatic(self):
        self.discover.return_value = [DEVICE | dict(customSize=True)]
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        available = self.settings.automatic_modes()
        capture = self.capture
        mode = MODE | dict(width=960, height=640)
        fmt = {key: value for key, value in mode.items() if not key.startswith("fps")}
        custom = DEVICE | dict(modes=[mode], rateRanges=[fmt | dict(shortest=[1, 30], longest=[1, 15])])
        with patch("solin.features.scenes.capture.discover", return_value=[custom]) as probe:
            capture.setSize(960, 640)
            self.assertTrue(capture.checking)
            self.settings.save(LOCAL, "", "")
            self.assertFalse(self.requests)
            wait_for_signal(self.tasks.idle)
            self.assertEqual(probe.call_args.kwargs["size"], ("dev", 960, 640))
            self.assertEqual(capture.selected, mode)
            for invalid in ("15/0", "0/00", "14.999", "31", "-20", "1e1"):
                capture.setRate(invalid)
                self.assertEqual(capture.error, "rate")
                self.assertEqual(capture.selected, mode)
            capture.setRate("22,5")
            self.settings.save(LOCAL, "", "")
            saved = self.requests[-1]["camera"]
            self.assertEqual(saved["mode"], mode | dict(fpsNumerator=45, fpsDenominator=2))
            self.assertEqual(self.settings.automatic_modes(), available)
            self.settings.completed(True)
            self.settings.watch(False)
            self.begin(saved, key=saved["id"], adding=False)
            self.settings.watch(True)
            wait_for_signal(self.tasks.idle)
            self.assertGreater(capture.property("index"), 0)
            self.assertEqual(capture.selected, saved["mode"])
            probe.return_value = [DEVICE | dict(modes=[mode])]
            self.settings.invalidate()
            wait_for_signal(self.tasks.idle)
            self.assertEqual(capture.property("index"), -1)
            self.settings.save(LOCAL | dict(id=saved["id"]), "", "")
            self.assertEqual(len(self.requests), 1)

    def test_switching_devices_cancels_an_inflight_size_query(self):
        started = Event()
        stopped = Event()

        def probe(*, size, cancel):
            started.set()
            if cancel.wait(5):
                stopped.set()
            return [DEVICE | dict(modes=[MODE | dict(width=960, height=640)])]

        self.discover.return_value = [DEVICE | dict(customSize=True), DEVICE | dict(id="second")]
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        with patch("solin.features.scenes.capture.discover", side_effect=probe):
            self.capture.setSize(960, 640)
            self.assertTrue(started.wait(5))
            self.settings.chooseDevice(1)
            wait_for_signal(self.tasks.idle)
        self.assertTrue(stopped.is_set())
        self.assertFalse(self.capture.checking)
        self.assertEqual(self.capture.property("index"), 0)
        self.assertFalse(self.capture.customSize)

    def test_discovery_cancellation_failure_and_cache(self):
        started = Event()
        stopped = Event()

        def scan(*, cancel):
            started.set()
            if cancel.wait(5):
                stopped.set()
            return [DEVICE]

        self.discover.side_effect = scan
        self.settings.watch(True)
        self.assertTrue(started.wait(5))
        self.settings.watch(False)
        wait_for_signal(self.tasks.idle)
        self.assertTrue(stopped.is_set())
        self.assertFalse(self.settings.devices)
        self.discover.side_effect = TimeoutError
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        self.assertTrue(self.settings.failed)
        self.discover.side_effect = None
        self.settings.invalidate()
        wait_for_signal(self.tasks.idle)
        self.assertTrue(self.settings.devices)
        self.settings.watch(False)
        self.settings.watch(True)
        self.assertFalse(self.tasks.running)

    def test_pasted_login_stays_out_of_document_and_rolls_back_on_failure(self):
        draft = NETWORK | {"uri": "rtsp://op%2Fer:s%40cr%3At@[::1]:554/live"}
        self.settings.save(draft, "", "")
        self.settings.save(draft, "", "")
        wait_for_signal(self.settings.saved)
        (args,) = self.requests
        camera = args["camera"]
        self.assertEqual(
            args, dict(camera=camera, adding=True, name="Entrance", sceneId="stage", collectionId="show")
        )
        self.assertEqual(camera, CAMERA | {"id": camera["id"], "credentialRef": camera["credentialRef"]})
        self.assertNotIn("s@cr:t", json.dumps(args))
        ref = camera["credentialRef"]
        self.assertNotEqual(self.ring.writer, get_ident())
        self.assertEqual(vault.resolve("test", ref), ("op/er", "s@cr:t"))
        self.assertIsNone(vault.resolve("other", ref))
        self.settings.completed(False)
        self.settings.shutdown()
        self.assertIsNone(vault.resolve("test", ref))

    def test_failed_replacement_retains_previous_login_and_retry_retires_it(self):
        old = uuid4().hex
        self.assertTrue(vault.store("test", old, "old", "login"))
        self.begin(CAMERA | {"credentialRef": old}, key="existing", adding=False)
        draft = NETWORK | {"id": "existing"}
        self.settings.save(draft, "", "")
        self.assertEqual(self.requests[-1]["camera"]["credentialRef"], old)
        self.settings.completed(False)
        self.settings.save(draft | {"uri": "rtsp://other/live"}, "", "")
        self.assertEqual(len(self.requests), 1)
        for success in (False, True):
            self.settings.save(draft, "new", "ñ")
            wait_for_signal(self.settings.saved)
            self.assertEqual(vault.resolve("test", old), ("old", "login"))
            self.settings.completed(success)
        self.settings.shutdown()
        self.assertIsNone(vault.resolve("test", old))
        self.assertEqual(len(self.ring.entries), 1)
        self.assertEqual(vault.resolve("test", self.requests[-1]["camera"]["credentialRef"]), ("new", "ñ"))

    def test_reuse_ignores_edits_and_removing_login_preserves_other_owners(self):
        ref = uuid4().hex
        self.assertTrue(vault.store("test", ref, "user", "secret"))
        existing = CAMERA | {"credentialRef": ref}
        self.begin(existing)
        draft = NETWORK | {"id": "existing", "name": "Edited", "removeLogin": True}
        self.settings.save(draft, "ignored", "ignored")
        self.assertEqual(self.requests[-1]["name"], "Edited")
        self.assertEqual(self.requests[-1]["camera"], existing)
        self.settings.completed(True)
        self.begin(existing, existing | {"id": "other"}, key="existing", adding=False)
        self.settings.save(draft, "", "")
        self.assertFalse(self.requests[-1]["camera"]["credentialRef"])
        self.settings.completed(True)
        self.settings.shutdown()
        self.assertEqual(vault.resolve("test", ref), ("user", "secret"))

    def test_invalid_addresses_never_reach_storage(self):
        for uri in (
            "http://camera",
            "rtsp://camera:0/",
            "rtsp://camera:70000/",
            "rtsp://host/a\n",
            "rtsp://host/?API-Key=secret",
            "rtsp://host/user=admin_password=secret",
            "rtsp://host/?%70assword=secret",
            "rtsp://[broken",
        ):
            with self.subTest(uri=uri):
                self.settings.save(NETWORK | {"uri": uri}, "user", "secret")
                self.assertTrue(self.settings.error)
        self.assertFalse(self.requests)
        self.assertFalse(self.ring.entries)

    def test_keyring_errors_are_redacted_and_fail_closed(self):
        with patch.object(vault, "_backend", side_effect=RuntimeError("private")):
            self.settings.save(NETWORK, "user", "private")
            wait_for_signal(self.settings.stateChanged)
            self.assertFalse(self.settings.saving)
            self.assertFalse(self.requests)
            self.assertNotIn("private", str(self.settings.error))
            self.assertIsNone(vault.resolve("test", uuid4().hex))
            self.settings.shutdown()

    def test_unrelated_commit_during_login_prompt_prevents_stale_submission(self):
        self.settings.save(NETWORK, "operator", "temporary")
        self.settings.abandon()
        wait_for_signal(self.settings.stateChanged)
        self.settings.shutdown()
        self.assertFalse(self.requests)
        self.assertFalse(self.ring.entries)

    def test_failed_inventory_preserves_local_capture_through_ptz_login(self):
        self.begin(LOCAL_CAMERA, key=LOCAL_CAMERA["id"], adding=False)
        self.discover.side_effect = TimeoutError
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        binding = dict(protocol="onvif", endpoint="https://cam.invalid/ptz", profileToken="main")
        draft = LOCAL | dict(id=LOCAL_CAMERA["id"], ptz=binding, ptzUsername="operator", ptzPassword="pw")
        self.settings.save(draft, "", "")
        self.assertTrue(self.settings.saving)
        wait_for_signal(self.settings.saved)
        (request,) = self.requests
        ref = request["camera"]["ptz"]["credentialRef"]
        self.assertEqual(vault.resolve("test", ref), ("operator", "pw"))
        expected = LOCAL_CAMERA | dict(name="Stage", ptz=binding | {"credentialRef": ref})
        self.assertEqual(request["camera"], expected)
        self.settings.completed(False)

    def test_missing_device_rejects_new_capture_and_changes_to_saved_capture(self):
        self.discover.return_value = [DEVICE, DEVICE | dict(id="other")]
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        for change in ("mode", "device", "new"):
            with self.subTest(change=change):
                if change == "new":
                    self.begin()
                    draft = LOCAL
                else:
                    self.begin(LOCAL_CAMERA, key=LOCAL_CAMERA["id"], adding=False)
                    draft = LOCAL | dict(id=LOCAL_CAMERA["id"])
                    if change == "mode":
                        self.capture.choose(0)
                    else:
                        self.settings.chooseDevice(1)
                self.discover.side_effect = TimeoutError
                self.settings.invalidate()
                wait_for_signal(self.tasks.idle)
                self.settings.save(draft, "", "")
                self.assertFalse(self.requests)
                self.assertTrue(self.settings.error)
                self.discover.side_effect = None
                self.settings.invalidate()
                wait_for_signal(self.tasks.idle)

    def test_disconnect_during_login_rejects_changed_capture_and_rolls_back(self):
        self.begin(LOCAL_CAMERA, key=LOCAL_CAMERA["id"], adding=False)
        self.settings.watch(True)
        wait_for_signal(self.tasks.idle)
        self.capture.choose(0)
        binding = dict(protocol="onvif", endpoint="https://cam.invalid/ptz", profileToken="main")
        draft = LOCAL | dict(id=LOCAL_CAMERA["id"], ptz=binding, ptzUsername="operator", ptzPassword="pw")
        release = Event()
        write = self.ring.set_password

        def blocked(*args):
            if release.wait(5):
                write(*args)

        with patch.object(self.ring, "set_password", blocked):
            self.settings.save(draft, "", "")
            self.assertTrue(self.settings.saving)
            self.discover.return_value = []
            self.settings.invalidate()
            wait_for_signal(self.tasks.idle)
            release.set()
            wait_for_signal(self.settings.stateChanged)
        self.settings.shutdown()
        self.assertFalse(self.requests)
        self.assertFalse(self.ring.entries)

    def test_disconnected_camera_can_be_reused_without_reconfiguring(self):
        offline = CAMERA | {"kind": "local", "deviceId": "gone", "uri": "", "mode": MODE}
        self.begin(offline, key=offline["id"])
        self.settings.save(LOCAL | {"id": offline["id"]}, "", "")
        self.assertEqual(self.requests[-1]["camera"], offline)
        self.discover.assert_not_called()

    def test_close_during_keyring_write_discards_unsubmitted_login(self):
        entered, release = Event(), Event()
        write = self.ring.set_password

        def blocked(*args):
            entered.set()
            if release.wait(5):
                write(*args)

        with patch.object(self.ring, "set_password", blocked):
            self.settings.save(NETWORK, "user", "secret")
            self.assertTrue(entered.wait(5))
            self.settings.close()
            release.set()
            self.settings.shutdown()
        self.assertFalse(self.requests)
        self.assertFalse(self.ring.entries)

    def test_independent_onvif_login_preservation_and_rotation(self):
        binding = dict(protocol="onvif", endpoint="https://cam/ptz", profileToken="")
        draft = NETWORK | dict(ptz=binding, ptzUsername="control", ptzPassword="separate")
        self.settings.save(draft, "stream", "view")
        wait_for_signal(self.settings.saved)
        camera = self.requests[-1]["camera"]
        stream = camera["credentialRef"]
        control = camera["ptz"]["credentialRef"]
        self.assertEqual(vault.resolve("test", stream), ("stream", "view"))
        self.assertEqual(vault.resolve("test", control), ("control", "separate"))
        self.assertNotIn("separate", json.dumps(self.requests))
        self.settings.completed(True)
        preset = dict(id="home", name="Home", remoteToken="1", position=None)
        camera["presets"] = [preset]
        self.begin(camera, key=camera["id"], adding=False)
        edit = NETWORK | dict(id=camera["id"], name="Rename")
        self.settings.save(edit, "", "")
        self.assertEqual(self.requests[-1]["camera"], camera | {"name": "Rename"})
        self.settings.completed(False)
        changed = edit | {"ptz": binding | {"endpoint": "https://other/ptz"}}
        self.settings.save(changed, "", "")
        self.assertEqual(self.settings.error, "login")
        self.settings.save(changed | {"ptzClearCredentials": True}, "", "")
        self.assertFalse(self.requests[-1]["camera"]["ptz"]["credentialRef"])
        self.settings.completed(True)
        self.settings.shutdown()
        self.assertIsNone(vault.resolve("test", control))
        self.assertIsNotNone(vault.resolve("test", stream))

    def test_explicit_stream_reuse_keeps_shared_reference_alive_after_stream_change(self):
        binding = dict(protocol="onvif", endpoint="https://cam/ptz", profileToken="profile")
        draft = NETWORK | dict(ptz=binding, ptzUseStreamCredentials=True)
        self.settings.save(draft, "", "")
        self.assertEqual(self.settings.error, "login")
        self.settings.save(draft, "shared", "secret")
        wait_for_signal(self.settings.saved)
        camera = self.requests[-1]["camera"]
        shared = camera["credentialRef"]
        self.assertEqual(camera["ptz"]["credentialRef"], shared)
        self.settings.completed(True)
        self.begin(camera, key=camera["id"], adding=False)
        self.settings.save(NETWORK | dict(id=camera["id"], ptz=binding), "new", "stream")
        wait_for_signal(self.settings.saved)
        updated = self.requests[-1]["camera"]
        self.assertNotEqual(updated["credentialRef"], shared)
        self.assertEqual(updated["ptz"]["credentialRef"], shared)
        self.settings.completed(True)
        self.settings.shutdown()
        self.assertEqual(vault.resolve("test", shared), ("shared", "secret"))

    def test_partial_vault_failure_rolls_back_both_login_writes(self):
        write = self.ring.set_password

        def fail_second(*args):
            write(*args)
            if len(self.ring.entries) == 2:
                raise RuntimeError("private")

        binding = dict(protocol="onvif", endpoint="https://cam/ptz", profileToken="")
        with patch.object(self.ring, "set_password", fail_second):
            self.settings.save(
                NETWORK | dict(ptz=binding, ptzUsername="ptz", ptzPassword="pw"), "stream", "pw"
            )
            wait_for_signal(self.settings.stateChanged)
            self.settings.shutdown()
        self.assertEqual(self.settings.error, "vault")
        self.assertFalse(self.requests)
        self.assertFalse(self.ring.entries)

    def test_existing_ptz_presets_prevent_disabling_or_switching_protocol(self):
        binding = dict(protocol="onvif", endpoint="https://cam/ptz", profileToken="", credentialRef="")
        preset = dict(id="home", name="Home", remoteToken="1", position=None)
        camera: dict = CAMERA | dict(ptz=binding, presets=[preset])
        self.begin(camera, key=camera["id"], adding=False)
        draft = NETWORK | {"id": camera["id"]}
        for target in ({}, dict(protocol="visca_ip", host="cam", port=52381, transport="tcp")):
            self.settings.save(draft | {"ptz": target}, "new", "login")
            self.assertEqual(self.settings.error, "presets_in_use")
        self.assertFalse(self.ring.entries)
        self.assertFalse(self.requests)

    def test_invalid_onvif_decisions_never_reach_vault_or_storage(self):
        binding = dict(protocol="onvif", endpoint="https://cam/ptz", profileToken="")
        for change in (
            dict(ptz=binding | {"credentialRef": "a" * 32}),
            dict(ptz=binding | {"endpoint": "https://user:private@cam"}),
            dict(ptzUseStreamCredentials=True, ptzClearCredentials=True),
            dict(ptzUsername="operator", ptzPassword="pw", ptzUseStreamCredentials=True),
            dict(ptzPassword="pw"),
            dict(ptzUsername="operator"),
            dict(ptzClearCredentials=1),
        ):
            with self.subTest(change=change):
                self.settings.save(NETWORK | {"ptz": binding} | change, "user", "stream")
                self.assertEqual(self.settings.error, "invalid")
        self.assertFalse(self.requests)
        self.assertFalse(self.ring.entries)

    def test_two_login_replacement_is_atomic_with_storage_and_preserves_shared_owners(self):
        stream, control = uuid4().hex, uuid4().hex
        for ref in (stream, control):
            self.assertTrue(vault.store("test", ref, "previous", "private"))
        binding = dict(protocol="onvif", endpoint="https://cam/ptz", profileToken="", credentialRef=control)
        camera: dict = CAMERA | dict(ptz=binding, credentialRef=stream)
        other = CAMERA | dict(id="other", ptz=binding)
        self.begin(camera, other, key=camera["id"], adding=False)
        draft = NETWORK | dict(id=camera["id"], ptz=binding, ptzUsername="new", ptzPassword="control")
        for success in (False, True):
            self.settings.save(draft, "new", "stream")
            wait_for_signal(self.settings.saved)
            self.assertEqual(vault.resolve("test", stream), ("previous", "private"))
            self.settings.completed(success)
        self.settings.shutdown()
        first, second = (args["camera"] for args in self.requests)
        self.assertIsNone(vault.resolve("test", first["credentialRef"]))
        self.assertIsNone(vault.resolve("test", first["ptz"]["credentialRef"]))
        self.assertIsNone(vault.resolve("test", stream))
        self.assertEqual(vault.resolve("test", control), ("previous", "private"))
        self.assertEqual(vault.resolve("test", second["credentialRef"]), ("new", "stream"))
        self.assertEqual(vault.resolve("test", second["ptz"]["credentialRef"]), ("new", "control"))
