import QtQuick
import QtQuick.Controls.Basic

Button {
    id: control

    required property var theme
    property string glyph: ""
    property bool choice: false
    property bool chosen: false

    implicitHeight: 34
    leftPadding: glyph === "" ? 12 : 6
    rightPadding: leftPadding
    Accessible.name: text
    Accessible.checkable: choice
    Accessible.checked: chosen
    ToolTip.visible: hovered && (glyph !== "" || label.truncated)
    ToolTip.text: text
    ToolTip.delay: 600

    contentItem: Text {
        id: label
        text: control.glyph || control.text
        color: control.theme.textPrimary
        textFormat: Text.PlainText
        font.pixelSize: control.glyph === "" ? 13 : 17
        font.weight: control.chosen ? Font.DemiBold : Font.Normal
        opacity: control.enabled ? 1 : 0.55
        elide: Text.ElideRight
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }

    background: Rectangle {
        radius: 5
        color: control.down ? control.theme.hoverStrong : control.chosen ? control.theme.accentTint
            : control.hovered ? control.theme.hover : "transparent"
        border.width: control.visualFocus ? 2 : control.chosen ? 1 : 0
        border.color: control.theme.accent
    }
}
