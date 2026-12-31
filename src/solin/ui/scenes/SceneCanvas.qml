pragma ComponentBehavior: Bound
import QtQuick
import "../design"
import "CanvasGeometry.js" as Geometry

Rectangle {
    id: root
    objectName: "sceneCanvas"
    required property var editor
    signal optionsRequested(real x, real y)
    readonly property size outputSize: Qt.size(1920, 1080)
    readonly property real aspect: outputSize.width / outputSize.height
    readonly property bool framing: frameId !== ""
    readonly property bool framingReady: framing && !!session && available
    readonly property bool interacting: framing || !!gesture
    readonly property bool busy: editor.busy
    readonly property bool ready: visible && enabled && editor.ready && !preview.failed && stage.width > 0
    readonly property bool available: ready && !busy
    readonly property bool hasSelection: ready && !!editor.layer.visible
    readonly property bool editable: hasSelection && !busy && !editor.layer.locked
    readonly property bool canFrame: editable && editor.online && editor.layer.rotation % 360 === 0
    readonly property var sourceSize: editor.sourceSizes[layerId]
    readonly property string sceneId: editor.sceneId
    readonly property string layerId: editor.layerId
    readonly property int revision: editor.document.revision ?? 0
    property string frameId: ""
    property var session: null
    property var frame: null
    property var gesture: null
    property var draft: null
    property var submitted: null
    property var guides: ({})
    property var hover: null

    clip: true
    color: Theme.canvas
    border.color: Theme.line
    radius: Theme.radius

    function beginFraming() {
        if (!canFrame || interacting)
            return
        box.forceActiveFocus()
        frameId = layerId
        editor.frameSource(frameId)
        prepareFrame()
    }

    function prepareFrame() {
        if (!framing || layerId !== frameId)
            return
        if (session) {
            if (sourceSize?.width !== session.width || sourceSize?.height !== session.height)
                cancelInteraction()
        } else if (sourceSize?.width > 0 && sourceSize.height > 0) {
            const initial = Geometry.openFrame(editor.layer, sourceSize, aspect, editor.sourceFrame(aspect))
            frame = initial.rect
            session = Object.assign(initial, {width: sourceSize.width, height: sourceSize.height})
        }
    }

    function applyFraming() {
        if (!framingReady || gesture)
            return
        const change = Geometry.framePatch(editor.layer, session, frame)
        cancelInteraction()
        if (change)
            editor.execute("updateLayer", change)
        box.forceActiveFocus()
    }

    function clearDrag() {
        gesture = null
        hover = null
        guides = {}
        draft = null
    }

    function cancelInteraction() {
        const discard = !!draft
        clearDrag()
        if (discard)
            editor?.cancelDraft()
        if (framing) {
            frameId = ""
            session = null
            frame = null
            editor?.frameSource("")
        }
    }

    onBusyChanged: if (!busy) submitted = null
    onSourceSizeChanged: prepareFrame()
    onSceneIdChanged: cancelInteraction()
    onLayerIdChanged: cancelInteraction()
    onHasSelectionChanged: if (!hasSelection) box.focus = false
    onRevisionChanged: cancelInteraction()
    onEditableChanged: if (!editable) cancelInteraction()
    onCanFrameChanged: if (framing && !canFrame) cancelInteraction()
    Component.onDestruction: cancelInteraction()

    function nudge(dx: real, dy: real) {
        if (framingReady) {
            frame = Geometry.adjustFrame(session.bounds, frame, null, dx, dy)
        } else if (editable && !framing) {
            const layer = editor.layer
            const change = Geometry.patch(layer, Geometry.move(layer, dx, dy).layer)
            if (change)
                editor.execute("updateLayer", change)
        }
    }

    function handleKey(event: KeyEvent) {
        if (event.key === Qt.Key_Escape) {
            if (interacting)
                cancelInteraction()
            else if (layerId)
                editor.selectLayer("")
            else
                return
        } else if (event.key === Qt.Key_Menu
                   || (event.key === Qt.Key_F10 && event.modifiers === Qt.ShiftModifier)) {
            if (!available || interacting || event.isAutoRepeat)
                return
            const center = box.mapToItem(stage, box.width / 2, box.height / 2)
            const anchor = stage.mapToItem(root, Geometry.clamp(center.x, 0, stage.width),
                                           Geometry.clamp(center.y, 0, stage.height))
            optionsRequested(anchor.x, anchor.y)
        } else if (framing && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)) {
            applyFraming()
        } else if (editable && !gesture && !(event.modifiers & ~Qt.ShiftModifier)) {
            const step = event.modifiers & Qt.ShiftModifier ? 10 : 1
            switch (event.key) {
            case Qt.Key_Left: nudge(-step / stage.width, 0); break
            case Qt.Key_Right: nudge(step / stage.width, 0); break
            case Qt.Key_Up: nudge(0, -step / stage.height); break
            case Qt.Key_Down: nudge(0, step / stage.height); break
            default: return
            }
        } else {
            return
        }
        box.keyboardNavigation = true
        event.accepted = true
    }

    function sourceAt(point: point): var {
        if (framing || !stage.contains(point))
            return null
        for (let i = layers.count - 1; i >= 0; --i) {
            const item = layers.itemAt(i) as LayerArea
            if (item?.visible && item.contains(item.mapFromItem(stage, point)))
                return item.modelData
        }
        return null
    }

    function hit(point: point): var {
        if (box.visible) {
            const local = box.mapFromItem(stage, point)
            const handle = box.handleAt(local)
            if (handle || (framing && box.contains(local)))
                return {layer: editor.layer, handle}
        }
        const layer = sourceAt(point)
        return layer ? {layer, handle: null} : null
    }

    function cursor(target: var): int {
        if (!target || target.layer.locked)
            return Qt.ArrowCursor
        const handle = target.handle
        if (!handle || handle.name === "rotate")
            return gesture ? Qt.ClosedHandCursor : Qt.OpenHandCursor
        const angle = Math.atan2(handle.y, handle.x) * 180 / Math.PI + target.layer.rotation
        const sector = (Math.round(angle / 45) + 12) % 4
        return [Qt.SizeHorCursor, Qt.SizeFDiagCursor, Qt.SizeVerCursor, Qt.SizeBDiagCursor][sector]
    }

    function selectSource(id: string): bool {
        if (!framing)
            editor.selectLayer(id)
        if (!id || id !== layerId)
            return false
        box.keyboardNavigation = false
        box.forceActiveFocus(Qt.MouseFocusReason)
        return true
    }

    function press(point: point) {
        const target = hit(point)
        if (selectSource(target?.layer.id ?? "") && editable) {
            const picture = !framing && target.handle && target.handle.name !== "rotate"
                ? editor.sourceFrame(aspect) : null
            gesture = Object.assign(target, {start: point, frame, picture})
        }
    }

    function drag(point: point, modifiers: int) {
        if (!gesture) {
            hover = hit(point)
            return
        }
        const {layer, handle, start} = gesture
        const dx = (point.x - start.x) / stage.width
        const dy = (point.y - start.y) / stage.height
        if (framingReady) {
            frame = Geometry.adjustFrame(session.bounds, gesture.frame, handle, dx, dy)
            return
        }
        const shift = !!(modifiers & Qt.ShiftModifier)
        if (!handle) {
            const snap = !(modifiers & Qt.ControlModifier)
            const moved = Geometry.move(layer, dx, dy, snap ? stage.width : 0, snap ? stage.height : 0, guides)
            guides = moved.guides
            draft = moved.layer
        } else if (handle.name === "rotate") {
            draft = Geometry.rotate(layer, start, point, stage.width, stage.height, shift)
        } else {
            draft = Geometry.resize(layer, handle, dx, dy, aspect, shift, !!(modifiers & Qt.AltModifier),
                                    gesture.picture)
        }
        editor.draft(draft)
    }

    function release(point: point) {
        const change = gesture && draft ? Geometry.patch(gesture.layer, draft) : null
        const released = draft
        clearDrag()
        if (change) {
            editor.execute("updateLayer", change)
            // The preview already shows this transform. Keep its outline in place
            // until the editor publishes the saved document or rejects the edit.
            if (busy)
                submitted = released
        } else if (released) {
            editor.cancelDraft()
        }
        hover = hit(point)
    }

    Rectangle {
        id: stage
        objectName: "sceneStage"
        anchors.centerIn: parent
        readonly property real inset: Math.min(32, root.height / 8)
        width: Math.max(0, Math.min(root.width - 28, (root.height - 2 * inset) * root.aspect))
        height: width / root.aspect
        color: "black"
        onWidthChanged: if (root.gesture) root.cancelInteraction()

        CanvasPreview {
            id: preview
            anchors.fill: parent
            editor: root.editor
            outputSize: root.outputSize
            onDetached: if (root.interacting) root.cancelInteraction()
        }

        Item {
            anchors.fill: parent
            clip: true
            visible: !root.framing && !preview.failed
            Repeater {
                id: layers
                model: root.editor.scene.layers ?? []
                delegate: LayerArea {}
            }
        }

        Item {
            anchors.fill: parent
            visible: root.framingReady
            clip: true
            Repeater {
                model: 4
                delegate: Rectangle {
                    required property int index
                    color: "#99000000"
                    x: index === 1 ? box.x + box.width : index < 2 ? 0 : box.x
                    y: index === 3 ? box.y + box.height : 0
                    width: index === 0 ? box.x : index === 1 ? stage.width - x : box.width
                    height: index === 2 ? box.y : index === 3 ? stage.height - y : stage.height
                }
            }
        }

        CanvasBox {
            id: box
            objectName: root.framing ? "sceneFrame" : "sceneSelection"
            // Keep the keyboard target across asynchronous saves, but skip it on reentry.
            activeFocusOnTab: activeFocus || (root.available && visible)
            Accessible.role: Accessible.Canvas
            Accessible.name: root.editor.layer.name ?? ""
            Keys.onPressed: event => root.handleKey(event)
            framing: root.framing
            editable: !root.editor.layer.locked
            visible: root.framing ? root.framingReady : root.hasSelection
            rect: !visible ? {x: 0, y: 0, width: 0, height: 0}
                : root.framing ? root.frame
                : root.draft ?? root.submitted ?? root.editor.layer
        }

        Rectangle {
            objectName: "sceneGuideX"
            visible: root.guides.x >= 0
            x: (root.guides.x ?? 0) * stage.width
            width: 1
            height: stage.height
            color: Theme.accent
        }
        Rectangle {
            objectName: "sceneGuideY"
            visible: root.guides.y >= 0
            y: (root.guides.y ?? 0) * stage.height
            width: stage.width
            height: 1
            color: Theme.accent
        }
    }

    component LayerArea: Rectangle {
        required property var modelData
        objectName: "sceneLayer_" + modelData.id
        visible: modelData.visible
        x: modelData.x * stage.width
        y: modelData.y * stage.height
        width: modelData.width * stage.width
        height: modelData.height * stage.height
        rotation: modelData.rotation
        color: "transparent"
        border.width: !root.gesture && root.hover?.layer.id === modelData.id ? 1 : 0
        border.color: Theme.accent
    }

    RightClickArea {
        enabled: root.available && !root.interacting
        onTriggered: pos => {
            const layer = root.sourceAt(stage.mapFromItem(root, pos))
            if (layer && root.selectSource(layer.id))
                root.optionsRequested(pos.x, pos.y)
        }
    }

    // One grab survives selection changes and updates to the displayed geometry.
    MouseArea {
        id: input
        anchors.fill: parent
        enabled: root.available
        hoverEnabled: true
        preventStealing: true
        cursorShape: root.cursor(root.gesture ?? root.hover)
        onPressed: mouse => root.press(mapToItem(stage, mouse.x, mouse.y))
        onPositionChanged: mouse => root.drag(mapToItem(stage, mouse.x, mouse.y), mouse.modifiers)
        onReleased: mouse => root.release(mapToItem(stage, mouse.x, mouse.y))
        onCanceled: root.cancelInteraction()
        onExited: root.hover = null
        onWheel: wheel => {
            const point = mapToItem(stage, wheel.x, wheel.y)
            wheel.accepted = root.framingReady && !root.gesture && box.contains(box.mapFromItem(stage, point))
            if (wheel.accepted)
                root.frame = Geometry.zoomFrame(root.session.bounds, root.frame, Math.exp(-wheel.angleDelta.y / 1200),
                                                point.x / stage.width, point.y / stage.height)
        }
    }
}
