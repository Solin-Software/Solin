pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

ComboBox {
    required property var devices
    property string defaultLabel: qsTr("System default")
    property string offLabel: qsTr("Off")
    property bool scanning: false
    property var selection: ({mode: "system_default", device_id: "", display_name: ""})

    textRole: "name"
    wheelEnabled: false
    model: {
        const rows = [{mode: "system_default", device_id: "", display_name: "", name: defaultLabel}]
        if (offLabel)
            rows.push({mode: "none", device_id: "", display_name: "", name: offLabel})
        for (const device of devices ?? [])
            rows.push({mode: "device", device_id: device.id, display_name: device.name, name: device.name})
        if (selection.mode === "device" && !rows.some(row => row.device_id === selection.device_id)) {
            const label = selection.display_name || selection.device_id
            const suffix = scanning ? "" : " · " + qsTr("Unavailable")
            rows.push(Object.assign({}, selection, {name: label + suffix}))
        }
        return rows
    }

    // Discovery may reorder the list or temporarily omit a saved device.
    // Only operator activation changes the draft, never a ComboBox model reset.
    currentIndex: model.findIndex(row => row.mode === selection.mode && row.device_id === selection.device_id)
    onActivated: index => {
        const row = model[index]
        if (row)
            selection = {mode: row.mode, device_id: row.device_id, display_name: row.display_name}
    }
    ToolTip.visible: hovered && !!currentText
    ToolTip.text: currentText
}
