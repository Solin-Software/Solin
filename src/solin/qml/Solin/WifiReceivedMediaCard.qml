pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: card
    required property string mediaTitle
    required property string mediaKind
    required property string thumbnailSource
    required property int previewHeight
    required property int footerHeight
    property bool highlighted: false
    signal previewRequested()
    signal addRequested()
    signal removeRequested()
    signal keyboardFocused()

    readonly property bool playable: mediaKind === "video" || mediaKind === "audio"
    readonly property bool canPreview: playable || mediaKind === "image"
    readonly property string kindIcon: canPreview ? mediaKind : "file"
    readonly property int hoverDuration: 150
    readonly property string kindName: {
        switch (mediaKind) {
        case "video": return qsTranslate("PlaylistPanel", "Video")
        case "image": return qsTranslate("PlaylistPanel", "Image")
        case "audio": return qsTranslate("PlaylistPanel", "Audio")
        default: return qsTranslate("WifiReceiveSession", "File")
        }
    }

    function iconSource(name, color) {
        return "image://wifiicons/" + name + "/32/" + String(color).substring(1)
    }

    implicitHeight: previewHeight + footerHeight

    HoverHandler { id: cardHover }

    Rectangle {
        anchors.fill: parent
        radius: 6
        color: cardHover.hovered ? appTheme.hover : appTheme.surfaceChrome
        Behavior on color {
            ColorAnimation { duration: card.hoverDuration; easing.type: Easing.OutCubic }
        }
    }

    AbstractButton {
        id: preview
        width: parent.width
        height: card.previewHeight
        enabled: card.canPreview
        focusPolicy: Qt.StrongFocus
        hoverEnabled: true
        Accessible.name: card.mediaTitle
        Accessible.description: card.kindName
        AppPointerCursor {}
        onClicked: card.previewRequested()
        onVisualFocusChanged: if (visualFocus) card.keyboardFocused()
        Keys.onReturnPressed: function(event) { if (!event.isAutoRepeat) preview.clicked() }
        Keys.onEnterPressed: function(event) { if (!event.isAutoRepeat) preview.clicked() }

        background: Rectangle {
            radius: 6
            bottomLeftRadius: 0
            bottomRightRadius: 0
            gradient: Gradient {
                GradientStop { position: 0; color: appTheme.accentTint }
                GradientStop { position: 1; color: appTheme.mediaPlaceholder }
            }
        }
        contentItem: Image {
            id: thumbnail
            source: card.thumbnailSource
            cache: false
            fillMode: Image.PreserveAspectCrop
            clip: true
        }

        Rectangle {
            anchors.centerIn: parent
            visible: thumbnail.status !== Image.Ready
            width: 40
            height: 40
            radius: 11
            color: preview.hovered ? appTheme.hoverStrong : appTheme.surface2
            border.color: appTheme.border
            border.width: 1
            Behavior on color {
                ColorAnimation { duration: card.hoverDuration; easing.type: Easing.OutCubic }
            }

            Image {
                anchors.centerIn: parent
                width: 20
                height: 20
                source: card.iconSource(card.kindIcon, appTheme.textSecondary)
            }
        }

        Rectangle {
            anchors.centerIn: parent
            visible: thumbnail.status === Image.Ready && opacity > 0
            opacity: card.canPreview && (preview.hovered || preview.visualFocus) ? 1 : 0
            width: 36
            height: 36
            radius: 18
            color: appTheme.surface2
            Behavior on opacity {
                NumberAnimation { duration: card.hoverDuration; easing.type: Easing.OutCubic }
            }

            Image {
                anchors.centerIn: parent
                width: 18
                height: 18
                source: card.iconSource(card.playable ? "play" : card.kindIcon, appTheme.textPrimary)
            }
        }
    }

    RowLayout {
        anchors.top: preview.bottom
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.leftMargin: 10
        anchors.rightMargin: 4
        spacing: 7

        Image {
            Layout.preferredWidth: 16
            Layout.preferredHeight: 16
            source: card.iconSource(card.kindIcon, appTheme.textMuted)
        }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            Text {
                id: filename
                anchors.fill: parent
                text: card.mediaTitle
                textFormat: Text.PlainText
                color: appTheme.textPrimary
                elide: Text.ElideRight
                verticalAlignment: Text.AlignVCenter
                font.pixelSize: 13
            }

            HoverHandler { id: titleHover }
            AppToolTip {
                visible: titleHover.hovered
                text: card.kindName + " · " + card.mediaTitle
            }
        }

        Row {
            id: actions
            readonly property int buttonWidth: 30

            WifiReceiveButton {
                objectName: "wifiAddMedia"
                width: actions.buttonWidth
                iconName: "add"
                description: qsTranslate("MediaDestinationDialog", "Add to…")
                Accessible.description: card.mediaTitle
                onClicked: card.addRequested()
                onVisualFocusChanged: if (visualFocus) card.keyboardFocused()
            }

            WifiReceiveButton {
                objectName: "wifiRemoveMedia"
                width: actions.buttonWidth
                iconName: "trash"
                description: qsTranslate("WifiReceiveSession", "Remove media")
                Accessible.description: card.mediaTitle
                onClicked: card.removeRequested()
                onVisualFocusChanged: if (visualFocus) card.keyboardFocused()
            }
        }
    }

    Rectangle {
        anchors.fill: parent
        visible: preview.visualFocus || card.highlighted
        color: "transparent"
        radius: 6
        border.width: 2
        border.color: appTheme.accent
    }
}
