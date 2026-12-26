pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../automations"

Rectangle {
    id: card
    required property var preferences
    required property var service
    required property var keys
    readonly property bool hasTarget: preferences.shareX >= 0 && preferences.shareY >= 0
    readonly property bool hasShortcut: service.accepts(preferences.shareHotkey)
    readonly property bool ready: service.supported && service.trusted && hasShortcut && hasTarget
    implicitHeight: fields.implicitHeight + 32
    color: Theme.card
    border.color: Theme.line
    radius: Theme.radius

    ColumnLayout {
        id: fields
        anchors.centerIn: parent
        width: parent.width - 40
        spacing: 14

        DialogOption {
            id: automatic
            title: qsTranslate("SettingsPage", "Share automatically")
            detail: !card.service.supported ? qsTr("On Linux, use an X11 session with xdotool installed.")
                  : !card.hasTarget || !card.hasShortcut ? qsTr("Set the Zoom shortcut and choose what to share before turning this on.")
                  : qsTr("Share visual media when a projection window is open. Sharing stops when the media closes.")
            Switch {
                objectName: "autoShare"
                Accessible.name: automatic.title
                Accessible.description: automatic.detail
                checked: card.preferences.autoShare
                enabled: checked || card.ready
                onToggled: card.preferences.setAutoShare(checked)
            }
        }
        DialogOption {
            id: permission
            visible: !card.service.trusted
            title: qsTr("Accessibility permission")
            detail: qsTr("Allow Solin to control the keyboard and mouse in macOS settings.")
            EditDialog.ActionButton {
                text: qsTr("Open settings")
                Accessible.description: permission.detail
                onClicked: card.service.openPermission()
            }
        }
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 1
            color: Theme.line
            visible: card.service.supported
        }
        DialogOption {
            id: shortcut
            visible: card.service.supported
            title: qsTranslate("SettingsPage", "Share shortcut")
            detail: qsTr("Use the same global shortcut that starts and stops sharing in Zoom.")
            EditDialog.ActionButton {
                objectName: "shareShortcut"
                // Key names come from Qt, so the binding follows the language explicitly.
                text: card.hasShortcut ? Qt.uiLanguage && card.keys.display(card.preferences.shareHotkey) : qsTranslate("ShortcutRecorder", "Record shortcut")
                Accessible.name: shortcut.title + " · " + text
                Accessible.description: shortcut.detail
                onClicked: {
                    editor.draft = card.preferences.shareHotkey
                    editor.open()
                }
            }
        }
        DialogOption {
            id: target
            visible: card.service.supported
            title: qsTranslate("SettingsPage", "Share target")
            detail: card.hasTarget ? qsTr("Click position: %1, %2. Choose again if the Zoom layout changes.")
                .arg(card.preferences.shareX).arg(card.preferences.shareY)
                : qsTr("Open the Zoom sharing dialog on your main display, then mark the screen or window to share.")
            EditDialog.ActionButton {
                objectName: "shareTarget"
                text: card.hasTarget ? qsTranslate("RecordingDialog", "Change…") : qsTr("Choose…")
                Accessible.name: target.title + " · " + text
                Accessible.description: target.detail
                onClicked: picker.active = true
            }
        }
    }

    EditDialog {
        id: editor
        objectName: "shareShortcutDialog"
        property string draft
        title: shortcut.title
        canSave: card.keys.assignable(draft) && card.service.accepts(draft)
        onVisibleChanged: if (visible) capture.begin()
        onAccepted: if (canSave) card.preferences.setShareHotkey(draft)
        contentItem: ColumnLayout {
            spacing: 12
            ShortcutRecorder {
                id: capture
                Layout.fillWidth: true
                keys: card.keys
                sequence: editor.draft
                acceptable: editor.canSave
                onCaptured: chord => editor.draft = chord
                onConfirmed: editor.accept()
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                color: Theme.muted
                text: editor.draft && !editor.canSave ? qsTr("This shortcut is unavailable. Try another combination.")
                                                     : capture.captureHelp || shortcut.detail
            }
        }
    }

    Loader {
        id: picker
        active: false
        sourceComponent: ShareTargetPicker {
            savedX: card.preferences.shareX
            savedY: card.preferences.shareY
            onPicked: (x, y) => card.preferences.setSharePosition(x, y)
            onClosing: picker.active = false
        }
    }
}
