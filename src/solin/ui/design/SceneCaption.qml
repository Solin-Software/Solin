pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

Item {
    id: caption
    required property string name
    required property bool live
    property bool direct: true
    property bool selected: false
    property bool reveal: false
    property string glyph: "camera"
    readonly property bool truncated: title.truncated

    Rectangle {
        anchors.bottom: parent.bottom
        width: parent.width
        height: Math.min(46, parent.height)
        gradient: Gradient {
            GradientStop { position: 0; color: "transparent" }
            GradientStop { position: 1; color: "#ed000000" }
        }
    }
    Item {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 8
        height: title.implicitHeight
        Label {
            id: title
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.rightMargin: indicator.visible ? indicator.width + 4 : 0
            text: caption.name
            textFormat: Text.PlainText
            font: Typography.secondaryStrong
            color: "white"
            elide: Text.ElideRight
            Accessible.ignored: true
        }
        IconButton {
            id: indicator
            anchors.right: parent.right
            anchors.verticalCenter: title.verticalCenter
            visible: !caption.direct || caption.live || caption.selected
            opacity: caption.direct || caption.reveal ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: Theme.hoverDuration } }
            enabled: false
            Accessible.ignored: true
            glyph: caption.direct ? caption.glyph : "chevron-right"
            size: 15
            implicitWidth: caption.direct ? 23 : size
            implicitHeight: caption.direct ? 20 : size
            ink: !caption.direct ? title.color : caption.live ? Theme.accentText : Theme.accent
            background: Rectangle {
                visible: caption.direct
                radius: 4
                color: caption.live ? Theme.accent : Theme.card
                border.color: Theme.accent
            }
        }
    }
}
