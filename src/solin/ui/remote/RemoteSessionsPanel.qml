pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

ToolPanel {
    id: panel
    required property var remote
    readonly property var snapshot: remote.state
    readonly property var sessions: snapshot.sessions
    readonly property bool canDisconnectAll: sessions.length > 0 && !sessions.some(row => row.pending)
    entryFocus: disconnectAll

    component Detail: Label {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        textFormat: Text.PlainText
        color: Theme.muted
        font: Typography.secondary
        wrapMode: Text.Wrap
    }

    component SessionGroup: ColumnLayout {
        id: group
        required property string scope
        required property string title
        readonly property var rows: panel.sessions.filter(row => row.scope === scope)
        readonly property int viewers: scope === "timer" ? panel.snapshot.timerViewers : 0
        visible: rows.length || viewers || panel.snapshot[scope].qrEnabled
        Layout.fillWidth: true
        spacing: 8

        Detail {
            text: qsTr("%1 (%2)").arg(group.title).arg(group.rows.length)
            font: Typography.bodyStrong
            color: Theme.text
            Accessible.role: Accessible.Heading
        }
        Detail {
            objectName: "timerViewers"
            visible: group.viewers > 0
            text: qsTr("Fullscreen viewers without sign-in · %1").arg(group.viewers)
        }
        Detail {
            visible: !group.rows.length
            text: qsTr("No signed-in devices")
        }
        Repeater {
            // Keep controls mounted across activity and connection updates.
            model: group.rows.length
            delegate: Rectangle {
                id: device
                required property int index
                readonly property var session: group.rows[index]
                Layout.fillWidth: true
                implicitHeight: body.implicitHeight + 20
                radius: Theme.radius
                color: Theme.card
                border.color: Theme.line
                RowLayout {
                    id: body
                    anchors.centerIn: parent
                    width: parent.width - 20
                    spacing: 6
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 3
                        Detail {
                            text: device.session?.label || qsTr("Remote device")
                            font: Typography.bodyStrong
                            color: Theme.text
                            maximumLineCount: 2
                            elide: Text.ElideRight
                        }
                        Detail {
                            text: device.session?.pending ? qsTr("Disconnecting…")
                                : device.session?.connected ? qsTr("Connected now") : qsTr("Signed in")
                            color: device.session?.connected ? Theme.accent : Theme.muted
                        }
                        Detail {
                            text: [device.session?.address, device.session?.activity].filter(Boolean).join(" · ")
                            visible: !!text
                        }
                    }
                    IconButton {
                        objectName: "disconnectSession"
                        glyph: "sign-out"
                        text: qsTr("Disconnect %1").arg(device.session?.label ?? "")
                        enabled: !!device.session && !device.session.pending
                        onClicked: confirm.request(device.session.id)
                        Keys.onReturnPressed: click()
                        Keys.onEnterPressed: click()
                    }
                }
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 12
        Detail {
            text: panel.snapshot.statusMessage
            visible: !!text
            color: panel.snapshot.statusKind === "error" ? Theme.recording : Theme.muted
        }
        FormScrollPane {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            form: groups
            ColumnLayout {
                id: groups
                spacing: 16
                SessionGroup { scope: "media"; title: qsTranslate("Workspace", "Media") }
                SessionGroup { scope: "timer"; title: qsTranslate("Workspace", "Timer") }
            }
        }
        Detail {
            text: panel.snapshot.sessionError
            visible: !!text
            color: Theme.recording
            Accessible.role: Accessible.AlertMessage
        }
        EditDialog.ActionButton {
            id: disconnectAll
            objectName: "disconnectAll"
            Layout.fillWidth: true
            text: qsTr("Disconnect all")
            enabled: panel.canDisconnectAll
            onClicked: confirm.request("")
        }
    }

    EditDialog {
        id: confirm
        objectName: "confirmDisconnect"
        property string target
        property list<string> ids
        readonly property var device: panel.sessions.find(row => row.id === target)
        title: target ? qsTr("Disconnect this device?") : qsTr("Disconnect all devices?")
        acceptText: qsTr("Disconnect")
        canSave: panel.snapshot.enabled && (target ? !!device && !device.pending
            : panel.canDisconnectAll && ids.length === panel.sessions.length
                && panel.sessions.every(row => ids.includes(row.id)))
        onCanSaveChanged: if (visible && !canSave) reject()
        function request(id: string) {
            target = id
            ids = panel.sessions.map(row => row.id)
            if (canSave) open()
        }
        onAccepted: {
            if (!canSave) return
            if (target) panel.remote.disconnectSession(target)
            else panel.remote.disconnectAll()
        }
        contentItem: DialogMessage {
            text: confirm.target
                ? qsTr("%1 will need to sign in again.").arg(
                    [confirm.device?.label, confirm.device?.address].filter(Boolean).join(" · "))
                : qsTr("All signed-in devices will need to sign in again. Fullscreen viewers without a sign-in stay connected.")
        }
    }
}
