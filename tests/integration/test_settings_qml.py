"""Settings navigation and controls exercised through the real Qt Quick surface."""
from __future__ import annotations

import os
import math
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest
from PySide6.QtCore import (
    Q_ARG,
    QMetaObject,
    QObject,
    QPointF,
    QSize,
    Property,
    Qt,
    QTranslator,
    Slot,
)
from PySide6.QtGui import QColor, QImage, QKeySequence, QTextDocument
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtQml import QQmlExpression
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from solin.styles.icons import ICON_NAV_SETTINGS
from solin.styles.theme import PALETTE, activate_theme, current_theme
from solin.ui.qml.host import configure_qml_host
from solin.ui.qml.settings.catalogue import SECTIONS
from solin.ui.qml.settings.domain import SettingsDomain
from solin.ui.qml.settings.navigation import SettingsNavigation
from solin.ui.qml.svg_icons import SvgIconProvider
from solin.ui.release_notes import release_notes_html
from tests._qt import (
    dispose_qobject,
    dispose_widget,
    key_click,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_press,
    mouse_release,
    show_and_activate,
    wait_for_geometry,
    wait_until,
)


REMOTE_ORIGIN = "https://192.168.1.2:8765"
REMOTE_SETUP_URL = f"{REMOTE_ORIGIN}/remote/K7M4/setup/"


class RecordingDomain(SettingsDomain):
    def __init__(self, state):
        super().__init__()
        self.calls = []
        self.reject_enable = False
        self.reject_copy = False
        self.publish(**state)

    @Slot(str, "QVariant")
    def setValue(self, key, value):  # noqa: N802 - QML slot
        self.calls.append((key, value))
        if key == "enabled" and value and self.reject_enable:
            self.publish(remoteError="Configuration required.")
            return
        self.publish(**{key: value})

    @Slot(str)
    def invoke(self, action):
        self.calls.append((action,))

    @Slot(str, result=bool)
    def copyAddress(self, key):  # noqa: N802 - QML slot
        self.calls.append((key,))
        return not self.reject_copy and bool(self.state.get(key))

    @Slot()
    def activate(self):
        self.calls.append(("activate",))

    @Slot()
    def loadMore(self):  # noqa: N802 - QML slot
        self.calls.append(("loadMore",))

    @Slot()
    def retry(self):
        self.calls.append(("retry",))

    @Slot(str, bool)
    def setReleaseExpanded(self, version, expanded):  # noqa: N802 - QML slot
        self.publish(historyEntries=[
            {**entry, "expanded": expanded} if entry["version"] == version else entry
            for entry in self.state["historyEntries"]
        ])

    @Slot(str)
    def openLink(self, link):  # noqa: N802 - QML slot
        self.calls.append(("openLink", link))

    @Property(int, constant=True)
    def searchDebounceMs(self):  # noqa: N802 - QML API
        return 900

    @Slot(str)
    def searchCongregation(self, query):  # noqa: N802 - QML API
        self.calls.append(("searchCongregation", query))

    @Slot(str, str)
    def chooseCongregation(self, guid, name):  # noqa: N802 - QML API
        self.calls.append(("chooseCongregation", guid, name))


class RecordingRemoteDomain(RecordingDomain):
    @Slot(str)
    def invoke(self, action):
        super().invoke(action)
        destinations = {
            "openSetup": ("setup", REMOTE_SETUP_URL),
            "openMediaQr": ("media", self.state["mediaEndpoint"]),
            "openTimerQr": ("timer", self.state["timerEndpoint"]),
        }
        if action in destinations:
            destination, address = destinations[action]
            self.publish(qrDestination=destination, qrAddress=address)
        elif action in {"closeQr", "completeSetup"}:
            self.publish(qrDestination="", qrAddress="")


def _domain_states():
    states = {name: {} for name in ("general", "integrations", "meetingHosting", "remote", "about")}
    for section in SECTIONS:
        for group in _catalogue_groups(section.groups):
            state = states[group.domain]
            if group.visible_when:
                state[group.visible_when] = True
            if group.status_key:
                state[group.status_key] = "Ready"
            for row in group.rows:
                state.setdefault(row.key, False if row.kind == "toggle" else
                                 [] if row.kind in {"screens", "shortcuts"} else "")
                if row.options:
                    state[row.options] = [{"value": "one", "label": "Example option"}]
                if row.enabled_when:
                    state[row.enabled_when] = True
                if row.visible_when:
                    state[row.visible_when] = False
                if row.description_key:
                    state[row.description_key] = "Description of this setting."
    states["general"].update(
        themeId="dark", themeOptions=[{"value": "dark", "label": "Dark"},
                                       {"value": "light", "label": "Light"}],
        interfaceLanguage="pt", mediaLanguage="T", yeartextQuote="Annual text",
        yeartextReference="Isaiah 41:10", midweekTime="19:30", weekendTime="09:30",
        mediaLanguagesError="", yeartextDirty=True,
        congregationQuery="", congregationName="", congregationSuggestions=[],
        congregationStatusKind="idle",
        congregationStatusText="Search your congregation to fill the days and times below.",
    )
    states["integrations"].update(
        shortcutEditorOpen=False, shortcutEnabled=True, shortcutError="", shortcutEvent="play",
        shortcutEvents=[{"value": "play", "label": "Play"}], shortcutSequence="",
        shortcutShareMode=False, shortcuts=[], shortcutCaptureText="", shortcutKeyLabel="",
    )
    states["remote"].update(
        enabled=False,
        qrDestination="", qrAddress="", fingerprint="", fingerprintVisible=False,
        qrBusy=False, qrError="", qrImage="", verificationCode="",
        setupFeedback="", setupFeedbackKind="",
        mediaEnabled=False, timerEnabled=False,
        mediaEndpoint=f"{REMOTE_ORIGIN}/remote/K7M4/media/",
        timerEndpoint=f"{REMOTE_ORIGIN}/remote/K7M4/timer/",
        mediaQrEnabled=True, timerQrEnabled=True,
        setupEnabled=False,
        mediaUsername="", mediaPassword="", mediaPasswordConfirmation="",
        timerUsername="", timerPassword="", timerPasswordConfirmation="",
        mediaCredentialsSummary="Not configured", timerCredentialsSummary="Not configured",
        remoteError="", remoteFeedback="",
        mediaError="",
        mediaCredentialsError="", mediaCredentialsFeedback="",
        timerError="",
        timerCredentialsError="", timerCredentialsFeedback="",
    )
    states["about"].update(
        installedVersion="26.33.0-beta.2", installedIsBeta=True,
        historyEntries=[], historyBusy=False, historyLoaded=False,
        historyHasMore=False, historyError="",
    )
    return states


def _catalogue_groups(groups):
    for group in groups:
        yield group
        yield from _catalogue_groups(group.children)


def _translated_groups(groups):
    for group in groups:
        yield group
        yield from _translated_groups(group.get("children", []))


def _items(item):
    yield item
    for child in item.childItems():
        yield from _items(child)


def _find(root, name):
    return next((item for item in _items(root) if item.objectName() == name), None)


def _control(row, class_fragment):
    controls = [item for item in _items(row)
                if class_fragment in item.metaObject().className() and item.isVisible()]
    assert controls, [(item.metaObject().className(), item.width(), item.height(), item.isVisible())
                      for item in _items(row)]
    return controls[0]


def _settle(view):
    wait_for_geometry(view.widget, size=view.widget.size())
    # Controls popups live in the window overlay, outside the view's visual tree.
    for item in _items(view.widget.quickWindow().contentItem()):
        item.ensurePolished()
    wait_until(
        lambda: not any(
            obj.inherits("QQuickAbstractAnimation") and obj.property("running")
            for obj in view.root.findChildren(QObject)
        ),
        description="settings transitions to finish",
    )


def _wait_until(predicate, timeout=3000):
    wait_until(predicate, description="QML state", timeout_ms=timeout)


def _standard_key_click(widget, standard_key):
    bindings = QKeySequence.keyBindings(standard_key)
    assert bindings, f"No native binding for {standard_key.name}"
    combination = bindings[0][0]
    key_click(widget, combination.key(), combination.keyboardModifiers())


def _expanded_body_settled(body):
    target = body.property("targetHeight")
    return (
        target > 0
        and body.property("animatedHeight") == pytest.approx(target)
        and body.height() == pytest.approx(target, abs=1)
        and body.opacity() == pytest.approx(1)
    )


@pytest.fixture
def create_view(request):
    original_theme = current_theme().id
    request.addfinalizer(lambda: activate_theme(original_theme))

    def create(width=1000, height=740, theme="dark"):
        activate_theme(theme)
        domains = {}
        for name, state in _domain_states().items():
            domain = RecordingRemoteDomain(state) if name == "remote" else RecordingDomain(state)
            request.addfinalizer(lambda domain=domain: dispose_qobject(domain))
            domains[name] = domain
        navigation = SettingsNavigation(domains)
        request.addfinalizer(lambda: dispose_qobject(navigation))
        widget = QQuickWidget()
        request.addfinalizer(lambda: dispose_widget(widget))
        # The production QQuickWidget is a child viewport without an OS frame.
        widget.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        widget.resize(width, height)
        warnings = []
        widget.engine().warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
        icons = {name: ICON_NAV_SETTINGS for name in (
            "settings", "appearance", "media", "meetings", "projection", "integrations",
            "automations", "remote", "about", "back", "next", "down", "up", "close",
        )}
        handle = configure_qml_host(
            widget, type_name="SettingsView", clear_color=PALETTE.bg0,
            context_properties={"settingsGeneral": domains["general"],
                                "settingsIntegrations": domains["integrations"],
                                "settingsRemote": domains["remote"],
                                "settingsMeetingHosting": domains["meetingHosting"],
                                "settingsAbout": domains["about"],
                                "settingsNavigation": navigation},
            image_providers={"settingsicons": SvgIconProvider(icons, default_icon="settings")},
            mouse_tracking=True,
        )
        view = SimpleNamespace(widget=widget, root=widget.rootObject(), domains=domains,
                               navigation=navigation, warnings=warnings, handle=handle)
        show_and_activate(widget, size=QSize(width, height))
        _settle(view)
        assert widget.errors() == [], "\n".join(error.toString() for error in widget.errors())
        assert view.root is not None
        return view

    return create


