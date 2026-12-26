import QtQuick.Controls

Button {
    required property var room
    signal setupRequested()

    text: room.enabled ? qsTr("Open room") : qsTr("Set up room")
    highlighted: true
    enabled: !room.active && (!room.enabled || room.available)
    onClicked: room.enabled ? room.start("") : setupRequested()
}
