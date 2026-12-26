pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

RowLayout {
    id: strip
    required property var tabs
    required property string pinned
    required property int selected
    signal select(int index)
    signal move(int from, int to)
    signal close(int index)
    signal create()
    spacing: 4

    ListView {
        id: list
        Layout.fillWidth: true
        Layout.maximumWidth: count * 212
        Layout.minimumWidth: 0
        Layout.fillHeight: true
        orientation: ListView.Horizontal
        clip: true
        model: strip.tabs
        currentIndex: strip.selected
        keyNavigationEnabled: false
        interactive: false
        WheelHandler {
            target: null
            onWheel: event => {
                const delta = event.pixelDelta.x || event.pixelDelta.y || event.angleDelta.x || event.angleDelta.y
                list.contentX = Math.max(0, Math.min(list.contentWidth - list.width, list.contentX - delta))
            }
        }
        boundsBehavior: Flickable.StopAtBounds
        readonly property real tabWidth: Math.max(124, Math.floor(width / Math.max(1, count)))
        onCurrentIndexChanged: positionViewAtIndex(currentIndex, ListView.Contain)
        onWidthChanged: positionViewAtIndex(currentIndex, ListView.Contain)
        moveDisplaced: Transition { NumberAnimation { property: "x"; duration: Theme.fast } }
        delegate: FocusScope {
            id: tab
            required property int index
            required property string tabKey
            required property string caption
            readonly property bool selected: index === strip.selected
            width: list.tabWidth
            height: list.height
            z: drag.active ? 1 : 0
            Item {
                id: body
                width: tab.width - 3
                height: 36
                anchors.verticalCenter: parent.verticalCenter
                x: drag.active ? list.mapFromItem(null, drag.centroid.scenePosition).x + list.contentX - tab.x - drag.origin : 0
                DragHandler {
                    id: drag
                    target: null
                    yAxis.enabled: false
                    property real origin
                    onActiveChanged: {
                        if (active) {
                            origin = centroid.pressPosition.x
                            strip.select(tab.index)
                        }
                    }
                    onActiveTranslationChanged: {
                        const x = list.mapFromItem(null, centroid.scenePosition).x + list.contentX
                        const to = Math.max(0, Math.min(list.count - 1, Math.floor(x / tab.width)))
                        if (active && tab.index !== to)
                            strip.move(tab.index, to)
                    }
                }
                ToolButton {
                    id: trigger
                    focus: true
                    anchors.fill: parent
                    rightPadding: dismiss.width + 4
                    leftPadding: 10
                    activeFocusOnTab: tab.selected || activeFocus
                    text: tab.caption
                    Accessible.role: Accessible.PageTab
                    Accessible.selected: tab.selected
                    contentItem: RowLayout {
                        spacing: 6
                        Rectangle {
                            visible: strip.pinned === tab.tabKey
                            color: Theme.accent
                            implicitWidth: 8
                            implicitHeight: 8
                            radius: 4
                        }
                        Label {
                            Layout.fillWidth: true
                            text: tab.caption
                            textFormat: Text.PlainText
                            font: tab.selected ? Typography.secondaryStrong : Typography.secondary
                            color: tab.selected ? Theme.text : Theme.muted
                            elide: Text.ElideRight
                        }
                    }
                    background: HoverSurface {
                        radius: 5
                        highlighted: tab.selected
                        hovered: trigger.hovered || dismiss.hovered
                        Rectangle {
                            visible: tab.selected
                            color: Theme.accent
                            anchors.bottom: parent.bottom
                            anchors.horizontalCenter: parent.horizontalCenter
                            width: 24
                            height: 3
                            radius: 1.5
                        }
                    }
                    function step(offset: int) {
                        strip.select((tab.index + list.count + offset) % list.count)
                        list.currentItem?.forceActiveFocus(Qt.TabFocusReason)
                    }
                    Keys.onLeftPressed: step(-1)
                    Keys.onRightPressed: step(1)
                    Keys.onDeletePressed: strip.close(tab.index)
                    onClicked: strip.select(tab.index)
                    ToolTip.visible: hovered && !drag.active
                    ToolTip.delay: 650
                    ToolTip.text: tab.caption.replace(/&/g, "&amp;").replace(/</g, "&lt;")
                }
                IconButton {
                    id: dismiss
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.right: parent.right
                    anchors.rightMargin: 3
                    width: 28
                    height: 28
                    size: 14
                    glyph: "close"
                    text: qsTr("Close tab")
                    activeFocusOnTab: tab.selected || activeFocus
                    onClicked: strip.close(tab.index)
                }
            }
        }
    }
    IconButton {
        glyph: "add"
        text: qsTr("New tab")
        onClicked: strip.create()
    }
    Item { Layout.fillWidth: true; Layout.preferredWidth: 0; Layout.maximumWidth: Math.max(0, strip.width - list.count * 212 - 44) }
}
