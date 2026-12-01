import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Frame {
    id: group

    required property var theme
    required property string title
    default property alias rows: fields.data

    padding: 14

    background: Rectangle {
        radius: 8
        color: group.theme.surfaceChrome
        border.color: group.theme.borderChrome
    }

    contentItem: ColumnLayout {
        spacing: 10

        Label {
            Layout.fillWidth: true
            text: group.title
            color: group.theme.textPrimary
            font.pixelSize: 15
            font.weight: Font.DemiBold
            wrapMode: Text.WordWrap
            Accessible.role: Accessible.Heading
        }

        ColumnLayout {
            id: fields
            Layout.fillWidth: true
            spacing: 8
        }
    }
}
