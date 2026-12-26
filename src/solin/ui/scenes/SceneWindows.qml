pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"
import "../shell"

Item {
    id: manager
    required property var editor
    readonly property var scenes: editor.document.scenes ?? []
    readonly property var windows: new Map()

    function open(sceneId: string) {
        if (!editor.operator.ready || !scenes.some(scene => scene.id === sceneId))
            return
        let view = windows.get(sceneId)
        if (!view) {
            view = surface.createObject(manager, {sceneId}) as SceneWindow
            if (!view)
                return
            windows.set(sceneId, view)
            view.restore()
        }
        if (!view.visible || view.visibility === Window.Minimized)
            view.showNormal()
        view.raise()
        view.requestActivate()
    }

    function closeAll() {
        for (const view of Array.from(windows.values()))
            view.close()
    }
    Connections {
        target: manager.Window.window
        function onVisibleChanged() {
            if (!manager.Window.window?.visible)
                manager.closeAll()
        }
    }
    Component.onDestruction: closeAll()

    Component {
        id: surface

        SceneWindow {}
    }

    component SceneWindow: InteractionWindow {
        id: view
        required property string sceneId
        readonly property string windowKey: manager.editor.renderId(sceneId)
        readonly property var scene: manager.scenes.find(item => item.id === sceneId)
        objectName: "sceneWindow_" + windowKey
        title: scene?.name ?? ""
        color: Theme.surface
        palette.highlight: Theme.accent
        palette.highlightedText: Theme.accentText
        palette.accent: Theme.accent
        transientParent: null
        minimumWidth: 360
        minimumHeight: 420
        width: 540
        height: 640
        onSceneChanged: if (!scene && visible) close()
        onClosing: {
            save.stop()
            persist()
            manager.windows.delete(sceneId)
            destroy()
        }

        function restore() {
            const value = manager.editor.operator.windowGeometry(windowKey)
            if (!value)
                return
            let rect
            try {
                rect = JSON.parse(value)
            } catch (error) {
                return
            }
            if (!rect || ![rect.x, rect.y, rect.width, rect.height].every(Number.isFinite))
                return
            const screen = Application.screens.find(s => rect.x >= s.virtualX && rect.y >= s.virtualY
                && rect.x + 80 <= s.virtualX + s.width && rect.y + 48 <= s.virtualY + s.height)
            if (!screen)
                return
            width = Math.max(minimumWidth, Math.min(screen.desktopAvailableWidth, rect.width))
            height = Math.max(minimumHeight, Math.min(screen.desktopAvailableHeight - 48, rect.height))
            x = Math.min(rect.x, screen.virtualX + screen.width - width)
            y = Math.max(screen.virtualY + 32, Math.min(rect.y, screen.virtualY + screen.height - height))
        }

        function scheduleSave() {
            if (visibility === Window.Windowed)
                save.restart()
        }
        function persist() {
            if (!scene || visibility !== Window.Windowed)
                return
            manager.editor.operator.saveWindowGeometry(windowKey, JSON.stringify({x, y, width, height}))
        }
        Timer {
            id: save
            interval: 300
            onTriggered: view.persist()
        }
        onXChanged: scheduleSave()
        onYChanged: scheduleSave()
        onWidthChanged: scheduleSave()
        onHeightChanged: scheduleSave()

        FocusPolicy {
            host: view
            overlay: view.Overlay.overlay
        }
        SceneDetail {
            windowCommands: true
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: 12
            horizontal: width >= 680 && width > height
            editor: manager.editor
            scene: view.scene
        }
    }
}
