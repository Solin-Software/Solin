import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

RowLayout {
    id: header
    objectName: "desktopBrowserHeader"

    required property Item page
    required property var theme
    property QtObject projection: null

    readonly property Item browser: page ? page.browser : null
    readonly property bool operational: browser !== null && browser.initializationState === "ready"
    property bool acquisitionFailed: false
    readonly property string projectionState: projection ? projection.state : acquisitionFailed ? "error" : "idle"
    readonly property bool projectionActive: projectionState === "starting"
        || projectionState === "waiting" || projectionState === "live"
    readonly property string projectionFeedback: {
        switch (projectionState) {
        case "starting": return qsTranslate("ScenesBridge", "Starting scene engine…")
        case "waiting": return qsTranslate("TalkThemeEditorWidget", "Projection is not ready yet.")
        case "error":
            if (projection && projection.errorCode === "busy")
                return qsTranslate("TalkThemeBridge", "Projection is currently protected.")
            if (!projection || projection.errorCode === "unavailable")
                return qsTranslate("ScenesBridge", "Scene engine unavailable")
            return qsTranslate("TalkThemeEditorWidget", "Projection is not ready yet.")
        default: return ""
        }
    }

    signal previewRequested()
    signal projectionRequested(var browser)

    spacing: 2

    component NavigationButton: ToolButton {
        id: button
        required property string glyph

        Layout.preferredWidth: 36
        Layout.fillHeight: true
        padding: 0
        Accessible.name: text
        ToolTip.visible: hovered && enabled
        ToolTip.text: text
        ToolTip.delay: 700

        contentItem: Text {
            text: button.glyph
            color: header.theme.textPrimary
            opacity: button.enabled ? 1 : 0.45
            font.pixelSize: 18
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }

        background: Rectangle {
            color: button.down ? header.theme.hoverStrong : button.hovered ? header.theme.hover : "transparent"
            border.width: button.visualFocus ? 2 : 0
            border.color: header.theme.accent
        }
    }

    NavigationButton {
        objectName: "desktopBrowserBack"
        glyph: "←"
        text: qsTranslate("MediaDestinationDialog", "Back")
        enabled: header.operational && header.browser.canGoBack
        onClicked: header.browser.goBack()
    }

    NavigationButton {
        objectName: "desktopBrowserForward"
        glyph: "→"
        text: qsTr("Forward")
        enabled: header.operational && header.browser.canGoForward
        onClicked: header.browser.goForward()
    }

    NavigationButton {
        objectName: "desktopBrowserReload"
        glyph: header.browser && header.browser.loading ? "×" : "↻"
        text: header.browser && header.browser.loading ? qsTranslate("AdvancedTimerPage", "Stop")
            : qsTranslate("AdvancedTimerPage", "Reload")
        enabled: header.operational
        onClicked: {
            if (header.browser.loading)
                header.browser.stop()
            else
                header.browser.reload()
        }
    }

    TextField {
        id: address
        objectName: "desktopBrowserAddress"

        property bool edited: false
        readonly property string errorMessage: header.page ? header.page.navigationError : ""

        function syncUrl() {
            if (!edited) {
                const current = header.browser ? header.browser.url.toString() : ""
                text = current === "about:blank" ? "" : current
            }
        }

        Layout.fillWidth: true
        Layout.preferredHeight: 30
        Layout.leftMargin: 4
        Layout.rightMargin: 2
        enabled: header.browser !== null && !header.page.unavailable
        leftPadding: 10
        rightPadding: 10
        color: header.theme.textPrimary
        placeholderTextColor: header.theme.textSecondary
        selectionColor: header.theme.accentMuted
        selectedTextColor: header.theme.textPrimary
        placeholderText: qsTranslate("BrowserWidget", "Paste or type a URL…")
        Accessible.name: placeholderText
        Accessible.description: errorMessage
        ToolTip.text: errorMessage
        ToolTip.visible: errorMessage !== "" && (activeFocus || hovered)
        selectByMouse: true

        background: Rectangle {
            radius: 4
            color: header.theme.bg
            border.color: address.activeFocus ? header.theme.accent : header.theme.borderChrome
        }

        onTextEdited: {
            edited = true
            header.page.navigationError = ""
        }
        onAccepted: {
            edited = false
            header.page.navigate(text)
        }
        Keys.onEscapePressed: event => {
            if (!edited)
                return
            edited = false
            syncUrl()
            event.accepted = true
        }

        Connections {
            target: header.browser
            function onUrlChanged() { address.syncUrl() }
        }
    }

    onBrowserChanged: address.syncUrl()

    NavigationButton {
        id: projectButton
        objectName: "desktopBrowserProject"
        glyph: header.projectionState === "error" ? "!" : header.projectionActive ? "■" : "▶"
        text: header.projectionActive ? qsTranslate("ProjectionBar", "Stop projection")
            : qsTranslate("BrowserWidget", "Project this tab live")
        enabled: header.projectionActive || header.operational
        Accessible.description: header.projectionFeedback
        ToolTip.text: header.projectionFeedback === "" ? text : header.projectionFeedback + "\n" + text
        ToolTip.visible: enabled && (hovered || visualFocus)
        background: Rectangle {
            color: projectButton.down ? header.theme.hoverStrong
                : header.projectionState === "live" ? header.theme.accentMuted
                : projectButton.hovered ? header.theme.hover : "transparent"
            border.width: projectButton.visualFocus ? 2 : 0
            border.color: header.theme.accent
        }
        Rectangle {
            visible: header.projectionState === "starting" || header.projectionState === "waiting"
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 3
            anchors.horizontalCenter: parent.horizontalCenter
            width: 12
            height: 2
            color: header.theme.accent
        }
        onClicked: {
            if (header.projectionActive) {
                header.projection.stop()
            } else if (header.projection) {
                header.projection.start(header.browser)
            } else {
                header.projectionRequested(header.browser)
                header.acquisitionFailed = header.projection === null
            }
        }
    }

    NavigationButton {
        objectName: "desktopBrowserPreview"
        Layout.rightMargin: 6
        glyph: "▣"
        text: qsTranslate("MonitorManagerPopup", "Windowed Preview")
        enabled: header.operational && header.browser.capabilities.snapshotStreaming
        onClicked: header.previewRequested()
    }

    Shortcut {
        sequence: "Ctrl+L"
        enabled: address.enabled
        onActivated: {
            address.forceActiveFocus(Qt.ShortcutFocusReason)
            address.selectAll()
        }
    }
}
