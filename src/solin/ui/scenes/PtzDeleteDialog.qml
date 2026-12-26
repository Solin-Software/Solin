import QtQuick
import "../design"

SceneEditDialog {
    id: dialog
    objectName: "ptzDeleteDialog"
    required property var ptz
    required property var preset
    required property bool idle
    title: qsTr("Delete preset")
    acceptText: qsTr("Delete")
    valid: idle && !!preset
    onAccepted: if (canSave) editor.execute("deletePreset", {
        cameraId: ptz.camera.id, presetId: preset.id
    })
    contentItem: DialogMessage {
        text: qsTr("Delete “%1” and its entry actions in all scene profiles? The preset on the camera will stay unchanged.")
            .arg(dialog.preset?.name ?? "")
    }
}
