import QtQuick
import "../design"

IconButton {
    id: button
    required property var obs

    glyph: "obs"
    visible: !!obs?.mediaSceneAvailable
    enabled: visible && obs.writable && !obs.sceneBusy && (!checked || !!obs.returnScene)
    checked: !!obs?.mediaSceneOnAir
    text: checked ? qsTr("Return to the previous OBS scene") : qsTr("Switch to the OBS media scene")
    onClicked: obs.toggleMediaScene()
}
