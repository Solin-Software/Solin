pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts

ColumnLayout {
    id: inspector

    required property var session
    required property var theme
    required property int selectedIndex
    required property bool supportsBlur
    readonly property var selectedTextLayer: selectedIndex >= 0 ? session.layers[selectedIndex] : null
    readonly property var backgroundSpec: session.background
    readonly property var presets: session.presets
    required property var chooseImage
    required property var deletePreset
    signal layerSelected(string layerId)
    signal presetSelected(string presetId)

    spacing: 10

    function editLayer(field: string, value: var) {
        if (selectedTextLayer)
            session.editLayer(selectedTextLayer.id, { [field]: value })
    }

    function editBackground(field: string, value: var) {
        session.editBackground({ [field]: value })
    }

    function activePresetIndex(): int {
        return presets.findIndex(preset => preset.id === session.activePreset)
    }

    Label {
        text: qsTranslate("TalkThemeEditorView", "Styles")
        font.weight: Font.DemiBold
    }

    InspectorRow {

        ComboBox {
            objectName: "desktopThemeStyles"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            model: inspector.presets
            textRole: "name"
            valueRole: "id"
            currentIndex: inspector.activePresetIndex()
            Accessible.name: qsTranslate("TalkThemeEditorView", "Styles")
            onActivated: {
                const target = currentValue
                currentIndex = Qt.binding(inspector.activePresetIndex)
                inspector.presetSelected(target)
            }
        }

        Button {
            text: qsTranslate("TalkThemeEditorView", "Delete preset")
            enabled: inspector.session.canDeletePreset
            onClicked: inspector.deletePreset()
        }
    }

    Label {
        text: qsTranslate("TalkThemeEditorView", "Layers")
        font.weight: Font.DemiBold
    }

    InspectorRow {

        ComboBox {
            objectName: "desktopThemeLayers"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            model: inspector.session.layers
            textRole: "name"
            valueRole: "id"
            currentIndex: inspector.selectedIndex
            displayText: currentIndex < 0
                ? qsTranslate("TalkThemeEditorView", "Select a text") : currentText
            Accessible.name: qsTranslate("TalkThemeEditorView", "Layers")
            onActivated: inspector.layerSelected(currentValue)
        }

        Button {
            objectName: "desktopThemeAddText"
            text: qsTranslate("TalkThemeEditorView", "Add text")
            enabled: inspector.session.canAddLayer
            onClicked: {
                inspector.layerSelected(inspector.session.addLayer())
                layerText.forceActiveFocus()
            }
        }
    }

    ColumnLayout {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        visible: Boolean(inspector.selectedTextLayer)
        spacing: 6

        InspectorRow {

            TextField {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                maximumLength: 120
                text: inspector.selectedTextLayer ? inspector.selectedTextLayer.name : ""
                placeholderText: qsTranslate("TalkThemeEditorWidget", "Name")
                Accessible.name: placeholderText
                onEditingFinished: inspector.editLayer("name", text)
            }

            ToolButton {
                text: "↑"
                Accessible.name: qsTranslate("AdvancedTimerPage", "Move up")
                ToolTip.text: Accessible.name
                ToolTip.visible: hovered
                enabled: inspector.selectedIndex > 0
                onClicked: inspector.session.moveLayer(inspector.selectedTextLayer.id, -1)
            }

            ToolButton {
                text: "↓"
                Accessible.name: qsTranslate("AdvancedTimerPage", "Move down")
                ToolTip.text: Accessible.name
                ToolTip.visible: hovered
                enabled: inspector.selectedIndex < inspector.session.layers.length - 1
                onClicked: inspector.session.moveLayer(inspector.selectedTextLayer.id, 1)
            }
        }

        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: 74
            contentWidth: availableWidth
            clip: true

            TextArea {
                id: layerText
                objectName: "desktopThemeText"
                text: inspector.selectedTextLayer ? inspector.selectedTextLayer.text : ""
                placeholderText: qsTranslate("TalkThemeEditorView", "Write something…")
                Accessible.name: qsTranslate("TalkThemeEditorView", "Text")
                wrapMode: TextEdit.Wrap
                onTextChanged: {
                    const layer = inspector.selectedTextLayer
                    if (activeFocus && layer && text !== layer.text)
                        inspector.session.editLayerText(layer.id, text.slice(0, 4000))
                }
                onActiveFocusChanged: if (!activeFocus) inspector.session.finishTyping()
            }
        }

        InspectorRow {

            CheckBox {
                Layout.fillWidth: true
                text: qsTranslate("TalkThemeEditorView", "Show layer")
                checked: inspector.selectedTextLayer ? inspector.selectedTextLayer.visible : false
                onToggled: inspector.editLayer("visible", checked)
            }

            Button {
                text: qsTranslate("TalkThemeEditorView", "Delete layer")
                onClicked: if (inspector.selectedTextLayer)
                    inspector.session.deleteLayer(inspector.selectedTextLayer.id)
            }
        }

        Label { text: qsTranslate("TalkThemeEditorView", "Font") }
        ComboBox {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            model: inspector.session.fontFamilies
            editable: true
            currentIndex: inspector.selectedTextLayer ? find(inspector.selectedTextLayer.font_family) : -1
            editText: inspector.selectedTextLayer ? inspector.selectedTextLayer.font_family : ""
            Accessible.name: qsTranslate("TalkThemeEditorView", "Font")
            onActivated: inspector.editLayer("font_family", currentText)
            onAccepted: inspector.editLayer("font_family", editText.trim())
        }

        InspectorRow {

            ComboBox {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                textRole: "label"
                valueRole: "value"
                model: [
                    { value: "normal", label: qsTranslate("TalkThemeEditorView", "Normal") },
                    { value: "medium", label: qsTranslate("TalkThemeEditorView", "Medium") },
                    { value: "semibold", label: qsTranslate("TalkThemeEditorView", "Semibold") },
                    { value: "bold", label: qsTranslate("TalkThemeEditorView", "Bold") }
                ]
                currentIndex: inspector.selectedTextLayer ? indexOfValue(inspector.selectedTextLayer.font_weight) : 0
                Accessible.name: qsTranslate("TalkThemeEditorView", "Weight")
                onActivated: inspector.editLayer("font_weight", currentValue)
            }

            Button {
                text: qsTranslate("TalkThemeEditorView", "Text color")
                onClicked: if (inspector.selectedTextLayer) {
                    textColor.layerId = inspector.selectedTextLayer.id
                    textColor.selectedColor = inspector.selectedTextLayer.color
                    textColor.open()
                }
            }
        }

        InspectorRow {
            Label {
                Layout.fillWidth: true
                text: qsTranslate("TalkThemeEditorView", "Alignment")
            }
            Repeater {
                model: ["left", "center", "right"]
                ToolButton {
                    required property string modelData
                    required property int index
                    text: ["←", "↔", "→"][index]
                    Accessible.name: qsTranslate("TalkThemeEditorView", "Alignment") + " " + text
                    checkable: true
                    checked: Boolean(inspector.selectedTextLayer)
                        && inspector.selectedTextLayer.alignment === modelData
                    onClicked: inspector.editLayer("alignment", modelData)
                }
            }
        }

        MetricControl {
            label: qsTranslate("TalkThemeEditorView", "Size")
            from: 0.012
            to: 0.30
            value: inspector.selectedTextLayer ? inspector.selectedTextLayer.font_size : 0
            onCommitted: value => inspector.editLayer("font_size", value)
        }

        MetricControl {
            label: qsTranslate("ScenesEditorView", "Width")
            from: 0.08
            to: 1
            value: inspector.selectedTextLayer ? inspector.selectedTextLayer.width : 1
            onCommitted: value => inspector.editLayer("width", value)
        }

        MetricControl {
            label: qsTranslate("ScenesEditorView", "Height")
            from: 0.75
            to: 2
            value: inspector.selectedTextLayer ? inspector.selectedTextLayer.line_height : 1
            onCommitted: value => inspector.editLayer("line_height", value)
        }

        MetricControl {
            label: qsTranslate("TalkThemeEditorView", "Letter spacing")
            from: -5
            to: 30
            value: inspector.selectedTextLayer ? inspector.selectedTextLayer.letter_spacing : 0
            onCommitted: value => inspector.editLayer("letter_spacing", value)
        }
    }

    Rectangle {
        Layout.fillWidth: true
        implicitHeight: 1
        color: inspector.theme.borderChrome
    }

    Label {
        text: qsTranslate("TalkThemeEditorView", "Background")
        font.weight: Font.DemiBold
    }

    InspectorRow {

        Button {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: inspector.backgroundSpec.source
                ? qsTranslate("TalkThemeEditorView", "Replace image")
                : qsTranslate("TalkThemeEditorView", "Choose image")
            onClicked: inspector.chooseImage()
        }

        Button {
            text: qsTranslate("TalkThemeEditorView", "Remove image")
            enabled: inspector.backgroundSpec.source !== ""
            onClicked: inspector.session.removeImage()
        }
    }

    InspectorRow {

        Button {
            text: qsTranslate("TalkThemeEditorView", "Background color")
            onClicked: {
                backgroundColor.selectedColor = inspector.backgroundSpec.base_color
                backgroundColor.open()
            }
        }

        Button {
            text: qsTranslate("ImagePreviewWidget", "Reset")
            Accessible.name: qsTranslate("TalkThemeEditorView", "Restore preset background")
            onClicked: inspector.session.restoreBackground()
        }
    }

    Flow {
        Layout.fillWidth: true
        Layout.preferredHeight: childrenRect.height
        spacing: 4
        visible: inspector.session.customColors.length > 0

        Repeater {
            model: inspector.session.customColors
            Button {
                id: swatch
                required property string modelData
                width: 22
                height: 22
                Accessible.name: qsTranslate("TalkThemeEditorView", "Background color") + " " + modelData
                background: Rectangle {
                    color: swatch.modelData
                    border.color: swatch.visualFocus ? inspector.theme.accent : inspector.theme.borderChrome
                    border.width: swatch.visualFocus ? 2 : 1
                }
                onClicked: inspector.editBackground("base_color", modelData)
            }
        }
    }

    ColumnLayout {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        visible: inspector.backgroundSpec.source !== ""

        InspectorRow {
            Label {
                Layout.fillWidth: true
                text: qsTranslate("TalkThemeEditorView", "Image fit")
            }
            ComboBox {
                textRole: "label"
                valueRole: "value"
                model: [
                    { value: "cover", label: qsTranslate("TalkThemeEditorView", "Fill") },
                    { value: "contain", label: qsTranslate("TalkThemeEditorView", "Fit") }
                ]
                currentIndex: indexOfValue(inspector.backgroundSpec.fill_mode)
                Accessible.name: qsTranslate("TalkThemeEditorView", "Image fit")
                onActivated: inspector.editBackground("fill_mode", currentValue)
            }
        }

        MetricControl {
            label: qsTranslate("TalkThemeEditorView", "Image zoom")
            from: 0.1
            to: 10
            value: inspector.backgroundSpec.zoom
            onCommitted: value => inspector.editBackground("zoom", value)
        }

        MetricControl {
            label: qsTranslate("TalkThemeEditorView", "Darken image")
            from: 0
            to: 0.95
            value: inspector.backgroundSpec.overlay_opacity
            onCommitted: value => inspector.editBackground("overlay_opacity", value)
        }

        MetricControl {
            readonly property string blurLabel: qsTranslate("TalkThemeEditorView", "Blur image")
            label: inspector.supportsBlur ? blurLabel : qsTranslate("ScenesBridge", "%1 (unavailable)").arg(blurLabel)
            enabled: inspector.supportsBlur
            from: 0
            to: 1
            value: inspector.backgroundSpec.blur
            onCommitted: value => inspector.editBackground("blur", value)
        }

        InspectorRow {
            Label {
                Layout.fillWidth: true
                text: qsTranslate("TalkThemeEditorView", "Adjust image position")
                wrapMode: Text.WordWrap
            }
            Slider {
                from: -1
                to: 1
                value: inspector.backgroundSpec.norm_x
                Accessible.name: qsTranslate("TalkThemeEditorView", "Adjust image position") + " ↔"
                Layout.preferredWidth: 66
                onMoved: if (!pressed) inspector.editBackground("norm_x", value)
                onPressedChanged: if (!pressed) inspector.editBackground("norm_x", value)
            }
            Slider {
                from: -1
                to: 1
                value: inspector.backgroundSpec.norm_y
                Accessible.name: qsTranslate("TalkThemeEditorView", "Adjust image position") + " ↕"
                Layout.preferredWidth: 66
                onMoved: if (!pressed) inspector.editBackground("norm_y", value)
                onPressedChanged: if (!pressed) inspector.editBackground("norm_y", value)
            }
        }
    }

    ColorDialog {
        id: textColor
        property string layerId
        title: qsTranslate("TalkThemeEditorView", "Text color")
        options: ColorDialog.ShowAlphaChannel
        onAccepted: {
            inspector.session.editLayer(layerId, { color: selectedColor.toString() })
            inspector.session.rememberColor(selectedColor.toString())
        }
    }

    ColorDialog {
        id: backgroundColor
        title: qsTranslate("TalkThemeEditorView", "Background color")
        onAccepted: {
            inspector.editBackground("base_color", selectedColor.toString())
            inspector.session.rememberColor(selectedColor.toString())
        }
    }

    component InspectorRow: RowLayout {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
    }

    component MetricControl: InspectorRow {
        id: metric

        required property string label
        required property real from
        required property real to
        required property real value
        signal committed(real value)

        Label {
            Layout.fillWidth: true
            text: metric.label
            elide: Text.ElideRight
        }

        Slider {
            Layout.preferredWidth: 130
            from: metric.from
            to: metric.to
            value: metric.value
            Accessible.name: metric.label
            onMoved: if (!pressed) metric.committed(value)
            onPressedChanged: if (!pressed) metric.committed(value)
        }
    }
}
