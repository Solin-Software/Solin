pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

AppPage {
    id: preview
    required property var player
    signal collapseRequested()
    required property bool shortcutsEnabled
    readonly property bool canFrame: shortcutsEnabled && player.isImage && !player.failed
    pageShortcuts: canFrame ? ["+", "=", "-"] : []
    Shortcut {
        sequences: ["+", "="]
        enabled: preview.canFrame
        onActivated: preview.player.framing.magnify(1.15)
    }
    Shortcut {
        sequence: "-"
        enabled: preview.canFrame
        onActivated: preview.player.framing.magnify(1 / 1.15)
    }
    title: qsTr("Preview")
    leadingControls: IconButton {
        glyph: "chevron-down"
        text: qsTranslate("PlayerBar", "Collapse preview")
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        onClicked: preview.collapseRequested()
    }
    headerControls: Button {
        id: toggle
        visible: preview.player.count > 1
        checkable: true
        text: qsTr("Queue")
        icon.source: Theme.icon("playlist")
        Accessible.expandable: true
        Accessible.expanded: checked
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        onToggled: if (checked && visualFocus) (queue.item as Item)?.forceActiveFocus(Qt.TabFocusReason)
    }
    // Back closes the panel first, then follows the same path as the collapse button.
    canGoBack: true
    onBackRequested: reason => {
        if (!queue.active) {
            collapseRequested()
            return
        }
        toggle.checked = false
        toggle.forceActiveFocus(reason)
    }

    Loader {
        id: queue
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: active ? Math.min(380, Math.max(272, Math.round(parent.width * 0.34))) : 0
        active: toggle.visible && toggle.checked
        sourceComponent: QueuePanel { player: preview.player }
    }

    Rectangle {
        id: stage
        anchors.fill: parent
        anchors.rightMargin: queue.width
        gradient: Gradient {
            GradientStop { position: 0; color: Theme.tint }
            GradientStop { position: 1; color: Theme.surface }
        }
        ColumnLayout {
            visible: preview.player.timed && !preview.player.hasVideo
            anchors.centerIn: parent
            width: parent.width - 2 * Theme.gutter
            spacing: 6
            MediaThumbnail {
                Layout.alignment: Qt.AlignHCenter
                Layout.preferredWidth: Math.round(Math.min(420, stage.height * 0.56, stage.width * 0.65))
                Layout.preferredHeight: Layout.preferredWidth
                Layout.bottomMargin: 14
                source: visible ? preview.player.current.thumbnail : ""
                mediaType: preview.player.current.mediaType
                fallbackArtwork: Qt.resolvedUrl("audio.svg")
                resolution: 420
            }
            Label {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                elide: Text.ElideRight
                textFormat: Text.PlainText
                font: stage.height < 480 ? Typography.compactTitle : Typography.title
                color: Theme.text
                text: preview.player.current.title
            }
            Label {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                elide: Text.ElideRight
                textFormat: Text.PlainText
                font: Typography.lead
                color: Theme.muted
                text: preview.player.current.format
            }
        }
    }
    Loader {
        anchors.fill: stage
        active: preview.player.isImage && !preview.player.failed
        sourceComponent: ImageStage {
            editor: preview.player.framing
            ready: preview.player.hasVideo
        }
    }
    BusyIndicator {
        anchors.centerIn: stage
        visible: !preview.player.timed && !preview.player.hasVideo && !preview.player.failed
        running: visible
    }
    Label {
        anchors.centerIn: stage
        visible: !preview.player.timed && preview.player.failed
        text: qsTr("Preview unavailable")
        color: Theme.text
    }
    Item {
        id: surface
        anchors.fill: stage
        visible: preview.player.hasVideo && !preview.player.isImage

        Loader {
            id: video
            anchors.fill: parent
            active: surface.visible
            source: "VideoSurface.qml"
            readonly property var target: item
            Binding {
                target: video.item
                property: "epoch"
                value: preview.player.epoch
                when: !!video.item
                restoreMode: Binding.RestoreNone
            }
            Binding {
                target: video.item
                property: "sourceSize"
                value: preview.player.videoSize
                when: !!video.item
                restoreMode: Binding.RestoreNone
            }
            Connections {
                target: video.item
                function onTargetChanged(endpoint: string, pixelWidth: int, pixelHeight: int) {
                    preview.player.preview(endpoint, pixelWidth, pixelHeight)
                }
            }
        }

        ColumnLayout {
            anchors.centerIn: parent
            width: parent.width - 2 * Theme.gutter
            visible: video.status === Loader.Error || !!video.target?.error || preview.player.previewFailed
            spacing: Theme.pageSpacing
            Label {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                text: qsTr("Preview unavailable")
                color: Theme.text
                font: Typography.lead
            }
            Button {
                Layout.alignment: Qt.AlignHCenter
                text: qsTr("Try again")
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
                onClicked: {
                    preview.player.detachPreview()
                    if (video.target)
                        video.target.retry()
                    else
                        video.setSource("VideoSurface.qml")
                }
            }
        }
    }
}
