pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Item {
    id: bar
    required property string backLabel
    required property bool hasHistory
    required property bool canGoBack
    required property bool integrated
    required property int hoveredButton
    readonly property real buttonWidth: 46
    readonly property real backExtent: hasHistory ? backButton.width : 0
    signal back(int reason)

    implicitHeight: integrated ? 32 : 38

    Loader {
        anchors.right: parent.right
        active: bar.integrated
        sourceComponent: CaptionButtons {
            buttonWidth: bar.buttonWidth
            height: bar.height
            hoveredButton: bar.hoveredButton
        }
    }

    Image {
        visible: bar.integrated
        anchors.centerIn: backButton
        source: "../../resources/assets/icon-96.png"
        sourceSize: Qt.size(22, 22)
        opacity: bar.hasHistory ? 0 : 1
        scale: 0.86 + 0.14 * opacity
        Behavior on opacity { NumberAnimation { duration: Theme.fast } }
    }

    IconButton {
        id: backButton
        width: Theme.rail
        height: parent.height
        topInset: 0
        bottomInset: 0
        leftInset: 0
        rightInset: 0
        background: HoverSurface {
            bottomRightRadius: Theme.radius
            hovered: backButton.hovered
            highlighted: backButton.down
        }
        glyph: "back"
        text: bar.backLabel
        enabled: bar.canGoBack
        opacity: enabled ? 1 : bar.integrated && !bar.hasHistory ? 0 : 0.45
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: Theme.fast } }
        onClicked: bar.back(visualFocus ? Qt.TabFocusReason : Qt.MouseFocusReason)
    }

    Label {
        visible: bar.integrated
        anchors.left: backButton.right
        anchors.leftMargin: 10
        anchors.verticalCenter: parent.verticalCenter
        font: Typography.secondary
        color: Theme.text
        text: Application.name
    }
}
