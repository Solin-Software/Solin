import QtQuick
import QtQuick.Templates as T

T.ScrollBar {
    id: bar
    readonly property bool expanded: hovered || pressed || Theme.highContrast

    implicitWidth: ScrollPolicy.barWidth
    orientation: Qt.Vertical
    visible: size < 1 && height > 0
    minimumSize: Math.min(1, ScrollPolicy.minimumThumbLength / Math.max(1, availableHeight))
    hoverEnabled: true
    padding: 2
    focusPolicy: Qt.NoFocus

    contentItem: Item {
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            height: parent.height
            width: bar.expanded ? 8 : 5
            radius: width / 2
            color: Theme.highContrast ? bar.palette.text : bar.pressed ? Theme.accent : Theme.muted
            opacity: bar.expanded || bar.active ? 1 : 0.72
            Behavior on width { NumberAnimation { duration: Theme.motion ? Theme.fast : 0 } }
            Behavior on opacity { NumberAnimation { duration: Theme.motion ? Theme.fast : 0 } }
        }
    }

    background: Item {
        HoverSurface {
            hovered: bar.hovered || bar.pressed
            anchors.horizontalCenter: parent.horizontalCenter
            height: parent.height
            width: 12
            radius: width / 2
        }
    }
}
