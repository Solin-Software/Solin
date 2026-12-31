pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "CanvasGeometry.js" as Geometry

SceneEditDialog {
    id: dialog
    objectName: "sourcePropertiesDialog"
    title: qsTr("Source properties")
    preferredWidth: 500
    height: Math.min(implicitHeight, parent.height - 2 * Theme.pageInset)
    required property var fitModes

    readonly property var fields: [horizontal, vertical, extentX, extentY, left, top, right, bottom, angle]
    readonly property bool acceptable: fields.every(field => field.inputValid)
    readonly property bool hasArea: left.value + right.value < 1 && top.value + bottom.value < 1
    valid: acceptable && hasArea && !!editor.layerId && !editor.layer.locked

    function edit() {
        if (!editor.layerId || editor.layer.locked || editor.busy)
            return
        const layer = editor.layer
        fit.currentValue = layer.fit
        mirror.checked = layer.mirror
        pane.resetPosition()
        for (const field of fields)
            field.load(field.edge ? layer.crop[field.key] : layer[field.key])
        open()
    }

    onAccepted: {
        if (!canSave)
            return
        const layer = editor.layer
        const updated = Object.assign({}, layer, {fit: fit.currentValue, mirror: mirror.checked,
                                                  crop: Object.assign({}, layer.crop)})
        for (const field of fields) {
            const target = field.edge ? updated.crop : updated
            target[field.key] = field.value
        }
        const changes = Geometry.patch(layer, updated)
        if (changes)
            editor.execute("updateLayer", changes)
    }

    component Field: ColumnLayout {
        id: control
        required property string key
        required property string label
        property bool edge: false
        property real minimum: edge ? 0 : -200
        property real maximum: edge ? 99 : 200
        property real original
        property string initialText
        readonly property int factor: key === "rotation" ? 1 : 100
        readonly property bool inputValid: field.acceptableInput
        // Avoid quantizing an untouched component to the displayed precision.
        readonly property real value: field.text === initialText ? original
                                     : inputValid ? Number.fromLocaleString(dialog.locale, field.text) / factor : NaN
        spacing: 3
        Layout.fillWidth: true
        function load(number: real) {
            original = number
            const scaled = number * factor
            initialText = scaled.toLocaleString(dialog.locale, "f", Number.isInteger(scaled) ? 0 : 3)
            field.text = initialText
        }
        Label {
            text: control.label
            color: Theme.muted
            font: Typography.secondary
        }
        AppTextField {
            id: field
            objectName: "transform_" + control.key
            Layout.fillWidth: true
            Accessible.name: control.label
            font: Typography.tabular
            validator: DoubleValidator {
                bottom: control.minimum
                top: control.maximum
                notation: DoubleValidator.StandardNotation
                decimals: 5
                locale: dialog.locale.name
            }
            onAccepted: if (dialog.canSave) dialog.accept()
        }
    }

    contentItem: FormScrollPane {
        id: pane
        form: grid

        GridLayout {
            id: grid
            columns: 2
            uniformCellWidths: true
            columnSpacing: 16
            rowSpacing: 8
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 3
                Label {
                    id: fitLabel
                    text: qsTr("Fit")
                    color: Theme.muted
                    font: Typography.secondary
                }
                ComboBox {
                    id: fit
                    objectName: "sourceFit"
                    Layout.fillWidth: true
                    Accessible.name: fitLabel.text
                    model: dialog.fitModes
                    textRole: "label"
                    valueRole: "mode"
                }
            }
            Field { id: angle; key: "rotation"; label: qsTr("Rotation (°)"); minimum: -360; maximum: 360 }
            Field { id: horizontal; key: "x"; label: qsTr("X (%)") }
            Field { id: vertical; key: "y"; label: qsTr("Y (%)") }
            Field { id: extentX; key: "width"; label: qsTr("Width (%)"); minimum: 0.1; maximum: 400 }
            Field { id: extentY; key: "height"; label: qsTr("Height (%)"); minimum: 0.1; maximum: 400 }
            CheckBox {
                id: mirror
                objectName: "sourceMirror"
                Layout.columnSpan: 2
                text: qsTr("Mirror horizontally")
            }
            Rectangle {
                Layout.columnSpan: 2
                Layout.fillWidth: true
                Layout.topMargin: 4
                implicitHeight: 1
                color: Theme.line
            }
            Field { id: left; key: "left"; label: qsTr("Crop left (%)"); edge: true }
            Field { id: top; key: "top"; label: qsTr("Crop top (%)"); edge: true }
            Field { id: right; key: "right"; label: qsTr("Crop right (%)"); edge: true }
            Field { id: bottom; key: "bottom"; label: qsTr("Crop bottom (%)"); edge: true }
            Label {
                Layout.fillWidth: true
                Layout.columnSpan: 2
                visible: !dialog.valid
                color: Theme.accent
                font: Typography.caption
                wrapMode: Text.Wrap
                text: dialog.acceptable ? qsTr("Leave part of the source visible.") : qsTr("Check the values.")
            }
        }
    }
}
