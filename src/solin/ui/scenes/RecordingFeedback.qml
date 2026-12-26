import QtQml

QtObject {
    required property var recorder
    readonly property string message: {
        switch (recorder.error) {
        case "": return recorder.path ? qsTr("Recording saved") : ""
        case "microphone": return qsTr("Microphone unavailable")
        case "system_audio": return qsTr("System audio unavailable")
        case "audio": return qsTr("Check recording audio")
        case "devices": return qsTr("Could not list audio devices")
        case "permission": return qsTr("Allow microphone access or turn it off.")
        case "path": return qsTr("Check the folder and available space.")
        case "storage": return qsTr("Could not save recording settings.")
        case "interrupted": return qsTr("An unfinished recording was found.")
        default: return qsTr("Recording failed")
        }
    }
}
