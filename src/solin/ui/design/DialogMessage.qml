import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Measure wrapped text at the width allocated by the dialog. A Label used
// directly as the popup content can re-enter Fluent's implicit height binding.
ColumnLayout {
    id: message
    required property string text

    Label {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        color: Theme.text
        text: message.text
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }
}
