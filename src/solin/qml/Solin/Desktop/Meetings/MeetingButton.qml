import QtQuick
import QtQuick.Controls.Basic

Button {
    id: control

    required property var theme
    property bool emphasized: false

    implicitHeight: 32
    leftPadding: 10
    rightPadding: 10
    opacity: enabled ? 1 : 0.48
    hoverEnabled: true
    font.pixelSize: 13

    contentItem: Text {
        text: control.text
        font: control.font
        color: control.emphasized ? control.theme.textOnAccent : control.theme.textPrimary
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }

    background: Rectangle {
        radius: 6
        color: control.emphasized
            ? (control.down || control.hovered ? control.theme.accentHover : control.theme.accent)
            : (control.down || control.hovered ? control.theme.surfaceAlt : "transparent")
        border.color: control.visualFocus ? control.theme.accent : "transparent"
    }
}
