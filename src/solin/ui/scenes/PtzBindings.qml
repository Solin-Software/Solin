pragma ComponentBehavior: Bound
import QtQuick
import "../design"

QtObject {
    id: bindings
    required property Item host
    required property var ptz
    required property bool idle
    required property bool active

    readonly property bool exposed: active && host.visible && host.enabled && host.Window.active
    readonly property bool accepting: exposed && idle
        && !(host.Window.window as InteractionWindow)?.popupBlocking

    readonly property Instantiator shortcuts: Instantiator {
        model: bindings.active ? [
            { key: "ptz.previousCamera", sequence: "Ctrl+PgUp" },
            { key: "ptz.nextCamera", sequence: "Ctrl+PgDown" },
            { key: "ptz.stop", sequence: "Space" },
            ...Array.from({ length: 9 }, (_, i) => ({ key: "ptz.preset." + (i + 1), sequence: String(i + 1) }))
        ] : []
        delegate: CommandShortcut {
            id: binding
            required property var modelData
            // Only an active movement takes Space away from the focused control.
            active: command.key === "ptz.stop" ? bindings.exposed : bindings.accepting
            sequence: modelData.sequence
            command: PythonCommand {
                target: bindings.ptz
                key: binding.modelData.key
            }
        }
    }
}
