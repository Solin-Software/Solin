import QtQuick
import QtQuick.Layouts

// The commands of a flyout that keeps its changes until they are confirmed.
RowLayout {
    id: actions
    property bool acceptable: true
    signal accepted
    signal rejected

    spacing: 6
    uniformCellSizes: true

    EditDialog.ActionButton {
        objectName: "flyoutAccept"
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        text: qsTr("OK")
        highlighted: true
        enabled: actions.acceptable
        onClicked: actions.accepted()
    }
    EditDialog.ActionButton {
        objectName: "flyoutCancel"
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        text: qsTranslate("EditDialog", "Cancel")
        onClicked: actions.rejected()
    }
}
