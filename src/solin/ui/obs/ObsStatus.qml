import QtQuick
import QtQuick.Controls

QtObject {
    required property var obs
    readonly property string description: {
        switch (obs.status) {
        case "disabled": return qsTr("OBS Studio integration is off.")
        case "connecting": return qsTr("Connecting to OBS Studio…")
        case "connected": return qsTr("Connected to OBS Studio")
        case "authentication": return qsTr("Check the OBS WebSocket password.")
        case "protocol": return qsTr("Check that OBS Studio has WebSocket v5 enabled.")
        case "timeout": return qsTr("OBS Studio did not respond.")
        default: return qsTr("Waiting for OBS Studio.")
        }
    }
    readonly property string issue: {
        switch (obs.issue) {
        case "scenes": return qsTr("Could not refresh OBS scenes.")
        case "scene": return qsTr("OBS could not switch scenes.")
        case "record": return qsTr("OBS could not update the recording.")
        default: return ""
        }
    }

    component RetryButton: Button {
        required property var obs
        objectName: "obsRetry"
        visible: obs.enabled && !obs.connected && obs.status !== "connecting"
        enabled: obs.writable
        text: qsTr("Retry")
        onClicked: obs.retry()
    }
}
