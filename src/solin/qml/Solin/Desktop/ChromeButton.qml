import QtQuick
import QtQuick.Controls.Basic

AbstractButton {
    id: control

    required property var theme
    required property string glyph
    property int iconSize: 18
    property int iconColumnWidth: width
    property bool selected: false
    property bool showLabel: false
    property bool showHint: !showLabel

    padding: 0
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.name: text

    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    ToolTip.visible: showHint && hovered && enabled && !down
    ToolTip.delay: 700
    ToolTip.text: text

    background: Rectangle {
        color: control.down ? control.theme.hoverStrong
            : control.hovered ? control.theme.hover
            : control.selected ? control.theme.accentTint : "transparent"

        Rectangle {
            visible: control.selected
            width: 3
            height: 20
            anchors.verticalCenter: parent.verticalCenter
            color: control.theme.accent
        }

        Rectangle {
            anchors.fill: parent
            visible: control.visualFocus
            color: "transparent"
            border.color: control.theme.accent
            border.width: 2
        }
    }

    contentItem: Item {
        clip: true
        opacity: control.enabled ? 1 : 0.45

        ShellIcon {
            width: control.iconSize
            height: width
            x: Math.round((control.iconColumnWidth - width) / 2)
            anchors.verticalCenter: parent.verticalCenter
            glyph: control.glyph
            ink: control.selected ? control.theme.accentText : control.theme.textSecondary
            fill: control.selected ? control.theme.accentMuted : "none"
        }

        Text {
            visible: control.showLabel
            x: control.iconColumnWidth + 8
            width: Math.max(0, parent.width - x - 8)
            anchors.verticalCenter: parent.verticalCenter
            text: control.text
            textFormat: Text.PlainText
            elide: Text.ElideRight
            color: control.selected ? control.theme.accentText : control.theme.textSecondary
            font.pixelSize: 14
            font.weight: Font.Medium
        }
    }
}