@pytest.mark.parametrize("width", [360, 480, 839, 840, 1280])
@pytest.mark.parametrize("theme", ["dark", "light"])
def test_settings_all_sections_fit_available_width(create_view, width, theme):
    view = create_view(width=width, theme=theme)
    assert view.root.property("compact") is (width < 840)
    assert view.root.property("showingPage") is (width >= 840)
    sections = _find(view.root, "settingsSections")
    assert sections is not None
    assert sections.isVisible()
    if width >= 840:
        pane = _find(view.root, "settingsNavigationPane")
        assert pane.width() == pytest.approx(292, abs=1)
        assert sections.property("delegateWidth") == pytest.approx(
            pane.width() - 40, abs=1
        )
    assert len(view.navigation.sections) == 8
    for section in view.navigation.sections:
        for group in _translated_groups(section["groups"]):
            view.navigation.expand(group["id"], True)
        view.navigation.openSection(section["id"], "", "")
        _settle(view)
        assert view.root.property("showingPage") is True
        assert sections.isVisible() is (width >= 840)
        for group in _translated_groups(section["groups"]):
            for row in group["rows"]:
                item = _find(view.root, "setting_" + row["key"])
                assert item is not None, row["key"]
                state = view.domains[group["domain"]].state
                if not row["visibleWhen"] or state.get(row["visibleWhen"]):
                    assert item.isVisible(), row["key"]
        for item in _items(view.root):
            if item.objectName().startswith("setting_") and item.isVisible():
                left = item.mapToItem(view.root, QPointF(0, 0)).x()
                assert left >= -1, item.objectName()
                assert left + item.width() <= width + 1, item.objectName()
                assert item.height() >= 44, item.objectName()
        assert view.widget.errors() == []
    assert view.warnings == []


def test_compact_search_result_reveals_control_and_back_restores_query(create_view):
    view = create_view(width=360)
    view.navigation.search("websocket")
    _settle(view)
    assert view.root.property("showingSearch") is True
    results = _find(view.root, "settingsResults")
    results.forceActiveFocus()
    results.setProperty("currentIndex", 0)
    key_click(view.widget, Qt.Key.Key_Return)
    _settle(view)
    assert view.navigation.currentSection["id"] == "integrations"
    assert view.navigation.targetKey == "obsPort"
    row = _find(view.root, "setting_obsPort")
    assert row is not None and row.isVisible()
    assert row.property("highlighted") is True
    assert view.widget.quickWindow().activeFocusItem() in list(_items(row))
    _standard_key_click(view.widget, QKeySequence.StandardKey.Back)
    _wait_until(lambda: view.root.property("showingSearch") is True)
    _settle(view)
    assert view.navigation.query == "websocket"
    assert view.root.property("showingSearch") is True
    assert view.warnings == []


def test_control_shortcut_search_points_to_the_visible_add_action(create_view):
    view = create_view(width=560)
    view.navigation.search("Add control shortcut")
    assert [item["key"] for item in view.navigation.results] == ["controlShortcuts"]

    view.navigation.search("Control Shortcuts")
    assert "controlKeysBackground" not in {item["key"] for item in view.navigation.results}
    view.navigation.search("Add control shortcut")
    _settle(view)
    results = _find(view.root, "settingsResults")
    results.forceActiveFocus()
    results.setProperty("currentIndex", 0)
    key_click(view.widget, Qt.Key.Key_Return)
    _settle(view)
    row = _find(view.root, "setting_controlShortcuts")
    assert row is not None, (view.navigation.currentSection["id"], view.warnings)
    button = _find(row, "settingsAddShortcut")
    assert button.isVisible()
    assert view.widget.quickWindow().activeFocusItem() is button
    key_click(view.widget, Qt.Key.Key_Space)
    assert ("addControlShortcut",) in view.domains["integrations"].calls


@pytest.mark.parametrize("width", [360, 1000])
def test_word_navigation_edits_focused_setting_without_leaving_page(create_view, width):
    view = create_view(width=width)
    view.domains["general"].publish(yeartextReference="Draft reference")
    view.navigation.openSection("projection", "yeartext", "yeartextReference")
    _settle(view)
    field = _control(_find(view.root, "setting_yeartextReference"), "TextField")
    assert view.widget.quickWindow().activeFocusItem() is field
    field.setProperty("cursorPosition", len("Draft reference"))

    _standard_key_click(view.widget, QKeySequence.StandardKey.MoveToPreviousWord)
    _wait_until(lambda: field.property("cursorPosition") == len("Draft "))
    assert field.property("text") == "Draft reference"
    assert view.root.property("showingPage") is True
    assert view.navigation.detailsOpen is True
    assert view.navigation.currentSection["id"] == "projection"
    assert view.navigation.targetKey == "yeartextReference"
    assert view.widget.quickWindow().activeFocusItem() is field

    key_click(view.widget, Qt.Key.Key_X)
    _wait_until(lambda: view.domains["general"].state["yeartextReference"] == "Draft xreference")
    assert field.property("text") == "Draft xreference"
    assert field.property("cursorPosition") == len("Draft x")
    assert view.root.property("showingPage") is True
    assert view.navigation.detailsOpen is True
    assert view.warnings == []


