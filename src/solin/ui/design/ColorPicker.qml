pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "ColorText.js" as ColorText

ColumnLayout {
    id: picker
    property bool alphaEnabled: false
    readonly property bool acceptable: code.valid
    readonly property color color: draft.color
    readonly property color previous: draft.previous
    signal accepted

    spacing: 12
    Keys.onReturnPressed: accept()
    Keys.onEnterPressed: accept()

    function reset(color: color) {
        // Set the initial focus before opening so the transition cannot interrupt an edit.
        area.focus = true
        draft.hue = 0
        draft.saturation = 0
        draft.assign(alphaEnabled ? color : Qt.alpha(color, 1))
        draft.previous = draft.color
        code.sync()
    }

    function accept() {
        if (acceptable)
            accepted()
    }

    QtObject {
        id: draft
        property color color: "#000000"
        property color previous: color
        readonly property var channels: [color.r, color.g, color.b].map(value => Math.round(value * 255))
        // Grays have no hue and black has no saturation. Keep the last ones for the next change.
        property real hue: 0
        property real saturation: 0
        property real brightness: 0

        function assign(next: color) {
            if (next.hsvValue > 0) {
                saturation = next.hsvSaturation
                if (saturation > 0)
                    hue = next.hsvHue
            }
            brightness = next.hsvValue
            color = next
        }

        function adjust(nextHue: real, nextSaturation: real, nextBrightness: real) {
            hue = nextHue
            saturation = nextSaturation
            brightness = nextBrightness
            color = Qt.hsva(hue, saturation, brightness, color.a)
        }
    }

    component Field: AppTextField {
        id: field
        required property string label
        required property string value
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        implicitWidth: 0
        selectByMouse: true
        font: Typography.tabular
        Accessible.name: label
        ToolTip.text: label
        ToolTip.visible: hovered && !activeFocus
        ToolTip.delay: 600
        onActiveFocusChanged: {
            if (activeFocus) {
                selectAll()
            } else {
                deselect()
                sync()
            }
        }
        function sync() { text = value }
        Component.onCompleted: sync()
    }

    component Channel: Field {
        id: channel
        required property int level
        property int maximum: 255
        signal adjusted(int level)
        value: level
        inputMethodHints: Qt.ImhDigitsOnly
        validator: IntValidator { bottom: 0; top: channel.maximum }
        // Typing "05" keeps its zero until the field loses focus.
        onValueChanged: if (text.length === 0 || Number(text) !== level) sync()
        onTextEdited: {
            if (text.length === 0)
                return
            adjusted(Math.min(maximum, Number(text)))
            if (Number(text) !== level)
                sync()
        }
        Keys.onUpPressed: adjusted(Math.min(maximum, level + 1))
        Keys.onDownPressed: adjusted(Math.max(0, level - 1))
    }

    ColorArea {
        id: area
        objectName: "colorArea"
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumHeight: 96
        hue: draft.hue
        saturation: draft.saturation
        brightness: draft.brightness
        handleColor: Qt.alpha(draft.color, 1)
        onAdjusted: (saturation, brightness) => draft.adjust(draft.hue, saturation, brightness)
    }

    ColorSlider {
        objectName: "colorHue"
        Layout.fillWidth: true
        label: qsTr("Hue")
        to: 360
        value: draft.hue * to
        handleColor: Qt.hsva(draft.hue, 1, 1, 1)
        onAdjusted: value => draft.adjust(value / to, draft.saturation, draft.brightness)
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: "#ff0000" }
            GradientStop { position: 1 / 6; color: "#ffff00" }
            GradientStop { position: 2 / 6; color: "#00ff00" }
            GradientStop { position: 3 / 6; color: "#00ffff" }
            GradientStop { position: 4 / 6; color: "#0000ff" }
            GradientStop { position: 5 / 6; color: "#ff00ff" }
            GradientStop { position: 1; color: "#ff0000" }
        }
    }

    ColorSlider {
        objectName: "colorOpacity"
        visible: picker.alphaEnabled
        Layout.fillWidth: true
        label: qsTr("Opacity")
        to: 100
        value: draft.color.a * to
        translucent: true
        handleColor: Qt.alpha(draft.color, 1)
        onAdjusted: value => draft.color = Qt.alpha(draft.color, value / to)
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: Qt.alpha(draft.color, 0) }
            GradientStop { position: 1; color: Qt.alpha(draft.color, 1) }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Row {
            Accessible.ignored: true
            ColorSwatch { value: draft.previous; width: 28; height: 32 }
            ColorSwatch { value: draft.color; width: 28; height: 32 }
        }
        Field {
            id: code
            objectName: "colorCode"
            readonly property bool valid: ColorText.parse(text).length > 0
            label: qsTr("Hex color code")
            value: ColorText.hex(draft.color)
            onValueChanged: if (ColorText.parse(text).toUpperCase() !== value) sync()
            onTextEdited: {
                const typed = ColorText.parse(text)
                if (typed)
                    draft.assign(Qt.alpha(typed, draft.color.a))
            }
            ToolTip.text: valid ? label : qsTranslate("CustomAppearance", "Use six hex digits, for example #41b6c4.")
            ToolTip.visible: activeFocus ? !valid : hovered
        }
        Channel {
            objectName: "colorOpacityField"
            visible: picker.alphaEnabled
            Layout.fillWidth: false
            Layout.preferredWidth: 52
            label: qsTr("Opacity")
            maximum: 100
            level: Math.round(draft.color.a * 100)
            onAdjusted: level => draft.color = Qt.alpha(draft.color, level / 100)
        }
        Label {
            visible: picker.alphaEnabled
            text: "%"
            color: Theme.muted
            Accessible.ignored: true
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Repeater {
            model: ["R", "G", "B"]
            RowLayout {
                id: entry
                required property string modelData
                required property int index
                spacing: 6
                Label {
                    text: entry.modelData
                    color: Theme.muted
                    Accessible.ignored: true
                }
                Channel {
                    objectName: "colorChannel" + entry.modelData
                    label: [qsTr("Red"), qsTr("Green"), qsTr("Blue")][entry.index]
                    level: draft.channels[entry.index]
                    onAdjusted: level => {
                        const next = draft.channels.map((value, index) => (index === entry.index ? level : value) / 255)
                        draft.assign(Qt.rgba(next[0], next[1], next[2], draft.color.a))
                    }
                }
            }
        }
    }
}
