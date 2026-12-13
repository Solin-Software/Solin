from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from io import BytesIO
import json
from pathlib import Path
import re
import struct
import time
from urllib.parse import quote, urlencode, urlsplit
from uuid import UUID

from PIL import Image
import pytest

from solin.core.remote_control.server import _CSP
from solin.core.remote_control.web_assets import WEB_ASSET_CONTENT_TYPES, RemoteControlWebAssets


playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

MEDIA_PATH = "/remote/K7M4/media/"
MEDIA_URL = f"http://127.0.0.1:8877{MEDIA_PATH}"
API_URL = f"{MEDIA_URL}api/"
BOOTSTRAP_URL = f"{API_URL}bootstrap"
SCENE_COMMANDS_URL = f"{API_URL}scenes/commands"
EVENTS_URL = f"ws://127.0.0.1:8877{MEDIA_PATH}api/ws"
PREVIEWS_URL = f"ws://127.0.0.1:8877{MEDIA_PATH}api/scenes/previews"
REMOTE_ROOT = Path(__file__).resolve().parents[2] / "src/solin/resources/remote_control"
CONTEXT = "46fecd40-f70d-476e-980d-8d05f24ab00e"
NEXT_CONTEXT = "a7d543ee-2ed3-4132-89ab-b9871baea5d4"


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except playwright.Error as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Run playwright install chromium for remote-control browser tests")
            raise
        with browser:
            yield browser


@pytest.fixture
def open_media(browser):
    contexts = []

    def open_media(scenes, *, width=1280, height=820, has_touch=False, preview_limits=None):
        context = browser.new_context(
            viewport={"width": width, "height": height},
            has_touch=has_touch,
            reduced_motion="reduce",
            service_workers="block",
        )
        contexts.append(context)
        page = context.new_page()
        page.set_default_timeout(4_000)
        host = MediaHost(page, scenes, preview_limits)
        page.goto(MEDIA_URL)
        expect(page.locator("#connection-chip")).to_have_attribute("data-state", "online")
        return page, host

    yield open_media
    for context in contexts:
        context.close()


class MediaHost:
    def __init__(self, page, scenes, preview_limits):
        self.scenes = scenes
        self.profile = {"locale": "en", "theme": "dark", "name": "Studio"}
        self.playback = {"playbackRevision": 1, "state": "idle", "capabilities": {}}
        self.catalog = {"catalogRevision": 1, "collections": []}
        self.sequence = 0
        self.csrf = "test-csrf"
        self.bootstraps = 0
        self.commands = []
        self.reply = lambda command: {"commandId": command["commandId"], "ok": True}
        self.preview_sockets = []
        self.errors = []
        self.assets = RemoteControlWebAssets(
            REMOTE_ROOT / "media",
            shared_root=REMOTE_ROOT / "shared",
            installation_id="scenes-web-test",
            url_prefix=MEDIA_PATH.removesuffix("/"),
        )
        self.index_html = self.assets.render_index_html()
        if preview_limits is not None:
            batch_size, scene_limit = preview_limits
            self.index_html = re.sub(
                rb'data-preview-batch-size="\d+"', f'data-preview-batch-size="{batch_size}"'.encode(), self.index_html,
            )
            self.index_html = re.sub(
                rb'data-preview-scene-limit="\d+"', f'data-preview-scene-limit="{scene_limit}"'.encode(), self.index_html,
            )

        page.on("pageerror", lambda error: self.errors.append(error))
        page.route(f"{MEDIA_URL}**", self.route_http)
        page.route_web_socket(EVENTS_URL, self.route_events)
        page.route_web_socket(PREVIEWS_URL, lambda socket: self.preview_sockets.append(socket))
        page.add_init_script(
            """((previewUrl) => {
                window.previewMessages = [];
                window.previewCloses = 0;
                window.cspViolations = [];
                document.addEventListener("securitypolicyviolation", event => {
                    window.cspViolations.push(event.violatedDirective);
                });
                const send = WebSocket.prototype.send;
                const close = WebSocket.prototype.close;
                WebSocket.prototype.send = function(data) {
                    if (this.url === previewUrl) {
                        window.previewMessages.push(JSON.parse(data));
                    }
                    return send.call(this, data);
                };
                WebSocket.prototype.close = function(...args) {
                    if (this.url === previewUrl) window.previewCloses++;
                    return close.apply(this, args);
                };
                const create = window.createImageBitmap;
                window.createImageBitmap = async (...args) => {
                    const bitmap = await create(...args);
                    if (window.holdPreview) await new Promise(resolve => { window.releasePreview = resolve; });
                    return bitmap;
                };
            })(""" + json.dumps(PREVIEWS_URL) + ");"
        )

    def session(self):
        result = {"profile": self.profile, "catalog": self.catalog, "playback": self.playback}
        if self.scenes is not None:
            result["scenes"] = self.scenes
        return result

    def route_http(self, route):
        path = urlsplit(route.request.url).path.removeprefix(MEDIA_PATH)
        if not path:
            route.fulfill(
                body=self.index_html,
                content_type="text/html",
                headers={"Content-Security-Policy": _CSP},
            )
        elif path == "api/localization":
            route.fulfill(json=self.profile)
        elif path == "api/bootstrap":
            self.bootstraps += 1
            route.fulfill(json={
                **self.session(),
                "serverInstanceId": "media-host",
                "eventSequence": self.sequence,
                "csrfToken": self.csrf,
                "catalogRevision": self.catalog["catalogRevision"],
            })
        elif path == "api/catalog":
            route.fulfill(json=self.catalog)
        elif path == "api/scenes/commands" and route.request.method == "POST":
            command = route.request.post_data_json
            self.commands.append((route.request.headers.get("x-csrf-token"), command))
            result = self.reply(command)
            if result is None:
                route.fulfill(status=403, body="Invalid session or CSRF token")
            else:
                route.fulfill(json=result)
        elif asset := self.assets.resolve_versioned(path):
            route.fulfill(path=asset, content_type=WEB_ASSET_CONTENT_TYPES[asset.suffix])
        else:
            route.fulfill(status=404)

    def route_events(self, socket):
        self.events = socket
        self.send("session.snapshot", self.session())

    def send(self, kind, payload):
        self.sequence += 1
        self.events.send(json.dumps({
            "serverInstanceId": "media-host", "sequence": self.sequence,
            "type": kind, "payload": payload,
        }))

    def update(self, **patch):
        self.scenes = {**self.scenes, "revision": self.scenes["revision"] + 1, **patch}
        self.send("scenes.snapshot", self.scenes)


