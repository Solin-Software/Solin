pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
Item {
    id: host
    required property var room
    readonly property var info: room.info
    readonly property var calendar: Qt.locale(Qt.uiLanguage)
    readonly property string datePattern: calendar.dateFormat(Locale.ShortFormat).replace(/y+/g, "yyyy")
    property string selected: ""
    readonly property var meeting: info.upcoming?.find(m => m.id === selected)
    readonly property string url: selected ? meeting?.url ?? "" : info.invitationUrl ?? ""
    readonly property string password: selected ? meeting?.password ?? "" : info.password ?? ""
    function link(base: string, secret: string): string {
        return base && secret ? base + "#" + encodeURIComponent(secret) : base
    }
    function share(meetings: var): bool {
        return room.copy(meetings.filter(m => !m.cancelled && !!m.url)
                  .map(m => Qt.formatDateTime(new Date(m.startsAt), host.calendar.dateTimeFormat(Locale.ShortFormat))
                            + " · " + link(m.url, m.password)).join("\n"))
    }
    function confirmEnd() { confirm.mode = "end"; confirm.open() }
    function details() { status.open() }
    function connectionState(state: string): string {
        switch (state) {
        case "running":
        case "online": return qsTr("Connected")
        case "starting":
        case "connecting": return qsTr("Connecting…")
        case "restarting": return qsTr("Reconnecting…")
        case "refused": return qsTr("Connection refused")
        case "off": return qsTr("Local network")
        default: return qsTr("Unavailable")
        }
    }
    function removeMeeting(key: string) { selected = key; confirm.mode = "remove"; confirm.open() }
    function renew(key: string) { selected = key; confirm.mode = "renew"; confirm.open() }
    function invite(key: string) {
        selected = key
        invitations.open()
    }
    function schedule(item: var) {
        selected = item.id ?? ""
        const when = item.startsAt ? new Date(item.startsAt) : new Date()
        if (!item.startsAt)
            when.setHours(when.getHours() + 1, 0, 0, 0)
        day.text = when.toLocaleDateString(calendar, datePattern)
        time.value = Qt.formatTime(when, "HH:mm")
        scheduleError.visible = false
        scheduleDialog.open()
    }
    EditDialog {
        id: confirm
        property string mode
        title: mode === "end" ? qsTr("End the meeting for everyone?")
               : mode === "remove" ? qsTr("Remove meeting?") : qsTr("Replace invitation links?")
        acceptText: mode === "end" ? qsTr("End meeting") : mode === "remove" ? qsTr("Remove") : qsTr("Replace")
        canSave: true
        contentItem: DialogMessage {
            text: confirm.mode === "end" ? qsTr("All participants will be disconnected.")
                  : confirm.mode === "remove" ? qsTr("This meeting will no longer open automatically.")
                  : qsTr("Share the new invitations. Previously approved devices may need approval again.")
        }
        onAccepted: {
            if (mode === "end") host.room.end()
            else if (mode === "remove") host.room.removeMeeting(host.selected)
            else host.room.renew(host.selected)
        }
    }
    AppDialog {
        id: invitations
        objectName: "roomLinks"
        width: Math.min(490, parent.width - 32)
        title: qsTr("Invitations")
        footer: DialogFooter { text: qsTranslate("ProfileFlow", "Close") }
        contentItem: ColumnLayout {
            spacing: 12
            Label {
                Layout.fillWidth: true
                text: !host.url ? qsTr("No invitation is available yet.")
                    : qsTr("The participant link includes the meeting password.")
                wrapMode: Text.Wrap
                color: Theme.muted
            }
            Repeater {
                model: host.url ? [
                    {label: qsTr("Participant"), url: host.link(host.url, host.password)},
                    {label: qsTr("Stage"), url: host.url + "/s"},
                    {label: qsTr("Moderator"), url: host.url + "/m"}
                ] : []
                RowLayout {
                    id: inviteRow
                    required property var modelData
                    Label {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: inviteRow.modelData.label
                        font: Typography.bodyStrong
                        wrapMode: Text.Wrap
                    }
                    CopyButton {
                        objectName: "roomCopyLink"
                        label: qsTr("Copy link")
                        value: inviteRow.modelData.url
                        copyAction: () => host.room.copy(value)
                        Accessible.name: label + " · " + inviteRow.modelData.label
                    }
                    Button {
                        text: qsTr("QR code")
                        onClicked: {
                            code.address = inviteRow.modelData.url
                            code.title = inviteRow.modelData.label
                            host.room.showQr(code.address)
                            code.open()
                        }
                    }
                }
            }
            Label {
                visible: !!host.url
                text: qsTr("Password: %1").arg(host.password)
                textFormat: Text.PlainText
            }
            RowLayout {
                visible: !!host.url && (host.info.linkMode === "same" || !!host.selected || !!host.info.meetingId)
                Button {
                    text: qsTr("Change password…")
                    onClicked: { secret.clear(); changePassword.open() }
                }
                Button {
                    enabled: !host.room.active
                    text: qsTr("New link…")
                    onClicked: { invitations.close(); host.renew(host.selected) }
                }
            }
        }
    }
    AppDialog {
        id: code
        property string address
        width: Math.min(400, parent.width - 40)
        footer: DialogFooter { text: qsTranslate("ProfileFlow", "Close") }
        onClosed: { host.room.showQr(""); address = "" }
        contentItem: ColumnLayout {
            Image {
                Layout.alignment: Qt.AlignHCenter
                Layout.preferredWidth: Math.min(260, code.availableWidth, code.parent.height - 240)
                Layout.preferredHeight: Layout.preferredWidth
                fillMode: Image.PreserveAspectFit
                smooth: false
                source: host.room.qr === "failed" ? "" : host.room.qr
                BusyIndicator { anchors.centerIn: parent; running: !host.room.qr }
            }
            Label {
                Layout.fillWidth: true
                text: host.room.qr === "failed" ? qsTr("Couldn’t generate a QR code.") : code.address
                wrapMode: Text.WrapAnywhere
                textFormat: Text.PlainText
            }
        }
    }
    EditDialog {
        id: changePassword
        title: qsTr("Change password")
        canSave: secret.acceptableInput
        contentItem: TextField {
            id: secret
            placeholderText: qsTr("4 to 32 characters without spaces")
            validator: RegularExpressionValidator { regularExpression: /\S{4,32}/ }
        }
        onAccepted: {
            if (!host.room.password(host.selected || host.info.meetingId || "", secret.text))
                open()
        }
    }
    AppDialog {
        id: scheduleDialog
        objectName: "roomScheduleDialog"
        width: Math.min(420, parent.width - 32)
        title: host.selected ? qsTr("Change date and time") : qsTr("Add meeting")
        contentItem: ColumnLayout {
            RowLayout {
                TextField {
                    id: day
                    objectName: "roomScheduleDate"
                    Layout.fillWidth: true
                    Accessible.name: qsTr("Date")
                    placeholderText: host.datePattern
                    maximumLength: 24
                }
                TimePicker { id: time; value: "19:00"; onTimeEdited: next => value = next }
            }
            Label {
                id: scheduleError
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: qsTr("Check the date and time. Use %1 for the date.").arg(host.datePattern)
                color: Theme.recording
            }
        }
        footer: DialogButtonBox {
            Button {
                objectName: "roomScheduleSave"
                text: qsTr("Save")
                DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
                onClicked: {
                    const date = Date.fromLocaleDateString(host.calendar, day.text.trim(), host.datePattern)
                    if (!isNaN(date.getTime()) && host.room.schedule(host.selected, Qt.formatDate(date, "yyyy-MM-dd"), time.value))
                        scheduleDialog.accept()
                    else scheduleError.visible = true
                }
            }
            Button { text: qsTr("Cancel"); DialogButtonBox.buttonRole: DialogButtonBox.RejectRole }
        }
    }
    AppDialog {
        id: status
        width: Math.min(460, parent.width - 32)
        title: qsTr("Connection details")
        footer: DialogFooter { text: qsTranslate("ProfileFlow", "Close") }
        contentItem: ColumnLayout {
            Label { text: qsTr("Server: %1").arg(host.info.server || qsTr("Local network")); textFormat: Text.PlainText }
            Label { text: qsTr("Connection: %1").arg(host.connectionState(host.info.tunnel)) }
            Label { text: qsTr("Participant audio: %1").arg(host.connectionState(host.info.commenterAudio)) }
            Label {
                Layout.fillWidth: true
                visible: !!host.info.officialCount
                text: qsTr("Official attendance: %1").arg(host.info.officialCount?.people ?? 0)
            }
            Label {
                Layout.fillWidth: true
                text: (host.info.warnings ?? []).join("\n")
                textFormat: Text.PlainText
                wrapMode: Text.WrapAnywhere
                maximumLineCount: 6
                elide: Text.ElideRight
            }
        }
    }
}
