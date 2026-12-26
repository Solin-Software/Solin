pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: router
    required property var output
    readonly property bool running: !!Window.window?.visible
    readonly property var windows: new Map()

    Component {
        id: surface
        ClockWindow { output: router.output }
    }

    Connections {
        target: router.output
        function onRoutesChanged() { router.reconcile() }
    }

    onRunningChanged: reconcile()
    Component.onCompleted: reconcile()
    Component.onDestruction: {
        output?.setMounted(false)
        for (const window of windows.values())
            window.hide()
    }

    function reconcile() {
        const handles = running && output ? output.handles : []
        for (const [handle, window] of Array.from(windows.entries())) {
            if (!handles.includes(handle)) {
                windows.delete(handle)
                window.hide()
                window.destroy()
            }
        }
        // Release retired screens synchronously. Let media finish the same ownership
        // notification before showing a new window, regardless of connection order.
        if (handles.length)
            Qt.callLater(present)
        else
            output?.setMounted(false)
    }

    function present() {
        if (!running || !output)
            return
        for (const handle of output.handles) {
            const window = windows.get(handle) ?? surface.createObject(router, { handle })
            if (window && output.present(handle, window))
                windows.set(handle, window)
            else {
                windows.delete(handle)
                window?.hide()
                window?.destroy()
                output.reportFailure(handle)
            }
        }
        output.setMounted(windows.size > 0)
    }
}
