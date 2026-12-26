pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"
import "../scenes"

AppPage {
    id: page
    objectName: "roomPage"
    required property var room
    required property var editor
    signal pinRequested(bool pinned)
    signal scenesRequested()
    readonly property bool audioOnly: room.config.quality === "audio"
    readonly property bool compact: width < 790
    readonly property bool showingPeople: room.live && (!compact || switcher.currentIndex === 1)
    function showParticipants(keyboard: bool) {
        const reason = keyboard ? Qt.TabFocusReason : Qt.MouseFocusReason
        if (compact && !showingPeople) {
            participants.revealReason = reason
            switcher.setCurrentIndex(1)
        } else {
            participants.focusPanel(reason)
        }
    }
    titleBadge: qsTr("Beta")
    subtitle: room.active ? room.status : ""
    component HeaderButton: Button {
        display: page.compact ? AbstractButton.IconOnly : AbstractButton.TextBesideIcon
        ToolTip.visible: page.compact && (hovered || visualFocus)
        ToolTip.text: text
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    }
    headerControls: [
        HeaderButton {
            objectName: "roomScenes"
            text: qsTr("Room scenes")
            icon.source: Theme.icon("scenes")
            onClicked: page.scenesRequested()
        },
        HeaderButton {
            objectName: "roomInvites"
            text: qsTr("Invitations")
            icon.source: Theme.icon("people")
            visible: page.room.enabled
            onClicked: dialogs.invite("")
        },
        IconButton {
            objectName: "roomSettings"
            text: qsTr("Room settings")
            glyph: "settings"
            onClicked: settings.edit(false)
        },
        IconButton {
            visible: page.room.active
            text: qsTr("End meeting")
            glyph: "hang-up"
            ink: Theme.recording
            enabled: page.room.info.state !== "ending"
            onClicked: dialogs.confirmEnd()
        }
    ]
    subheader: PageTabs {
        id: switcher
        objectName: "roomSwitcher"
        visible: page.compact && page.room.live
        titles: [qsTr("Broadcast"), qsTr("Participants")]
    }
    RoomSettings { id: settings; room: page.room }
    RoomActions { id: dialogs; room: page.room }

    RowLayout {
        anchors.fill: parent
        spacing: 0
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.margins: Theme.pageInset
            visible: !page.compact || !page.showingPeople
            spacing: 10
            Loader {
                active: page.room.live && !page.audioOnly
                visible: active
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumWidth: 0
                Layout.minimumHeight: 0
                sourceComponent: Item {
                    SceneFeed {
                        anchors.centerIn: parent
                        width: Math.min(parent.width, parent.height * 16 / 9)
                        height: width * 9 / 16
                        editor: page.editor
                        sceneId: page.room.programFeed
                        objectName: "roomProgram"
                    }
                }
            }
            Label {
                visible: page.room.live && page.audioOnly
                objectName: "roomAudioOnly"
                Layout.fillWidth: true
                Layout.fillHeight: true
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                text: qsTr("Audio only")
                font: Typography.panelTitle
                color: Theme.muted
            }
            RowLayout {
                visible: page.room.live
                Layout.fillWidth: true
                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: page.room.outputStatus
                    color: page.room.info.output === "live" ? Theme.accent : Theme.recording
                    elide: Text.ElideRight
                }
                Button {
                    visible: page.room.groups.live
                    text: qsTr("End spotlight")
                    onClicked: page.room.groups.stop()
                }
                Button { text: qsTr("Details"); onClicked: dialogs.details() }
            }
            ColumnLayout {
                visible: page.room.live
                Layout.fillWidth: true
                spacing: 5
                component Meter: RowLayout {
                    required property string label
                    required property real db
                    Layout.fillWidth: true
                    Label {
                        text: parent.label
                        Layout.preferredWidth: 110
                        elide: Text.ElideRight
                        font: Typography.secondary
                    }
                    ProgressBar {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        from: -60
                        to: 0
                        value: parent.db
                        Accessible.name: parent.label
                    }
                    Label {
                        text: parent.db > -60 ? Math.round(parent.db) + " dB" : "—"
                        Layout.preferredWidth: 55
                        horizontalAlignment: Text.AlignRight
                        color: Theme.muted
                        font: Typography.caption
                    }
                }
                Meter { label: qsTr("Hall"); db: page.room.levels.hall ?? -60 }
                Meter { label: qsTr("Broadcast"); db: page.room.levels.program ?? -60 }
            }
            RoomSchedule {
                Layout.fillWidth: true
                Layout.fillHeight: true
                visible: !page.room.live
                room: page.room
                actions: dialogs
                onSetupRequested: settings.edit(true)
            }
            Label {
                Layout.fillWidth: true
                visible: !!text
                text: page.room.error
                wrapMode: Text.Wrap
                color: Theme.recording
                textFormat: Text.PlainText
            }
        }
        Rectangle { visible: page.showingPeople && !page.compact; Layout.fillHeight: true; implicitWidth: 1; color: Theme.line }
        Loader {
            id: participants
            property int revealReason: Qt.NoFocusReason
            function focusPanel(reason: int) {
                (item as RoomPanel)?.entryFocus?.forceActiveFocus(reason)
            }
            onLoaded: {
                if (revealReason !== Qt.NoFocusReason)
                    focusPanel(revealReason)
                revealReason = Qt.NoFocusReason
            }
            onActiveChanged: if (!active) revealReason = Qt.NoFocusReason
            Layout.fillHeight: true
            Layout.fillWidth: page.compact
            Layout.preferredWidth: 340
            visible: active
            active: page.showingPeople && page.visible
            sourceComponent: RoomPanel {
                room: page.room
                editor: page.editor
                embedded: true
                onPinRequested: pinned => page.pinRequested(pinned)
            }
        }
    }
}
