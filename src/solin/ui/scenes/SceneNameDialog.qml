pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

SceneEditDialog {
    id: dialog
    objectName: "sceneNameDialog"
    property string action
    readonly property bool profile: action.endsWith("Collection")
    readonly property bool creating: action.startsWith("create")
    readonly property bool layer: action === "updateLayer"
    readonly property string name: field.text.trim()
    readonly property bool duplicate: {
        if (!name || (!profile && !layer))
            return false
        const entries = profile ? editor.document.collections : editor.scene.layers
        const excluded = creating ? "" : profile ? collectionId : layerId
        const key = value => (profile ? value.replace(/\s+/g, " ") : value).toLowerCase()
        return entries?.some(item => item.id !== excluded && key(item.name) === key(name)) ?? false
    }
    title: layer ? qsTr("Rename source")
                 : profile ? (creating ? qsTr("New scene profile") : qsTr("Rename scene profile"))
                           : (creating ? qsTr("New scene") : qsTr("Rename scene"))
    acceptText: creating ? qsTr("Create") : qsTr("Save")
    valid: !!name && !duplicate

    function edit(command: string, value = "") {
        action = command
        field.text = value
        open()
        field.forceActiveFocus()
        field.selectAll()
    }

    onAccepted: {
        if (!canSave)
            return
        const args = {name}
        if (layer || action === "renameScene")
            args.id = layer ? layerId : sceneId
        editor.execute(action, args)
    }
    contentItem: ColumnLayout {
        AppTextField {
            id: field
            objectName: "sceneName"
            Layout.fillWidth: true
            placeholderText: qsTr("Name")
            Accessible.name: placeholderText
            maximumLength: dialog.profile ? 80 : 120
            onAccepted: if (dialog.canSave) dialog.accept()
        }
        Label {
            visible: dialog.duplicate
            text: qsTr("This name is already in use.")
            color: Theme.accent
        }
    }
}
