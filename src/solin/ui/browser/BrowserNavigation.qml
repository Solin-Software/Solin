pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: nav
    required property var owner
    readonly property var web: owner.web
    readonly property real zoom: owner.preferences.browserZoom
    readonly property bool active: owner.interactive && !!web
    readonly property list<string> sequences: [addressKey.sequence, refreshKey.sequence,
        clearKey.sequence, ...zoomInKey.sequences, zoomOutKey.sequence, resetKey.sequence]
    spacing: 3
    function adjustZoom(delta: int) {
        owner.preferences.setBrowserZoom(Math.round(zoom * 10 + delta) / 10)
    }
    RowLayout {
        Layout.fillWidth: true
        spacing: 2
        IconButton {
            glyph: "chevron-left"
            text: qsTranslate("WindowHeader", "Back")
            enabled: !!nav.web?.canGoBack
            onClicked: nav.web.goBack()
        }
        IconButton {
            glyph: "chevron-right"
            text: qsTr("Forward")
            enabled: !!nav.web?.canGoForward
            onClicked: nav.web.goForward()
        }
        IconButton {
            glyph: nav.web?.loading ? "close" : "reload"
            text: nav.web?.loading ? qsTr("Stop loading") : qsTr("Reload (F5). Ctrl+F5 clears cookies for this site and reloads.")
            enabled: nav.owner.available && !nav.web?.pendingClear
            onClicked: nav.web.loading ? nav.web.stop() : nav.web.refresh(false)
        }
        IconButton {
            glyph: "home"
            text: qsTr("Watchtower Online Library")
            onClicked: nav.owner.navigate(nav.owner.browser.wol(nav.owner.language))
        }
        AppTextField {
            id: address
            objectName: "browserAddress"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.leftMargin: 6
            Layout.preferredHeight: 34
            placeholderText: qsTr("Search or enter an address")
            Accessible.name: placeholderText
            inputMethodHints: Qt.ImhUrlCharactersOnly | Qt.ImhNoPredictiveText
            onAccepted: nav.owner.navigate(text)
            onActiveFocusChanged: {
                if (focusReason === Qt.PopupFocusReason) return
                if (activeFocus) {
                    selectAll()
                } else {
                    deselect()
                    // A native page can take window focus without changing the Quick focus item.
                    // Let the next click acquire focus instead of restoring it before the press.
                    if (focusReason === Qt.ActiveWindowFocusReason) focus = false
                }
            }
            Keys.onEscapePressed: nav.owner.forceActiveFocus(Qt.OtherFocusReason)
            Binding {
                target: address
                property: "text"
                value: nav.web?.url.toString() ?? ""
                when: !address.activeFocus
                restoreMode: Binding.RestoreNone
            }
            DropArea {
                anchors.fill: parent
                onDropped: drop => {
                    if (drop.hasUrls || drop.hasText) {
                        nav.owner.navigate(drop.hasUrls ? drop.urls[0].toString() : drop.text)
                        drop.acceptProposedAction()
                    }
                }
            }
            ProgressBar {
                anchors.bottom: parent.bottom
                width: parent.width
                readonly property bool transferring: !!nav.owner.browser.media.busy
                visible: !!nav.web?.loading || !!nav.web?.pendingClear || transferring
                indeterminate: visible && (transferring || nav.web.loadProgress < 0 || !!nav.web.pendingClear)
                value: (nav.web?.loadProgress ?? 0) / 100
            }
        }
        ToolButton {
            Layout.leftMargin: 4
            visible: nav.zoom !== 1
            text: Math.round(nav.zoom * 100) + "%"
            font: Typography.secondaryStrong
            Accessible.name: qsTr("Reset zoom (%1)").arg(text)
            ToolTip.text: Accessible.name
            ToolTip.visible: hovered
            onClicked: nav.owner.preferences.setBrowserZoom(1)
        }
    }
    RowLayout {
        visible: !!nav.web?.warning
        Layout.fillWidth: true
        Label {
            Layout.fillWidth: true
            text: nav.web?.warning ?? ""
            color: Theme.text
            wrapMode: Text.WordWrap
        }
        IconButton {
            glyph: "close"
            text: qsTr("Dismiss")
            onClicked: nav.web.warning = ""
        }
    }
    Shortcut {
        id: addressKey
        sequence: "Ctrl+L"
        enabled: nav.active
        onActivated: {
            address.forceActiveFocus(Qt.ShortcutFocusReason)
            address.selectAll()
        }
    }
    Shortcut { id: refreshKey; sequence: "F5"; enabled: nav.active; onActivated: nav.web.refresh(false) }
    Shortcut { id: clearKey; sequence: "Ctrl+F5"; enabled: nav.active; autoRepeat: false; onActivated: nav.web.refresh(true) }
    Shortcut { id: zoomInKey; sequences: ["Ctrl++", "Ctrl+="]; enabled: nav.active; onActivated: nav.adjustZoom(1) }
    Shortcut { id: zoomOutKey; sequence: "Ctrl+-"; enabled: nav.active; onActivated: nav.adjustZoom(-1) }
    Shortcut { id: resetKey; sequence: "Ctrl+0"; enabled: nav.active; onActivated: nav.owner.preferences.setBrowserZoom(1) }
}