def scene_snapshot(*, preview=False, count=2, camera_enabled=True):
    return {
        "contextId": CONTEXT,
        "revision": 3,
        "engineStatus": "ready",
        "previewEnabled": preview,
        "scenes": [{"id": f"scene-{index}", "name": f"Scene {index}"} for index in range(count)],
        "outputs": {
            "projection": {"canSelect": True, "desiredSceneId": "scene-0", "appliedSceneId": "scene-0"},
            "virtualCamera": {
                "canSelect": camera_enabled, "desiredSceneId": "scene-0", "appliedSceneId": None,
                "enabled": camera_enabled, "health": "ready" if camera_enabled else "stopped",
                "canToggle": True,
            },
        },
        "recording": {
            "supported": True, "status": "idle", "canStart": camera_enabled, "canStop": False,
            "startedAtEpochMs": None, "elapsedMs": None, "errorCode": None,
        },
    }


def command_from(response):
    request = response.value.request
    command = request.post_data_json
    assert UUID(command["commandId"]).version == 4
    return command


def test_profile_snapshot_updates_the_installed_app_metadata(open_media):
    page, host = open_media(None)
    name = "Salão · Mídia"
    host.send("profile.snapshot", {**host.profile, "locale": "pt-BR", "messages": {"app.title": name}})

    expect(page).to_have_title(name)
    expect(page.locator("html")).to_have_attribute("lang", "pt-BR")
    for meta_name in ("application-name", "apple-mobile-web-app-title"):
        expect(page.locator(f'meta[name="{meta_name}"]')).to_have_attribute("content", name)


def test_media_requests_thumbnails_under_the_active_profile(open_media):
    page, host = open_media(None)
    clip = {"kind": "media", "mediaKind": "image", "id": "Clip #3", "thumbnailId": "item&4"}
    meeting = {
        "kind": "meeting",
        "id": "Sessão/1",
        "title": "Public meeting",
        "thumbnailId": "cover?2",
        "nodes": [clip],
    }
    collection_path = f"meeting/{quote(meeting['id'], safe='')}"
    cover_query = urlencode({"v": meeting["thumbnailId"]})
    item_query = urlencode({"v": clip["thumbnailId"]})
    cover_url = f"{API_URL}collection-thumbnails/{collection_path}?{cover_query}"
    item_url = f"{API_URL}thumbnails/{collection_path}/{quote(clip['id'], safe='')}?{item_query}"
    image_path = REMOTE_ROOT / "media" / "icons" / "icon-192.png"

    def serve_image(route):
        route.fulfill(path=image_path, content_type="image/png")

    page.route(cover_url, serve_image)
    page.route(item_url, serve_image)
    with page.expect_response(cover_url) as cover:
        host.send("catalog.snapshot", {"catalogRevision": 2, "collections": [meeting]})
    assert cover.value.ok and cover.value.request.resource_type == "image"

    with page.expect_response(item_url) as item:
        page.get_by_role("button", name=meeting["title"]).click()
    assert item.value.ok and item.value.request.resource_type == "image"
    assert not host.errors


