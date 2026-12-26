pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

FocusScope {
    id: panel
    required property var player

    Rectangle { width: 1; height: parent.height; color: Theme.line }
    AppListView {
        id: rows
        anchors.fill: parent
        anchors.leftMargin: 12
        topMargin: 12
        bottomMargin: 12
        spacing: 2
        model: panel.player.rows
        focus: true
        activeFocusOnTab: true
        keyNavigationEnabled: true
        Accessible.name: qsTranslate("PlaybackPreview", "Queue")
        Component.onCompleted: currentIndex = panel.player.index
        Connections {
            target: panel.player
            function onTrackChanged() {
                if (!rows.activeFocus)
                    rows.currentIndex = panel.player.index
            }
        }

        delegate: AbstractButton {
            id: row
            required property int index
            required property var track
            readonly property bool current: index === panel.player.index
            enabled: current ? !panel.player.transportBlocked : !panel.player.locked
            width: rows.availableWidth
            height: 60
            focusPolicy: Qt.NoFocus
            Accessible.name: track.title + ", " + track.format
            Accessible.selected: current
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onClicked: {
                rows.currentIndex = index
                panel.player.toggle(index)
            }
            background: HoverSurface {
                radius: 6
                hovered: row.hovered
                highlighted: row.current
                border.color: row.activeFocus ? Theme.accent : "transparent"
            }
            horizontalPadding: 10
            contentItem: RowLayout {
                spacing: 10
                TrackSummary {
                    Layout.fillWidth: true
                    track: row.track
                    titleColor: row.current ? Theme.accent : row.enabled ? Theme.text : Theme.muted
                }
                Label {
                    visible: row.track.duration > 0
                    text: Duration.mediaTime(row.track.duration)
                    color: Theme.muted
                    font: Typography.caption
                }
            }
        }
    }
}
