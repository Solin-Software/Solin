import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

RowLayout {
    id: header
    objectName: "desktopBrowserHeader"

    required property Item page
    required property var theme

    readonly property Item browser: page ? page.browser : null
    readonly property bool operational: browser !== null && browser.initializationState === "ready"

    signal previewRequested()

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