@pytest.mark.parametrize(
    ("width", "height", "touch"), [(1440, 900, False), (360, 740, True)], ids=["desktop", "mobile"],
)
def test_scenes_navigation_theme_and_independent_outputs(open_media, width, height, touch):
    page, host = open_media(scene_snapshot(), width=width, height=height, has_touch=touch)
    meetings = page.get_by_role("tab", name="Meetings")
    playlists = page.get_by_role("tab", name="Playlists")
    scenes = page.get_by_role("tab", name="Scenes")
    if touch:
        scenes.tap()
    else:
        meetings.focus()
        page.keyboard.press("ArrowRight")
        expect(playlists).to_be_focused()
        page.keyboard.press("End")
        expect(scenes).to_be_focused()

    panel = page.get_by_role("tabpanel", name="Scenes")
    expect(panel).to_be_visible()
    expect(page.locator("#library-panel")).to_be_hidden()
    assert page.locator(".tab-list").evaluate("node => node.scrollWidth <= node.clientWidth")
    assert panel.evaluate("node => node.scrollWidth <= node.clientWidth")

    expect(page.locator("#scenes-count")).to_have_text("2")
    outputs_menu = page.locator("#scenes-outputs summary")
    single_output = page.get_by_role("radio", name="Virtual camera", exact=True)
    both_outputs = page.get_by_role("radio", name="Virtual camera and projection")
    projection = page.get_by_role("button", name=r"Projection · Scene 1")
    camera = page.get_by_role("button", name=r"Virtual camera · Scene 1")
    expect(projection).to_be_hidden()
    expect(camera).to_be_visible()
    outputs_menu.click()
    expect(single_output).to_be_checked()
    both_outputs.click()
    expect(outputs_menu).to_be_focused()
    expect(projection).to_be_visible()
    assert not host.commands

    playlists.click()
    expect(panel).to_be_hidden()
    expect(page.get_by_role("tabpanel", name="Playlists")).to_be_visible()
    scenes.click()
    expect(projection).to_be_visible()
    outputs_menu.click()
    expect(both_outputs).to_be_checked()
    single_output.click()
    expect(projection).to_be_hidden()

    with page.expect_response(SCENE_COMMANDS_URL) as response:
        camera.click(position={"x": 20, "y": 24})
    command = command_from(response)
    assert command == {
        "commandId": command["commandId"], "contextId": CONTEXT, "revision": 3,
        "type": "select_scene", "sceneId": "scene-1", "output": "virtual_camera",
    }
    assert host.commands == [("test-csrf", command)]
    previous_bounds = camera.bounding_box()
    outputs = deepcopy(host.scenes["outputs"])
    outputs["virtualCamera"].update(appliedSceneId="scene-0", desiredSceneId="scene-1")
    host.update(outputs=outputs)
    expect(page.get_by_role("button", name="Virtual camera · Scene 0", pressed=True)).to_be_visible()
    expect(camera).to_have_accessible_description("Switching")
    expect(camera).to_have_attribute("aria-pressed", "false")
    assert camera.bounding_box() == previous_bounds
    outputs = deepcopy(outputs)
    outputs["virtualCamera"]["appliedSceneId"] = "scene-1"
    host.update(outputs=outputs)
    expect(page.get_by_role("button", name="Virtual camera · Scene 1", pressed=True)).to_be_visible()
    expect(camera).to_have_accessible_description("")

    dark = page.locator(".scene-card").first.evaluate("node => getComputedStyle(node).color")
    host.profile = {**host.profile, "theme": "light"}
    host.send("profile.snapshot", host.profile)
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.wait_for_function(
        "dark => getComputedStyle(document.querySelector('.scene-card')).color !== dark", arg=dark,
    )

    outputs_menu.click()
    both_outputs.click()
    with page.expect_response(SCENE_COMMANDS_URL) as response:
        projection.click()
    command = command_from(response)
    assert command["output"] == "projection" and command["revision"] == 5
    page.reload()
    expect(page.locator("#connection-chip")).to_have_attribute("data-state", "online")
    scenes.click()
    expect(projection).to_be_hidden()
    outputs_menu.click()
    expect(single_output).to_be_checked()
    host.update(scenes=[{"id": "scene-1", "name": "Scene 1"}])
    expect(page.locator("#scenes-count")).to_have_text("1")
    assert not host.preview_sockets
    assert not host.errors


def test_scene_camera_control_remains_the_same_across_output_modes(open_media):
    page, host = open_media(scene_snapshot())
    page.get_by_role("tab", name="Scenes").click()
    camera = page.get_by_role("button", name="Virtual camera · Scene 1").element_handle()
    assert camera.is_visible()

    page.get_by_text("Outputs", exact=True).first.click()
    page.get_by_role("radio", name="Virtual camera and projection").click()
    assert camera.is_visible()
    with page.expect_response(SCENE_COMMANDS_URL) as response:
        camera.click()
    assert command_from(response)["output"] == "virtual_camera"
    assert len(host.commands) == 1


