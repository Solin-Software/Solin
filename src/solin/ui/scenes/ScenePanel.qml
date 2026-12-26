pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

ToolPanel {
    id: panel
    objectName: "sceneOperator"
    required property var editor
    signal windowRequested(string sceneId)
    signal viewPartRequested()
    readonly property var scenes: editor.document.scenes ?? []
    readonly property bool horizontal: placement === WorkspaceTool.Bottom
    readonly property bool showLocators: scenes.length >= 20 && !canGoBack && !editor.routesLocked
    property string detailId
    readonly property int detailIndex: detailId ? scenes.findIndex(scene => scene.id === detailId) : -1
    canGoBack: detailIndex >= 0
    detailTitle: scenes[detailIndex]?.name ?? ""
    entryFocus: editor.routesLocked ? viewPart : cards.count ? cards : null
    returnFocus: cards.opener
    onBackRequested: detailId = ""
    onDetailIndexChanged: {
        if (detailIndex >= 0)
            cards.currentIndex = detailIndex
        else
            detailId = ""
    }
    Component.onCompleted: editor.ensureLoaded()

    component Locators: RowLayout {
        id: locators
        readonly property bool compact: panel.horizontal && panel.width < 840
        spacing: 4
        Repeater {
            model: panel.editor.operator.cardMode === "both" ? ["projection", "program"] : ["program"]
            ToolButton {
                id: locator
                required property string modelData
                objectName: "locate_" + modelData
                SceneDestination { id: output; editor: panel.editor; bus: locator.modelData }
                readonly property string targetId: output.liveId || output.selectedId
                readonly property int targetIndex: panel.scenes.findIndex(scene => scene.id === targetId)
                readonly property string sceneName: panel.scenes[targetIndex]?.name ?? ""
                enabled: targetIndex >= 0
                Layout.preferredWidth: locators.compact ? 34 : panel.horizontal ? 118 : 160
                Layout.preferredHeight: 34
                Layout.fillWidth: !panel.horizontal
                Layout.minimumWidth: 0
                icon.source: Theme.icon(output.glyph)
                icon.color: output.liveId ? Theme.accent : Theme.muted
                icon.width: 16
                icon.height: 16
                horizontalPadding: 5
                display: locators.compact ? AbstractButton.IconOnly : AbstractButton.TextBesideIcon
                text: sceneName
                font: Typography.secondary
                Accessible.name: qsTr("Locate %1 · %2").arg(output.name).arg(sceneName)
                ToolTip.visible: hovered || visualFocus
                ToolTip.delay: 500
                ToolTip.text: Accessible.name
                onClicked: cards.locate(targetIndex, visualFocus ? Qt.TabFocusReason : Qt.MouseFocusReason)
            }
        }
    }

    headerActions: horizontal ? header : null
    Component {
        id: header
        RowLayout {
            spacing: 8
            Loader { active: panel.showLocators; visible: active; sourceComponent: Locators {} }
            ProgramBar { editor: panel.editor }
        }
    }

    GridLayout {
        id: content
        columns: panel.horizontal && panel.editor.routesLocked ? 2 : 1
        anchors.fill: parent
        anchors.leftMargin: 10
        anchors.rightMargin: 10
        anchors.topMargin: 8
        columnSpacing: 12
        rowSpacing: 8
        Loader {
            Layout.fillWidth: true
            active: !panel.horizontal
            visible: active
            sourceComponent: ProgramBar { editor: panel.editor }
        }
        RecordingFeedback { id: feedbackRecording; recorder: panel.editor.recording }
        Label {
            visible: !!text && (!panel.horizontal || !!panel.editor.recording.error)
            Layout.columnSpan: content.columns
            Layout.fillWidth: true
            color: panel.editor.recording.error ? Theme.recording : Theme.muted
            text: feedbackRecording.message
            wrapMode: Text.Wrap
            maximumLineCount: panel.horizontal ? 1 : 3
            elide: Text.ElideRight
            font: Typography.secondary
        }
        RowLayout {
            // Only the active part can retry a rejected room take.
            visible: !!panel.editor.error && !(panel.editor.routesLocked && panel.editor.error === "entry")
                     && (panel.editor.error !== "camera" || panel.canGoBack || panel.editor.failedSceneIds.length === 0)
            Layout.columnSpan: content.columns
            Layout.fillWidth: true
            SceneMessages { id: feedback; code: panel.editor.error }
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: feedback.message
                color: Theme.text
                font: Typography.secondary
                wrapMode: Text.Wrap
                maximumLineCount: panel.horizontal ? 1 : 3
                elide: Text.ElideRight
                ToolTip.visible: truncated && errorHover.hovered
                ToolTip.text: text
                HoverHandler { id: errorHover }
            }
            IconButton {
                glyph: "reload"
                text: qsTr("Try again")
                enabled: !panel.editor.busy
                onClicked: panel.editor.retry()
            }
        }
        Loader {
            Layout.fillWidth: true
            active: !panel.horizontal && panel.showLocators
            visible: active
            sourceComponent: Locators {}
        }
        GridLayout {
            visible: panel.editor.routesLocked
            columns: panel.horizontal ? 1 : 2
            columnSpacing: 8
            rowSpacing: 4
            Layout.fillWidth: !panel.horizontal
            Layout.preferredWidth: panel.horizontal ? 170 : -1
            Layout.minimumWidth: 0
            Label {
                text: qsTr("The online room controls the outputs")
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                font: Typography.secondaryStrong
                color: Theme.text
                wrapMode: Text.Wrap
                Accessible.role: Accessible.AlertMessage
                onVisibleChanged: if (visible) Accessible.announce(text)
            }
            Button {
                id: viewPart
                objectName: "viewPart"
                text: qsTr("View part")
                Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
                Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
                onClicked: panel.viewPartRequested()
            }
        }
        SceneGrid {
            id: cards
            visible: !panel.canGoBack
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            editor: panel.editor
            horizontal: panel.horizontal
            scenes: panel.scenes
            onOperate: sceneId => panel.detailId = sceneId
            onDetach: sceneId => panel.windowRequested(sceneId)
        }
        Loader {
            active: panel.canGoBack
            visible: active
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            Layout.bottomMargin: 8
            sourceComponent: SceneDetail {
                editor: panel.editor
                scene: panel.scenes[panel.detailIndex]
                horizontal: panel.horizontal
                detachable: true
                onDetachRequested: panel.windowRequested(panel.detailId)
            }
        }
    }
}
