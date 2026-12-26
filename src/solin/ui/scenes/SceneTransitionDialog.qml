pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

SceneEditDialog {
    id: dialog
    objectName: "sceneTransitionDialog"
    property bool overrideScene
    readonly property var choices: [
        {kind: "cut", label: qsTr("Cut"), detail: qsTr("Switch immediately.")},
        {kind: "dissolve", label: qsTr("Dissolve"), detail: qsTr("Blend the two scenes.")},
        {kind: "fade_to_black", label: qsTr("Fade through black"), detail: qsTr("Fade out, then fade in.")},
        {kind: "merge", label: qsTr("Merge"), detail: qsTr("Move shared sources and fade the rest.")}
    ]
    readonly property bool inheriting: overrideScene && inherit.checked
    readonly property int milliseconds: duration.acceptableInput ? Number(duration.text) : 0
    readonly property bool animated: kind.currentIndex > 0
    title: overrideScene ? qsTr("Scene transition") : qsTr("Profile transition")
    acceptText: qsTr("Apply")
    valid: inheriting || !animated || (duration.acceptableInput && /^\d+$/.test(duration.text))

    function edit(scene: bool) {
        overrideScene = scene
        inherit.checked = scene && !editor.scene.transition
        load(scene && editor.scene.transition || editor.document.transition)
        open()
    }

    function load(spec: var) {
        kind.currentIndex = choices.findIndex(choice => choice.kind === spec.kind)
        duration.text = String(spec.duration || 350)
    }

    onAccepted: {
        if (canSave)
            editor.execute("setTransition", {
                id: overrideScene ? sceneId : "",
                transition: inheriting ? null : {kind: kind.currentValue, duration: animated ? milliseconds : 0}
            })
    }

    contentItem: ColumnLayout {
        spacing: 10
        CheckBox {
            id: inherit
            objectName: "inheritTransition"
            visible: dialog.overrideScene
            text: qsTr("Use profile transition")
            onToggled: dialog.load(checked ? dialog.editor.document.transition
                                           : dialog.editor.scene.transition ?? dialog.editor.document.transition)
        }
        ComboBox {
            id: kind
            objectName: "transitionKind"
            Layout.fillWidth: true
            Accessible.name: dialog.title
            model: dialog.choices
            valueRole: "kind"
            textRole: "label"
            enabled: !dialog.inheriting
        }
        Label {
            Layout.fillWidth: true
            text: dialog.choices[kind.currentIndex]?.detail ?? ""
            color: Theme.muted
            wrapMode: Text.Wrap
        }
        RowLayout {
            enabled: dialog.animated && !dialog.inheriting
            Label {
                id: label
                Layout.fillWidth: true
                text: qsTr("Duration (ms)")
            }
            AppTextField {
                id: duration
                objectName: "transitionDuration"
                Accessible.name: label.text
                validator: IntValidator { bottom: 50; top: 10000; locale: "C" }
                maximumLength: 5
                inputMethodHints: Qt.ImhDigitsOnly
                onAccepted: if (dialog.canSave) dialog.accept()
            }
        }
        Label {
            visible: !dialog.valid
            text: qsTr("Enter a duration from 50 to 10000 ms.")
            color: Theme.accent
        }
    }
}
