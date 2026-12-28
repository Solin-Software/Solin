pragma ComponentBehavior: Bound
import QtQuick

// Reconcile by connection handle. Hotplug must not tear down unaffected GPU consumers.
Item {
    id: router
    required property var monitors
    required property var player
    property var windows: new Map()
    readonly property bool running: !!Window.window?.visible
    onRunningChanged: reconcile()
    Component.onCompleted: reconcile()
    Component.onDestruction: {
        for (const output of windows.values())
            output.release()
        windows.clear()
    }
    Connections {
        target: router.monitors
        function onChanged() { router.reconcile() }
    }
    Component {
        id: surface
        ProjectionWindow {
            id: projection
            onDismissed: router.remove(projection)
            player: router.player
            monitors: router.monitors
        }
    }
    function raiseVisible() {
        for (const output of windows.values()) {
            if (output.visible)
                output.raise()
        }
    }
    function remove(output: ProjectionWindow) {
        windows.delete(output.handle)
        output.release()
    }
    function reconcile() {
        if (!monitors || !player)
            return
        const handles = running ? monitors.outputs : []
        // Snapshot before deletion. Mutating Qt's live Map iterator can skip adjacent windows.
        for (const [handle, output] of Array.from(windows.entries())) {
            if (!handles.includes(handle)) {
                // Disconnection, reassignment and shutdown must free the display immediately.
                if (running && monitors.screens.some(s => s.handle === handle && s.owner === "off"))
                    output.dismiss()
                else
                    remove(output)
            }
        }
        for (const handle of handles) {
            let output = windows.get(handle)
            if (!output) {
                output = surface.createObject(router, { handle })
                if (!output) {
                    monitors.reportStatus(handle, "failed")
                    continue
                }
                windows.set(handle, output)
            }
            output.present()
        }
    }
}
