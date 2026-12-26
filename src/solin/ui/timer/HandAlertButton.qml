import QtQuick
import "../design"

IconButton {
    required property var clock
    enabled: clock.handAlertsAvailable
    checked: clock.manualHandRaised
    Accessible.checkable: true
    Accessible.checked: checked
    glyph: checked ? "raised-hand-active" : "raised-hand"
    ink: !enabled ? palette.buttonText : checked ? Theme.accent : Theme.text
    text: !enabled ? qsTr("Show the clock or enable the remote timer to raise a hand.")
          : checked ? qsTr("Clear hand alert") : qsTr("Raise hand")
    onClicked: clock.setManualHand(!checked)
    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
}