def test_scenes_camera_and_recording_require_current_explicit_confirmation(open_media):
    page, host = open_media(scene_snapshot(camera_enabled=False))
    page.clock.set_fixed_time(datetime(2035, 1, 1, tzinfo=UTC))
    page.get_by_role("tab", name="Scenes").click()
    outputs_menu = page.locator("#scenes-outputs summary")
    camera_toggle = page.locator("#scenes-camera-toggle")
    recording_toggle = page.locator("#scenes-recording-toggle")
    dialog = page.get_by_role("dialog")
    expect(recording_toggle).to_be_disabled()
    outputs_menu.click()
    with page.expect_response(SCENE_COMMANDS_URL) as response:
        camera_toggle.click()
    enabled = command_from(response)
    assert enabled["type"] == "set_virtual_camera" and enabled["enabled"] is True

    ready = scene_snapshot()
    host.update(outputs=ready["outputs"], recording=ready["recording"])
    with page.expect_response(SCENE_COMMANDS_URL) as response:
        recording_toggle.click()
    assert command_from(response)["type"] == "start_recording"

    outputs = deepcopy(ready["outputs"])
    outputs["virtualCamera"]["canToggle"] = False
    host.update(outputs=outputs, recording={**ready["recording"], "status": "starting", "canStart": False})
    outputs_menu.click()
    expect(camera_toggle).to_be_disabled()
    expect(recording_toggle).to_be_disabled()
    page.keyboard.press("Escape")
    expect(camera_toggle).to_be_hidden()
    recording = {
        **ready["recording"], "status": "recording", "canStart": False, "canStop": True,
        "startedAtEpochMs": int(time.time() * 1000) - 13_000, "elapsedMs": 13_000,
    }
    host.update(outputs=ready["outputs"], recording=recording)
    clock = page.locator("#scenes-recording-time")
    expect(clock).to_have_text(re.compile(r"^00:1[3-9]$"))
    expect(clock).to_have_text(re.compile(r"^00:1[4-9]$"))
    host.scenes["recording"]["elapsedMs"] = 27_000
    host.send("session.snapshot", host.session())
    expect(clock).to_have_text(re.compile(r"^00:(2[7-9]|3[0-3])$"))
    outputs_menu.click()
    camera_toggle.click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(outputs_menu).to_be_focused()
    assert len(host.commands) == 2

    outputs_menu.click()
    camera_toggle.click()
    expect(dialog).to_be_visible()
    host.update(contextId=NEXT_CONTEXT)
    expect(dialog).to_be_hidden()
    assert len(host.commands) == 2

    outputs_menu.click()
    camera_toggle.click()
    with page.expect_response(SCENE_COMMANDS_URL) as response:
        dialog.locator("#scenes-confirm-stop").click()
    assert command_from(response) == {
        "commandId": host.commands[-1][1]["commandId"], "type": "set_virtual_camera",
        "enabled": False, "confirmStop": True, "contextId": NEXT_CONTEXT, "revision": 7,
    }
    expect(dialog).to_be_hidden()
    with page.expect_response(SCENE_COMMANDS_URL) as response:
        recording_toggle.click()
    assert command_from(response)["type"] == "stop_recording"
    assert not host.errors


def test_remote_recording_button_cancels_a_microphone_wait(open_media):
    snapshot = scene_snapshot()
    page, host = open_media(snapshot)
    page.get_by_role("tab", name="Scenes").click()
    record = page.locator("#scenes-recording-toggle")
    idle_bounds = record.bounding_box()
    host.update(recording={
        **snapshot["recording"], "status": "starting", "canStart": False, "canStop": True,
    })
    expect(record).to_have_accessible_name("Cancel")
    assert record.bounding_box() == idle_bounds
    with page.expect_response(SCENE_COMMANDS_URL) as response:
        record.click()
    assert command_from(response)["type"] == "stop_recording"
    assert not host.errors


@pytest.mark.parametrize("width", [641, 854])
def test_desktop_recording_status_keeps_the_button_next_to_outputs(open_media, width):
    snapshot = scene_snapshot()
    page, host = open_media(snapshot, width=width)
    page.get_by_role("tab", name="Scenes").click()
    record = page.locator("#scenes-recording-toggle")
    menu = page.locator("#scenes-outputs summary")
    status = page.locator(".scenes-recording-readout")
    expect(record).to_have_accessible_name("Record")
    ready_bounds = record.bounding_box()
    menu_bounds = menu.bounding_box()

    host.update(recording={
        **snapshot["recording"], "status": "recording", "canStart": False, "canStop": True,
        "startedAtEpochMs": 1, "elapsedMs": 42_000,
    })
    expect(page.locator("#scenes-recording-time")).to_be_visible()
    expect(record).to_have_accessible_name("Stop")
    active_bounds = status.bounding_box()
    assert record.bounding_box() == ready_bounds
    assert menu.bounding_box() == menu_bounds
    assert active_bounds["x"] + active_bounds["width"] <= ready_bounds["x"]


