pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: host
    required property var editor
    readonly property bool opened: form.sourceComponent !== null
    Component.onDestruction: if (editor && opened) editor.discard()

    function edit() { begin(false) }
    function timing() { begin(true) }

    function begin(timingOnly: bool) {
        if (opened)
            return
        if (editor.begin(timingOnly))
            form.sourceComponent = timingOnly ? timingView : structureView
    }

    function showAction(action: string, schedule: var) {
        showForm(action, schedule, null)
    }

    function showForm(action: string, schedule: var, section: var) {
        if (opened || editor.busy || editor.running || editor.needsReload)
            return
        editor.clearError()
        form.action = action
        form.target = schedule
        form.section = section
        form.sourceComponent = !section ? actionView : action === "delete" ? removalView : entryView
    }

    Connections {
        target: host.editor
        function onCompleted() { (form.item as CustomDialog)?.close() }
    }

    Loader {
        id: form
        property string action
        property var target
        property var section
        onLoaded: (item as CustomDialog).open()
    }
    Connections {
        target: form.item
        function onClosed() {
            const draft = form.sourceComponent === timingView || form.sourceComponent === structureView
            form.sourceComponent = null
            if (draft)
                host.editor.discard()
            else
                host.editor.clearError()
        }
    }
    Component {
        id: structureView
        CustomStructure { editor: host.editor }
    }
    Component {
        id: timingView
        CustomTiming { editor: host.editor }
    }
    Component {
        id: entryView
        CustomEntry {
            editor: host.editor
            schedule: form.target
            onAboutToShow: {
                const add = form.action === "addPart"
                prepare(add ? {parentKey: form.section.key} : form.section, !add, false)
            }
        }
    }
    Component {
        id: removalView
        CustomRemoval {
            editor: host.editor
            schedule: form.target
            target: form.section
        }
    }
    Component {
        id: actionView
        CustomScheduleAction {
            editor: host.editor
            action: form.action
            target: form.target
        }
    }
}
