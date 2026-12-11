pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: card
    objectName: "playlistCatalogCard"
    required property string entryKey
    required property string entryTitle
    required property string countLabel
    required property string coverKey
    readonly property string desiredCover: coverVisible && !pooled ? coverKey : ""
    property string requestedCover: ""
    property string loadedCover: ""
    property bool pooled: false
    property bool complete: false
    required property bool entryAvailable
    required property bool coverVisible
    required property int navigationColumns
    signal opened()
    signal menuRequested(Item anchor)
    signal navigate(int step, bool horizontal)

    function syncCover() {
        if (!complete || requestedCover === desiredCover)
            return
        if (requestedCover)
            playlistCoverLoader.release(requestedCover)
        loadedCover = ""
        requestedCover = desiredCover
        if (requestedCover)
            playlistCoverLoader.request(requestedCover)
    }

    onDesiredCoverChanged: syncCover()
    Component.onCompleted: {
        complete = true
        syncCover()
    }
    Component.onDestruction: if (requestedCover) playlistCoverLoader.release(requestedCover)
    GridView.onPooled: pooled = true
    GridView.onReused: pooled = false

    Connections {
        target: playlistCoverLoader
        function onReady(key, url) {
            if (key === card.requestedCover)
                card.loadedCover = url
        }
    }

    function focusCard() { opener.forceActiveFocus(Qt.TabFocusReason) }

    enabled: entryAvailable
    opacity: enabled ? 1 : 0.56

    AppActionButton {
        id: opener
        objectName: "playlistCardOpen"
        anchors.fill: parent
        text: card.entryTitle
        Accessible.description: card.countLabel
        onClicked: card.opened()

        Keys.onLeftPressed: card.navigate(-1, true)
        Keys.onRightPressed: card.navigate(1, true)
        Keys.onUpPressed: card.navigate(-card.navigationColumns, false)
        Keys.onDownPressed: card.navigate(card.navigationColumns, false)
        Keys.onPressed: function(event) {
            if (event.key === Qt.Key_Menu || (event.key === Qt.Key_F10 && event.modifiers & Qt.ShiftModifier)) {
                card.menuRequested(actions)
                event.accepted = true
            }
        }

        contentItem: Item {
            Item {
                id: cover
                x: 10
                width: 60
                height: width
                anchors.verticalCenter: parent.verticalCenter
                clip: true

                AppMediaPlaceholder {
                    objectName: "playlistCoverPlaceholder"
                    anchors.fill: parent
                    visible: thumbnail.status !== Image.Ready
                }
                Image {
                    id: thumbnail
                    objectName: "playlistCardCover"
                    anchors.fill: parent
                    asynchronous: true
                    sourceSize: Qt.size(width * Screen.devicePixelRatio, height * Screen.devicePixelRatio)
                    fillMode: Image.PreserveAspectCrop
                    source: card.loadedCover
                }
            }

            Column {
                anchors.left: cover.right
                anchors.leftMargin: 12
                anchors.right: parent.right
                anchors.rightMargin: 46
                anchors.verticalCenter: parent.verticalCenter
                spacing: 4

                Text {
                    id: name
                    width: parent.width
                    text: card.entryTitle
                    textFormat: Text.PlainText
                    color: appTheme.textPrimary
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                Text {
                    width: parent.width
                    text: card.countLabel
                    color: appTheme.textSecondary
                    font.pixelSize: 12
                    elide: Text.ElideRight
                }
            }
            AppToolTip {
                visible: name.truncated && opener.hovered && !actions.hovered
                text: card.entryTitle
            }
        }

        background: Rectangle {
            radius: 10
            color: opener.down ? appTheme.hoverStrong : opener.hovered ? appTheme.hover : appTheme.surface
            border.width: opener.visualFocus ? 2 : 1
            border.color: opener.visualFocus ? appTheme.accent : appTheme.border
        }
    }

    AppActionButton {
        id: actions
        objectName: "playlistCardActions"
        anchors.right: parent.right
        anchors.rightMargin: 5
        anchors.verticalCenter: parent.verticalCenter
        width: 36
        height: 36
        Accessible.name: qsTranslate("PlaylistListView", "More options")
        Accessible.description: card.entryTitle
        onClicked: card.menuRequested(actions)

        contentItem: Text {
            text: "•••"
            color: appTheme.textSecondary
            font.pixelSize: 11
            font.letterSpacing: 1
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle {
            radius: 6
            color: actions.hovered || actions.down ? appTheme.hoverStrong : "transparent"
            border.width: actions.visualFocus ? 2 : 0
            border.color: appTheme.accent
        }
    }
}
