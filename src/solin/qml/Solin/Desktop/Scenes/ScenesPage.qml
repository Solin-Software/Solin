pragma Translator: "ScenesEditorView"
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

FocusScope {
    id: page
    objectName: "desktopScenesPage"
    required property QtObject sceneModel
    required property var theme
    readonly property bool available: !!sceneModel && sceneModel.available

    function openCreate() {
        sceneModel.clearFeedback()
        nameDialog.sceneId = ""
        sceneName.text = ""
        nameDialog.open()
    }

    function openRename(sceneId, name) {
        sceneModel.clearFeedback()
        nameDialog.sceneId = sceneId
        sceneName.text = name
        nameDialog.open()
    }

    function openDelete(sceneId, name) {
        sceneModel.clearFeedback()
        deleteDialog.sceneId = sceneId
        deleteDialog.sceneName = name
        deleteDialog.refreshReplacement(false)
        deleteDialog.open()
    }

    component SceneDialog: Dialog {
        id: dialog
        required property string acceptText
        property string acceptObjectName: ""
        property bool canSubmit: true
        signal submitRequested()

        anchors.centerIn: Overlay.overlay
        width: Math.min(420, Overlay.overlay ? Overlay.overlay.width - 32 : page.width)
        modal: true
        padding: 16
        palette.windowText: page.theme.textPrimary
        palette.text: page.theme.textPrimary
        palette.base: page.theme.bg
        palette.button: page.theme.surfaceChrome
        palette.buttonText: page.theme.textPrimary
        palette.highlight: page.theme.accentMuted
        palette.highlightedText: page.theme.textPrimary

        background: Rectangle {
            radius: 8
            color: page.theme.surfaceChrome
            border.color: page.theme.borderChrome
        }

        footer: ColumnLayout {
            spacing: 8

            Label {
                Layout.fillWidth: true
                Layout.leftMargin: 16
                Layout.rightMargin: 16
                visible: text.length > 0
                text: dialog.visible && page.available ? page.sceneModel.feedback : ""
                color: page.theme.dangerText || page.theme.textPrimary
                wrapMode: Text.WordWrap
            }

            RowLayout {
                Layout.alignment: Qt.AlignRight
                Layout.rightMargin: 16
                Layout.bottomMargin: 12
                ScenesButton {
                    theme: page.theme
                    text: qsTr("Cancel")
                    onClicked: dialog.close()
                }
                ScenesButton {
                    theme: page.theme
                    primary: true
                    objectName: dialog.acceptObjectName
                    text: dialog.acceptText
                    enabled: dialog.canSubmit
                    onClicked: dialog.submitRequested()
                }
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            visible: page.available

            Label {
                Layout.fillWidth: true
                text: page.available ? page.sceneModel.obsStatus : ""
                color: page.theme.textSecondary
                wrapMode: Text.WordWrap
            }

            ScenesButton {
                theme: page.theme
                text: qsTr("Undo")
                enabled: page.available && page.sceneModel.canUndo
                onClicked: page.sceneModel.undo()
            }

            ScenesButton {
                theme: page.theme
                text: qsTr("Redo")
                enabled: page.available && page.sceneModel.canRedo
                onClicked: page.sceneModel.redo()
            }
        }

        Label {
            objectName: "desktopScenesFeedback"
            Layout.fillWidth: true
            visible: !nameDialog.visible && !deleteDialog.visible && !transitionDialog.visible && text.length > 0
            text: page.available ? page.sceneModel.feedback : ""
            color: page.theme.dangerText || page.theme.textPrimary
            wrapMode: Text.WordWrap
        }

        ListView {
            id: sceneList
            objectName: "desktopScenesList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: page.available
            clip: true
            spacing: 4
            model: page.available ? page.sceneModel.scenes : null
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            delegate: ItemDelegate {
                id: sceneRow
                required property int index
                required property string sceneId
                required property string sceneName
                required property bool isMediaScene
                required property bool isLiveScene

                objectName: "desktopSceneRow-" + sceneId
                width: Math.max(0, ListView.view.width - 10)
                height: 44
                padding: 8
                highlighted: page.available && page.sceneModel.selectedSceneId === sceneId
                text: sceneName
                Accessible.selected: highlighted
                onClicked: page.sceneModel.selectScene(sceneId)
                onHighlightedChanged: {
                    if (highlighted)
                        sceneList.positionViewAtIndex(index, ListView.Contain)
                }

                contentItem: RowLayout {
                    spacing: 6

                    Label {
                        Layout.fillWidth: true
                        color: page.theme.textPrimary
                        text: sceneRow.sceneName
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                    }

                    Label {
                        visible: sceneRow.isMediaScene
                        color: page.theme.textSecondary
                        text: qsTranslate("ScenesBridge", "Media")
                    }

                    Label {
                        visible: sceneRow.isLiveScene
                        color: page.theme.success || page.theme.accentText
                        text: qsTranslate("ScenesBridge", "Live")
                    }

                    ScenesButton {
                        id: options
                        objectName: "desktopSceneOptions-" + sceneRow.sceneId
                        theme: page.theme
                        text: "⋯"
                        Accessible.name: qsTranslate("TalkThemeEditorView", "More options")
                        onClicked: {
                            page.sceneModel.selectScene(sceneRow.sceneId)
                            actionMenu.targetIndex = sceneRow.index
                            actionMenu.targetId = sceneRow.sceneId
                            actionMenu.targetName = sceneRow.sceneName
                            actionMenu.targetMedia = sceneRow.isMediaScene
                            actionMenu.popup(options, 0, options.height)
                        }
                    }
                }

                background: Rectangle {
                    radius: 5
                    color: sceneRow.highlighted ? page.theme.accentTint
                        : sceneRow.hovered ? page.theme.hover : page.theme.surfaceChrome
                    border.color: sceneRow.visualFocus ? page.theme.accent : page.theme.borderChrome
                    border.width: sceneRow.visualFocus ? 2 : 1
                }
            }
        }

        Label {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: !page.available
            text: qsTranslate("OBSScenePopup", "No scenes available")
            color: page.theme.textSecondary
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            wrapMode: Text.WordWrap
        }
    }

    Menu {
        id: actionMenu
        objectName: "desktopScenesMenu"
        property int targetIndex: -1
        property string targetId: ""
        property string targetName: ""
        property bool targetMedia: false
        palette.window: page.theme.surfaceChrome
        palette.text: page.theme.textPrimary
        palette.highlight: page.theme.hoverStrong
        palette.highlightedText: page.theme.textPrimary

        MenuItem {
            text: qsTranslate("SceneWindow", "Show this scene on the virtual camera")
            enabled: page.available && page.sceneModel.takeOutputs.indexOf("virtual_camera") >= 0
            onTriggered: page.sceneModel.takeScene(actionMenu.targetId, "virtual_camera")
        }
        MenuItem {
            text: qsTranslate("SceneWindow", "Show this scene on the projection")
            enabled: page.available && page.sceneModel.takeOutputs.indexOf("media_windows") >= 0
            onTriggered: page.sceneModel.takeScene(actionMenu.targetId, "media_windows")
        }
        MenuSeparator {}
        MenuItem {
            objectName: "desktopSceneRenameAction"
            text: qsTr("Rename…")
            onTriggered: page.openRename(actionMenu.targetId, actionMenu.targetName)
        }
        MenuItem {
            text: qsTr("Duplicate")
            onTriggered: page.sceneModel.duplicateScene(actionMenu.targetId)
        }
        MenuItem {
            text: qsTranslate("ScenePtzPanel", "Move up")
            enabled: actionMenu.targetIndex > 0
            onTriggered: page.sceneModel.moveScene(actionMenu.targetId, -1)
        }
        MenuItem {
            text: qsTranslate("ScenePtzPanel", "Move down")
            enabled: actionMenu.targetIndex < sceneList.count - 1
            onTriggered: page.sceneModel.moveScene(actionMenu.targetId, 1)
        }
        MenuItem {
            text: actionMenu.targetMedia ? qsTr("Remove media") : qsTr("Set as media")
            onTriggered: page.sceneModel.setMediaScene(actionMenu.targetId, !actionMenu.targetMedia)
        }
        MenuItem {
            objectName: "desktopSceneTransitionAction"
            text: qsTr("Transition override")
            onTriggered: transitionDialog.openFor(actionMenu.targetId)
        }
        MenuSeparator {}
        MenuItem {
            objectName: "desktopSceneDeleteAction"
            text: qsTr("Delete…")
            enabled: sceneList.count > 1
            onTriggered: page.openDelete(actionMenu.targetId, actionMenu.targetName)
        }
    }

    SceneDialog {
        id: transitionDialog
        objectName: "desktopSceneTransitionDialog"
        property string sceneId: ""
        title: qsTr("Transition override")
        acceptText: qsTr("Save")
        acceptObjectName: "desktopSceneTransitionSave"
        onSubmitRequested: {
            if (page.sceneModel.setSceneTransition(sceneId, kind.currentValue, duration.value))
                close()
        }

        function openFor(id) {
            const current = page.sceneModel.sceneTransition(id)
            if (current.kind === undefined)
                return
            page.sceneModel.clearFeedback()
            sceneId = id
            kind.currentIndex = kind.indexOfValue(current.kind)
            duration.value = current.duration
            open()
        }

        contentItem: ColumnLayout {
            spacing: 12

            ComboBox {
                id: kind
                objectName: "desktopSceneTransitionKind"
                Layout.fillWidth: true
                Accessible.name: transitionDialog.title
                textRole: "label"
                valueRole: "key"
                model: [
                    {key: "", label: qsTr("Use profile transition")},
                    {key: "cut", label: qsTr("Cut")},
                    {key: "dissolve", label: qsTr("Dissolve")},
                    {key: "fade_to_black", label: qsTr("Fade through black")},
                    {key: "merge", label: qsTr("Merge")}
                ]
            }

            SpinBox {
                id: duration
                objectName: "desktopSceneTransitionDuration"
                Layout.fillWidth: true
                Accessible.name: qsTr("Transition duration") + " (" + qsTr("ms") + ")"
                enabled: kind.currentValue !== "" && kind.currentValue !== "cut"
                from: 50
                to: 10000
                stepSize: 50
                editable: true
            }

        }
    }

    SceneDialog {
        id: nameDialog
        objectName: "desktopSceneNameDialog"
        property string sceneId: ""
        title: sceneId ? qsTr("Rename scene") : qsTr("New scene")
        acceptText: sceneId ? qsTr("Save") : qsTr("Create")
        acceptObjectName: "desktopSceneSave"
        canSubmit: sceneName.text.trim().length > 0
        onOpened: { sceneName.forceActiveFocus(); sceneName.selectAll() }

        onSubmitRequested: {
            const saved = sceneId ? page.sceneModel.renameScene(sceneId, sceneName.text)
                : page.sceneModel.createScene(sceneName.text)
            if (saved)
                close()
        }

        contentItem: TextField {
            id: sceneName
            objectName: "desktopSceneName"
            placeholderText: qsTr("Name")
            Accessible.name: placeholderText
            onAccepted: if (nameDialog.canSubmit) nameDialog.submitRequested()
            onTextEdited: page.sceneModel.clearFeedback()
        }
    }

    SceneDialog {
        id: deleteDialog
        objectName: "desktopSceneDeleteDialog"
        property string sceneId: ""
        property string sceneName: ""
        property bool needsReplacement: false
        title: qsTr("Delete scene")
        acceptText: qsTr("Delete")
        acceptObjectName: "desktopSceneDelete"
        canSubmit: !needsReplacement || replacement.currentIndex >= 0
        onSubmitRequested: {
            const target = needsReplacement ? replacement.currentValue : ""
            if (page.sceneModel.deleteScene(sceneId, target))
                close()
            else
                refreshReplacement(true)
        }

        function refreshReplacement(preserveChoice) {
            const previous = preserveChoice ? replacement.currentValue : ""
            needsReplacement = page.sceneModel.requiresReplacement(sceneId)
            replacement.model = needsReplacement ? page.sceneModel.replacementScenes(sceneId) : []
            replacement.currentIndex = previous ? replacement.indexOfValue(previous) : -1
        }

        contentItem: ColumnLayout {
            spacing: 12

            Label {
                Layout.fillWidth: true
                text: qsTr("Delete “%1” and remove every reference to it?").arg(deleteDialog.sceneName)
                textFormat: Text.PlainText
                color: page.theme.textPrimary
                wrapMode: Text.WordWrap
            }

            ComboBox {
                id: replacement
                Layout.fillWidth: true
                visible: deleteDialog.needsReplacement
                displayText: currentIndex < 0 ? qsTr("Show this scene instead") : currentText
                Accessible.name: qsTr("Show this scene instead")
                textRole: "name"
                valueRole: "id"
            }

        }
    }
}
