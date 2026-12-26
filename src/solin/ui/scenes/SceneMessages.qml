import QtQml

QtObject {
    required property string code
    property var diagnostic: null
    readonly property bool network: !!diagnostic?.network
    readonly property string outputs: diagnostic?.projection && diagnostic?.program
        ? qsTr("Used by projection and the virtual camera")
        : diagnostic?.projection ? qsTr("Used by projection")
        : diagnostic?.program ? qsTr("Used by the virtual camera") : ""
    readonly property string message: {
        switch (code) {
        case "": return ""
        case "duplicate_name": return qsTr("This name is already in use.")
        case "duplicate_device": return qsTr("This camera is already configured.")
        case "cycle": return qsTr("These scenes would refer back to each other.")
        case "replacement_required": return qsTr("Choose a replacement scene first.")
        case "locked": return qsTr("Unlock the source before editing it.")
        case "limit": return qsTr("This collection has reached its limit.")
        case "not_found": return qsTr("The selected item is no longer available.")
        case "conflict": return qsTr("Scenes changed elsewhere. Reload before editing.")
        case "storage": return qsTr("Could not save scenes. Check local storage and try again.")
        case "corrupt": return qsTr("Could not read this scene collection.")
        case "camera": return qsTr("Scene camera unavailable. Check the source connection and settings.")
        case "camera_credentials_unavailable": return qsTr("The saved camera login is unavailable. Enter it again.")
        case "camera_decoder_unavailable": return qsTr("This video engine cannot open a protected camera stream. Check the installation.")
        case "camera_observation_failed": return qsTr("Could not check camera capture. Reconnect the camera.")
        case "camera_update_failed": return network ? qsTr("Could not apply the stream settings. Check the RTSP address and login.")
                                                    : qsTr("Could not apply the capture mode. Choose another resolution, frame rate or format.")
        case "camera_mode_mismatch": return qsTr("The camera is sending a different resolution. Choose a supported capture mode.")
        case "camera_no_frames":
        case "camera_unavailable": return network ? qsTr("No video from the camera. Check the connection, RTSP address and login.")
                                                  : qsTr("No video from the camera. Check the connection, privacy permissions and other apps using the camera.")
        case "output_no_frames":
        case "output_frame_write_failed": return qsTr("No frames are reaching the virtual camera.")
        case "virtual_camera_unavailable":
        case "output_broker_unavailable":
        case "output_stopped":
        case "output_observation_failed": return qsTr("Check the virtual camera installation and try again.")
        case "offline": return qsTr("The video engine disconnected.")
        case "entry": return qsTr("Could not prepare the camera position.")
        case "composition": return qsTr("Could not prepare the scene.")
        default: return qsTr("Check the scene settings and try again.")
        }
    }
}
