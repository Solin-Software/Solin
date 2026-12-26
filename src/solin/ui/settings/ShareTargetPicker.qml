pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Window
import "../design"

// The Zoom chooser is calibrated on the primary display. Quartz uses points,
// while Win32 and X11 receive desktop pixels.
InteractionWindow {
    id: picker
    objectName: "shareTargetPicker"
    required property int savedX
    required property int savedY
    signal picked(int x, int y)
    readonly property real scaleFactor: Qt.platform.os === "osx" ? 1 : screen.devicePixelRatio
    title: qsTranslate("SettingsPage", "Share target")
    flags: Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
    transientParent: null
    screen: Application.screens[0]
    x: screen.virtualX
    y: screen.virtualY
    width: screen.width
    height: screen.height
    color: "#62000000"
    Component.onCompleted: {
        show()
        raise()
        requestActivate()
    }
    Shortcut {
        sequence: "Escape"
        onActivated: picker.close()
    }
    MouseArea {
        id: pointer
        anchors.fill: parent
        cursorShape: Qt.CrossCursor
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onClicked: mouse => {
            if (mouse.button === Qt.LeftButton)
                picker.picked(Math.round(mouse.x * picker.scaleFactor), Math.round(mouse.y * picker.scaleFactor))
            picker.close()
        }
    }
    Rectangle {
        width: 42
        height: width
        radius: width / 2
        color: "transparent"
        border.width: 3
        border.color: "white"
        visible: picker.savedX >= 0 && picker.savedY >= 0
        x: picker.savedX / picker.scaleFactor - radius
        y: picker.savedY / picker.scaleFactor - radius
        Rectangle {
            anchors.centerIn: parent
            width: 7
            height: 7
            radius: 4
            color: "white"
        }
    }
    Label {
        anchors.horizontalCenter: parent.horizontalCenter
        y: pointer.mouseY < height + 48 ? parent.height - height - 24 : 24
        width: Math.min(implicitWidth, parent.width - 48)
        padding: 14
        wrapMode: Text.Wrap
        horizontalAlignment: Text.AlignHCenter
        text: qsTr("Click the screen or window in Zoom’s sharing dialog. Press Esc to cancel.")
        color: Theme.text
        font: Typography.bodyStrong
        background: Rectangle {
            color: Theme.card
            border.color: Theme.line
            radius: Theme.radius
        }
    }
}
