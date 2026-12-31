pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"
import "CanvasGeometry.js" as Geometry

AppMenu {
    id: commands
    objectName: "sourceMenu"
    margins: 8
    required property var editor
    required property SceneCanvas canvas
    required property var fitModes
    required property ReorderListView sourceList
    readonly property var layer: editor.layer
    readonly property bool editable: !!editor.layerId && !layer.locked && !editor.busy
    signal frameRequested()
    signal propertiesRequested()
    signal renameRequested()
    signal configureRequested()
    signal windowRequested()
    signal imageRequested()
    signal controlsRequested()

    function update(fields: var) {
        if (editor.layerId && !editor.busy)
            editor.execute("updateLayer", Object.assign({id: editor.layerId}, fields))
    }

    function center() {
        update({x: (1 - layer.width) / 2, y: (1 - layer.height) / 2})
    }

    function reset() {
        if (editable)
            update({x: 0, y: 0, width: 1, height: 1, rotation: 0, fit: "contain",
                    mirror: false, crop: {left: 0, top: 0, right: 0, bottom: 0}})
    }

    function fill() {
        const change = Geometry.fillFromCrop(layer)
        if (change)
            editor.execute("updateLayer", change)
    }

    MenuItem {
        objectName: "showProperties"
        text: qsTr("Source properties…")
        enabled: commands.editable
        onTriggered: commands.propertiesRequested()
    }
    MenuItem {
        objectName: "renameSource"
        text: qsTr("Rename…")
        onTriggered: commands.renameRequested()
    }
    MenuItem {
        objectName: "cameraControls"
        visible: commands.editor.ptz.available
        enabled: visible && !commands.editor.busy
        height: visible ? implicitHeight : 0
        text: qsTr("Camera controls…")
        onTriggered: commands.controlsRequested()
    }
    MenuItem {
        objectName: "adjustCameraImage"
        visible: commands.layer.kind === "camera"
        enabled: visible && !commands.editor.busy
        height: visible ? implicitHeight : 0
        text: qsTr("Adjust image…")
        onTriggered: commands.imageRequested()
    }
    MenuItem {
        objectName: "configureCamera"
        visible: commands.layer.kind === "camera"
        enabled: visible
        height: visible ? implicitHeight : 0
        text: qsTr("Configure camera…")
        onTriggered: commands.configureRequested()
    }
    MenuItem {
        objectName: "configureWindow"
        visible: commands.layer.kind === "window" && !!commands.editor.windows?.platform
        enabled: visible && commands.editable
        height: visible ? implicitHeight : 0
        text: qsTr("Configure window capture…")
        onTriggered: commands.windowRequested()
    }
    MenuSeparator {}
    MenuItem {
        objectName: "frameSource"
        text: qsTr("Frame…")
        enabled: commands.canvas.canFrame
        onTriggered: commands.frameRequested()
    }
    Menu {
        id: fitMenu
        objectName: "sourceFitMenu"
        title: qsTr("Fit")
        enabled: commands.editable
        AppMenu.Items {
            target: fitMenu
            model: commands.fitModes
            delegate: MenuItem {
                required property var modelData
                objectName: "fit_" + modelData.mode
                text: modelData.label
                checkable: true
                autoExclusive: true
                checked: commands.layer.fit === modelData.mode
                onTriggered: if (commands.editable && commands.layer.fit !== modelData.mode)
                                 commands.update({fit: modelData.mode})
            }
        }
    }
    MenuItem {
        objectName: "mirrorSource"
        text: qsTr("Mirror horizontally")
        checkable: true
        checked: !!commands.layer.mirror
        enabled: commands.editable
        onTriggered: if (commands.editable) commands.update({mirror: !commands.layer.mirror})
    }
    MenuItem {
        objectName: "centerSource"
        text: qsTr("Center")
        enabled: commands.editable
        onTriggered: commands.center()
    }
    MenuItem {
        objectName: "fillFromCrop"
        text: qsTr("Fill canvas from crop")
        enabled: commands.canvas.editable && !commands.canvas.interacting && commands.layer.rotation % 360 === 0
        onTriggered: commands.fill()
    }
    MenuItem {
        objectName: "resetTransform"
        text: qsTr("Reset transform")
        enabled: commands.editable
        onTriggered: commands.reset()
    }
    MenuSeparator {}
    MenuItem {
        text: commands.layer.visible ? qsTr("Hide source") : qsTr("Show source")
        onTriggered: commands.update({visible: !commands.layer.visible})
    }
    MenuItem {
        text: commands.layer.locked ? qsTr("Unlock source") : qsTr("Lock source")
        onTriggered: commands.update({locked: !commands.layer.locked})
    }
    ReorderMenu {
        objectName: "sourceOrderMenu"
        view: commands.sourceList
    }
    MenuSeparator {}
    MenuItem {
        objectName: "removeSource"
        text: qsTr("Remove source")
        onTriggered: commands.editor.execute("removeLayer", {id: commands.editor.layerId})
    }
}
