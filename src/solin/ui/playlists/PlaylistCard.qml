pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/ContextKeys.js" as ContextKeys

AbstractButton {
    id: card
    required property var modelData
    required property int index
    signal opened()
    signal options(point position)
    property bool pooled
    PlaylistSummary { id: summary; entry: card.modelData }
    text: modelData.name
    Accessible.name: text
    Accessible.description: detail.text
    focusPolicy: Qt.NoFocus
    hoverEnabled: true
    padding: 10
    rightPadding: 6
    GridView.onPooled: pooled = true
    GridView.onReused: pooled = false
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()
    Keys.onPressed: event => {
        if (ContextKeys.matches(event)) {
            more.click()
            event.accepted = true
        }
    }
    onClicked: if (!gestures.held) opened()
    ContextHandler {
        id: gestures
        excluded: [more]
        onRequested: position => card.options(position)
    }
    ToolTip.visible: hovered && !more.hovered && name.truncated
    ToolTip.delay: 550
    ToolTip.text: text

    background: HoverSurface {
        radius: Theme.radius
        baseColor: Theme.card
        hovered: card.hovered
        highlighted: card.down
        border.width: card.visualFocus ? 2 : 1
        border.color: card.visualFocus ? Theme.accent : Theme.line
    }
    contentItem: RowLayout {
        spacing: 10
        MediaThumbnail {
            Layout.preferredWidth: 60
            Layout.preferredHeight: 60
            source: !card.pooled && card.visible ? card.modelData.thumbnail : ""
            mediaType: card.modelData.kind || "playlist"
        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            spacing: 4
            Label {
                id: name
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: card.text
                textFormat: Text.PlainText
                font: Typography.rowStrong
                color: Theme.text
                elide: Text.ElideRight
                Accessible.ignored: true
            }
            Label {
                id: detail
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: summary.text
                font: Typography.secondary
                color: card.modelData.temporary ? Theme.accent : Theme.muted
                elide: Text.ElideRight
                Accessible.ignored: true
            }
        }
        IconButton {
            id: more
            glyph: "more"
            focusPolicy: Qt.NoFocus
            text: qsTranslate("HeaderActions", "More actions")
            Accessible.name: text + " " + card.text
            onClicked: card.options(mapToItem(card, 0, height))
        }
    }
}
