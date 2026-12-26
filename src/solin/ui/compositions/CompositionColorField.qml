pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: field
    required property var editor
    required property string label
    required property string value
    required property bool allowAlpha
    readonly property string selection: editor.selection
    signal chosen(string hex)

    spacing: 4
    // The picker belongs to the layer that was selected when it opened.
    onSelectionChanged: button.dismiss()

    function choose(color: color): string {
        const hex = (allowAlpha ? color : Qt.alpha(color, 1)).toString().toUpperCase()
        chosen(hex)
        return hex
    }

    Label {
        Layout.fillWidth: true
        text: field.label
        color: Theme.text
        font: Typography.secondaryStrong
        wrapMode: Text.Wrap
    }

    ColorButton {
        id: button
        objectName: "compositionColor"
        Layout.fillWidth: true
        label: field.label
        value: field.value
        alphaEnabled: field.allowAlpha
        onChosen: color => field.editor.rememberColor(field.choose(color))
    }

    Flow {
        Layout.fillWidth: true
        visible: colors.count > 0
        spacing: 2
        Repeater {
            id: colors
            model: field.editor.palette
            ToolButton {
                id: option
                required property string modelData
                objectName: "compositionSwatch_" + modelData
                implicitWidth: 28
                implicitHeight: 28
                text: swatch.label
                Accessible.name: text
                ToolTip.text: text
                ToolTip.visible: hovered
                ToolTip.delay: 500
                leftPadding: 3
                rightPadding: 3
                topPadding: 3
                bottomPadding: 3
                contentItem: ColorSwatch { id: swatch; value: option.modelData }
                Keys.onReturnPressed: click()
                onClicked: field.choose(modelData)
            }
        }
    }
}
