pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

RowLayout {
    id: option
    required property string title
    required property string detail
    Layout.fillWidth: true
    spacing: 12

    ColumnLayout {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        spacing: 3
        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: option.title
            textFormat: Text.PlainText
            font: Typography.bodyStrong
            color: Theme.text
            wrapMode: Text.Wrap
        }
        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: option.detail
            textFormat: Text.PlainText
            font: Typography.secondary
            color: Theme.muted
            wrapMode: Text.Wrap
        }
    }
}
