import QtQuick
import QtQuick.Controls.Basic

Button {
    id: control

    required property var theme
    property bool prominent: false
    property bool selected: false
    property string hint: ""

    leftPadding: 10
    rightPadding: 10
    implicitHeight: 34
    focusPolicy: Qt.StrongFocus
    Accessible.name: hint || text
    Accessible.selected: selected
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()

    ToolTip.text: hint
    ToolTip.visible: hint !== "" && (hovered || visualFocus)
    ToolTip.delay: 700

    contentItem: Text {
        text: control.text
        color: control.prominent ? control.theme.textOnAccent
            : control.selected ? control.theme.accentText : control.theme.textPrimary
        opacity: control.enabled || control.selected ? 1 : 0.45
        font.pixelSize: 13
        font.weight: Font.DemiBold
        elide: Text.ElideRight
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }

    background: Rectangle {
        radius: 6
        color: control.prominent
            ? (control.down ? control.theme.accentPressed
                : control.hovered ? control.theme.accentHover : control.theme.accent)
            : control.down ? control.theme.hoverStrong
            : control.hovered ? control.theme.hover
            : control.selected ? control.theme.accentTint : control.theme.surfaceAlt
        border.width: control.visualFocus ? 2 : 1
        border.color: control.visualFocus
            ? (control.prominent ? control.theme.textOnAccent : control.theme.accent)
            : control.prominent ? "transparent" : control.theme.border
    }
}
