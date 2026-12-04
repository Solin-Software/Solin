pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

Item {
    id: header

    required property string title
    property string subtitle: ""
    property Component icon
    property int sideMargin: 20
    property bool compact: false
    property alias actions: row.data

    implicitHeight: Math.max(70, row.implicitHeight + 16)

    RowLayout {
        id: row
        anchors.fill: parent
        anchors.leftMargin: header.sideMargin
        anchors.rightMargin: header.sideMargin
        spacing: header.compact ? 8 : 14

        Rectangle {
            Layout.preferredWidth: 40
            Layout.preferredHeight: 40
            Layout.alignment: Qt.AlignVCenter
            radius: 11
            readonly property color accent: appTheme.accent
            color: Qt.rgba(accent.r, accent.g, accent.b, 0.10)
            border.color: Qt.rgba(accent.r, accent.g, accent.b, 0.28)
            border.width: 1

            Loader {
                anchors.centerIn: parent
                width: 20
                height: 20
                sourceComponent: header.icon
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.alignment: Qt.AlignVCenter
            spacing: 2

            Text {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: header.title
                textFormat: Text.PlainText
                color: appTheme.textPrimary
                font.pixelSize: header.compact ? 18 : 20
                font.weight: Font.Bold
                wrapMode: Text.Wrap
                Accessible.role: Accessible.Heading
            }

            Text {
                Layout.fillWidth: true
                visible: header.subtitle !== ""
                text: header.subtitle
                textFormat: Text.PlainText
                color: appTheme.textMuted
                font.pixelSize: 12
                elide: Text.ElideRight
            }
        }
    }
}