def test_toggle_dispatch_and_draft_survive_page_navigation_and_resize(create_view):
    view = create_view()
    view.navigation.openSection("media", "playback", "startVideosPaused")
    _settle(view)
    row = _find(view.root, "setting_startVideosPaused")
    toggle = _control(row, "Switch")
    position = toggle.mapToItem(view.root, QPointF(toggle.width() / 2, toggle.height() / 2))
    mouse_click(view.widget, Qt.MouseButton.LeftButton, pos=position.toPoint())
    _settle(view)
    assert ("startVideosPaused", True) in view.domains["general"].calls
    view.navigation.openSection("projection", "yeartext", "yeartextReference")
    _settle(view)
    row = _find(view.root, "setting_yeartextReference")
    field = _control(row, "TextField")
    field.forceActiveFocus()
    QTest.keyClick(view.widget, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(view.widget, "Draft reference")
    _settle(view)
    assert view.domains["general"].state["yeartextReference"] == "Draft reference"
    for width in (360, 1280, 480):
        view.widget.resize(width, 360)
        _settle(view)
        assert view.navigation.currentSection["id"] == "projection"
        assert view.root.property("showingPage") is True
        assert _control(_find(view.root, "setting_yeartextReference"), "TextField").property("text") == "Draft reference"
    view.navigation.openSection("about", "", "")
    _settle(view)
    view.navigation.openSection("projection", "yeartext", "yeartextReference")
    _settle(view)
    assert _control(_find(view.root, "setting_yeartextReference"), "TextField").property("text") == "Draft reference"
    assert view.warnings == []


class _AccentedTranslator(QTranslator):
    def translate(self, context, source, disambiguation=None, n=-1):
        if context == "SettingsWidget" and source == "Playback protection":
            return "Proteção de reprodução"
        return ""


def test_translated_search_ignores_accents_and_private_values():
    translator = _AccentedTranslator()
    app = QApplication.instance()
    app.installTranslator(translator)
    try:
        domains = {
            name: RecordingDomain(state) for name, state in _domain_states().items()
        }
        navigation = SettingsNavigation(domains)
        navigation.search("PROTECAO reproducao")
        assert [result["key"] for result in navigation.results] == ["playbackProtection"]
        domains["remote"].setValue("mediaPassword", "unique-private-secret")
        domains["remote"].setValue("timerPassword", "unique-private-secret")
        navigation.search("unique-private-secret")
        assert navigation.results == []
    finally:
        app.removeTranslator(translator)


def test_desktop_selection_control_is_to_right_of_label(create_view):
    view = create_view(width=1280)
    row = _find(view.root, "setting_themeId")
    button = _control(row, "Button")
    label = next(item for item in _items(row) if item.property("text") == "Theme")
    label_top = label.mapToItem(row, QPointF(0, 0)).y()
    button_top = button.mapToItem(row, QPointF(0, 0)).y()
    assert button_top < label_top + label.height()
    assert button_top + button.height() > label_top
    assert button.mapToItem(row, QPointF(0, 0)).x() > row.width() / 2
    assert view.warnings == []


@pytest.mark.parametrize("width", [360, 1280])
def test_section_header_controls_center_on_combined_heading(create_view, width):
    view = create_view(width=width)
    view.navigation.openSection("appearance", "", "")
    _settle(view)
    page = _find(view.root, "settingsPage")
    title = next(item for item in _items(page)
                 if item.property("text") == "Appearance and languages"
                 and item.isVisible())
    title_block = title.parentItem()
    heading = title_block.parentItem()
    icon = next(
        (item for item in _items(page)
         if item.objectName() == "settingsSectionTitleIcon" and item.isVisible()),
        None,
    )
    text_center = title_block.mapToItem(heading, QPointF(0, title_block.height() / 2)).y()
    if width < 840:
        back = _find(page, "settingsBackButton")
        back_center = back.mapToItem(heading, QPointF(0, back.height() / 2)).y()
        assert back.isVisible() and icon is None
        assert back_center == pytest.approx(text_center, abs=1)
        assert heading.mapToItem(page, QPointF(0, 0)).y() <= 18
    else:
        assert not _find(page, "settingsBackButton").isVisible()
        assert icon is not None and icon.isVisible()
        assert icon.width() == 24 and icon.height() == 24
        icon_center = icon.mapToItem(heading, QPointF(0, icon.height() / 2)).y()
        assert icon_center == pytest.approx(text_center, abs=1)
    assert view.warnings == []


@pytest.mark.parametrize("width", [360, 1280])
def test_action_status_aligns_with_actions_and_stacks_on_narrow_width(create_view, width):
    view = create_view(width=width)
    view.domains["general"].publish(yeartextStatusText="Annual text updated for 2026")
    view.navigation.openSection("projection", "yeartext", "yeartextStatusText")
    _settle(view)
    row = _find(view.root, "setting_yeartextStatusText")
    status = next(item for item in _items(row)
                  if item.property("text") == "Annual text updated for 2026")
    button = _control(row, "Button")
    label = next(item for item in _items(row)
                 if item.property("text") == "Update" and "Text" in item.metaObject().className()
                 and item is not button.property("contentItem"))
    expected_alignment = Qt.AlignmentFlag.AlignLeft if width < 480 else Qt.AlignmentFlag.AlignRight
    expression = QQmlExpression(view.widget.rootContext(), status, "Number(horizontalAlignment)")
    assert expression.evaluate()[0] == expected_alignment.value
    status_pos = status.mapToItem(row, QPointF(0, 0))
    button_pos = button.mapToItem(row, QPointF(0, 0))
    assert status_pos.y() + status.height() <= button_pos.y()
    assert status_pos.x() + status.width() == pytest.approx(button_pos.x() + button.width(), abs=1)
    if width < 480:
        label_pos = label.mapToItem(row, QPointF(0, 0))
        assert status_pos.y() >= label_pos.y() + label.height()
        assert status_pos.x() == pytest.approx(button_pos.x(), abs=1)
    else:
        assert status_pos.x() > row.width() / 2
    assert view.warnings == []


def test_settings_high_dpi_short_window_layout(create_view):
    # Qt samples scale environment variables while creating QApplication. Run
    # this scenario in a fresh process to exercise real 200% scaling.
    if os.environ.get("SOLIN_SETTINGS_DPI_TEST") != "1":
        environment = dict(os.environ, QT_SCALE_FACTOR="2", SOLIN_SETTINGS_DPI_TEST="1")
        with tempfile.TemporaryDirectory(prefix="solin-settings-dpi-") as basetemp:
            result = subprocess.run(
                [sys.executable, "-m", "pytest", __file__, "-k", "test_settings_high_dpi_short_window_layout",
                 "-q", f"--basetemp={basetemp}"],
                env=environment, capture_output=True, text=True, timeout=45,
            )
        assert result.returncode == 0, result.stdout + result.stderr
        return
    view = create_view(width=840, height=320)
    assert view.widget.devicePixelRatioF() >= 2
    assert view.root.width() == 840
    view.navigation.openSection("projection", "yeartext", "yeartextReference")
    _settle(view)
    row = _find(view.root, "setting_yeartextReference")
    assert row is not None and row.isVisible()
    position = row.mapToItem(view.root, QPointF(0, 0))
    assert 0 <= position.y() < view.root.height()
    assert row.width() + position.x() <= view.root.width() + 1
    assert view.warnings == []


def test_page_scroll_and_rapid_navigation_are_preserved(create_view):
    view = create_view(width=1000, height=360)
    view.navigation.openSection("media", "", "")
    _settle(view)
    flickable = _find(view.root, "settingsPageViewport")
    flickable.setProperty("contentY", 80.0)
    _settle(view)
    assert view.navigation.scrollPosition("media") == pytest.approx(80, abs=1)
    for name in ("projection", "integrations", "about", "media"):
        view.navigation.openSection(name, "", "")
    _settle(view)
    assert view.navigation.currentSection["id"] == "media"
    flickable = _find(view.root, "settingsPageViewport")
    assert flickable.property("contentY") == pytest.approx(80, abs=1)
    assert view.warnings == []


def test_settings_page_scrolls_with_a_mouse_drag(create_view):
    view = create_view(width=1000, height=360)
    view.navigation.openSection("media", "", "")
    _settle(view)
    page = _find(view.root, "settingsPage")
    flickable = _find(view.root, "settingsPageViewport")
    assert flickable.property("contentHeight") > page.height()
    start = page.mapToItem(view.root, page.width() / 2, page.height() - 24)
    end = page.mapToItem(view.root, page.width() / 2, 72)
    mouse_drag(view.widget, start.toPoint(), end.toPoint())
    _settle(view)
    assert flickable.property("contentY") > 20


def test_compact_section_header_stays_fixed_while_content_scrolls(create_view):
    view = create_view(width=480, height=360)
    view.navigation.openSection("media", "", "")
    _settle(view)
    page = _find(view.root, "settingsPage")
    header = _find(page, "settingsCompactHeader")
    viewport = _find(page, "settingsPageViewport")
    title = next(item for item in _items(header) if item.property("text") == "Media and files")
    description = next(
        item for item in _items(header)
        if item.property("text") == "Playback, downloads and folders"
    )
    assert header.isVisible() and title.isVisible() and description.isVisible()
    assert header.mapToItem(page, QPointF(0, 0)).y() == pytest.approx(0, abs=1)
    assert viewport.mapToItem(page, QPointF(0, 0)).y() == pytest.approx(header.height(), abs=1)
    viewport.setProperty("contentY", 90.0)
    _settle(view)
    assert viewport.property("contentY") == pytest.approx(90, abs=1)
    assert header.mapToItem(page, QPointF(0, 0)).y() == pytest.approx(0, abs=1)
    assert 0 <= title.mapToItem(header, QPointF(0, 0)).y() < header.height()
    assert view.warnings == []


def test_section_scrollbar_has_a_dedicated_gutter(create_view):
    view = create_view(width=1000, height=360)
    sections = _find(view.root, "settingsSections")
    first = _find(view.root, "settingsSection_appearance")
    assert sections.property("scrollbarGutter") >= 12
    assert first.width() <= sections.width() - sections.property("scrollbarGutter")


def test_settings_button_uses_pointing_cursor(create_view):
    view = create_view(width=1000, height=740)
    row = _find(view.root, "setting_themeId")
    button = _control(row, "SettingsButton")
    position = button.mapToItem(
        view.root, QPointF(button.width() / 2, button.height() / 2)
    )
    mouse_move(view.widget, position.toPoint())
    _wait_until(lambda: view.widget.cursor().shape() == Qt.CursorShape.PointingHandCursor)
    assert view.widget.cursor().shape() == Qt.CursorShape.PointingHandCursor
    mouse_move(view.widget, QPointF(1, 1).toPoint())
    _wait_until(lambda: view.widget.cursor().shape() == Qt.CursorShape.ArrowCursor)
    assert view.widget.cursor().shape() == Qt.CursorShape.ArrowCursor


def test_rejected_remote_enable_restores_toggle_state(create_view):
    view = create_view(width=1000, height=740)
    view.navigation.openSection("remote", "", "")
    view.domains["remote"].reject_enable = True
    _settle(view)
    row = _find(view.root, "setting_enabled")
    toggle = _control(row, "Switch")
    assert not toggle.property("checked")
    position = toggle.mapToItem(
        view.root, QPointF(toggle.width() / 2, toggle.height() / 2)
    )
    mouse_click(view.widget, Qt.MouseButton.LeftButton, pos=position.toPoint())
    _settle(view)
    assert view.domains["remote"].state["enabled"] is False
    assert toggle.property("checked") is False
    host_error = _find(view.root, "groupError_remote")
    assert host_error is not None and host_error.isVisible()
    assert host_error.property("text") == "Configuration required."
    view.domains["remote"].reject_enable = False
    view.domains["remote"].publish(enabled=True, remoteError="")
    _settle(view)
    assert toggle.property("checked") is True
    assert not host_error.isVisible()


def test_remote_contextual_notices_render_inside_their_owning_groups_and_setup_dialog(
    create_view,
):
    view = create_view(width=1000, height=900)
    domain = view.domains["remote"]
    view.navigation.expand("mediaCredentials", True)
    view.navigation.expand("timerCredentials", True)
    view.navigation.openSection("remote", "", "")
    _settle(view)

    domain.publish(
        enabled=True,
        feedback="legacy-bottom-notice-must-not-render",
        feedbackKind="error",
        remoteFeedback="Host active",
        mediaError="Media credentials required",
        mediaCredentialsError="Media password mismatch",
        timerError="Timer credentials required",
        timerCredentialsFeedback="Saved",
    )
    _settle(view)

    assert not any(
        item.isVisible() and item.property("text") == "legacy-bottom-notice-must-not-render"
        for item in _items(view.root)
    )

    expected = (
        ("groupFeedback_remote", "groupBody_remote", "Host active"),
        ("groupError_remoteMedia", "groupBody_remoteMedia", "Media credentials required"),
        ("groupError_mediaCredentials", "groupBody_mediaCredentials", "Media password mismatch"),
        ("groupError_remoteTimer", "groupBody_remoteTimer", "Timer credentials required"),
        ("groupFeedback_timerCredentials", "groupBody_timerCredentials", "Saved"),
    )
    for notice_name, body_name, expected_text in expected:
        notice = _find(view.root, notice_name)
        body = _find(view.root, body_name)
        assert notice is not None and body is not None, notice_name
        assert body.isAncestorOf(notice), notice_name
        assert notice.isVisible(), notice_name
        assert notice.property("text") == expected_text
        # The notice can become visible before its parent layout applies the new height.
        wait_until(
            lambda body=body, notice=notice: _expanded_body_settled(body)
            and body.boundingRect().adjusted(0, 0, 1, 1).contains(
                notice.mapRectToItem(body, notice.boundingRect())
            ),
            description=f"{notice_name} to fit inside the expanded {body_name}",
        )

    # Media error renders above the nested Media credentials card and well above Timer.
    media_error = _find(view.root, "groupError_remoteMedia")
    media_creds = _find(view.root, "group_mediaCredentials")
    timer_group = _find(view.root, "group_remoteTimer")
    assert (
        media_error.mapToItem(view.root, QPointF(0, media_error.height())).y()
        <= media_creds.mapToItem(view.root, QPointF(0, 0)).y() + 1
    )
    assert (
        media_error.mapToItem(view.root, QPointF(0, media_error.height())).y()
        < timer_group.mapToItem(view.root, QPointF(0, 0)).y()
    )

    domain.publish(
        qrDestination="setup",
        qrAddress=REMOTE_SETUP_URL,
        verificationCode="1234 · 5678",
        setupFeedback="Certificate saved.",
        setupFeedbackKind="success",
    )
    _settle(view)
    window_root = view.widget.quickWindow().contentItem()
    setup_feedback = _find(window_root, "remoteSetupFeedback")
    assert setup_feedback is not None and setup_feedback.isVisible()
    assert setup_feedback.property("text") == "Certificate saved."
    assert view.warnings == []


def test_remote_setup_button_is_shared_and_copy_confirmation_stays_in_each_button(create_view):
    view = create_view(width=1000, height=900)
    view.navigation.openSection("remote", "", "")
    domain = view.domains["remote"]
    domain.publish(setupEnabled=True, mediaError="Media credentials required")
    _settle(view)

    setup = _control(_find(view.root, "setting_setupEnabled"), "SettingsButton")
    assert [
        item for item in _items(view.root)
        if item.isVisible() and "SettingsButton" in item.metaObject().className()
        and item.property("text") == setup.property("text")
    ] == [setup]
    assert QMetaObject.invokeMethod(setup, "clicked")
    assert domain.calls[-1] == ("openSetup",)
    dialog = view.root.findChild(QObject, "settingsRemoteAddressDialog")
    assert dialog is not None
    assert dialog.property("title") == setup.property("text")
    assert dialog.property("visible")
    domain.invoke("closeQr")
    _settle(view)

    media = _control(_find(view.root, "setting_mediaEndpoint"), "SettingsButton")
    timer = _control(_find(view.root, "setting_timerEndpoint"), "SettingsButton")
    media_label = _control(media, "QQuickText")
    timer_label = _control(timer, "QQuickText")
    idle_label = media_label.property("text")
    idle_width = media.width()
    assert idle_label == timer_label.property("text")

    domain.reject_copy = True
    assert QMetaObject.invokeMethod(media, "clicked")
    assert media_label.property("text") == idle_label

    domain.reject_copy = False
    assert QMetaObject.invokeMethod(media, "clicked")
    assert domain.calls[-1] == ("mediaEndpoint",)
    copied_label = media_label.property("text")
    assert copied_label and copied_label != idle_label
    assert media.width() == pytest.approx(idle_width, abs=1)
    assert timer_label.property("text") == idle_label
    assert _find(view.root, "groupError_remoteMedia").isVisible()
    assert not _find(view.root, "groupFeedback_remoteMedia").isVisible()

    assert QMetaObject.invokeMethod(timer, "clicked")
    assert domain.calls[-1] == ("timerEndpoint",)
    assert timer_label.property("text") == copied_label
    assert not _find(view.root, "groupFeedback_remoteTimer").isVisible()
    domain.publish(timerEndpoint="")
    assert timer_label.property("text") == idle_label
    assert not timer.isEnabled()
    _wait_until(lambda: media_label.property("text") == idle_label)
    assert view.warnings == []


@pytest.mark.parametrize("width", [360, 620, 1280])
@pytest.mark.parametrize(("scope", "open_action", "other_scope"), [
    ("media", "openMediaQr", "timer"),
    ("timer", "openTimerQr", "media"),
])
def test_remote_module_qr_actions_follow_their_own_scope(
    create_view, width, scope, open_action, other_scope,
):
    view = create_view(width=width, height=780)
    view.navigation.openSection("remote", "", "")
    domain = view.domains["remote"]
    domain.publish(**{f"{scope}QrEnabled": False})
    _settle(view)

    row = _find(view.root, f"setting_{scope}Endpoint")
    copy = _find(row, "settingsPrimaryAction")
    qr = _find(row, "settingsSecondaryAction")
    other_qr = _find(_find(view.root, f"setting_{other_scope}Endpoint"), "settingsSecondaryAction")
    assert qr.isVisible() and not qr.isEnabled()
    assert other_qr.isVisible() and other_qr.isEnabled()
    assert copy.isVisible() and copy.isEnabled()
    bounds = qr.mapRectToItem(row, qr.boundingRect())
    assert row.boundingRect().adjusted(0, 0, 1, 1).contains(bounds)
    assert not bounds.intersects(copy.mapRectToItem(row, copy.boundingRect()))

    address = domain.state[f"{scope}Endpoint"]
    domain.publish(**{f"{scope}QrEnabled": True, f"{other_scope}QrEnabled": False})
    _settle(view)
    assert qr.isEnabled() and not other_qr.isEnabled()
    assert qr.mapRectToItem(row, qr.boundingRect()) == bounds
    assert QMetaObject.invokeMethod(qr, "clicked")
    _settle(view)

    dialog = view.root.findChild(QObject, "settingsRemoteAddressDialog")
    assert domain.calls[-1] == (open_action,)
    assert dialog.property("visible")
    assert dialog.property("title") == QApplication.translate(
        "_RemoteControlWeb", f"Solin {scope.title()}"
    )
    assert dialog.findChild(QObject, "addressQrAddress").property("text") == address
    for name in ("remoteSetupFingerprint", "remoteSetupSaveCertificate", "remoteSetupDone",
                 "remoteSetupFeedback"):
        assert dialog.findChild(QObject, name) is None

    key_click(view.widget, Qt.Key.Key_Escape)
    _settle(view)
    assert domain.calls[-1] == ("closeQr",)
    assert not dialog.property("visible")
    assert view.warnings == []


def test_settings_secondary_action_without_a_gate_keeps_cancel_available(create_view):
    view = create_view()
    domain = view.domains["general"]
    domain.publish(yeartextDirty=False)
    view.navigation.openSection("projection", "", "")
    _settle(view)

    row = _find(view.root, "setting_yeartextDirty")
    save = _find(row, "settingsPrimaryAction")
    cancel = _find(row, "settingsSecondaryAction")
    assert not save.isEnabled()
    assert cancel.isEnabled()
    assert QMetaObject.invokeMethod(cancel, "clicked")
    assert domain.calls[-1] == ("cancelYeartext",)


def test_remote_qr_keeps_the_address_usable_when_generation_fails(create_view, tmp_path):
    view = create_view()
    domain = view.domains["remote"]
    domain.invoke("openMediaQr")
    domain.publish(qrBusy=True)
    _settle(view)

    window_root = view.widget.quickWindow().contentItem()
    image = _find(window_root, "addressQrImage")
    copy = _find(window_root, "addressQrCopy")
    assert not image.isVisible()
    assert copy.isEnabled()
    assert any(
        item.isVisible() and
        item.property("text") == QApplication.translate("SettingsWidget", "Generating QR code…")
        for item in _items(window_root)
    )

    failure = "QR generation failed."
    domain.publish(qrBusy=False, qrError=failure)
    _settle(view)
    assert not image.isVisible()
    assert copy.isEnabled()
    assert any(item.isVisible() and item.property("text") == failure for item in _items(window_root))

    png = QImage(16, 16, QImage.Format.Format_RGB32)
    png.fill(Qt.GlobalColor.white)
    source = tmp_path / "qr.png"
    assert png.save(str(source))
    domain.publish(qrImage=source.as_uri(), qrError="")
    _wait_until(image.isVisible)
    assert view.warnings == []


def _tab_to_remote_qr_copy(widget, copy):
    for _ in range(4):
        if copy.hasActiveFocus():
            return
        key_click(widget, Qt.Key.Key_Tab)
    assert copy.hasActiveFocus()


def _wait_for_copy_in_viewport(copy, viewport):
    wait_until(
        lambda: viewport.boundingRect().adjusted(-1, -1, 1, 1).contains(
            copy.mapRectToItem(viewport, copy.boundingRect())
        ),
        description=lambda: (
            f"the copy button to fit in {viewport.boundingRect()}. "
            f"Actual bounds: {copy.mapRectToItem(viewport, copy.boundingRect())}"
        ),
    )


@pytest.mark.usefixtures("all_controls_tab_focus")
@pytest.mark.parametrize("destination", ["setup", "media", "timer"])
def test_remote_qr_copy_confirmation_is_local_and_resets(create_view, destination):
    view = create_view(width=360, height=380)
    domain = view.domains["remote"]
    address = f"{REMOTE_ORIGIN}/remote/K7M4/{destination}/"
    domain.publish(qrDestination=destination, qrAddress=address)
    _settle(view)

    window_root = view.widget.quickWindow().contentItem()
    dialog = view.root.findChild(QObject, "settingsRemoteAddressDialog")
    field = _find(window_root, "addressQrAddress")
    copy = _find(window_root, "addressQrCopy")
    viewport = _find(window_root, "addressQrViewport")
    assert field.property("text") == address

    # Tabs can reach the copy button and reveal it even in a short window.
    _tab_to_remote_qr_copy(view.widget, copy)
    _wait_for_copy_in_viewport(copy, viewport)
    copy_bounds = copy.mapRectToItem(viewport, copy.boundingRect())
    idle_label = copy.property("displayedText")
    geometry = (dialog.property("height"), viewport.property("contentY"), copy_bounds)

    key_click(view.widget, Qt.Key.Key_Space)
    assert domain.calls[-1] == ("qrAddress",)
    assert copy.property("displayedText") == copy.property("confirmationText")
    assert copy.property("displayedText") != idle_label
    _settle(view)
    assert (
        dialog.property("height"), viewport.property("contentY"),
        copy.mapRectToItem(viewport, copy.boundingRect()),
    ) == geometry
    feedback = _find(window_root, "remoteSetupFeedback")
    assert feedback is None or not feedback.isVisible()

    domain.reject_copy = True
    key_click(view.widget, Qt.Key.Key_Space)
    assert copy.property("displayedText") == idle_label

    domain.reject_copy = False
    key_click(view.widget, Qt.Key.Key_Space)
    assert copy.property("displayedText") != idle_label
    domain.publish(qrAddress=address.replace("192.168.1.2", "192.168.1.3"))
    assert field.property("text") == domain.state["qrAddress"]
    assert copy.property("displayedText") == idle_label

    key_click(view.widget, Qt.Key.Key_Space)
    assert copy.property("displayedText") != idle_label
    # Model-driven invalidation must not dispatch a second dismissal.
    calls = domain.calls[:]
    domain.publish(qrDestination="")
    _settle(view)
    assert not dialog.property("visible")
    assert domain.calls == calls
    domain.publish(qrDestination=destination)
    _settle(view)
    assert copy.property("displayedText") == idle_label
    close = _find(window_root, "addressQrClose")
    assert QMetaObject.invokeMethod(close, "clicked")
    _settle(view)
    assert not dialog.property("visible")
    assert domain.calls[len(calls):] == [("closeQr",)]
    assert view.warnings == []


@pytest.mark.usefixtures("all_controls_tab_focus")
def test_remote_setup_reveals_focused_copy_after_layout_reflow(create_view):
    view = create_view(width=470, height=380)
    view.domains["remote"].publish(qrDestination="setup", qrAddress=REMOTE_SETUP_URL)
    _settle(view)

    window_root = view.widget.quickWindow().contentItem()
    copy = _find(window_root, "addressQrCopy")
    viewport = _find(window_root, "addressQrViewport")
    _tab_to_remote_qr_copy(view.widget, copy)
    _wait_for_copy_in_viewport(copy, viewport)

    # Rewrap the setup instructions while keeping the window height fixed.
    view.widget.resize(360, 380)
    _settle(view)
    assert copy.hasActiveFocus()
    _wait_for_copy_in_viewport(copy, viewport)
    assert view.warnings == []


def test_remote_page_has_no_manual_network_refresh_action(create_view):
    view = create_view(width=1000, height=740)
    view.navigation.openSection("remote", "", "")
    _settle(view)
    assert _find(view.root, "setting_statusMessage") is None
    assert all(
        row.get("action") != "refreshNetworks"
        for group in view.navigation.currentSection["groups"]
        for row in group["rows"]
    )


@pytest.mark.parametrize("width", [360, 1280])
def test_integrations_have_no_camera_fallback_control_or_search_result(create_view, width):
    view = create_view(width=width)
    view.navigation.openSection("integrations", "", "")
    _settle(view)
    assert _find(view.root, "setting_cameraEnabled") is None
    assert _find(view.root, "group_camera") is None
    view.navigation.search("camera")
    assert view.navigation.results == []
    assert view.warnings == []


def test_remote_setup_reserves_scrollbar_gutter_and_scrolls_with_mouse_drag(create_view):
    view = create_view(width=620, height=380)
    view.domains["remote"].publish(
        qrDestination="setup",
        qrAddress=REMOTE_SETUP_URL,
        verificationCode="123 456",
        fingerprint="AA:BB:CC:DD " * 12,
        fingerprintVisible=True,
    )
    _settle(view)
    window_root = view.widget.quickWindow().contentItem()
    dialog = view.root.findChild(QObject, "settingsRemoteAddressDialog")
    viewport = _find(window_root, "addressQrViewport")
    scrollbar = _find(window_root, "addressQrScrollBar")
    assert dialog is not None and dialog.property("visible") is True
    assert viewport is not None and scrollbar is not None
    assert viewport.property("contentHeight") > viewport.height()
    assert viewport.x() + viewport.width() + scrollbar.width() <= (
        viewport.parentItem().width() + 1
    )

    start = viewport.mapToScene(QPointF(viewport.width() / 2, viewport.height() - 20))
    end = viewport.mapToScene(QPointF(viewport.width() / 2, 50))
    mouse_drag(view.widget, start.toPoint(), end.toPoint())
    _settle(view)
    assert viewport.property("contentY") > 20
    assert view.warnings == []


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_remote_setup_fits_window_and_routes_dismissal_actions(create_view, theme):
    view = create_view(width=360, height=640, theme=theme)
    domain = view.domains["remote"]
    domain.publish(
        qrDestination="setup",
        qrAddress=REMOTE_SETUP_URL,
        verificationCode="123 456",
        fingerprint="AA:BB:CC:DD " * 12,
        fingerprintVisible=True,
    )
    _settle(view)
    dialog = view.root.findChild(QObject, "settingsRemoteAddressDialog")
    assert dialog is not None

    for width, height in [
        (360, 640),
        (480, 640),
        (839, 700),
        (840, 700),
        (1280, 800),
        (480, 360),
    ]:
        view.widget.resize(width, height)
        _settle(view)
        assert dialog.property("visible")
        assert 0 < dialog.property("width") <= width
        assert 0 < dialog.property("height") <= height
        for name in (
            "addressQrClose",
            "addressQrCopy",
            "remoteSetupSaveCertificate",
            "remoteSetupDone",
        ):
            button = dialog.findChild(QObject, name)
            assert button is not None
            assert button.property("height") >= 44

    domain.calls.clear()
    QMetaObject.invokeMethod(dialog, "close", Qt.ConnectionType.DirectConnection)
    _settle(view)
    assert domain.calls == [("closeQr",)]
    assert not dialog.property("visible")

    domain.publish(qrDestination="setup", qrAddress=REMOTE_SETUP_URL)
    _settle(view)
    assert dialog.property("visible")
    window_root = view.widget.quickWindow().contentItem()
    for name in ("remoteSetupSaveCertificate", "remoteSetupDone"):
        button = _find(window_root, name)
        assert button is not None and button.isVisible()
        position = button.mapToScene(QPointF(button.width() / 2, button.height() / 2))
        mouse_click(view.widget, Qt.MouseButton.LeftButton, pos=position.toPoint())
        _settle(view)
        if name == "remoteSetupSaveCertificate":
            assert domain.calls[-1] == ("saveCertificate",)
            assert dialog.property("visible")
    assert domain.calls == [("closeQr",), ("saveCertificate",), ("completeSetup",)]
    assert not dialog.property("visible")
    assert view.warnings == []


def test_compact_toggle_remains_beside_its_label(create_view):
    view = create_view(width=360)
    view.navigation.openSection("media", "playback", "startVideosPaused")
    _settle(view)
    row = _find(view.root, "setting_startVideosPaused")
    toggle = _control(row, "Switch")
    label = next(item for item in _items(row) if item.property("text") == "Start videos paused")
    label_position = label.mapToItem(row, QPointF(0, 0))
    toggle_position = toggle.mapToItem(row, QPointF(0, 0))
    assert toggle_position.y() < label_position.y() + label.height()
    assert toggle_position.y() + toggle.height() > label_position.y()
    assert toggle_position.x() >= label_position.x() + label.width()
    assert toggle_position.x() + toggle.width() <= row.width()
    assert view.warnings == []


def test_desktop_section_delegates_have_symmetric_padding(create_view):
    view = create_view(width=1280)
    pane = _find(view.root, "settingsNavigationPane")
    sections = _find(view.root, "settingsSections")
    delegates = [item for item in _items(sections)
                 if "ItemDelegate" in item.metaObject().className() and item.isVisible()]
    assert len(delegates) == 8
    for delegate in delegates:
        left = delegate.mapToItem(pane, QPointF(0, 0)).x()
        right = pane.width() - left - delegate.width()
        assert left == pytest.approx(20, abs=1)
        assert left == pytest.approx(right, abs=1)
    assert view.warnings == []


def test_wide_navigation_pane_contains_plain_title_search_and_sections(create_view):
    view = create_view(width=1280)
    pane = _find(view.root, "settingsNavigationPane")
    content = _find(view.root, "settingsContentPane")
    search = _find(view.root, "settingsSearch")
    sections = _find(view.root, "settingsSections")
    title = next(item for item in _items(pane) if item.property("text") == "Settings")

    for item in (title, search, sections):
        position = item.mapToItem(pane, QPointF(0, 0))
        assert 0 <= position.x() <= pane.width() - item.width()
        assert 0 <= position.y() <= pane.height() - item.height()
    search_top = search.mapToItem(pane, QPointF(0, 0)).y()
    header_icons = [
        item for item in _items(pane)
        if "SettingsIcon" in item.metaObject().className()
        and item.mapToItem(pane, QPointF(0, 0)).y() < search_top
    ]
    assert header_icons == []
    assert content.mapToItem(view.root, QPointF(0, 0)).x() == pytest.approx(
        pane.mapToItem(view.root, QPointF(0, 0)).x() + pane.width() + 12,
        abs=1,
    )
    assert view.warnings == []


def test_wide_search_results_stay_in_content_pane(create_view):
    view = create_view(width=1280)
    pane = _find(view.root, "settingsNavigationPane")
    view.navigation.search("websocket")
    _settle(view)
    results = _find(view.root, "settingsResults")
    assert results is not None and results.isVisible()
    assert results.mapToItem(view.root, QPointF(0, 0)).x() > (
        pane.mapToItem(view.root, QPointF(0, 0)).x() + pane.width()
    )
    assert _find(view.root, "settingsSearch").isVisible()
    assert _find(view.root, "settingsSections").isVisible()
    assert view.warnings == []


def test_noncollapsible_group_title_has_no_filled_header(create_view):
    view = create_view(width=1280)
    theme_button = _control(_find(view.root, "setting_themeId"), "SettingsButton")
    button_position = theme_button.mapToItem(
        view.root, QPointF(theme_button.width() / 2, theme_button.height() / 2)
    )
    mouse_move(view.widget, button_position.toPoint())
    _wait_until(lambda: view.widget.cursor().shape() == Qt.CursorShape.PointingHandCursor)
    assert view.widget.cursor().shape() == Qt.CursorShape.PointingHandCursor
    for group_name in ("appearance", "languages"):
        heading = _find(view.root, "groupHeading_" + group_name)
        assert heading.property("background") is None
        heading_position = heading.mapToItem(
            view.root, QPointF(heading.width() / 2, heading.height() / 2)
        )
        mouse_move(view.widget, heading_position.toPoint())
        _wait_until(lambda: view.widget.cursor().shape() == Qt.CursorShape.ArrowCursor)
        assert view.widget.cursor().shape() == Qt.CursorShape.ArrowCursor
        assert not _find(view.root, "groupSurface_" + group_name).isVisible()
        assert _find(view.root, "groupBodySurface_" + group_name).isVisible()
    assert view.warnings == []


def test_obs_encloses_nested_ndi_and_animates_expansion(create_view):
    view = create_view(width=1280, height=900)
    view.navigation.openSection("integrations", "", "")
    _settle(view)
    obs = _find(view.root, "group_obs")
    body = _find(view.root, "groupBody_obs")
    heading = _find(view.root, "groupHeading_obs")
    surface = _find(view.root, "groupSurface_obs")
    assert obs.property("expanded") is False
    assert body.height() == 0

    view.widget.raise_()
    view.widget.activateWindow()
    assert QTest.qWaitForWindowActive(view.widget, 2000)
    samples = []

    def sample():
        samples.append((
            body.property("animatedHeight"), body.property("targetHeight"), body.opacity()
        ))

    # Observe every property change, including frames delivered during the
    # click. Wall-clock sleeps can miss the start or the entire transition.
    body.animatedHeightChanged.connect(sample)
    body.opacityChanged.connect(sample)
    position = heading.mapToScene(QPointF(heading.width() / 2, heading.height() / 2))
    try:
        mouse_click(view.widget, Qt.MouseButton.LeftButton, pos=position.toPoint())
        _wait_until(lambda: obs.property("expanded") is True)
        _wait_until(lambda: _expanded_body_settled(body))
    finally:
        body.animatedHeightChanged.disconnect(sample)
        body.opacityChanged.disconnect(sample)
    # Layout can retarget the animation as the newly visible rows are polished.
    # Measure the animated value against its contemporaneous target, rather
    # than comparing an intermediate layout height with the final geometry.
    intermediate_heights = [height for height, target, opacity in samples
                            if height > 0 and height != pytest.approx(target) and 0 < opacity < 1]
    assert intermediate_heights, samples
    assert body.opacity() == pytest.approx(1)
    assert surface.height() == pytest.approx(obs.height(), abs=1)
    assert not _find(view.root, "groupBodySurface_obs").isVisible()

    view.navigation.search("Available NDI sources")
    result = next(result for result in view.navigation.results if result["key"] == "ndiSource")
    view.navigation.openSection(result["section"], result["group"], result["key"])
    # The ancestor follows the nested group's changing implicit height, so
    # both expansion animations must finish before checking containment.
    _wait_until(lambda: view.navigation.expanded("obs") and view.navigation.expanded("ndi"))
    ndi_body = _find(view.root, "groupBody_ndi")
    assert ndi_body is not None
    _wait_until(lambda: _expanded_body_settled(body) and _expanded_body_settled(ndi_body))
    assert view.navigation.expanded("obs") and view.navigation.expanded("ndi")
    ndi = _find(view.root, "group_ndi")
    assert ndi in list(_items(obs))
    assert ndi.property("expanded") is True
    for key in ("obsEnabled", "obsPort", "ndiEnabled", "ndiSource", "ndiStatus"):
        row = _find(view.root, "setting_" + key)
        assert row.isVisible()
        top_left = row.mapToItem(surface, QPointF(0, 0))
        assert top_left.x() >= 0 and top_left.y() >= 0
        assert top_left.x() + row.width() <= surface.width() + 1
        assert top_left.y() + row.height() <= surface.height() + 1
    assert view.warnings == []


def test_remote_credentials_expand_from_header_with_summary_and_keep_drafts(create_view):
    view = create_view(width=1280, height=900)
    view.domains["remote"].publish(
        mediaCredentialsSummary="Configured as operator",
        mediaPassword="draft",
    )
    view.navigation.openSection("remote", "", "")
    _settle(view)
    group = _find(view.root, "group_mediaCredentials")
    heading = _find(view.root, "groupHeading_mediaCredentials")
    body = _find(view.root, "groupBody_mediaCredentials")
    assert group.property("expanded") is False
    assert body.height() == 0
    assert any(item.property("text") == "Configured as operator" for item in _items(heading))
    assert _find(view.root, "setting_mediaCredentialsSummary") is None
    assert not any(item.property("text") == "Change" for item in _items(group))
    position = heading.mapToScene(QPointF(heading.width() / 2, heading.height() / 2))
    mouse_click(view.widget, Qt.MouseButton.LeftButton, pos=position.toPoint())
    _wait_until(lambda: _expanded_body_settled(body))
    _settle(view)
    assert group.property("expanded") is True
    for key in (
        "mediaUsername",
        "mediaPassword",
        "mediaPasswordConfirmation",
        "saveMediaCredentials",
    ):
        assert _find(view.root, "setting_" + key).isVisible()
    view.navigation.expand("mediaCredentials", False)
    _settle(view)
    view.navigation.search("Confirm password")
    result = next(
        result for result in view.navigation.results if result["key"] == "mediaPasswordConfirmation"
    )
    view.navigation.openSection(result["section"], result["group"], result["key"])
    _settle(view)
    assert _find(view.root, "group_mediaCredentials").property("expanded") is True
    assert view.domains["remote"].state["mediaPassword"] == "draft"
    assert view.domains["remote"].calls == []
    assert view.warnings == []


@pytest.mark.parametrize(("kind", "time_key"), [
    ("midweek", "midweekTime"),
    ("weekend", "weekendTime"),
])
def test_meeting_time_picker_requires_configured_day(create_view, kind, time_key):
    view = create_view(width=1000, height=740)
    domain = view.domains["general"]
    domain.publish(**{f"{kind}Day": -1, f"{kind}TimeEnabled": False})
    view.navigation.openSection("meetings", "schedule", time_key)
    _settle(view)
    button = _control(_find(view.root, f"setting_{time_key}"), "Button")

    assert button.property("enabled") is False
    position = button.mapToScene(QPointF(button.width() / 2, button.height() / 2))
    mouse_click(view.widget, Qt.MouseButton.LeftButton, pos=position.toPoint())
    QTest.keyClick(view.widget, Qt.Key.Key_Return)
    _settle(view)

    assert not any(obj.property("modal") is True and obj.property("visible") is True
                   for obj in view.root.findChildren(QObject))
    assert domain.calls == []
    assert view.warnings == []


def test_congregation_lookup_uses_shared_search_and_selection_controls(create_view):
    view = create_view(width=1000, height=740)
    view.navigation.openSection("meetings", "schedule", "congregationName")
    _settle(view)
    button = _control(_find(view.root, "setting_congregationName"), "Button")
    position = button.mapToScene(QPointF(button.width() / 2, button.height() / 2))
    mouse_click(view.widget, Qt.MouseButton.LeftButton, pos=position.toPoint())
    _settle(view)

    window_root = view.widget.quickWindow().contentItem()
    search = _find(window_root, "settingsCongregationSearch")
    results = _find(window_root, "settingsCongregationResults")
    assert search is not None and search.property("searchIcon") is True
    assert results is not None

    view.domains["general"].publish(congregationSuggestions=[{
        "guid": "congregation-id",
        "name": "Central",
        "label": "Central · São Paulo",
        "description": "Central",
    }])
    _settle(view)
    option = _find(window_root, "settingsCongregationOption_congregation-id")
    position = option.mapToScene(QPointF(option.width() / 2, option.height() / 2))
    mouse_click(view.widget, Qt.MouseButton.LeftButton, pos=position.toPoint())
    _settle(view)

    assert ("chooseCongregation", "congregation-id", "Central") in (
        view.domains["general"].calls
    )
    assert view.warnings == []


def test_meeting_time_picker_applies_clock_selection(create_view):
    view = create_view(width=1000, height=740)
    view.navigation.openSection("meetings", "schedule", "midweekTime")
    _settle(view)
    row = _find(view.root, "setting_midweekTime")
    button = _control(row, "Button")

    def click(item):
        position = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
        mouse_click(view.widget, Qt.MouseButton.LeftButton, pos=position.toPoint())
        _settle(view)

    click(button)
    assert any(obj.property("modal") is True and obj.property("visible") is True
               for obj in view.root.findChildren(QObject))
    window_root = view.widget.quickWindow().contentItem()
    clock = next(item for item in _items(window_root)
                 if item.property("hour") == 19 and item.property("minute") == 30)
    hour_buttons = [item for item in _items(clock)
                    if isinstance(item.property("displayValue"), int) and item.isVisible()]
    assert {item.property("displayValue") for item in hour_buttons} == set(range(24))
    assert not any(item.isVisible() and item.property("text") in {"AM", "PM"}
                   for item in _items(clock))
    radii = set()
    for item in hour_buttons:
        face = item.parentItem()
        center_x = item.x() + item.width() / 2 - face.width() / 2
        center_y = item.y() + item.height() / 2 - face.height() / 2
        radii.add(round((center_x ** 2 + center_y ** 2) ** 0.5))
    assert len(radii) == 2
    hour_button = next(item for item in hour_buttons if item.property("displayValue") == 21)
    click(hour_button)
    assert clock.property("hour") == 21
    assert clock.property("mode") == "minute"
    minute_button = next(item for item in _items(clock)
                         if item.property("displayValue") == 25 and item.isVisible())
    click(minute_button)
    assert clock.property("minute") == 25

    # Move the pointer while its button remains pressed: both stages must
    # update continuously, and hour selection advances only on release.
    click(_find(window_root, "clockHourMode"))
    face = _find(window_root, "clockFace")

    def dial_point(degrees, radius):
        angle = math.radians(degrees)
        return face.mapToScene(QPointF(
            face.width() / 2 + math.sin(angle) * radius,
            face.height() / 2 - math.cos(angle) * radius,
        )).toPoint()

    mouse_press(view.widget, Qt.MouseButton.LeftButton, pos=dial_point(0, 72))
    try:
        QApplication.processEvents()
        assert clock.property("hour") == 12
        assert clock.property("mode") == "hour"
        mouse_move(view.widget, dial_point(270, 72), delay=40)
        QApplication.processEvents()
        assert clock.property("hour") == 21
        assert clock.property("mode") == "hour"
    finally:
        mouse_release(view.widget, Qt.MouseButton.LeftButton, pos=dial_point(270, 72))
    _settle(view)
    assert clock.property("mode") == "minute"

    mouse_press(view.widget, Qt.MouseButton.LeftButton, pos=dial_point(0, 108))
    try:
        QApplication.processEvents()
        assert clock.property("minute") == 0
        mouse_move(view.widget, dial_point(90, 108), delay=40)
        QApplication.processEvents()
        assert clock.property("minute") == 15
        mouse_move(view.widget, dial_point(150, 108), delay=40)
        QApplication.processEvents()
        assert clock.property("minute") == 25
    finally:
        mouse_release(view.widget, Qt.MouseButton.LeftButton, pos=dial_point(150, 108))
    _settle(view)
    assert clock.property("minute") == 25
    apply_button = next(item for item in _items(window_root)
                        if item.property("text") == "Apply" and item.isVisible()
                        and "Button" in item.metaObject().className())
    click(apply_button)
    assert ("midweekTime", "21:25") in view.domains["general"].calls, (
        apply_button.mapToScene(QPointF(0, 0)), apply_button.width(), apply_button.height(),
        [(item.metaObject().className(), item.mapToScene(QPointF(0, 0)), item.width(), item.height())
         for item in _items(window_root) if item.isVisible() and item.clip()],
    )
    assert view.domains["general"].state["midweekTime"] == "21:25"
    assert not any(obj.property("modal") is True and obj.property("visible") is True
                   for obj in view.root.findChildren(QObject))
    assert view.warnings == []


def _release_entry(version, *, expanded=False, beta=False, installed=False):
    return dict(version=version, isBeta=beta, isInstalled=installed,
                html="<h2>Changes</h2>" + "<p>Readable release notes with wrapping and selection.</p>" * 24,
                language="en", expanded=expanded, compatibility="compatible",
                requirementsText="Requires glibc 2.43 or later.",
                releaseUrl=f"https://github.com/Solin-Software/Solin/releases/tag/{version}")


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("width", [360, 1000])
@pytest.mark.parametrize(
    "compatibility,requirements_text",
    [
        ("unverified", "Requires glibc 2.43 or later. Your version could not be detected; check before updating."),
        ("system_too_old", "Requires glibc 2.43 or later; detected 2.38."),
    ],
)
def test_about_requirements_remain_visible_and_download_page_is_explicit(
    create_view, theme, width, compatibility, requirements_text
):
    view = create_view(width=width, theme=theme)
    domain = view.domains["about"]
    entry = _release_entry("26.33.0")
    entry.update(
        compatibility=compatibility,
        requirementsText=requirements_text,
        html="<p>Complete notes remain available.</p>",
    )
    domain.publish(historyEntries=[entry], historyLoaded=True)
    view.navigation.openSection("about", "", "")
    _settle(view)
    requirements = _find(view.root, "releaseRequirements_26.33.0")
    assert requirements.isVisible()
    assert requirements.property("text") == entry["requirementsText"]
    assert requirements.height() >= requirements.property("contentHeight")
    assert _find(view.root, "releaseNotes_26.33.0") is None
    assert not any(call[0] == "openLink" for call in domain.calls)
    left = requirements.mapToItem(view.root, QPointF(0, 0)).x()
    assert left >= 0 and left + requirements.width() <= width

    heading = _find(view.root, "releaseHeading_26.33.0")
    heading.forceActiveFocus()
    key_click(view.widget, Qt.Key.Key_Right)
    _wait_until(lambda: _expanded_body_settled(_find(view.root, "releaseBody_26.33.0")))
    _settle(view)
    button = _find(view.root, "releaseDownload_26.33.0")
    assert button is not None and button.isVisible()
    button.forceActiveFocus()
    key_click(view.widget, Qt.Key.Key_Space)
    assert ("openLink", entry["releaseUrl"]) in domain.calls
    notes = _find(view.root, "releaseNotes_26.33.0")
    assert notes is not None and notes.isVisible()
    assert "Complete notes remain available." in notes.property("text")
    assert view.warnings == []


def test_about_unavailable_package_keeps_notes_without_offering_a_download(create_view):
    view = create_view(width=360)
    entry = _release_entry("26.33.0", expanded=True)
    entry.update(compatibility="unavailable", requirementsText="No download is available for this system.",
                 html="<p>Release notes remain readable.</p>")
    domain = view.domains["about"]
    domain.publish(historyEntries=[entry], historyLoaded=True)
    view.navigation.openSection("about", "", "")
    _wait_until(lambda: _expanded_body_settled(_find(view.root, "releaseBody_26.33.0")))
    _settle(view)
    assert _find(view.root, "releaseNotes_26.33.0").isVisible()
    assert _find(view.root, "releaseRequirements_26.33.0").isVisible()
    assert not _find(view.root, "releaseDownload_26.33.0").isVisible()
    assert not any(call[0] == "openLink" for call in domain.calls)
    assert view.warnings == []


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("width", [360, 1000])
def test_about_history_badges_expansion_and_append_preserve_scroll(create_view, theme, width):
    view = create_view(width=width, theme=theme)
    domain = view.domains["about"]
    assert domain.calls == []
    entries = [_release_entry("26.33.0-beta.2", beta=True, installed=True, expanded=True),
               _release_entry("26.32.0")]
    domain.publish(historyEntries=entries, historyLoaded=True, historyHasMore=True)
    view.navigation.openSection("about", "", "")
    _settle(view)
    assert ("activate",) in domain.calls
    assert _find(view.root, "aboutInstalledBeta").isVisible()
    assert _find(view.root, "releaseBadge_beta_26.33.0-beta.2").isVisible()
    assert _find(view.root, "releaseBadge_installed_26.33.0-beta.2").isVisible()
    assert _find(view.root, "releaseNotes_26.32.0") is None
    notes = _find(view.root, "releaseNotes_26.33.0-beta.2")
    assert notes is not None
    assert notes.property("readOnly") and notes.property("selectByMouse")
    assert QMetaObject.invokeMethod(notes, "selectAll")
    assert notes.property("selectedText")
    viewport = _find(view.root, "settingsPageViewport")
    viewport.setProperty("contentY", 100.0)
    _settle(view)
    position = viewport.property("contentY")
    assert position == pytest.approx(100, abs=1)
    domain.publish(historyEntries=entries + [_release_entry("26.31.0")])
    _settle(view)
    assert _find(view.root, "releaseNotes_26.33.0-beta.2") is notes
    assert notes.property("selectedText")
    assert viewport.property("contentY") == pytest.approx(position, abs=1)
    for item in _items(_find(view.root, "settingsReleaseHistory")):
        if item.objectName().startswith(("releaseHeading_", "releaseNotes_", "releaseBadge_")):
            left = item.mapToItem(view.root, QPointF(0, 0)).x()
            assert left >= -1, item.objectName()
            assert left + item.width() <= width + 1, item.objectName()

    heading = _find(view.root, "releaseHeading_26.32.0")
    heading.forceActiveFocus()
    key_click(view.widget, Qt.Key.Key_Right)
    _settle(view)
    assert _find(view.root, "releaseNotes_26.32.0") is not None
    assert _find(view.root, "releaseNotes_26.33.0-beta.2") is notes
    heading.forceActiveFocus()
    key_click(view.widget, Qt.Key.Key_Left)
    _wait_until(lambda: _find(view.root, "releaseNotes_26.32.0") is None)
    _settle(view)
    assert _find(view.root, "releaseNotes_26.32.0") is None
    assert view.warnings == []


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("width", [360, 1000])
def test_about_history_has_unified_animated_cards_before_the_final_disclaimer(create_view, theme, width):
    view = create_view(width=width, theme=theme)
    domain = view.domains["about"]
    domain.publish(historyLoaded=True, historyEntries=[_release_entry("26.32.0")])
    view.navigation.openSection("about", "", "")
    _settle(view)
    history = _find(view.root, "settingsReleaseHistory")
    disclaimer = _find(view.root, "aboutDisclaimer")
    filter_group = _find(view.root, "group_releaseHistory")
    assert filter_group.mapToItem(view.root, QPointF(0, filter_group.height())).y() <= (
        history.mapToItem(view.root, QPointF(0, 0)).y()
    )
    assert disclaimer.mapToItem(view.root, QPointF(0, 0)).y() >= (
        history.mapToItem(view.root, QPointF(0, history.height())).y()
    )

    heading = _find(view.root, "releaseHeading_26.32.0")
    surface = _find(view.root, "releaseSurface_26.32.0")
    body = _find(view.root, "releaseBody_26.32.0")
    assert surface is not None and body is not None
    assert body.clip() and body.height() == 0
    samples = []

    def sample():
        samples.append((body.property("animatedHeight"), body.property("targetHeight"), body.opacity()))

    body.animatedHeightChanged.connect(sample)
    try:
        heading.forceActiveFocus()
        key_click(view.widget, Qt.Key.Key_Right)
        _wait_until(lambda: _expanded_body_settled(body))
    finally:
        body.animatedHeightChanged.disconnect(sample)
    assert any(0 < height < target and 0 < opacity < 1
               for height, target, opacity in samples), samples
    _settle(view)
    notes = _find(view.root, "releaseNotes_26.32.0")
    for item in (heading, notes):
        top_left = item.mapToItem(surface, QPointF(0, 0))
        assert top_left.x() >= 0 and top_left.y() >= 0
        assert top_left.x() + item.width() <= surface.width() + 1
        assert top_left.y() + item.height() <= surface.height() + 1
    expanded_height = body.height()
    heading.forceActiveFocus()
    key_click(view.widget, Qt.Key.Key_Left)
    _wait_until(lambda: 0 < body.property("animatedHeight") < expanded_height)
    assert _find(view.root, "releaseNotes_26.32.0") is notes
    assert not notes.property("activeFocusOnTab")
    # Reversing a closing transition must reuse the live notes and their selection.
    key_click(view.widget, Qt.Key.Key_Right)
    _wait_until(lambda: _expanded_body_settled(body))
    assert _find(view.root, "releaseNotes_26.32.0") is notes
    key_click(view.widget, Qt.Key.Key_Left)
    _wait_until(lambda: body.property("animatedHeight") == 0 and not body.isVisible())
    _settle(view)
    assert _find(view.root, "releaseNotes_26.32.0") is None
    assert view.warnings == []


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_about_notes_links_follow_theme_and_keep_readable_font(create_view, theme):
    view = create_view(theme=theme)
    entry = _release_entry("26.32.0", expanded=True)
    entry["html"] = release_notes_html("Read the [release](https://example.com/release).")
    view.domains["about"].publish(historyLoaded=True, historyEntries=[entry])
    view.navigation.openSection("about", "", "")
    _settle(view)
    notes = _find(view.root, "releaseNotes_26.32.0")
    document = QTextDocument()
    document.setHtml(notes.property("text"))
    block = document.begin()
    anchors = []
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().isAnchor():
                anchors.append(fragment.charFormat())
            iterator += 1
        block = block.next()
    assert len(anchors) == 1
    assert anchors[0].foreground().color() == QColor(PALETTE.accent)
    assert anchors[0].font().pixelSize() == 14
    assert view.warnings == []


def test_about_toggles_are_searchable_independent_and_keep_beta_warning(create_view):
    view = create_view()
    for query, key in [("Receive beta", "betaUpdatesEnabled"),
                       ("Show beta", "includeBetaNotes")]:
        view.navigation.search(query)
        result = next(item for item in view.navigation.results if item["key"] == key)
        view.navigation.openSection(result["section"], result["group"], result["key"])
        _settle(view)
        row = _find(view.root, "setting_" + key)
        control = _control(row, "Switch")
        control.forceActiveFocus()
        key_click(view.widget, Qt.Key.Key_Space)
        assert (key, True) in view.domains["about"].calls
    domain = view.domains["about"]
    assert domain.state["betaUpdatesEnabled"] and domain.state["includeBetaNotes"]
    warning = _find(view.root, "setting_betaUpdatesEnabled")
    assert warning.isVisible() and warning.property("help")
    assert view.warnings == []


def test_about_history_loading_empty_error_retry_and_more_actions(create_view):
    view = create_view()
    domain = view.domains["about"]
    view.navigation.openSection("about", "", "")
    _settle(view)
    domain.publish(historyBusy=True)
    _settle(view)
    assert _find(view.root, "releaseHistoryLoading").isVisible()
    domain.publish(historyBusy=False, historyLoaded=True)
    _settle(view)
    assert _find(view.root, "releaseHistoryEmpty").isVisible()
    domain.publish(historyError="Offline")
    _settle(view)
    assert _find(view.root, "releaseHistoryError").isVisible()
    assert not _find(view.root, "releaseHistoryEmpty").isVisible()
    button = _find(view.root, "releaseHistoryRetry")
    button.forceActiveFocus()
    key_click(view.widget, Qt.Key.Key_Space)
    assert ("retry",) in domain.calls
    domain.publish(historyError="", historyHasMore=True,
                   historyEntries=[_release_entry("26.32.0")])
    _settle(view)
    button = _find(view.root, "releaseHistoryLoadMore")
    button.forceActiveFocus()
    key_click(view.widget, Qt.Key.Key_Space)
    assert ("loadMore",) in domain.calls
    assert view.warnings == []


def test_playback_devices_are_only_requested_for_native_meetings(tmp_path, monkeypatch):
    from threading import Event

    from PySide6.QtCore import QSettings

    from solin.core.foundation.settings_store import SettingsStore
    from solin.core.hosted_meeting.settings import HostedMeetingSettingsStore
    from solin.ui.qml.settings import hosted_meeting

    prefs = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(SettingsStore, "_settings", lambda self: prefs)
    store = HostedMeetingSettingsStore(SettingsStore.for_namespace("SolinTests", "devices"))
    requested = Event()
    monkeypatch.setattr(hosted_meeting, "list_playback_devices", lambda: requested.set() or [])
    domain = hosted_meeting.HostedMeetingSettings(store)
    domain.refresh_runtime()
    assert not requested.wait(0.1)
    domain.setValue("meetingProvider", "solin")
    assert requested.wait(2)
    requested.clear()
    domain.setValue("meetingProvider", "zoom")
    domain.refresh_runtime()
    assert not requested.wait(0.1)


def test_short_hosted_meeting_choices_are_inline_comboboxes(create_view):
    """Meeting links has two choices: a combobox in the row, not the searchable picker."""
    view = create_view(width=1280)
    domain = view.domains["meetingHosting"]
    domain.publish(solinHosting=True, linkMode="same", linkModeOptions=[
        {"value": "same", "label": "Same link for every meeting"},
        {"value": "per_meeting", "label": "A new link for each meeting"}])
    view.navigation.openSection("integrations", "meetingHosting", "linkMode")
    _settle(view)
    row = _find(view.root, "setting_linkMode")
    combo = _control(row, "ComboBox")
    assert combo.property("displayText") == "Same link for every meeting"
    QMetaObject.invokeMethod(combo, "activated", Q_ARG(int, 1))
    _settle(view)
    assert ("linkMode", "per_meeting") in domain.calls
    assert view.warnings == []
