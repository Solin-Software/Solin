pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

AppPage {
    id: root
    objectName: "scenesPage"
    required property var editor
    required property var preferences
    readonly property bool room: editor.isRoomEditor
    readonly property bool appRoutesLocked: !room && editor.routesLocked
    readonly property var document: editor.document
    readonly property var profiles: room ? [] : document.collections ?? []
    readonly property string profileName: profiles.find(item => item.id === document.collectionId)?.name ?? ""
    readonly property bool dragging: scenes.dragging || sourcePane.dragging
    readonly property bool conflict: editor.error === "conflict"
    readonly property bool editable: editor.ready && !editor.busy && !conflict && !stage.interacting
    readonly property var host: Window.window
    readonly property bool interactive: visible && enabled && !(host?.shortcutsBlocked
                                              ?? (Window.window as InteractionWindow)?.popupBlocking ?? false)
    readonly property bool shortcuts: interactive && editable && !dragging
    readonly property bool targetScene: scenes.focused || !editor.layerId
    signal windowRequested(string sceneId)
    readonly property int preferredCanvasWidth: 520
    readonly property var fitModes: [
        {mode: "contain", label: qsTr("Contain")},
        {mode: "cover", label: qsTr("Cover")},
        {mode: "stretch", label: qsTr("Stretch")}
    ]

    subtitle: profileName
    Component.onCompleted: editor.ensureLoaded()
    canGoBack: stage.interacting || dragging
    onBackRequested: cancelInteraction()
    onVisibleChanged: {
        if (!visible) {
            leftPanel.dismiss()
            rightPanel.dismiss()
            cancelInteraction()
        }
    }

    function cancelInteraction() {
        scenes.cancelDrag()
        sourcePane.cancelDrag()
        stage.cancelInteraction()
    }

    function renameSource() {
        names.edit("updateLayer", editor.layer.name)
    }

    function renameScene() {
        names.edit("renameScene", editor.scene.name)
    }

    headerControls: [
        IconButton {
            id: undo
            objectName: "sceneUndo"
            text: qsTr("Undo")
            glyph: "reset"
            enabled: root.editable && !root.appRoutesLocked && root.editor.canUndo
            onClicked: root.editor.execute("undo", {})
        },
        IconButton {
            id: redo
            objectName: "sceneRedo"
            text: qsTr("Redo")
            glyph: "redo"
            enabled: root.editable && !root.appRoutesLocked && root.editor.canRedo
            onClicked: root.editor.execute("redo", {})
        },
        IconButton {
            objectName: "sceneProfiles"
            visible: !root.room
            text: qsTr("Scene profiles")
            glyph: "slide-multiple"
            enabled: root.editable
            onClicked: profileMenu.popup(this, 0, height)
        },
        Button {
            objectName: "sceneTransition"
            text: qsTr("Transition")
            enabled: root.editable
            onClicked: transitionDialog.edit(false)
        },
        IconButton {
            objectName: "sceneSettings"
            text: qsTr("Output options")
            glyph: "settings"
            enabled: root.editable
            onClicked: (settings.item as AppMenu).popup(this, 0, height)
        }
    ]

    SceneMessages { id: feedback; code: root.editor.error }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: root.viewportLeftInset
        anchors.rightMargin: root.viewportRightInset
        anchors.topMargin: 10
        anchors.bottomMargin: 12
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            visible: !!root.editor.error
            Label {
                objectName: "sceneError"
                Layout.fillWidth: true
                text: feedback.message
                textFormat: Text.PlainText
                color: Theme.text
                font: Typography.secondary
                wrapMode: Text.Wrap
            }
            Button {
                objectName: "retryScenes"
                text: qsTr("Try again")
                enabled: !root.editor.busy
                onClicked: root.editor.retry()
            }
            IconButton {
                objectName: "dismissSceneError"
                visible: root.editor.ready && !root.conflict
                glyph: "close"
                text: qsTr("Dismiss")
                onClicked: root.editor.dismissError()
            }
        }

        BusyIndicator {
            Layout.alignment: Qt.AlignCenter
            Layout.fillHeight: true
            visible: !root.editor.ready
            running: visible && !root.editor.error
        }

        RowLayout {
            id: split
            spacing: 12
            objectName: "sceneSplit"
            visible: root.editor.ready
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0

            EditorSidePanel {
                id: leftPanel
                title: qsTranslate("SceneListPane", "Scenes")
                preferredWidth: root.preferences.panelSizes.scenes
                onWidthChosen: size => root.preferences.setPanelSize("scenes", size)
                popupName: "scenesFlyout"
                onFocusRequested: reason => scenes.focusList(reason)
                objectName: "scenesPanel"
                row: split
                reservedWidth: rightPanel.occupiedWidth
                trailing: false
                panel: SceneListPane {
                    id: scenes
                    anchors.fill: parent
                    editor: root.editor
                    sources: false
                    options: sceneMenu
                    enabled: root.editable && !sourcePane.dragging
                    onAddRequested: names.edit("createScene")
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 0
                Layout.minimumWidth: 320
                spacing: 8
                RowLayout {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 38
                    IconButton {
                        objectName: "toggleScenes"
                        glyph: leftPanel.expanded ? "chevron-left" : "dock-left"
                        text: leftPanel.expanded ? qsTr("Hide scenes") : qsTr("Show scenes")
                        onClicked: leftPanel.toggle(visualFocus)
                    }
                    Label {
                        Layout.fillWidth: true
                        text: root.editor.scene.name ?? ""
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        font: Typography.groupTitle
                        color: Theme.text
                    }
                    BusyIndicator {
                        implicitWidth: 24
                        implicitHeight: 24
                        running: root.editor.busy && root.visible
                    }
                    SceneRoute {
                        id: projection
                        objectName: "projectScene"
                        visible: !root.room
                        editor: root.editor
                        scene: root.editor.scene
                        bus: "projection"
                        compact: sourceBar.width < 540
                        editable: root.editable
                    }
                    SceneRoute {
                        id: program
                        objectName: "programScene"
                        editor: root.editor
                        scene: root.editor.scene
                        bus: "program"
                        compact: sourceBar.width < 540
                        editable: root.editable
                    }
                    IconButton {
                        objectName: "toggleSources"
                        glyph: rightPanel.expanded ? "chevron-right" : "dock-right"
                        text: rightPanel.expanded ? qsTr("Hide sources") : qsTr("Show sources")
                        onClicked: rightPanel.toggle(visualFocus)
                    }
                }
                SceneCanvas {
                    id: stage
                    onOptionsRequested: (x, y) => sourceMenu.popup(stage, x, y)
                    enabled: !root.conflict
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 0
                    editor: root.editor
                }
                RowLayout {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 38
                    visible: stage.framing
                    Label {
                        Layout.fillWidth: true
                        text: stage.framingReady ? qsTr("Frame source") : qsTr("Waiting for source…")
                        elide: Text.ElideRight
                        font: Typography.secondary
                    }
                    Button {
                        text: qsTr("Cancel")
                        onClicked: stage.cancelInteraction()
                    }
                    Button {
                        objectName: "applyFrame"
                        text: qsTr("Apply")
                        highlighted: true
                        enabled: stage.framingReady
                        onClicked: stage.applyFraming()
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 38
                    visible: !stage.framing
                    id: sourceBar
                    readonly property bool empty: !sourcePane.entries.length
                    readonly property bool selected: !!root.editor.layerId
                    readonly property bool showLabels: width >= root.preferredCanvasWidth + (root.editor.ptz.available ? 124 : 0)
                    enabled: root.editable
                    Button {
                        objectName: "addFirstSource"
                        visible: sourceBar.empty
                        enabled: !!root.editor.sceneId
                        icon.source: Theme.icon("add")
                        text: qsTr("Add source")
                        onClicked: addMenu.popup(this, 0, height)
                    }
                    Label {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: sourceBar.empty ? "" : root.editor.layer.name ?? qsTr("Select a source")
                        textFormat: Text.PlainText
                        font: Typography.secondaryStrong
                        color: Theme.muted
                        elide: Text.ElideRight
                    }
                    component SourceAction: ToolButton {
                        display: sourceBar.showLabels ? AbstractButton.TextBesideIcon : AbstractButton.IconOnly
                        icon.width: 18
                        icon.height: 18
                        ToolTip.visible: hovered && !sourceBar.showLabels
                        ToolTip.delay: 600
                        ToolTip.text: text
                    }
                    SourceAction {
                        objectName: "openPtz"
                        visible: root.editor.ptz.available
                        icon.source: Theme.icon("video")
                        text: qsTr("Camera controls")
                        onClicked: ptzPanel.popup()
                    }
                    SourceAction {
                        objectName: "beginFraming"
                        visible: sourceBar.selected
                        icon.source: Theme.icon("crop")
                        text: qsTr("Frame source")
                        enabled: stage.canFrame
                        onClicked: stage.beginFraming()
                    }
                    SourceAction {
                        objectName: "editSourceProperties"
                        visible: sourceBar.selected
                        icon.source: Theme.icon("bounds")
                        text: qsTr("Source properties")
                        enabled: sourceMenu.editable
                        onClicked: properties.edit()
                    }
                    IconButton {
                        objectName: "sourceProperties"
                        visible: sourceBar.selected
                        glyph: "more"
                        text: qsTr("Source options")
                        onClicked: sourceMenu.popup(this, 0, height)
                    }
                }
            }

            EditorSidePanel {
                id: rightPanel
                title: qsTranslate("SceneListPane", "Sources")
                preferredWidth: root.preferences.panelSizes.sources
                onWidthChosen: size => root.preferences.setPanelSize("sources", size)
                popupName: "sourcesFlyout"
                onFocusRequested: reason => sourcePane.focusList(reason)
                objectName: "sourcesPanel"
                row: split
                reservedWidth: root.preferredCanvasWidth
                trailing: true
                panel: SceneListPane {
                    id: sourcePane
                    anchors.fill: parent
                    enabled: root.editable && !scenes.dragging
                    editor: root.editor
                    sources: true
                    options: sourceMenu
                    onAddRequested: button => addMenu.popup(button, 0, button.height)
                }
            }
        }
    }

    AppMenu {
        id: profileMenu
        objectName: "sceneProfileMenu"
        AppMenu.Items {
            target: profileMenu
            model: root.profiles
            delegate: MenuItem {
                required property var modelData
                objectName: "activateProfile_" + modelData.id
                text: modelData.name
                checkable: true
                enabled: !root.appRoutesLocked && !root.editor.recording.busy
                checked: modelData.id === root.document.collectionId
                onTriggered: if (modelData.id !== root.document.collectionId)
                                 root.editor.execute("activateCollection", {id: modelData.id})
            }
        }
        MenuSeparator {}
        MenuItem {
            objectName: "createCollection"
            enabled: !root.editor.recording.busy
            text: qsTr("New scene profile…")
            onTriggered: names.edit("createCollection")
        }
        MenuItem {
            objectName: "renameCollection"
            text: qsTr("Rename profile…")
            onTriggered: names.edit("renameCollection", root.profileName)
        }
        MenuItem {
            objectName: "deleteCollection"
            text: qsTr("Delete profile…")
            enabled: !root.appRoutesLocked && root.profiles.length > 1 && !root.editor.recording.busy
            onTriggered: deletion.confirm(true)
        }
    }

    component SceneToggle: MenuItem {
        id: toggle
        required property bool committed
        checkable: true
        Binding on checked {
            when: !root.editor.busy
            value: toggle.committed
            restoreMode: Binding.RestoreNone
        }
    }

    component AutoSwitch: SceneToggle {
        objectName: "setAutomatic"
        text: qsTr("Auto-switch media")
        committed: !!root.document.automatic
        enabled: !root.appRoutesLocked && !!root.document.mediaId
        onTriggered: root.editor.execute("setAutomatic", {enabled: !root.document.automatic})
    }
    Loader {
        id: settings
        sourceComponent: root.room ? roomOptions : appOptions
    }
    Component {
        id: roomOptions
        AppMenu { AutoSwitch {} }
    }
    Component {
        id: appOptions
        AppMenu {
            id: optionsMenu
            SceneToggle {
                objectName: "toggleProgram"
                text: qsTr("Virtual camera")
                enabled: !root.appRoutesLocked && !root.editor.recording.busy
                committed: root.editor.programEnabled
                onTriggered: root.editor.enableProgram(!root.editor.programEnabled)
            }
            AutoSwitch {}
            MenuSeparator {}
            AppMenu {
                id: outputMenu
                objectName: "singleOutputMenu"
                title: qsTr("Show one output")
                enabled: root.editor.operator.ready
                AppMenu.Items {
                    target: outputMenu
                    model: [
                        { mode: "both", label: qsTr("Off (both outputs)") },
                        { mode: "direct", label: qsTr("Entire thumbnail") },
                        { mode: "controls", label: qsTr("Button below thumbnail") }
                    ]
                    delegate: MenuItem {
                        required property var modelData
                        objectName: "cardMode_" + modelData.mode
                        text: modelData.label
                        checkable: true
                        autoExclusive: true
                        checked: root.editor.operator.cardMode === modelData.mode
                        onTriggered: root.editor.operator.setCardMode(modelData.mode)
                    }
                }
            }
            MenuItem {
                objectName: "recordingSettings"
                text: qsTr("Recording…")
                enabled: root.editor.recording.editable
                onTriggered: optionsMenu.recordingDialog.open()
            }
            property RecordingDialog recordingDialog: RecordingDialog { recorder: root.editor.recording }
        }
    }
    AppMenu {
        id: sceneMenu
        objectName: "sceneMenu"
        MenuItem {
            objectName: "takeScene"
            visible: !root.room
            height: visible ? implicitHeight : 0
            text: projection.label
            icon.source: projection.icon.source
            enabled: !root.room && projection.enabled
            onTriggered: projection.click()
        }
        MenuItem {
            objectName: "takeProgram"
            text: program.label
            icon.source: program.icon.source
            enabled: program.enabled
            onTriggered: program.click()
        }
        MenuItem {
            objectName: "openSceneWindow"
            text: qsTr("Open in a new window")
            enabled: root.editor.operator.ready
            onTriggered: root.windowRequested(root.editor.sceneId)
        }
        MenuItem {
            objectName: "renameScene"
            text: qsTr("Rename…")
            onTriggered: root.renameScene()
        }
        MenuItem {
            objectName: "duplicateScene"
            text: qsTr("Duplicate")
            onTriggered: root.editor.execute("duplicateScene", {id: root.editor.sceneId})
        }
        MenuItem {
            objectName: "setMedia"
            readonly property bool media: root.editor.sceneId === root.document.mediaId
            text: media ? qsTr("Remove media role") : qsTr("Set as media")
            enabled: !root.appRoutesLocked && !!root.editor.sceneId
            onTriggered: root.editor.execute("setMedia", {id: media ? "" : root.editor.sceneId})
        }
        SceneToggle {
            objectName: "setPart"
            visible: !root.room
            enabled: !root.room
            height: visible ? implicitHeight : 0
            text: qsTr("Use both outputs when sending")
            committed: !!root.editor.scene.part
            onTriggered: root.editor.execute("setPart", {id: root.editor.sceneId, enabled: !root.editor.scene.part})
        }
        MenuItem {
            objectName: "overrideTransition"
            text: qsTr("Scene transition…")
            onTriggered: transitionDialog.edit(true)
        }
        MenuItem {
            objectName: "sceneEntryActions"
            action: ptzPanel.entryAction
            visible: ptzPanel.hasPresets
            height: visible ? implicitHeight : 0
        }
        ReorderMenu {
            objectName: "sceneOrderMenu"
            view: scenes.reorderView
        }
        MenuSeparator {}
        MenuItem {
            id: deleteScene
            objectName: "deleteScene"
            text: qsTr("Delete…")
            enabled: !root.appRoutesLocked && scenes.entries.length > 1
            onTriggered: deletion.confirm(false)
        }
    }

    AppMenu {
        id: addMenu
        objectName: "addSourceMenu"
        MenuItem {
            objectName: "addParticipants"
            visible: root.room
            enabled: root.room
            height: visible ? implicitHeight : 0
            text: qsTr("Part participants")
            onTriggered: sourceDialog.addSource("participants", text)
        }
        MenuItem {
            objectName: "addContent"
            text: qsTr("Solin content")
            onTriggered: sourceDialog.addSource("content", text)
        }
        MenuItem {
            objectName: "addCamera"
            text: qsTr("Camera…")
            onTriggered: camera.openCamera("", true)
        }
        MenuItem {
            objectName: "addWindow"
            text: qsTr("Window capture…")
            visible: !!root.editor.windows?.platform
            enabled: visible && root.editable
            height: visible ? implicitHeight : 0
            onTriggered: capture.configure(true)
        }
        MenuItem {
            objectName: "addNestedScene"
            text: qsTr("Scene…")
            enabled: scenes.entries.length > 1
            onTriggered: sourceDialog.choose()
        }
    }

    SourceMenu {
        id: sourceMenu
        editor: root.editor
        fitModes: root.fitModes
        sourceList: sourcePane.reorderView
        canvas: stage
        onFrameRequested: {
            rightPanel.dismiss()
            stage.beginFraming()
        }
        onPropertiesRequested: properties.edit()
        onRenameRequested: root.renameSource()
        onControlsRequested: {
            rightPanel.dismiss()
            ptzPanel.popup()
        }
        onConfigureRequested: camera.openCamera(root.editor.layer.sourceId, false)
        onWindowRequested: capture.configure(false)
        onImageRequested: imageDialog.edit()
    }

    PtzPanel { id: ptzPanel; editor: root.editor; canvas: stage }
    CameraDialog { id: camera; editor: root.editor }
    WindowCaptureDialog { id: capture; editor: root.editor }
    CameraImageDialog {
        id: imageDialog
        editor: root.editor
        locale: root.ApplicationWindow.window.locale
    }
    SceneDeleteDialog { id: deletion; editor: root.editor }
    SceneNameDialog { id: names; editor: root.editor }
    SceneSourceDialog { id: sourceDialog; editor: root.editor }
    SceneTransitionDialog { id: transitionDialog; editor: root.editor }
    SourcePropertiesDialog {
        id: properties
        editor: root.editor
        locale: root.ApplicationWindow.window.locale
        fitModes: root.fitModes
    }

    pageShortcuts: ["Ctrl+Z", "Ctrl+Shift+Z", "Ctrl+Y", "F2", "Delete", "F", "Ctrl+R", "Alt+Up", "Alt+Down"]
    Shortcut {
        sequence: "Ctrl+Z"
        enabled: root.shortcuts && undo.enabled
        onActivated: undo.click()
    }
    Shortcut {
        sequences: ["Ctrl+Shift+Z", "Ctrl+Y"]
        enabled: root.shortcuts && redo.enabled
        onActivated: redo.click()
    }
    Shortcut {
        sequence: "F2"
        enabled: root.shortcuts && !!root.editor.sceneId
        onActivated: root.targetScene ? root.renameScene() : root.renameSource()
    }
    Shortcut {
        sequence: "Delete"
        autoRepeat: false
        enabled: root.shortcuts && (root.targetScene ? deleteScene.enabled : !!root.editor.layerId)
        onActivated: {
            if (root.targetScene)
                deletion.confirm(false)
            else
                root.editor.execute("removeLayer", {id: root.editor.layerId})
        }
    }
    Shortcut {
        sequence: "Ctrl+R"
        enabled: root.shortcuts && sourceMenu.editable
        onActivated: sourceMenu.reset()
    }
    Shortcut {
        sequence: "F"
        enabled: root.shortcuts && stage.canFrame
        onActivated: stage.beginFraming()
    }
    Shortcut {
        sequence: "Escape"
        enabled: root.interactive && (root.dragging || stage.interacting)
        onActivated: root.cancelInteraction()
    }
}
