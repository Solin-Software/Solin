import QtQuick
import QtQuick.Layouts

Item {
    id: root
    required property var section
    property bool compact: false

    implicitHeight: compact ? 44 : titleBlock.implicitHeight

    RowLayout {
        anchors.fill: parent
        spacing: 12

        Loader {
            active: !root.compact
            visible: active
            Layout.minimumWidth: active ? 24 : 0
            Layout.preferredWidth: active ? 24 : 0
            Layout.maximumWidth: active ? 24 : 0
            Layout.preferredHeight: 24
            Layout.alignment: Qt.AlignVCenter
            sourceComponent: SettingsIcon {
                objectName: "settingsSectionTitleIcon"
                width: 24
                height: 24
                name: root.section.icon
            }
        }

        ColumnLayout {
            id: titleBlock
            Layout.fillWidth: true
            spacing: root.compact ? 2 : 6
            Text {
                Layout.fillWidth: true
                text: root.section.title
                color: appTheme.textPrimary
                font.pixelSize: root.compact ? 18 : 25
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
                verticalAlignment: Text.AlignVCenter
            }
            Text {
                Layout.fillWidth: true
                visible: text.length > 0
                text: root.section.description
                color: appTheme.textMuted
                font.pixelSize: root.compact ? 11 : 13
                wrapMode: Text.Wrap
            }
        }
    }
}
