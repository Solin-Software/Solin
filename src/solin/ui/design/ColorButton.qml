pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

// Shows a color and opens its picker. The owner stores the chosen color.
Button {
    id: button
    required property string label
    required property color value
    property bool alphaEnabled: false
    signal chosen(color color)

    text: swatch.label
    Accessible.name: label + " " + text
    leftPadding: 38
    rightPadding: 38
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()
    onEnabledChanged: if (!enabled) dismiss()
    onVisibleChanged: if (!visible) dismiss()
    onClicked: {
        // Lists can hold many of these buttons, so only the used ones create a picker.
        picker.active = true
        picker.flyout.choose(value)
    }

    function dismiss() {
        picker.flyout?.close()
    }

    ColorSwatch {
        id: swatch
        x: 8
        anchors.verticalCenter: parent.verticalCenter
        value: button.value
    }

    Loader {
        id: picker
        readonly property ColorPickerFlyout flyout: item as ColorPickerFlyout
        active: false
        sourceComponent: ColorPickerFlyout {
            parent: button
            alphaEnabled: button.alphaEnabled
            onChosen: color => button.chosen(color)
            onClosed: if (button.visible && button.enabled) button.forceActiveFocus(Qt.PopupFocusReason)
        }
    }
}
