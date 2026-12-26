import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

RowLayout {
    id: summary
    required property var editor
    Layout.fillWidth: true
    Label {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        text: summary.editor.title
        textFormat: Text.PlainText
        elide: Text.ElideRight
        font: Typography.rowStrong
    }
    Label {
        color: Theme.muted
        text: qsTr("Total %1").arg(Duration.format(summary.editor.total))
        font: Typography.tabular
    }
}
