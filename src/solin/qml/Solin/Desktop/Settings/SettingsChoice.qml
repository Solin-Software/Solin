import QtQuick
import QtQuick.Controls.Basic

ComboBox {
    id: control

    required property string label
    required property var options
    required property var selected
    signal chosen(value: var)

    implicitHeight: 36
    model: options
    textRole: "label"
    valueRole: "value"
    currentValue: selected
    Accessible.name: label

    onActivated: index => {
        chosen(valueAt(index))
        currentValue = Qt.binding(() => selected)
    }
}
