pragma ComponentBehavior: Bound
import QtQuick
import "../design"

Rectangle {
    id: root
    objectName: "compositionCanvas"
    required property var editor
    readonly property bool editing: editKey !== ""
    readonly property bool drawable: stage.width > 0 && art.status === Image.Ready
    readonly property bool ready: drawable && !captureDeadline.running
    property bool waitingForArtwork: false
    onDrawableChanged: if (drawable && waitingForArtwork) Qt.callLater(grabArtwork)
    signal captured(var image)

    readonly property string selection: editor.selection
    readonly property var selected: editor.selected
    readonly property var layers: editor.layers
    readonly property int selectedIndex: layers.findIndex(row => row.id === selection)
    readonly property var current: selectedIndex >= 0 ? art.layerAt(selectedIndex) : null
    readonly property bool available: visible && enabled && !editor.busy && stage.width > 0
    readonly property bool editable: available && !!selected.visible && !selected.locked
    property string editKey: ""
    property real editCenter
    property var gesture: null
    property var hover: null
    property var guideX: null
    property var guideY: null
    property int request: 0

    clip: true
    color: Theme.canvas
    border.color: Theme.line
    radius: Theme.radius

    function capture() {
        if (captureDeadline.running)
            return
        if (!visible || !root.Window.window?.visible || gesture || art.status === Image.Error) {
            captured(null)
            return
        }
        finishEdit(true)
        captureDeadline.start()
        waitingForArtwork = true
        grabArtwork()
    }

    function grabArtwork() {
        if (!waitingForArtwork || !drawable)
            return
        waitingForArtwork = false
        const token = ++request
        // Qt multiplies the logical grab size by the window's device pixel ratio.
        const dpr = Screen.devicePixelRatio
        const size = Qt.size(Math.max(1, Math.round(editor.width / dpr)),
                             Math.max(1, Math.round(editor.height / dpr)))
        if (!art.grabToImage(result => {
            if (token !== root.request)
                return
            captureDeadline.stop()
            root.captured(result.image)
        }, size))
            captureFailed()
    }

    function captureFailed() {
        ++request
        waitingForArtwork = false
        captureDeadline.stop()
        captured(null)
    }

    Timer {
        id: captureDeadline
        interval: 5000
        onTriggered: root.captureFailed()
    }

    function editText() {
        if (editing || !editable || !current || selected.kind !== "text")
            return
        release(false)
        field.text = selected.text
        editCenter = selected.y + current.bounds.height / stage.height / 2
        editKey = selection
        field.forceActiveFocus()
        field.selectAll()
    }

    function finishEdit(commit: bool) {
        if (!editing)
            return
        const apply = commit && editKey === selection && field.text !== selected.text
        const patch = {text: field.text, y: field.y / stage.height}
        editKey = ""
        if (field.activeFocus) {
            if (box.visible)
                box.forceActiveFocus()
            else
                field.focus = false
        }
        if (apply) {
            editor.beginGesture()
            editor.updateLayer(patch)
            editor.endGesture()
        }
    }

    function hit(point: point): var {
        const handle = box.handleAt(box.mapFromItem(stage, point))
        if (handle)
            return {item: current, handle}
        if (stage.contains(point)) {
            for (let i = 0; i < layers.length; ++i) {
                const item = art.layerAt(i)
                if (item?.visible && item.contains(item.mapFromItem(stage, point)))
                    return {item, handle: null}
            }
        }
        return null
    }

    function cursor(target: var): int {
        if (!target?.item || target.item.dataLayer?.locked)
            return Qt.ArrowCursor
        const handle = target.handle
        if (!handle)
            return gesture ? Qt.ClosedHandCursor : Qt.OpenHandCursor
        if (!handle.x)
            return Qt.SizeVerCursor
        if (!handle.y)
            return Qt.SizeHorCursor
        return handle.x === handle.y ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor
    }

    function geometry(item: var): var {
        return Object.assign({}, item.dataLayer, {height: item.bounds.height / stage.height})
    }

    function press(point: point) {
        finishEdit(true)
        const target = hit(point)
        editor.pick(target?.item.dataLayer.id ?? "")
        if (!target || selection !== target.item.dataLayer.id)
            return
        box.forceActiveFocus(Qt.MouseFocusReason)
        if (!editable)
            return
        const origin = geometry(target.item)
        const peers = []
        if (!target.handle) {
            for (let i = 0; i < layers.length; ++i) {
                if (i !== selectedIndex && layers[i].visible)
                    peers.push(geometry(art.layerAt(i)))
            }
        }
        gesture = {item: target.item, handle: target.handle, start: point, origin,
                   horizontal: geometryTools.targets(origin.width, peers, "x", "width"),
                   vertical: geometryTools.targets(origin.height, peers, "y", "height"),
                   locked: "", moved: false}
        editor.beginGesture()
    }

    function drag(point: point, modifiers: int) {
        if (!gesture) {
            hover = hit(point)
            return
        }
        const {origin, start, handle} = gesture
        const dx = point.x - start.x
        const dy = point.y - start.y
        if (!gesture.moved && Math.hypot(dx, dy) < 3)
            return
        gesture.moved = true
        const shift = !!(modifiers & Qt.ShiftModifier)
        if (handle) {
            editor.updateLayer(geometryTools.resize(origin, handle, dx / stage.width, dy / stage.height, shift))
            return
        }
        if (!shift)
            gesture.locked = ""
        else if (!gesture.locked)
            gesture.locked = Math.abs(dx) > Math.abs(dy) ? "y" : "x"
        const snap = !(modifiers & (Qt.ControlModifier | Qt.AltModifier))
        const x = geometryTools.move(origin.x, origin.width, dx / stage.width)
        const y = geometryTools.move(origin.y, origin.height, dy / stage.height)
        guideX = snap && gesture.locked !== "x"
            ? geometryTools.snap(x, stage.width, gesture.horizontal, guideX) : null
        guideY = snap && gesture.locked !== "y"
            ? geometryTools.snap(y, stage.height, gesture.vertical, guideY) : null
        editor.updateLayer({x: gesture.locked === "x" ? origin.x : guideX?.start ?? x,
                            y: gesture.locked === "y" ? origin.y : guideY?.start ?? y})
    }

    function release(commit: bool) {
        hover = null
        if (!gesture)
            return
        gesture = null
        guideX = null
        guideY = null
        if (commit)
            editor.endGesture()
        else
            editor?.cancelGesture()
    }

    function nudge(dx: int, dy: int) {
        const origin = geometry(current)
        editor.updateLayer({x: geometryTools.move(origin.x, origin.width, dx / editor.width),
                            y: geometryTools.move(origin.y, origin.height, dy / editor.height)})
    }

    function handleKey(event: KeyEvent) {
        if (event.key === Qt.Key_Escape) {
            if (gesture)
                release(false)
            else
                editor.pick("")
        } else if (available && !gesture && event.matches(StandardKey.Undo)) {
            editor.undo()
        } else if (available && !gesture && event.matches(StandardKey.Redo)) {
            editor.redo()
        } else if (editable && !gesture && !(event.modifiers & ~Qt.ShiftModifier)) {
            const step = event.modifiers & Qt.ShiftModifier ? 10 : 1
            switch (event.key) {
            case Qt.Key_F2: editText(); break
            case Qt.Key_Delete:
            case Qt.Key_Backspace: editor.removeLayer(selection); break
            case Qt.Key_Left: nudge(-step, 0); break
            case Qt.Key_Right: nudge(step, 0); break
            case Qt.Key_Up: nudge(0, -step); break
            case Qt.Key_Down: nudge(0, step); break
            default: return
            }
        } else {
            return
        }
        event.accepted = true
    }

    onSelectionChanged: {
        release(false)
        finishEdit(false)
    }
    onEditableChanged: if (!editable) {
        release(false)
        finishEdit(!visible && !editor.busy)
    }
    onVisibleChanged: if (!visible && captureDeadline.running) captureFailed()
    Component.onDestruction: release(false)

    CompositionGeometry { id: geometryTools }

    Item {
        id: stage
        objectName: "compositionStage"
        anchors.centerIn: parent
        readonly property real aspect: root.editor.width / root.editor.height
        width: Math.max(0, Math.min(root.width - 32, (root.height - 32) * aspect))
        height: width / aspect
        onWidthChanged: if (root.gesture) root.release(false)

        CompositionArt {
            id: art
            onStatusChanged: if (status === Image.Error && root.waitingForArtwork) root.captureFailed()
            anchors.fill: parent
            baseColor: root.editor.color
            designWidth: root.editor.width
            designHeight: root.editor.height
            layers: !root.editing ? root.layers : root.layers.map(row =>
                row.id === root.editKey ? Object.assign({}, row, {opacity: 0, text: field.text}) : row)
        }

        Rectangle {
            readonly property rect bounds: root.hover?.item?.bounds ?? Qt.rect(0, 0, 0, 0)
            visible: !!root.hover && !root.gesture && !root.editing && root.hover.item !== root.current
            x: bounds.x
            y: bounds.y
            width: bounds.width
            height: bounds.height
            color: "transparent"
            border.color: Theme.accent
        }

        CompositionSelection {
            id: box
            objectName: "compositionSelection"
            visible: !!root.selected.visible && !root.editing
            editable: root.editable
            bounds: root.current?.bounds ?? Qt.rect(0, 0, 0, 0)
            Accessible.name: root.selected.name ?? ""
            activeFocusOnTab: visible && root.available
            onVisibleChanged: if (!visible) focus = false
            Keys.onShortcutOverride: event => {
                event.accepted = event.key === Qt.Key_Escape || event.matches(StandardKey.Undo)
                    || event.matches(StandardKey.Redo) || event.key === Qt.Key_F2
                    || event.key === Qt.Key_Delete || event.key === Qt.Key_Backspace
            }
            Keys.onPressed: event => root.handleKey(event)
        }

        Rectangle {
            visible: root.guideX?.guide >= 0
            x: (root.guideX?.guide ?? 0) * stage.width
            width: 1
            height: stage.height
            color: Theme.accent
        }
        Rectangle {
            visible: root.guideY?.guide >= 0
            y: (root.guideY?.guide ?? 0) * stage.height
            width: stage.width
            height: 1
            color: Theme.accent
        }
    }

    MouseArea {
        id: pointer
        anchors.fill: parent
        enabled: root.available
        hoverEnabled: true
        preventStealing: true
        cursorShape: root.cursor(root.gesture ?? root.hover)
        onPressed: mouse => root.press(mapToItem(stage, mouse.x, mouse.y))
        onPositionChanged: mouse => root.drag(mapToItem(stage, mouse.x, mouse.y), mouse.modifiers)
        onReleased: mouse => {
            root.release(true)
            root.hover = root.hit(mapToItem(stage, mouse.x, mouse.y))
        }
        onDoubleClicked: mouse => {
            root.release(false)
            const target = root.hit(mapToItem(stage, mouse.x, mouse.y))
            if (target && !target.handle) {
                root.editor.pick(target.item.dataLayer.id)
                root.editText()
            }
        }
        onCanceled: root.release(false)
        onExited: root.hover = null
    }

    Item {
        x: stage.x
        y: stage.y
        width: stage.width
        height: stage.height
        clip: true
        visible: root.editing

        TextEdit {
            id: field
            objectName: "compositionInlineText"
            readonly property var label: root.current?.textItem
            x: box.x
            y: geometryTools.clamp(root.editCenter * stage.height - box.height / 2, stage.height - box.height)
            scale: art.ratio
            transformOrigin: Item.TopLeft
            width: label?.width ?? 0
            font: label?.font ?? Typography.body
            color: label?.color ?? Theme.text
            horizontalAlignment: label?.horizontalAlignment ?? TextEdit.AlignLeft
            Accessible.name: root.selected.name ?? ""
            selectionColor: Theme.accent
            selectedTextColor: Theme.accentText
            textFormat: TextEdit.PlainText
            wrapMode: TextEdit.Wrap
            selectByMouse: true
            onActiveFocusChanged: if (!activeFocus) root.finishEdit(true)
            Keys.onShortcutOverride: event => {
                event.accepted = event.key === Qt.Key_Escape || event.matches(StandardKey.Undo)
                    || event.matches(StandardKey.Redo)
            }
            Keys.onPressed: event => {
                const commit = (event.modifiers & Qt.ControlModifier)
                    && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)
                if (event.key === Qt.Key_Escape || commit) {
                    root.finishEdit(!!commit)
                    event.accepted = true
                }
            }
        }

        Rectangle {
            x: field.x - 2
            y: field.y - 2
            width: box.width + 4
            height: field.height * field.scale + 4
            color: "transparent"
            border.color: Theme.accent
        }
    }
}
