import QtQuick
import QtQuick.Controls
import "Duration.js" as Duration

// A picture, its duration and up to two lines of title inside a MediaGrid.
AbstractButton {
    id: card
    required property url artwork
    required property string mediaType
    required property int durationMs
    required property bool outlined
    property string caption
    // A dialog is already a raised surface, so its cards have no body of their own.
    property bool subtle: false
    property bool pooled
    readonly property string length: Duration.mediaTime(durationMs)
    default property alias overlay: art.data

    padding: 8
    focusPolicy: Qt.NoFocus
    hoverEnabled: true
    Accessible.name: text
    Accessible.description: [length, caption].filter(Boolean).join(", ")
    GridView.onPooled: pooled = true
    GridView.onReused: pooled = false
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()
    ToolTip.visible: (hovered || outlined) && title.truncated && !pooled
    ToolTip.delay: 550
    ToolTip.text: text

    background: HoverSurface {
        radius: Theme.radius
        baseColor: card.subtle ? "transparent" : Theme.card
        hovered: card.hovered
        highlighted: card.down
        border.width: card.outlined ? 2 : card.subtle ? 0 : 1
        border.color: card.outlined ? Theme.accent : Theme.line
    }
    contentItem: Item {
        MediaThumbnail {
            id: art
            width: parent.width
            height: Math.round(width * 9 / 16)
            resolution: 320
            source: card.pooled ? "" : card.artwork
            mediaType: card.mediaType
        }
        Rectangle {
            anchors { right: art.right; bottom: art.bottom; margins: 5 }
            visible: !!card.length
            width: time.implicitWidth + 10
            height: time.implicitHeight + 4
            radius: 4
            color: "#cc000000"
            Label {
                id: time
                anchors.centerIn: parent
                text: card.length
                font: Typography.timestamp
                color: "white"
                Accessible.ignored: true
            }
        }
        Label {
            id: title
            anchors { top: art.bottom; topMargin: 8; left: parent.left; right: parent.right }
            text: card.text
            textFormat: Text.PlainText
            font: Typography.bodyStrong
            color: Theme.text
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            Accessible.ignored: true
        }
        Label {
            // Without a body, captions line up along the row instead.
            y: card.subtle ? parent.height - height : title.y + title.height + 2
            width: parent.width
            text: card.caption
            font: Typography.caption
            color: Theme.muted
            elide: Text.ElideRight
            Accessible.ignored: true
        }
    }
}