@pytest.mark.parametrize("font_size", [16, 24], ids=["default", "enlarged"])
def test_scenes_recording_and_outputs_fit_a_narrow_screen(open_media, font_size):
    snapshot = scene_snapshot(preview=True)
    snapshot["outputs"]["virtualCamera"]["appliedSceneId"] = "scene-0"
    page, host = open_media(snapshot, width=320, height=620, has_touch=True)
    page.evaluate("size => { document.documentElement.style.fontSize = `${size}px`; }", font_size)
    page.get_by_role("tab", name="Scenes").tap()
    panel = page.locator("#scenes-panel")
    record = page.locator("#scenes-recording-toggle")
    clock = page.locator("#scenes-recording-time")
    menu = page.locator("#scenes-outputs summary")
    expect(record).to_be_enabled()
    ready_bounds = record.bounding_box()
    host.update(recording={
        **snapshot["recording"], "status": "recording", "canStart": False, "canStop": True,
        "startedAtEpochMs": 1, "elapsedMs": 42_000,
    })
    expect(clock).to_be_visible()
    assert panel.evaluate("node => node.scrollWidth <= node.clientWidth")
    recording_bounds = record.bounding_box()
    assert recording_bounds["x"] == ready_bounds["x"]
    assert recording_bounds["y"] == ready_bounds["y"]
    assert recording_bounds["height"] >= 44
    assert page.locator("#scenes-recording-status").bounding_box()["x"] >= (
        recording_bounds["x"] + recording_bounds["width"]
    )
    assert menu.bounding_box()["height"] >= 44
    assert clock.bounding_box()["y"] <= recording_bounds["y"] + recording_bounds["height"]
    menu.tap()
    options = page.locator(".scenes-output-options").bounding_box()
    assert options["x"] >= 0 and options["x"] + options["width"] <= 320
    page.get_by_role("radio", name="Virtual camera and projection").tap()
    camera = page.get_by_role("button", name="Virtual camera · Scene 0")
    projection = page.get_by_role("button", name="Projection · Scene 0")
    for button in (camera, projection):
        expect(button).to_have_attribute("aria-pressed", "true")
        expect(button.locator("svg")).to_be_visible()
        bounds = button.bounding_box()
        assert bounds["width"] >= 44 and bounds["height"] >= 44
    assert panel.locator(".scene-preview").first.bounding_box()["width"] > 1.5 * bounds["width"]
    assert panel.evaluate("node => node.scrollWidth <= node.clientWidth")
    assert not host.commands


def test_scenes_stale_resynchronizes_and_authentication_retry_reuses_uuid(open_media):
    page, host = open_media(scene_snapshot())
    page.get_by_role("tab", name="Scenes").click()
    camera = page.get_by_role("button", name="Virtual camera · Scene 1")

    def stale(command):
        host.scenes["revision"] = 4
        host.scenes["outputs"]["virtualCamera"].update(desiredSceneId="scene-1", appliedSceneId="scene-1")
        return {"commandId": command["commandId"], "ok": False, "error": {"code": "scenes_stale"}}

    host.reply = stale
    with page.expect_response(BOOTSTRAP_URL):
        camera.click()
    expect(camera).to_have_attribute("aria-pressed", "true")
    expect(camera).to_be_enabled()
    expect(page.locator("#toast-region")).to_contain_text("Try again")
    assert host.bootstraps == 2 and len(host.commands) == 1

    def refresh_auth(command):
        if host.commands[-1][0] == "test-csrf":
            host.csrf = "rotated-csrf"
            return None
        return {"commandId": command["commandId"], "ok": True}

    host.reply = refresh_auth
    with page.expect_response(lambda response: response.url == SCENE_COMMANDS_URL and response.ok):
        camera.click()
    initial, retried = host.commands[-2:]
    assert initial[0] == "test-csrf" and retried[0] == "rotated-csrf"
    assert initial[1] == retried[1] and retried[1]["revision"] == 4
    assert not host.errors


