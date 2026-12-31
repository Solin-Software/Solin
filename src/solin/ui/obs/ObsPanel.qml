pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Templates as T
import "../design"
import "../shell"

ToolPanel {
    id: panel
    required property var obs
    signal settingsRequested()
    readonly property bool horizontal: placement === WorkspaceTool.Bottom
    readonly property bool strip: horizontal && obs.connected && obs.showThumbnails
    readonly property bool split: horizontal && obs.connected && !obs.showThumbnails
    readonly property bool showLocator: obs.connected && obs.showThumbnails && scenes.showLocator
    entryFocus: !obs.connected ? settings : scenes.count ? scenes : null
    headerActions: obs.connected ? actions : null

    Component {
        id: locator
        RowLayout {
            SceneLocator {
                objectName: "locate_obs"
                horizontal: panel.horizontal
                panelWidth: panel.width
                glyph: "camera"
                destination: qsTranslate("ObsSettings", "OBS Studio")
                text: panel.obs.currentScene
                readonly property int targetIndex: panel.obs.scenes.indexOf(text)
                enabled: targetIndex >= 0
                live: enabled
                onClicked: scenes.locate(targetIndex, visualFocus ? Qt.TabFocusReason : Qt.MouseFocusReason)
            }
        }
    }

    Component {
        id: actions
        RowLayout {
            spacing: 6
            Loader { active: panel.horizontal && panel.showLocator; visible: active; sourceComponent: locator }
            Loader { active: panel.horizontal; visible: active; sourceComponent: recording }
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
        anchors.leftMargin: panel.strip ? 10 : anchors.margins
        anchors.rightMargin: anchors.leftMargin
        anchors.bottomMargin: panel.strip ? 0 : anchors.margins
        columns: panel.split ? 2 : 1
        rowSpacing: panel.horizontal ? 6 : 10
        columnSpacing: 12

        ColumnLayout {
            visible: !panel.strip || !!status.issue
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
                    maximumLineCount: panel.strip ? 1 : 3
                    elide: Text.ElideRight
                    ToolTip.visible: truncated && errorHover.hovered
                    ToolTip.text: text
                    HoverHandler { id: errorHover }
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
            Loader {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                active: !panel.horizontal && panel.showLocator
                visible: active
                sourceComponent: locator
            }
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                visible: panel.obs.connected && !panel.strip && !panel.showLocator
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

        SceneCardGrid {
            id: scenes
            objectName: "obsScenes"
            readonly property bool pictures: panel.obs.showThumbnails
            Layout.column: panel.split ? 1 : 0
            Layout.row: panel.split ? 0 : 1
            Layout.rowSpan: panel.split ? 2 : 1
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            visible: panel.obs.connected
            horizontal: panel.strip
            verticalColumns: pictures ? 2 : panel.horizontal ? Math.max(1, Math.floor(width / 168)) : 1
            rowHeight: pictures ? 0 : 38
            model: panel.obs.scenes
            Keys.onPressed: event => {
                if (!currentItem || event.modifiers & ~Qt.KeypadModifier || !navigate(event.key))
                    return
                event.accepted = true
                const button = currentItem as T.AbstractButton
                if (button)
                    button.focusReason = Qt.TabFocusReason
            }
            onPicturesChanged: Qt.callLater(keepCurrent)
            function take(index: int, name: string) {
                currentIndex = index
                panel.obs.selectScene(name)
            }

            delegate: pictures ? card : listRow
            Component {
                id: listRow
                ItemDelegate {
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
                    onClicked: scenes.take(index, modelData)
                }
            }
            Component {
                id: card
                SceneAction {
                    id: button
                    required property int index
                    required property string modelData
                    width: scenes.cardWidth
                    height: scenes.cardHeight
                    text: modelData
                    enabled: panel.obs.writable
                    focusPolicy: Qt.ClickFocus
                    thumbnail: true
                    live: panel.obs.currentScene === modelData
                    canChooseReturn: panel.obs.mediaSceneOnAir && !live
                    returnTarget: canChooseReturn && panel.obs.returnScene === modelData
                    onReturnRequested: panel.obs.setReturnScene(modelData)
                    onClicked: scenes.take(index, modelData)
                    Accessible.name: live ? qsTr("On air: %1").arg(modelData) : modelData
                    leftPadding: 1
                    rightPadding: 1
                    topPadding: 1
                    bottomPadding: 1
                    contentItem: ObsScenePreview {
                        name: button.modelData
                        thumbnails: panel.obs.thumbnails
                        onAir: button.live
                        inView: button.x + button.width > scenes.contentX && button.x < scenes.contentX + scenes.width
                                && button.y + button.height > scenes.contentY && button.y < scenes.contentY + scenes.height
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
            visible: !panel.strip && panel.obs.mediaSceneOnAir && panel.obs.scenes.length > 1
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
