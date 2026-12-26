import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// A lasting message about the page, with at most one action. Use a dialog when work cannot continue.
Rectangle {
    id: strip
    required property string text
    property string actionText
    signal triggered(int reason)
    signal dismissed()

    implicitWidth: row.implicitWidth + 16
    implicitHeight: row.implicitHeight + 8
    color: Theme.card
    radius: Theme.radius
    border.color: Theme.line
    // The message stays announced once even if the strip is reused for another one.
    onTextChanged: if (visible && text) message.Accessible.announce(text)
    onVisibleChanged: if (visible && text) message.Accessible.announce(text)

    RowLayout {
        id: row
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
        anchors.leftMargin: 14
        anchors.rightMargin: 4
        spacing: 8
        Label {
            id: message
            Layout.fillWidth: true
            Layout.topMargin: 6
            Layout.bottomMargin: 6
            text: strip.text
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.text
            Accessible.role: Accessible.AlertMessage
        }
        Button {
            id: action
            visible: !!strip.actionText
            text: strip.actionText
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onClicked: strip.triggered(visualFocus ? Qt.TabFocusReason : Qt.MouseFocusReason)
        }
        IconButton {
            glyph: "close"
            text: qsTranslate("ScenesPage", "Dismiss")
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onClicked: strip.dismissed()
        }
    }
}