@pytest.mark.parametrize("socket_recovers_first", [False, True], ids=["http-first", "socket-first"])
def test_scenes_stale_resyncs_after_bootstrap_returns_503(open_media, socket_recovers_first):
    page, host = open_media(scene_snapshot(preview=True))
    page.get_by_role("tab", name="Scenes").click()
    first_preview = next_subscription(page)
    camera = page.get_by_role("button", name="Virtual camera · Scene 1")

    def stale(command):
        host.scenes["revision"] = 4
        host.scenes["outputs"]["virtualCamera"].update(desiredSceneId="scene-1", appliedSceneId="scene-1")
        return {"commandId": command["commandId"], "ok": False, "error": {"code": "scenes_stale"}}

    host.reply = stale
    stale_socket = host.events
    if socket_recovers_first:
        held = []
        page.route(BOOTSTRAP_URL, lambda route: held.append(route), times=1)
        with page.expect_request(BOOTSTRAP_URL):
            camera.click()
        stale_socket.close()
        expect(camera).to_have_attribute("aria-pressed", "true")
        recovered_socket = host.events
        with page.expect_response(BOOTSTRAP_URL) as response:
            held[0].fulfill(status=503)
    else:
        page.route(BOOTSTRAP_URL, lambda route: route.fulfill(status=503), times=1)
        with page.expect_response(BOOTSTRAP_URL) as response:
            camera.click()
    assert response.value.status == 503
    expect(page.locator("#connection-chip")).to_have_attribute("data-state", "online", timeout=4_000)
    assert host.events is not stale_socket
    expect(camera).to_have_attribute("aria-pressed", "true")
    expect(camera).to_be_enabled()
    if socket_recovers_first:
        assert host.events is recovered_socket
    assert next_subscription(page, first_preview["subscriptionId"])["contextId"] == CONTEXT
    assert len(host.commands) == 1
    host.reply = lambda command: {"commandId": command["commandId"], "ok": True}
    with page.expect_response(SCENE_COMMANDS_URL) as follow_up:
        page.get_by_role("button", name="Virtual camera · Scene 0").click()
    assert command_from(follow_up)["revision"] == 4
    assert not host.errors


def test_scenes_pending_command_keeps_keyboard_focus_and_blocks_repeat_sends(open_media):
    page, host = open_media(scene_snapshot())
    page.get_by_role("tab", name="Scenes").click()
    camera = page.get_by_role("button", name="Virtual camera · Scene 0")
    next_camera = page.get_by_role("button", name="Virtual camera · Scene 1")
    held = []
    page.route(SCENE_COMMANDS_URL, lambda route: held.append(route))

    camera.focus()
    with page.expect_request(SCENE_COMMANDS_URL):
        page.keyboard.press("Enter")
    expect(camera).to_be_disabled()
    expect(camera).to_be_focused(timeout=1_000)
    page.keyboard.press("Enter")
    page.keyboard.press("Space")
    assert len(held) == 1
    with page.expect_response(SCENE_COMMANDS_URL):
        held[0].fallback()
    expect(camera).to_be_enabled()
    expect(camera).to_be_focused()
    page.keyboard.press("Tab")
    expect(next_camera).to_be_focused()
    assert len(host.commands) == 1


def test_scenes_tab_and_keyboard_order_follow_the_session_feature(open_media):
    page, host = open_media(None)
    meetings = page.get_by_role("tab", name="Meetings")
    playlists = page.get_by_role("tab", name="Playlists")
    scenes = page.get_by_role("tab", name="Scenes")

    expect(scenes).to_have_count(0)
    meetings.focus()
    page.keyboard.press("End")
    expect(playlists).to_be_focused()
    host.scenes = scene_snapshot()
    host.send("session.snapshot", host.session())
    expect(scenes).to_be_visible()
    page.keyboard.press("End")
    expect(scenes).to_be_focused()

    host.scenes = None
    host.send("session.snapshot", host.session())
    expect(scenes).to_have_count(0)
    expect(meetings).to_be_focused()
    expect(page.get_by_role("tabpanel", name="Meetings")).to_be_visible()
    assert not host.preview_sockets
    assert not host.errors


def preview_batch(subscription, sequence, frames):
    jpegs = {}
    for scene, frame in frames.items():
        if isinstance(frame, bytes):
            jpegs[scene] = frame
            continue
        buffer = BytesIO()
        Image.new("RGB", (20, 12), frame).save(buffer, format="JPEG")
        jpegs[scene] = buffer.getvalue()
    header = json.dumps({
        "contextId": subscription["contextId"], "subscriptionId": subscription["subscriptionId"],
        "sequence": sequence,
        "frames": [{"sceneId": scene, "length": len(jpeg)} for scene, jpeg in jpegs.items()],
    }).encode()
    return b"".join((struct.pack(">I", len(header)), header, *jpegs.values()))


def next_subscription(page, previous=0):
    return page.wait_for_function(
        "previous => window.previewMessages.find(item => item.type === 'subscribe' && item.subscriptionId > previous)",
        arg=previous,
    ).json_value()


def wait_for_ack(page, sequence):
    page.wait_for_function(
        "sequence => window.previewMessages.some(item => item.type === 'ack' && item.sequence === sequence)",
        arg=sequence,
    )


def visible_preview_ids(panel):
    return panel.evaluate("""panel => {
        const viewport = panel.getBoundingClientRect();
        return [...panel.querySelectorAll('canvas')].flatMap((canvas, index) => {
            const rect = canvas.getBoundingClientRect();
            return rect.bottom > viewport.top && rect.top < viewport.bottom ? [`scene-${index}`] : [];
        });
    }""")


