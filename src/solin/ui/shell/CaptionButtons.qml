pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Row {
    id: buttons
    required property real buttonWidth
    required property int hoveredButton
    readonly property bool maximized: Window.window?.visibility === Window.Maximized

    // Ordered from the right edge, as in the Windows hit test.
    component CaptionButton: AbstractButton {
        id: button
        required property int slotIndex
        readonly property bool hot: down || buttons.hoveredButton === slotIndex
        readonly property color ink: hot && slotIndex === 0 ? "white" : Theme.text
        width: buttons.buttonWidth
        height: buttons.height
        focusPolicy: Qt.NoFocus
        Accessible.name: text
        background: HoverSurface {
            hovered: button.hot
            hoverColor: button.slotIndex === 0 ? "#c42b1c" : Theme.hover
            opacity: button.down ? 0.75 : 1
        }
    }

    CaptionButton {
        id: minimize
        slotIndex: 2
        text: qsTr("Minimize")
        onClicked: Window.window.showMinimized()
        Rectangle {
            anchors.centerIn: parent
            width: 10
            height: 1
            color: minimize.ink
        }
    }

    CaptionButton {
        id: maximize
        slotIndex: 1
        text: buttons.maximized ? qsTr("Restore") : qsTr("Maximize")
        onClicked: buttons.maximized ? Window.window.showNormal() : Window.window.showMaximized()
        Item {
            anchors.centerIn: parent
            width: 10
            height: 10
            Rectangle {
                visible: buttons.maximized
                anchors.right: parent.right
                width: 8
                height: 8
                radius: 1
                border.color: maximize.ink
                color: "transparent"
            }
            HoverSurface {
                anchors.bottom: parent.bottom
                width: buttons.maximized ? 8 : 10
                height: width
                radius: 1
                border.color: maximize.ink
                hovered: maximize.hot
                baseColor: Theme.frame
            }
        }
    }

    CaptionButton {
        id: closeButton
        slotIndex: 0
        text: qsTr("Close")
        onClicked: Window.window.close()
        Repeater {
            model: [45, -45]
            Rectangle {
                required property int modelData
                anchors.centerIn: parent
                anchors.alignWhenCentered: false
                width: 14
                height: 1
                antialiasing: true
                rotation: modelData
                color: closeButton.ink
            }
        }
    }
}
