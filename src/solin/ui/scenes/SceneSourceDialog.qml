pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

SceneEditDialog {
    id: dialog
    objectName: "sceneSourceDialog"
    property var choices: []
    property string selectedId
    readonly property bool duplicate: used(field.text.trim())
    title: qsTr("Add scene")
    acceptText: qsTr("Add")
    valid: !!selectedId && !!field.text.trim() && !duplicate

    function used(name: string): bool {
        return editor.scene.layers?.some(item => item.name.toLowerCase() === name.toLowerCase()) ?? false
    }

    function suggest(label: string): string {
        let result = label
        for (let i = 2; used(result); ++i) {
            const suffix = " (" + i + ")"
            result = label.slice(0, 120 - suffix.length) + suffix
        }
        return result
    }

    function addSource(kind: string, label: string) {
        editor.execute("addLayer", {kind, sourceId: kind, name: suggest(label)})
    }

    function availableScenes(): var {
        // Exclude the current scene and its ancestors, including indirect references.
        const parents = new Map()
        for (const scene of editor.document.scenes) {
            for (const layer of scene.layers) {
                if (layer.kind === "scene") {
                    if (!parents.has(layer.sourceId))
                        parents.set(layer.sourceId, [])
                    parents.get(layer.sourceId).push(scene.id)
                }
            }
        }
        const excluded = new Set([editor.sceneId])
        excluded.forEach(id => parents.get(id)?.forEach(parentId => excluded.add(parentId)))
        return editor.document.scenes.filter(item => !excluded.has(item.id))
    }

    function choose() {
        choices = availableScenes().map(item => ({code: item.id, label: item.name}))
        selectedId = choices[0]?.code ?? ""
        field.text = choices.length ? suggest(choices[0].label) : ""
        open()
    }

    onAboutToHide: picker.active = false
    onAboutToShow: picker.active = true
    onAccepted: {
        if (canSave)
            editor.execute("addLayer", {kind: "scene", sourceId: selectedId, name: field.text.trim()})
    }

    contentItem: ColumnLayout {
        spacing: 10
        Loader {
            id: picker
            Layout.fillWidth: true
            visible: !!dialog.choices.length
            // The search flyout needs the overlay of an attached dialog.
            active: false
            sourceComponent: SearchableComboBox {
                objectName: "sourcePicker"
                Accessible.name: dialog.title
                model: dialog.choices
                currentValue: dialog.selectedId
                onChosen: code => {
                    dialog.selectedId = code
                    field.text = dialog.suggest(currentText)
                }
            }
        }
        AppTextField {
            id: field
            objectName: "sourceName"
            visible: !!dialog.choices.length
            Layout.fillWidth: true
            maximumLength: 120
            placeholderText: qsTr("Source name")
            Accessible.name: placeholderText
            onAccepted: if (dialog.canSave) dialog.accept()
        }
        Label {
            Layout.fillWidth: true
            visible: !dialog.choices.length || dialog.duplicate
            text: !dialog.choices.length ? qsTr("No other scene can be added without creating a loop.")
                                : qsTr("This name is already in use.")
            wrapMode: Text.Wrap
            color: Theme.muted
        }
    }
}
