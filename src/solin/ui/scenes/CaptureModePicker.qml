pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: picker
    required property var modes
    property string editing
    readonly property bool ready: !editing && !modes.checking && (modes.retained || (enabled && modes.index >= 0))
    readonly property bool sizing: editing === "size"
    spacing: 8

    function edit(field: string) {
        modes.cancel()
        editing = field
        if (field === "size") {
            wide.clear()
            high.clear()
            wide.forceActiveFocus(Qt.TabFocusReason)
        } else {
            fps.clear()
            fps.forceActiveFocus(Qt.TabFocusReason)
        }
    }

    function apply() {
        if (!confirm.enabled || !editing)
            return
        if (sizing)
            modes.setSize(Number(wide.text), Number(high.text))
        else
            modes.setRate(fps.text)
    }

    function finish() {
        if (!editing)
            return
        editing = ""
        if (visible && enabled)
            formats.forceActiveFocus(Qt.TabFocusReason)
    }

    Connections {
        target: picker.modes
        function onChanged() { picker.finish() }
    }

    Label {
        Layout.fillWidth: true
        font: Typography.strong
        color: Theme.text
        text: qsTr("Capture mode")
    }

    ComboBox {
        id: formats
        objectName: "cameraMode"
        Layout.fillWidth: true
        Accessible.name: qsTr("Capture mode")
        enabled: !picker.editing && !picker.modes.checking
        model: [qsTr("Automatic")].concat(picker.modes.labels)
        currentIndex: picker.modes.index
        displayText: picker.modes.checking && !picker.editing ? qsTr("Checking format…")
            : picker.modes.retainedLabel || (currentIndex >= 0 ? currentText : qsTr("Choose another mode"))
        onActivated: index => picker.modes.choose(index)
    }

    RowLayout {
        visible: !picker.editing && (picker.modes.customSize || picker.modes.customRate)
        enabled: !picker.modes.checking
        EditDialog.ActionButton {
            objectName: "customSize"
            visible: picker.modes.customSize
            text: qsTr("Custom resolution…")
            onClicked: picker.edit("size")
        }
        EditDialog.ActionButton {
            objectName: "customRate"
            visible: picker.modes.customRate
            text: qsTr("Custom FPS…")
            onClicked: picker.edit("rate")
        }
    }

    RowLayout {
        Layout.fillWidth: true
        visible: picker.sizing
        enabled: !picker.modes.checking
        component Dimension: AppTextField {
            Layout.fillWidth: true
            Layout.preferredWidth: 120
            Accessible.name: placeholderText
            maximumLength: 4
            validator: IntValidator { bottom: 1; top: 3840; locale: "C" }
            inputMethodHints: Qt.ImhDigitsOnly
        }
        Dimension {
            id: wide
            objectName: "captureWidth"
            placeholderText: qsTr("Width (px)")
            onAccepted: high.forceActiveFocus(Qt.TabFocusReason)
        }
        Label { text: "×" }
        Dimension {
            id: high
            objectName: "captureHeight"
            placeholderText: qsTr("Height (px)")
            onAccepted: picker.apply()
        }
    }

    AppTextField {
        id: fps
        objectName: "captureFps"
        Layout.fillWidth: true
        visible: picker.editing === "rate"
        Accessible.name: qsTr("Frame rate")
        placeholderText: qsTr("FPS, e.g. 25 or 30000/1001")
        maximumLength: 19
        onAccepted: picker.apply()
    }

    Label {
        Layout.fillWidth: true
        visible: !!text
        wrapMode: Text.Wrap
        color: Theme.accent
        text: {
            switch (picker.modes.error) {
            case "rate": return qsTr("Enter a frame rate supported by this format.")
            case "size": return qsTr("This resolution is unavailable. Try another size.")
            case "failed": return qsTr("Could not check the camera. Try again.")
            default: return ""
            }
        }
    }

    RowLayout {
        visible: !!picker.editing
        EditDialog.ActionButton {
            id: confirm
            objectName: "applyCaptureMode"
            text: picker.modes.checking ? qsTr("Checking format…") : qsTr("Apply")
            enabled: !picker.modes.checking && (picker.sizing ? wide.acceptableInput && high.acceptableInput
                                                              : !!fps.text.trim())
            onClicked: picker.apply()
        }
        EditDialog.ActionButton {
            objectName: "cancelCaptureMode"
            text: qsTr("Back")
            onClicked: {
                picker.modes.cancel()
                picker.finish()
            }
        }
    }
}
