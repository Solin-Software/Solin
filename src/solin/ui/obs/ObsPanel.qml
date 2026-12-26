pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

ToolPanel {
    id: panel
    required property var obs
    signal settingsRequested()
    readonly property bool horizontal: placement === WorkspaceTool.Bottom
    readonly property bool split: horizontal && obs.connected
    entryFocus: !obs.connected ? settings : scenes.count ? scenes : null
    headerActions: obs.connected ? actions : null

    Component {
        id: actions
        RowLayout {
            spacing: 6
            Loader { active: panel.split; visible: active; sourceComponent: recording }
            IconButton {
                objectName: "obsShowThumbnails"
                glyph: "image"
                text: qsTr("Show scene thumbnails")
                enabled: panel.obs.writable
                checkable: true
                checked: panel.obs.showThumbnails
                onToggled: panel.obs.setShowThumbnails(checked)
                Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
                Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
            }
        }
    }

    ObsStatus { id: status; obs: panel.obs }

    Component {
        id: recording
        Button {
            objectName: "obsRecord"
            enabled: panel.obs.writable && !panel.obs.recordingBusy
            text: panel.obs.recording ? qsTr("Stop recording") : qsTr("Start recording")
            icon.source: Theme.icon(panel.obs.recording ? "ptz-stop" : "record")
            icon.color: panel.obs.recording ? Theme.recording : Theme.text
            onClicked: panel.obs.toggleRecording()
        }
    }

    GridLayout {
        anchors.fill: parent
        anchors.margins: panel.horizontal ? 8 : 12
        columns: panel.split ? 2 : 1
        rowSpacing: panel.horizontal ? 6 : 10
        columnSpacing: 12

        ColumnLayout {
            Layout.row: 0
            Layout.column: 0
            Layout.fillWidth: true
            Layout.maximumWidth: panel.split ? Math.min(260, panel.width * 0.34) : Infinity
            Layout.preferredWidth: panel.split ? 260 : -1
            Layout.alignment: Qt.AlignTop
            spacing: panel.horizontal ? 4 : 10

            RowLayout {
                Layout.fillWidth: true
                Label {
                    objectName: "obsStatus"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    wrapMode: Text.Wrap
                    font: Typography.secondary
                    color: status.issue ? Theme.recording : Theme.muted
                    Accessible.role: status.issue ? Accessible.AlertMessage : Accessible.StaticText
                    text: status.issue || status.description
                }
                ObsStatus.RetryButton { obs: panel.obs }
            }
            Loader {
                Layout.fillWidth: true
                active: !panel.horizontal && panel.obs.connected
                visible: active
                sourceComponent: recording
            }
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                visible: panel.obs.connected
                text: panel.obs.currentScene ? qsTr("On air: %1").arg(panel.obs.currentScene) : qsTr("Scenes")
                textFormat: Text.PlainText
                elide: Text.ElideRight
                font: Typography.bodyStrong
            }
            Button {
                id: settings
                objectName: "obsOpenSettings"
                visible: !panel.obs.connected
                text: qsTr("OBS Studio settings")
                onClicked: panel.settingsRequested()
            }
        }

        ScrollView {
            Layout.column: panel.split ? 1 : 0
            Layout.row: panel.split ? 0 : 1
            Layout.rowSpan: panel.split ? 2 : 1
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            visible: panel.obs.connected
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

            GridView {
                id: scenes
                objectName: "obsScenes"
                readonly property bool pictures: panel.obs.showThumbnails
                readonly property int gap: 8
                readonly property real cardWidth: Math.max(124, (height - gap) * 16 / 9)
                readonly property int columns: pictures
                    ? (panel.horizontal ? Math.max(1, Math.min(10, Math.round(width / (cardWidth + gap)))) : 2)
                    : (panel.horizontal ? Math.max(1, Math.floor(width / 168)) : 1)
                cellWidth: Math.max(1, Math.floor(width / columns))
                cellHeight: !pictures ? 38 : panel.horizontal ? Math.max(64, height)
                                                             : Math.ceil((cellWidth - gap) * 9 / 16) + gap
                onPicturesChanged: Qt.callLater(keepCurrent)
                function keepCurrent() {
                    if (currentIndex >= 0)
                        positionViewAtIndex(currentIndex, GridView.Contain)
                }
                model: panel.obs.scenes
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                activeFocusOnTab: count > 0
                keyNavigationEnabled: true

                delegate: pictures ? card : listRow

                component SceneButton: ItemDelegate {
                    required property int index
                    required property string modelData
                    width: scenes.cellWidth
                    height: scenes.cellHeight
                    text: modelData
                    highlighted: panel.obs.currentScene === modelData
                    enabled: panel.obs.writable
                    focusPolicy: Qt.ClickFocus
                    Accessible.description: highlighted ? qsTr("On air") : ""
                    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
                    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
                    onClicked: {
                        scenes.currentIndex = index
                        panel.obs.selectScene(modelData)
                    }
                }
                Component { id: listRow; SceneButton {} }
                Component {
                    id: card
                    SceneButton {
                        id: button
                        width: Math.max(0, scenes.cellWidth - scenes.gap)
                        height: Math.max(0, scenes.cellHeight - scenes.gap)
                        leftPadding: 0
                        rightPadding: 0
                        topPadding: 0
                        bottomPadding: 0
                        Accessible.name: modelData
                        ToolTip.visible: (hovered || visualFocus) && preview.truncated
                        ToolTip.text: modelData
                        ToolTip.delay: 500
                        background: Rectangle { color: Theme.card }
                        contentItem: ObsScenePreview {
                            id: preview
                            name: button.modelData
                            thumbnails: panel.obs.thumbnails
                            onAir: button.highlighted
                            inView: button.x + button.width > scenes.contentX && button.x < scenes.contentX + scenes.width
                                    && button.y + button.height > scenes.contentY && button.y < scenes.contentY + scenes.height
                            focused: button.visualFocus || (button.GridView.isCurrentItem && scenes.activeFocus)
                            hovered: button.hovered
                            pressed: button.down
                        }
                    }
                }
            }
        }

        ColumnLayout {
            Layout.column: 0
            Layout.row: panel.split ? 1 : 2
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            spacing: 4
            visible: panel.obs.mediaSceneOnAir && panel.obs.scenes.length > 1
            Label {
                text: qsTr("Return scene")
                font: Typography.secondaryStrong
            }
            ObsSceneChoice {
                objectName: "obsReturnScene"
                Layout.fillWidth: true
                obs: panel.obs
                scene: panel.obs.returnScene
                allowEmpty: false
                excludedScene: panel.obs.mediaScene
                Accessible.name: qsTr("Return scene")
                onChosen: name => panel.obs.setReturnScene(name)
            }
        }

        Item {
            Layout.column: 0
            Layout.row: 1
            Layout.fillHeight: true
            visible: !panel.obs.connected
        }
    }
}
