pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

Item {
    id: pane
    required property var editor
    readonly property alias title: heading.text
    readonly property var entry: editor.selected
    readonly property bool isText: entry.kind === "text"
    readonly property bool isImage: entry.kind === "image"
    readonly property string selection: editor.selection
    signal replaceImage()

    implicitWidth: 280
    enabled: !editor.busy
    onSelectionChanged: scroll.resetPosition()

    component Caption: Label {
        Layout.fillWidth: true
        font: Typography.secondaryStrong
        color: Theme.text
        wrapMode: Text.Wrap
    }

    component Adjustment: ColumnLayout {
        id: adjustment
        required property string field
        required property string label
        property real minimum: 0
        property real maximum: 1
        readonly property real precision: percentage ? 100 : 10
        property bool percentage: true
        Layout.fillWidth: true
        spacing: 0

        RowLayout {
            Layout.fillWidth: true
            Caption { text: adjustment.label }
            Label {
                color: Theme.muted
                font: Typography.timestamp
                text: adjustment.percentage ? Math.round(slider.value * 100) + "%"
                                            : slider.value.toLocaleString(Qt.locale(), "f", 1)
            }
        }
        Slider {
            id: slider
            objectName: "composition_" + adjustment.field
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Accessible.name: adjustment.label
            from: adjustment.minimum
            to: adjustment.maximum
            wheelEnabled: false
            Binding on value {
                when: !slider.pressed
                value: pane.entry[adjustment.field] ?? slider.from
                restoreMode: Binding.RestoreNone
            }
            property bool canceled: false

            // Fluent draws a pair of tick marks for every discrete step. Keep
            // the track continuous and round only the value sent to the editor.
            function apply(next: real) {
                const bounded = Math.max(from, Math.min(to, next))
                const rounded = Math.round(bounded * adjustment.precision) / adjustment.precision
                pane.editor.updateLayer({[adjustment.field]: rounded})
            }

            Keys.onShortcutOverride: event => {
                if (pressed && event.key === Qt.Key_Escape)
                    event.accepted = true
            }
            Keys.onPressed: event => {
                if (pressed && event.key === Qt.Key_Escape) {
                    canceled = true
                    pane.editor.cancelGesture()
                } else if (!pressed && [Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down].includes(event.key)) {
                    const increase = event.key === Qt.Key_Up || event.key === (mirrored ? Qt.Key_Left : Qt.Key_Right)
                    apply(value + (increase ? 1 : -1) / adjustment.precision)
                } else {
                    return
                }
                event.accepted = true
            }
            onPressedChanged: {
                if (pressed) {
                    forceActiveFocus(Qt.MouseFocusReason)
                    canceled = false
                    pane.editor.beginGesture()
                } else if (!canceled) {
                    pane.editor.endGesture()
                }
            }
            onMoved: if (!canceled) apply(value)
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 6
        spacing: 4

        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 8
            Layout.rightMargin: 4
            Layout.preferredHeight: 34
            Label {
                id: heading
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                font: Typography.bodyStrong
                color: Theme.text
                text: pane.isText ? qsTr("Text") : pane.isImage ? qsTr("Image") : qsTr("Background")
                elide: Text.ElideRight
                Accessible.role: Accessible.Heading
            }
            IconButton {
                visible: !!pane.entry.locked
                implicitWidth: 32
                implicitHeight: 32
                glyph: "lock"
                text: qsTr("Unlock layer")
                Keys.onReturnPressed: click()
                onClicked: pane.editor.setLocked(pane.selection, false)
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
        FormScrollPane {
            id: scroll
            objectName: "compositionInspectorScroll"
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            Layout.leftMargin: 4
            Layout.rightMargin: -6
            form: fields

            ColumnLayout {
                id: fields
                enabled: !pane.entry.locked
                spacing: 10

                ColumnLayout {
                    Layout.fillWidth: true
                    visible: pane.isText
                    spacing: 5
                    Caption { id: contentLabel; text: qsTr("Content") }
                    ScrollView {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 78
                        clip: true
                        AppTextArea {
                            objectName: "compositionContent"
                            Accessible.name: contentLabel.text
                            verticalAlignment: TextEdit.AlignTop
                            wrapMode: TextEdit.Wrap
                            textFormat: TextEdit.PlainText
                            function documentText(): string { return pane.entry.text ?? "" }
                            text: documentText()
                            KeyNavigation.priority: KeyNavigation.BeforeItem
                            KeyNavigation.tab: family
                            onTextEdited: {
                                pane.editor.updateLayer({text: text})
                                // A rejected edit does not publish a new document.
                                if (text !== documentText())
                                    text = Qt.binding(documentText)
                            }
                        }
                    }
                    Caption { id: fontLabel; text: qsTr("Font") }
                    SearchableComboBox {
                        id: family
                        objectName: "compositionFamily"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Accessible.name: fontLabel.text
                        model: Qt.fontFamilies().map(name => ({label: name, code: name}))
                        currentValue: pane.entry.font_family ?? ""
                        displayText: pane.entry.font_family ?? ""
                        onChosen: code => pane.editor.updateLayer({font_family: code})
                    }
                    GridLayout {
                        id: typeGrid
                        Layout.fillWidth: true
                        flow: GridLayout.TopToBottom
                        rows: width >= 230 ? 2 : 4
                        columnSpacing: 6
                        Caption { id: weightLabel; text: qsTr("Weight") }
                        ComboBox {
                            readonly property var weights: ["normal", "medium", "semibold", "bold"]
                            objectName: "compositionWeight"
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            Accessible.name: weightLabel.text
                            model: [qsTr("Normal"), qsTr("Medium"), qsTr("Semibold"), qsTr("Bold")]
                            currentIndex: weights.indexOf(pane.entry.font_weight)
                            wheelEnabled: false
                            onActivated: index => pane.editor.updateLayer({font_weight: weights[index]})
                        }
                        Caption { id: sizeLabel; text: qsTr("Size (px)") }
                        SpinBox {
                            objectName: "compositionFontSize"
                            Layout.fillWidth: typeGrid.rows === 4
                            Layout.preferredWidth: 116
                            Layout.minimumWidth: 104
                            Accessible.name: sizeLabel.text
                            editable: true
                            wheelEnabled: false
                            from: 1
                            to: pane.editor.height
                            value: Math.round((pane.entry.font_size ?? 0) * to)
                            onValueModified: pane.editor.updateLayer({font_size: value / to})
                        }
                    }
                    Caption { id: alignmentLabel; text: qsTr("Alignment") }
                    ComboBox {
                        readonly property var alignments: ["left", "center", "right"]
                        objectName: "compositionAlignment"
                        Layout.fillWidth: true
                        Accessible.name: alignmentLabel.text
                        model: [qsTr("Left"), qsTr("Center"), qsTr("Right")]
                        currentIndex: alignments.indexOf(pane.entry.alignment)
                        wheelEnabled: false
                        onActivated: index => pane.editor.updateLayer({alignment: alignments[index]})
                    }
                    Adjustment {
                        field: "letter_spacing"
                        label: qsTr("Letter spacing")
                        minimum: -5
                        maximum: 30
                        percentage: false
                    }
                    Adjustment {
                        field: "line_height"
                        label: qsTr("Line height")
                        minimum: 0.75
                        maximum: 2
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    visible: pane.isImage
                    spacing: 5
                    Button {
                        objectName: "replaceCompositionImage"
                        Layout.fillWidth: true
                        text: qsTr("Replace image")
                        icon.source: Theme.icon("image")
                        Keys.onReturnPressed: click()
                        onClicked: pane.replaceImage()
                    }
                    Caption { id: fitLabel; text: qsTr("Image fit") }
                    ComboBox {
                        objectName: "compositionFit"
                        Layout.fillWidth: true
                        Accessible.name: fitLabel.text
                        model: [qsTr("Fill"), qsTr("Fit")]
                        currentIndex: pane.entry.fit === "contain" ? 1 : 0
                        wheelEnabled: false
                        onActivated: index => pane.editor.updateLayer({fit: index ? "contain" : "cover"})
                    }
                    Adjustment {
                        field: "zoom"
                        label: qsTr("Image zoom")
                        minimum: 0.1
                        maximum: 10
                    }
                    Adjustment {
                        field: "offset_x"
                        label: qsTr("Horizontal offset")
                        minimum: -1
                    }
                    Adjustment {
                        field: "offset_y"
                        label: qsTr("Vertical offset")
                        minimum: -1
                    }
                    Button {
                        objectName: "resetCompositionFraming"
                        Layout.fillWidth: true
                        text: qsTr("Reset framing")
                        enabled: pane.entry.zoom !== 1 || !!pane.entry.offset_x || !!pane.entry.offset_y
                        Keys.onReturnPressed: click()
                        onClicked: pane.editor.updateLayer({zoom: 1, offset_x: 0, offset_y: 0})
                    }
                    Adjustment {
                        field: "blur"
                        label: qsTr("Blur image")
                    }
                    Adjustment {
                        field: "overlay_opacity"
                        label: qsTr("Overlay opacity")
                    }
                }

                CompositionColorField {
                    Layout.fillWidth: true
                    editor: pane.editor
                    allowAlpha: pane.isText
                    label: pane.isText ? qsTr("Text color") : pane.isImage ? qsTr("Overlay color")
                                                                          : qsTr("Background color")
                    value: pane.isText ? pane.entry.color : pane.isImage ? pane.entry.overlay_color : pane.editor.color
                    onChosen: hex => {
                        if (pane.isText)
                            pane.editor.updateLayer({color: hex})
                        else if (pane.isImage)
                            pane.editor.updateLayer({overlay_color: hex})
                        else
                            pane.editor.setColor(hex)
                    }
                }
                Adjustment {
                    visible: !!pane.selection
                    field: "opacity"
                    label: qsTr("Opacity")
                }
            }
        }
    }
}
