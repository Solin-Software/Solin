import QtQuick
import QtQuick.Controls.Basic

Button {
    id: control
    required property var theme
    property bool primary: false

    implicitHeight: 32
    leftPadding: 10
    rightPadding: 10
    font.pixelSize: 13

    contentItem: Text {
        text: control.text
        color: control.primary ? control.theme.accentText : control.theme.textPrimary
        font: control.font
        opacity: control.enabled ? 1 : 0.45
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }

    background: Rectangle {
        radius: 5
        color: control.down ? control.theme.hoverStrong : control.hovered ? control.theme.hover
            : control.primary ? control.theme.accentTint : "transparent"
        border.width: control.visualFocus ? 2 : control.primary ? 1 : 0
        border.color: control.visualFocus ? control.theme.accent : control.theme.borderChrome
    }
}