@pytest.mark.parametrize("starting_inside", [True, False], ids=["exit-at-edge", "enter-from-edge"])
def test_scenes_preview_demand_crosses_the_viewport_edge(open_media, starting_inside):
    page, host = open_media(scene_snapshot(preview=True, count=24), width=400, height=780)
    page.get_by_role("tab", name="Scenes").click()
    first = next_subscription(page)
    panel = page.get_by_role("tabpanel", name="Scenes")
    assert "scene-0" in first["sceneIds"]
    edge = panel.evaluate("node => node.querySelector('canvas').getBoundingClientRect().bottom - node.getBoundingClientRect().top")

    def scroll_to(offset):
        panel.evaluate("(node, top) => { node.scrollTop = top; }", edge + offset)

    def wait_for_scene_0(present, previous):
        return page.wait_for_function(
            """({ present, previous }) => window.previewMessages.find(item => item.type === 'subscribe' &&
                 item.subscriptionId > previous && item.sceneIds.includes('scene-0') === present)""",
            arg={"present": present, "previous": previous},
            timeout=1_500,
        ).json_value()

    if not starting_inside:
        scroll_to(8)
        first = wait_for_scene_0(False, first["subscriptionId"])
    scroll_to(0)
    touching = panel.evaluate("""panel => new Promise(resolve => {
        const observer = new IntersectionObserver(([entry]) => {
            observer.disconnect();
            resolve(entry.isIntersecting && entry.intersectionRatio === 0);
        }, { root: panel });
        observer.observe(panel.querySelector('canvas'));
    })""")
    assert touching, "expected the canvas to touch the preview viewport with zero visible pixels"

    if starting_inside:
        wait_for_scene_0(False, first["subscriptionId"])
    else:
        scroll_to(-8)
        wait_for_scene_0(True, first["subscriptionId"])
    assert not host.errors


