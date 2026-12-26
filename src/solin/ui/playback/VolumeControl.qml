pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

RowLayout {
    id: control
    required property bool silent
    required property real volume
    required property var commands
    readonly property PythonCommand mute: PythonCommand { target: control.commands; key: "mute" }
    enabled: mute.enabled
    spacing: 4

    IconButton {
        ink: enabled ? Theme.text : palette.disabled.buttonText
        text: control.silent ? qsTr("Unmute") : qsTr("Mute")
        glyph: control.silent ? "mute" : control.volume < 0.5 ? "volume-low" : "volume"
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        action: control.mute
    }
    Slider {
        objectName: "playbackVolume"
        palette.disabled.accent: disabledPalette.buttonText
        SystemPalette { id: disabledPalette; colorGroup: SystemPalette.Disabled }
        Layout.fillWidth: true
        Layout.minimumWidth: 60
        leftPadding: 0
        rightPadding: 0
        Accessible.name: qsTr("Volume")
        value: control.volume
        onMoved: control.commands.adjustVolume(value)
    }
}
