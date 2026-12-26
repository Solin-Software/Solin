import QtQuick
import QtQuick.Controls

// A write may immediately disable the form. Finish the popup interaction first.
ComboBox {
    id: control
    signal committed(int index)
    property int pendingIndex: -1

    onActivated: index => {
        if (popup.visible)
            pendingIndex = index
        else
            committed(index)
    }
    Connections {
        target: control.popup
        function onClosed() {
            const index = control.pendingIndex
            control.pendingIndex = -1
            if (control.enabled && index >= 0 && index < control.count)
                control.committed(index)
        }
    }
}
