pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

SceneEditDialog {
    id: dialog
    objectName: "sceneDeleteDialog"
    property bool profile
    readonly property string target: profile ? editor.document.collectionId : editor.sceneId
    readonly property var entries: (profile ? editor.document.collections : editor.document.scenes) ?? []
    readonly property string name: entries.find(item => item.id === target)?.name ?? ""
    readonly property bool replacing: profile || target === editor.liveId || target === editor.programId
                                      || target === editor.document.baseId || target === editor.document.programId
    title: profile ? qsTr("Delete scene profile") : qsTr("Delete scene")
    acceptText: qsTr("Delete")
    valid: entries.length > 1 && (!replacing || !!replacement.currentValue)

    function confirm(isProfile: bool) {
        profile = isProfile
        replacement.currentIndex = 0
        open()
    }

    onAccepted: {
        if (!canSave)
            return
        if (profile)
            editor.execute("deleteCollection", {id: replacement.currentValue})
        else
            editor.execute("deleteScene", {id: target, replacementId: replacing ? replacement.currentValue : ""})
    }
    contentItem: ColumnLayout {
        spacing: 10
        Label {
            Layout.fillWidth: true
            text: dialog.profile ? qsTr("Delete “%1” and all its scenes?").arg(dialog.name)
                                 : qsTr("Delete “%1” and remove every reference to it?").arg(dialog.name)
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
        }
        Label {
            id: prompt
            visible: dialog.replacing
            text: dialog.profile ? qsTr("Switch to this profile") : qsTr("Show this scene instead")
            font: Typography.strong
        }
        ComboBox {
            id: replacement
            objectName: "sceneReplacement"
            Layout.fillWidth: true
            visible: dialog.replacing
            Accessible.name: prompt.text
            model: dialog.entries.filter(item => item.id !== dialog.target)
            textRole: "name"
            valueRole: "id"
        }
    }
}
