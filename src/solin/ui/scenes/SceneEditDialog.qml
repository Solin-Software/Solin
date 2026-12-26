import QtQuick
import "../design"

EditDialog {
    id: dialog
    required property var editor
    required property bool valid
    property string collectionId
    property string sceneId
    property string layerId
    property int revision

    // A queued edit may finish while focus is moving from a menu to its dialog.
    readonly property bool current: collectionId === editor.document.collectionId
                                    && sceneId === editor.sceneId && layerId === editor.layerId
                                    && revision === editor.document.revision
    canSave: current && editor.ready && !editor.busy && valid
    onAboutToShow: {
        collectionId = editor.document.collectionId
        sceneId = editor.sceneId
        layerId = editor.layerId
        revision = editor.document.revision
    }
    onCurrentChanged: if (visible && !current) reject()
}