def test_scenes_preview_demands_visible_cards_and_discards_obsolete_decodes(open_media):
    page, host = open_media(scene_snapshot(preview=True, count=24), width=390, height=800, has_touch=True)
    scenes = page.get_by_role("tab", name="Scenes")
    expect(scenes).to_be_visible()
    assert not host.preview_sockets
    scenes.tap()
    panel = page.get_by_role("tabpanel", name="Scenes")
    canvas = panel.locator("canvas")

    first = next_subscription(page)
    assert set(first["sceneIds"]) == set(visible_preview_ids(panel))
    assert first["sceneIds"][0] == "scene-0"
    socket = host.preview_sockets[-1]
    socket.send(preview_batch(first, 1, {"scene-0": (210, 40, 20), "scene-1": (18, 62, 215)}))
    wait_for_ack(page, 1)
    for index, channel in enumerate((0, 2)):
        assert canvas.nth(index).evaluate(
            "(node, channel) => node.getContext('2d').getImageData(0, 0, 1, 1).data[channel]", channel,
        ) > 190

    panel.evaluate("node => { node.scrollTop = node.scrollHeight; }")
    second = next_subscription(page, first["subscriptionId"])
    assert set(second["sceneIds"]) == set(visible_preview_ids(panel))
    assert "scene-0" not in second["sceneIds"]
    expect(canvas.first).not_to_have_attribute("data-live", "")
    socket.send(preview_batch(first, 2, {"scene-0": (20, 210, 40)}))
    wait_for_ack(page, 2)
    expect(canvas.first).not_to_have_attribute("data-live", "")

    page.evaluate("window.holdPreview = true")
    socket.send(preview_batch(second, 3, {second["sceneIds"][0]: (60, 200, 20)}))
    page.wait_for_function("() => Boolean(window.releasePreview)")
    outputs = deepcopy(host.scenes["outputs"])
    outputs["virtualCamera"].update(canSelect=False, canToggle=False)
    outputs["projection"]["canSelect"] = False
    host.update(engineStatus="preparing", outputs=outputs)
    expect(panel.locator("canvas[data-live]")).to_have_count(0)
    page.wait_for_function("() => window.previewCloses === 1")
    page.evaluate("() => { window.releasePreview(); window.holdPreview = false; }")
    expect(panel.locator("canvas[data-live]")).to_have_count(0)

    host.update(contextId=NEXT_CONTEXT, engineStatus="ready")
    third = next_subscription(page, second["subscriptionId"])
    assert third["contextId"] == NEXT_CONTEXT and third["sceneIds"][0] == "scene-0"
    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden', { configurable: true, value: true });
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_function("() => window.previewCloses === 2")
    page.evaluate("""() => {
        delete document.hidden;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    next_subscription(page, third["subscriptionId"])
    page.get_by_role("tab", name="Meetings").tap()
    page.wait_for_function("() => window.previewCloses === 3")
    assert page.evaluate("window.cspViolations") == []
    assert not host.errors


def test_scenes_preview_keeps_unsampled_frames_and_clears_explicitly_in_place(open_media):
    page, host = open_media(scene_snapshot(preview=True))
    page.get_by_role("tab", name="Scenes").click()
    panel = page.get_by_role("tabpanel", name="Scenes")
    first, second = (panel.locator("canvas").nth(index) for index in (0, 1))
    initial_layout = first.bounding_box()
    subscription = next_subscription(page)
    socket = host.preview_sockets[-1]

    socket.send(preview_batch(subscription, 1, {"scene-0": (208, 50, 30), "scene-1": (26, 70, 210)}))
    wait_for_ack(page, 1)
    expect(panel.locator("canvas[data-live]")).to_have_count(2)
    pixel = "node => [...node.getContext('2d').getImageData(0, 0, 1, 1).data]"
    first_pixel, second_pixel = first.evaluate(pixel), second.evaluate(pixel)

    socket.send(preview_batch(subscription, 2, {"scene-0": (37, 200, 52)}))
    wait_for_ack(page, 2)
    assert first.evaluate(pixel) != first_pixel
    expect(second).to_have_attribute("data-live", "")
    assert second.evaluate(pixel) == second_pixel

    socket.send(preview_batch(subscription, 3, {"scene-0": b""}))
    wait_for_ack(page, 3)
    expect(first).not_to_have_attribute("data-live", "")
    expect(second).to_have_attribute("data-live", "")

    socket.send(preview_batch(subscription, 4, {}))
    wait_for_ack(page, 4)
    assert second.evaluate(pixel) == second_pixel

    socket.send(preview_batch(subscription, 5, {"scene-1": b"invalid JPEG"}))
    wait_for_ack(page, 5)
    expect(panel.locator("canvas[data-live]")).to_have_count(0)
    assert first.bounding_box() == initial_layout
    assert not host.errors


@pytest.mark.parametrize(("height", "zoom"), [(1400, 1), (900, 0.65)], ids=["tall", "zoomed-out"])
def test_scenes_preview_subscribes_all_visible_desktop_cards(open_media, height, zoom):
    page, host = open_media(scene_snapshot(preview=True, count=48), width=1440, height=height)
    page.locator(".scenes-content").evaluate("(node, zoom) => { node.style.zoom = zoom; }", zoom)
    page.get_by_role("tab", name="Scenes").click()
    panel = page.get_by_role("tabpanel", name="Scenes")
    visible = visible_preview_ids(panel)
    assert len(visible) > 16
    subscription = next_subscription(page)
    assert set(subscription["sceneIds"]) == set(visible)
    socket = host.preview_sockets[-1]

    # A visible card beyond the first batch can receive its own sample later.
    socket.send(preview_batch(subscription, 1, {scene: (26, 70, 210) for scene in visible[:16]}))
    wait_for_ack(page, 1)
    socket.send(preview_batch(subscription, 2, {visible[-1]: (208, 50, 30)}))
    wait_for_ack(page, 2)
    expect(panel.locator("canvas[data-live]")).to_have_count(17)

    panel.evaluate("node => { node.scrollTop = node.scrollHeight; }")
    at_bottom = visible_preview_ids(panel)
    assert len(at_bottom) > 16 and at_bottom[-1] == "scene-47"
    bottom_subscription = next_subscription(page, subscription["subscriptionId"])
    assert set(bottom_subscription["sceneIds"]) == set(at_bottom)
    expect(panel.locator("canvas").first).to_have_attribute("width", "1")
    expect(panel.locator("canvas").last).not_to_have_attribute("data-live", "")
    host.preview_sockets[-1].send(preview_batch(bottom_subscription, 3, {at_bottom[-1]: (208, 50, 30)}))
    wait_for_ack(page, 3)
    expect(panel.locator("canvas").last).to_have_attribute("data-live", "")
    assert not host.errors


def test_scenes_preview_enforces_independent_configured_limits(open_media):
    batch_size, scene_limit = 4, 18
    page, host = open_media(
        scene_snapshot(preview=True, count=48), height=1400, width=1440, preview_limits=(batch_size, scene_limit),
    )
    page.get_by_role("tab", name="Scenes").click()
    panel = page.get_by_role("tabpanel", name="Scenes")
    visible = visible_preview_ids(panel)
    assert len(visible) > scene_limit
    subscription = next_subscription(page)
    scenes = subscription["sceneIds"]
    assert len(scenes) == scene_limit
    assert set(scenes) <= set(visible)
    socket = host.preview_sockets[-1]

    socket.send(preview_batch(subscription, 1, {scene: b"" for scene in scenes[:batch_size]}))
    wait_for_ack(page, 1)
    socket.send(preview_batch(subscription, 2, {scene: b"" for scene in scenes[:batch_size + 1]}))
    page.wait_for_function("() => window.previewCloses === 1")
    assert page.evaluate("() => window.previewMessages.filter(item => item.type === 'ack').map(item => item.sequence)") == [1]
    assert not host.errors
