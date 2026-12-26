pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
FocusScope {
    id: people
    required property var room
    property string target
    property string label
    component Person: RowLayout {
        id: row
        required property string device
        required property string name
        required property bool connected
        required property bool live
        required property bool canCall
        required property int nextSlot
        required property bool onStage
        required property bool hand
        property bool waiting: false
        spacing: 4
        Rectangle {
            implicitWidth: 30
            implicitHeight: 30
            radius: 15
            color: Theme.tint
            Label {
                anchors.centerIn: parent
                text: row.name.trim().slice(0, 1).toUpperCase()
                font: Typography.captionStrong
                color: Theme.accent
                textFormat: Text.PlainText
            }
        }
        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: row.name
            textFormat: Text.PlainText
            elide: Text.ElideRight
            color: row.waiting || row.connected ? Theme.text : Theme.muted
        }
        Button {
            visible: row.waiting
            text: qsTr("Admit")
            Accessible.name: text + " · " + row.name
            onClicked: people.room.admit(row.device)
        }
        IconButton {
            objectName: "roomLowerHand"
            visible: !row.waiting && row.hand
            glyph: "raised-hand-active"
            ink: Theme.accent
            text: qsTr("Lower hand") + " · " + row.name
            onClicked: people.room.lowerHand(row.device)
        }
        IconButton {
            objectName: "roomMic"
            visible: !row.waiting
            enabled: !row.nextSlot && (row.live || row.canCall)
            glyph: row.live || row.onStage ? "microphone" : "microphone-off"
            ink: row.live || row.onStage ? Theme.accent : Theme.muted
            text: (row.onStage ? qsTr("In spotlight") : row.live ? qsTr("Mute") : qsTr("Unmute")) + " · " + row.name
            onClicked: row.live ? people.room.done(row.device) : people.room.callOn(row.device)
        }
        IconButton {
            text: qsTr("More options") + " · " + row.name
            glyph: "more"
            onClicked: options.popup(this, 0, height)
            AppMenu {
                id: options
                MenuItem {
                    text: qsTr("Rename…")
                    onTriggered: {
                        people.target = row.device
                        nameField.text = row.name
                        rename.open()
                    }
                }
                MenuItem {
                    text: row.waiting ? qsTr("Decline") : qsTr("Remove from meeting")
                    onTriggered: {
                        people.target = row.device
                        people.label = row.name
                        remove.open()
                    }
                }
            }
        }
    }
    component Queue: AppListView {
        Layout.fillWidth: true
        Layout.minimumHeight: 0
        Layout.preferredHeight: Math.min(count, 3) * 42
        visible: count > 0
        reuseItems: false
    }
    ColumnLayout {
        anchors.fill: parent
        spacing: 4
        Queue {
            id: requests
            Layout.preferredHeight: Math.min(count, 2) * 42
            model: people.room.snapshot.staffRequests ?? []
            delegate: RowLayout {
                required property var modelData
                width: requests.availableWidth
                height: 42
                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: (parent.modelData.role === "stage" ? qsTr("Stage") : qsTr("Moderator")) + " · " + parent.modelData.name
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                }
                IconButton { glyph: "check"; text: qsTr("Approve device"); onClicked: people.room.approveStaff(parent.modelData.device) }
                IconButton { glyph: "close"; text: qsTr("Decline"); onClicked: people.room.refuseStaff(parent.modelData.device) }
            }
        }
        RowLayout {
            visible: lobby.count > 0
            Label { Layout.fillWidth: true; text: qsTr("Waiting room (%1)").arg(lobby.count); font: Typography.bodyStrong }
            Button { visible: lobby.count > 1; text: qsTr("Admit all"); onClicked: people.room.admitAll() }
        }
        Queue {
            id: lobby
            model: people.room.lobby
            delegate: Person { width: lobby.availableWidth; height: 42; waiting: true }
        }
        RowLayout {
            visible: hands.count > 0
            Label { Layout.fillWidth: true; text: qsTr("Raised hands (%1)").arg(hands.count); font: Typography.bodyStrong }
            Button { visible: hands.count > 1; text: qsTr("Lower all"); onClicked: people.room.lowerAllHands() }
        }
        Queue {
            id: hands
            model: people.room.hands
            delegate: Person { width: hands.availableWidth; height: 42 }
        }
        RowLayout {
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                font: Typography.secondaryStrong
                text: qsTr("%1 people on %2 devices").arg(people.room.snapshot.people ?? 0).arg(people.room.snapshot.devices ?? 0)
                wrapMode: Text.Wrap
            }
            IconButton {
                id: attendance
                text: countFeedback.running ? countFeedback.message : qsTr("Copy attendance")
                glyph: countFeedback.running ? (countFeedback.copied ? "check" : "close") : "copy"
                onClicked: countFeedback.report(people.room.copyCount())
                CopyFeedback { id: countFeedback; target: attendance }
            }
            IconButton {
                checked: !!people.room.snapshot.micsLocked
                glyph: checked ? "lock" : "unlock"
                text: checked ? qsTr("Unlock microphones") : qsTr("Lock microphones")
                onClicked: people.room.lockMics(!checked)
            }
        }
        Queue {
            id: attendees
            Layout.fillHeight: true
            Layout.preferredHeight: Math.max(80, people.height * 0.35)
            model: people.room.attendees
            delegate: Person { width: attendees.availableWidth; height: 42 }
        }
        Label {
            visible: !attendees.count
            Layout.fillWidth: true
            Layout.fillHeight: true
            text: qsTr("Waiting for participants")
            color: Theme.muted
            wrapMode: Text.Wrap
        }
    }
    EditDialog {
        id: rename
        title: qsTr("Rename participant")
        canSave: !!nameField.text.trim()
        contentItem: TextField { id: nameField; maximumLength: 80 }
        onAccepted: people.room.rename(people.target, nameField.text.trim())
    }
    EditDialog {
        id: remove
        title: qsTr("Remove participant?")
        canSave: true
        acceptText: qsTr("Remove")
        contentItem: DialogMessage { text: people.label }
        onAccepted: people.room.remove(people.target)
    }
}
