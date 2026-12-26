pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

EditDialog {
    id: editor
    required property var store
    required property bool incoming
    required property AutomationLabels strings
    required property var options
    property string rowId
    property string selected
    property string sequence
    property string port
    property int request
    property string feedback
    readonly property bool relay: !incoming && output.currentIndex === 1
    readonly property string kind: relay ? "usb_relay" : "shortcut"
    readonly property string chord: relay ? "" : sequence
    readonly property string issue: {
        if (!visible || (!relay && !chord))
            return ""
        return incoming ? store.bindingIssue(rowId, chord, active.checked)
                        : store.ruleIssue(rowId, selected, kind, chord, relay ? port : "", active.checked)
    }
    canSave: choice.currentIndex >= 0 && (relay || !!sequence) && !issue && !request
    preferredWidth: 468
    title: incoming ? (rowId ? qsTr("Edit shortcut") : qsTr("Add shortcut"))
                    : (rowId ? qsTr("Edit action") : qsTr("Add action"))
    signal saved(string key)

    function edit(row: var, key = "", enable = false) {
        rowId = row?.id ?? ""
        selected = key || row?.action || row?.event || options[0].code
        sequence = row?.sequence ?? ""
        port = row?.relay_port ?? ""
        relayState.currentIndex = row?.relay_on ? 1 : 0
        output.currentIndex = row?.kind === "usb_relay" ? 1 : 0
        active.checked = enable || (row?.enabled ?? true)
        request = 0
        feedback = ""
        open()
    }
    onVisibleChanged: {
        if (visible) {
            if (relay)
                store.output.refreshPorts()
            else
                capture.begin()
        } else if (incoming) {
            store.controls.setRecording(false)
        }
    }
    onAccepted: {
        const key = incoming ? store.saveBinding(rowId, selected, chord, active.checked)
                             : store.saveRule(rowId, selected, kind, chord, relay && relayState.currentIndex === 1,
                                              relay ? port : "", active.checked)
        if (key)
            saved(key)
    }
    Connections {
        target: editor.store.controls
        enabled: editor.visible && editor.incoming && capture.listening
        function onGamepadCaptured(value) {
            editor.sequence = value
            capture.listening = !editor.canSave
        }
    }
    Connections {
        target: editor.store.output
        enabled: editor.visible && !editor.incoming
        function onPortsReady(ports, error) {
            portsBox.ports = ports
            editor.feedback = editor.strings.issue(error)
        }
        function onTestFinished(requestId, error) {
            if (editor.request === requestId) {
                editor.request = 0
                editor.feedback = error ? editor.strings.issue(error) : qsTr("Command sent")
            }
        }
    }
    contentItem: ColumnLayout {
        spacing: 10
        Label {
            id: choiceLabel
            text: editor.incoming ? qsTr("Solin action") : qsTr("Event")
            font: Typography.strong
        }
        SearchableComboBox {
            id: choice
            objectName: "automationChoice"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            enabled: !editor.request
            Accessible.name: choiceLabel.text
            model: editor.options
            grouped: true
            searchCodes: false
            searchPlaceholder: editor.incoming ? qsTr("Search actions") : qsTr("Search events")
            currentValue: editor.selected
            displayText: currentIndex < 0 ? qsTr("Choose an action") : currentText
            onChosen: code => {
                editor.selected = code
                editor.feedback = ""
                if (!editor.relay)
                    capture.begin()
            }
        }
        ComboBox {
            id: output
            objectName: "automationOutput"
            visible: !editor.incoming
            Layout.fillWidth: true
            enabled: !editor.request
            Accessible.name: qsTr("Command type")
            model: [qsTr("Keyboard shortcut"), qsTr("USB relay · LCUS-1")]
            onActivated: {
                editor.feedback = ""
                if (editor.relay)
                    editor.store.output.refreshPorts()
                else if (popup.visible)
                    capture.begin()
            }
        }
        ShortcutRecorder {
            id: capture
            Layout.fillWidth: true
            visible: !editor.relay
            enabled: !editor.request
            keys: editor.strings.keys
            sequence: editor.sequence
            valueLabel: editor.strings.chord(sequence)
            hint: editor.incoming && editor.store.windows ? qsTr("Press keys or a controller button")
                                                         : qsTr("Press a key combination")
            acceptable: editor.canSave
            onListeningChanged: if (editor.incoming && editor.visible)
                editor.store.controls.setRecording(listening && editor.store.windows)
            onCaptured: chord => {
                editor.feedback = ""
                editor.sequence = chord
            }
            onConfirmed: editor.accept()
        }
        RowLayout {
            visible: editor.relay
            enabled: !editor.request
            ComboBox {
                id: portsBox
                property var ports: []
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Accessible.name: qsTr("USB port")
                textRole: "title"
                valueRole: "name"
                model: {
                    const rows = [{name: "", title: qsTr("Automatic")}]
                    for (const port of ports)
                        rows.push({name: port.name, title: port.description ? port.name + " · " + port.description : port.name})
                    if (editor.port && !ports.some(port => port.name === editor.port))
                        rows.push({name: editor.port, title: qsTr("%1 (unavailable)").arg(editor.port)})
                    return rows
                }
                currentValue: editor.port
                onActivated: {
                    editor.port = currentValue
                    editor.feedback = ""
                }
            }
            IconButton {
                text: qsTr("Refresh ports")
                glyph: "reload"
                ink: palette.buttonText
                onClicked: editor.store.output.refreshPorts()
            }
            ComboBox {
                id: relayState
                Accessible.name: qsTr("Relay state")
                model: [qsTr("Turn off"), qsTr("Turn on")]
                onActivated: editor.feedback = ""
            }
        }
        Label {
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            color: editor.issue ? palette.accent : palette.text
            text: editor.strings.issue(editor.issue) || editor.feedback || capture.captureHelp
                  || (editor.incoming && editor.store.windows && editor.store.background
                      && editor.sequence && !editor.sequence.startsWith("gamepad:")
                      && !editor.strings.keys.assignable(editor.sequence)
                      ? qsTr("This key may interrupt typing in other apps. Try a combination with Ctrl or Alt.") : "")
                  || (editor.incoming ? qsTr("You can assign several shortcuts to the same action.")
                      : editor.relay ? qsTr("Testing switches the relay immediately, even if automation is off.")
                                     : qsTr("Testing sends the shortcut immediately, even if automation is off."))
        }
        RowLayout {
            Switch {
                id: active
                Layout.fillWidth: true
                text: qsTr("Enabled")
            }
            EditDialog.ActionButton {
                visible: !editor.incoming
                text: editor.relay ? qsTr("Test relay") : qsTr("Test shortcut")
                enabled: editor.canSave
                onClicked: {
                    editor.request = editor.relay ? editor.store.output.testRelay(editor.port, relayState.currentIndex === 1)
                                                  : editor.store.output.testShortcut(editor.chord)
                    editor.feedback = editor.request ? qsTr("Sending…") : editor.strings.issue("failed")
                }
            }
            EditDialog.ActionButton {
                visible: !!editor.rowId
                text: qsTr("Remove")
                flat: true
                enabled: !editor.request
                onClicked: if (editor.store.remove(editor.incoming, editor.rowId)) editor.close()
            }
        }
    }
}
