pragma ComponentBehavior: Bound
import QtQuick
import "../design"

MediaGrid {
    id: grid
    property bool loading: false
    signal chosen(string key)

    // The first page follows newer videos until the user moves away from it.
    property bool atStart: true
    function reset() {
        currentIndex = -1
        atStart = true
        positionViewAtBeginning()
    }

    // GridView keeps contentY when rows arrive, which would put other videos in front of the user.
    QtObject {
        id: anchor
        property string key
        property real offset

        function hold() {
            key = ""
            if (grid.atStart && !grid.activeFocus) return
            grid.forceLayout()
            const focused = grid.activeFocus && grid.currentItem
            const item = (focused || grid.itemAtIndex(grid.indexAt(grid.contentX + 1, grid.contentY + 1))) as VideoCard
            if (!item) return
            key = item.videoKey
            offset = grid.contentY - item.y
            // The scroll that brings a newly focused card into view may still be running.
            if (focused) offset = Math.min(0, Math.max(grid.cellHeight - grid.height, offset))
        }
        function restore() {
            const row = key ? grid.model.rowOf(key) : -1
            key = ""
            if (row < 0) return
            grid.positionViewAtIndex(row, GridView.Beginning)
            const end = Math.max(grid.originY, grid.originY + grid.contentHeight - grid.height)
            grid.contentY = Math.max(grid.originY, Math.min(end, grid.itemAtIndex(row).y + offset))
        }
    }
    Connections {
        target: grid.model
        function onRearranging() { anchor.hold() }
        function onRearranged() { anchor.restore() }
    }

    onContentYChanged: atStart = atYBeginning
    onCountChanged: if (atStart && !activeFocus) positionViewAtBeginning()

    delegate: VideoCard {
        width: grid.cellWidth - grid.gap
        height: grid.cellHeight - grid.gap
        outlined: activeFocus && grid.keyboardNavigation
        onVisualFocusChanged: if (visualFocus) grid.keyboardNavigation = true
        onClicked: grid.chosen(videoKey)
    }

    // Same geometry as the cards, so arriving videos replace shapes without moving anything.
    Item {
        id: skeleton
        parent: grid
        anchors.fill: parent
        visible: grid.loading
        opacity: 0
        Repeater {
            model: skeleton.visible ? grid.columns * Math.ceil(grid.height / grid.cellHeight) : 0
            Item {
                id: shape
                required property int index
                readonly property real artHeight: Math.round((width - 16) * 9 / 16)
                x: (index % grid.columns) * grid.cellWidth
                y: Math.floor(index / grid.columns) * grid.cellHeight
                width: grid.cellWidth - grid.gap
                height: grid.cellHeight - grid.gap
                Rectangle {
                    x: 8; y: 8
                    width: shape.width - 16
                    height: shape.artHeight
                    radius: 5
                    color: Theme.line
                }
                Rectangle {
                    x: 8; y: shape.artHeight + 20
                    width: (shape.width - 16) * 0.85
                    height: 12
                    radius: 4
                    color: Theme.line
                }
                Rectangle {
                    x: 8; y: shape.artHeight + 40
                    width: (shape.width - 16) * 0.4
                    height: 10
                    radius: 4
                    color: Theme.line
                }
            }
        }
        // A saved catalog arrives before the shapes would be noticed.
        SequentialAnimation {
            running: skeleton.visible
            PropertyAction { target: skeleton; property: "opacity"; value: 0 }
            PauseAnimation { duration: 180 }
            NumberAnimation { target: skeleton; property: "opacity"; to: 1; duration: Theme.standard }
            SequentialAnimation {
                loops: Theme.motion ? Animation.Infinite : 1
                NumberAnimation { target: skeleton; property: "opacity"; to: Theme.motion ? 0.5 : 1; duration: 800; easing.type: Easing.InOutSine }
                NumberAnimation { target: skeleton; property: "opacity"; to: 1; duration: 800; easing.type: Easing.InOutSine }
            }
        }
    }
}
