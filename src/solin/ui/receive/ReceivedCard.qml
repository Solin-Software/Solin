pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.impl
import "../design"
import "../design/ContextKeys.js" as ContextKeys

MediaCard {
    id: card
    required property int index
    required property string itemKey
    required property string itemTitle
    required property string kind
    required property bool added
    property bool menuOpen: false
    readonly property bool publication: kind === "publication"
    signal opened()
    signal addRequested()
    signal options(point position)

    text: itemTitle
    mediaType: publication ? "book" : kind
    caption: {
        if (added) return qsTr("Added")
        switch (kind) {
        case "publication": return qsTr("Choose media…")
        case "video": return qsTr("Video")
        case "audio": return qsTr("Audio")
        default: return qsTr("Image")
        }
    }
    onClicked: if (!gestures.held) opened()
    Keys.onPressed: event => {
        if (ContextKeys.matches(event)) {
            options(Qt.point(padding, height / 2))
            event.accepted = true
        }
    }
    ContextHandler {
        id: gestures
        excluded: [actions]
        onRequested: position => card.options(position)
    }

    // Color alone would not carry this state, and the caption repeats it in words.
    Rectangle {
        anchors { left: parent.left; top: parent.top; margins: 5 }
        visible: card.added
        width: 22
        height: 22
        radius: 11
        color: Theme.accent
        IconImage {
            anchors.centerIn: parent
            source: Theme.icon("check")
            color: Theme.accentText
            width: 14
            height: 14
        }
    }
    // Shortcuts for the pointer. The context menu holds every command for touch and keyboard.
    Rectangle {
        id: actions
        anchors { right: parent.right; top: parent.top; margins: 4 }
        visible: !card.pooled && (card.hovered || card.outlined || card.menuOpen)
        width: buttons.width
        height: buttons.height
        radius: 4
        color: Theme.card
        Row {
            id: buttons
            IconButton {
                glyph: "add"
                visible: !card.publication
                focusPolicy: Qt.NoFocus
                text: qsTranslate("TreeCommands", "Add to…")
                Accessible.name: text + " " + card.text
                onClicked: card.addRequested()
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
}
