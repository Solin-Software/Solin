pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import "../design"

FormScrollPane {
    id: pane
    required property var editor
    readonly property var spec: editor.spec
    readonly property bool lateral: ["side", "end"].includes(spec.placement)
    readonly property bool hasImage: !!spec.image
    readonly property bool adjusting: horizontal.active || vertical.active || split.active
    readonly property var families: Qt.fontFamilies().map(name => ({label: name, code: name}))
    readonly property var fonts: [{label: qsTranslate("CustomAppearance", "Default"), code: ""}, ...families]

    objectName: "bibleEditorInspector"
    form: fields
    property FormExpander expanded: null

    function toggle(group: FormExpander) {
        cancelFlick()
        scroll.stop()
        expanded = group.expanded ? null : group

        // Compute the final header position independently of any interrupted fold.
        let top = 0
        let total = 0
        for (const section of fields.children) {
            if (section === group)
                top = total
            total += section.collapsedHeight + fields.spacing
        }
        const padding = contentHeight - fields.implicitHeight
        const extra = expanded ? group.bodyHeight : 0
        const limit = total - fields.spacing + extra + padding - height
        // Keep a fully visible section in place. A tall one starts at its header.
        const bottom = top + group.collapsedHeight + extra + padding
        scroll.to = Math.max(0, Math.min(limit, top, Math.max(contentY, bottom - height)))
        if (scroll.to !== contentY)
            scroll.start()
    }

    onMovementStarted: scroll.stop()
    NumberAnimation {
        id: scroll
        target: pane
        property: "contentY"
        duration: Theme.foldDuration
        easing.type: Easing.OutCubic
    }

    function describe(first: string, second: string): string {
        return qsTranslate("ProgramSwitch", "%1 · %2").arg(first).arg(second)
    }

    component Caption: Label {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        font: Typography.secondaryStrong
        color: Theme.highContrast ? palette.text : Theme.text
        wrapMode: Text.Wrap
    }

    component Group: FormExpander {
        id: group
        required property string key
        headerName: "bibleGroup_" + key
        Layout.fillWidth: true
        expanded: pane.expanded === group
        onToggleRequested: pane.toggle(group)
    }

    component Choice: ColumnLayout {
        id: choice
        required property string field
        required property string label
        required property list<string> values
        required property list<string> labels
        readonly property string current: selector.currentText
        Layout.fillWidth: true
        spacing: 4
        Caption { text: choice.label }
        ComboBox {
            id: selector
            objectName: "bibleEditor_" + choice.field
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Accessible.name: choice.label
            model: choice.labels
            currentIndex: choice.values.indexOf(pane.spec[choice.field])
            wheelEnabled: false
            ToolTip.visible: (hovered || visualFocus) && metrics.advanceWidth > availableWidth
            ToolTip.text: currentText
            TextMetrics { id: metrics; text: selector.currentText; font: selector.font }
            onActivated: index => pane.editor.update(choice.field, choice.values[index])
        }
    }

    component Measure: RowLayout {
        id: measure
        required property string field
        required property string label
        property int minimum: 0
        required property int maximum
        Layout.fillWidth: true
        Caption { text: measure.label }
        SpinBox {
            objectName: "bibleEditor_" + measure.field
            Layout.preferredWidth: 116
            Accessible.name: measure.label
            editable: true
            wheelEnabled: false
            from: measure.minimum
            to: measure.maximum
            value: pane.spec[measure.field]
            onValueModified: pane.editor.update(measure.field, value)
        }
    }

    component Percent: ColumnLayout {
        id: percent
        readonly property bool active: slider.pressed || slider.visualFocus
        required property string field
        required property string label
        property real minimum: 0
        property real maximum: 1
        property bool precise: false
        readonly property int units: precise ? 1000 : 100
        Layout.fillWidth: true
        spacing: 0
        RowLayout {
            Layout.fillWidth: true
            Caption { text: percent.label }
            Label {
                id: readout
                font: Typography.tabular
                text: qsTranslate("ClockSettingsDialog", "%1%").arg(
                    (slider.value * 100).toLocaleString(Qt.locale(), "f", percent.precise ? 1 : 0))
            }
        }
        Slider {
            id: slider
            objectName: "bibleEditor_" + percent.field
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Accessible.name: percent.label
            Accessible.description: readout.text
            wheelEnabled: false
            from: percent.minimum
            to: percent.maximum
            Binding on value {
                when: !slider.pressed
                value: pane.spec[percent.field]
                restoreMode: Binding.RestoreNone
            }
            function apply(next: real) {
                const bounded = Math.max(from, Math.min(to, next))
                pane.editor.update(percent.field, Math.round(bounded * percent.units) / percent.units)
            }
            // Avoid drawing hundreds of Fluent tick marks for fine adjustments.
            Keys.onPressed: event => {
                if (pressed || ![Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down].includes(event.key))
                    return
                const up = event.key === Qt.Key_Up || event.key === (mirrored ? Qt.Key_Left : Qt.Key_Right)
                apply(value + (up ? 1 : -1) / percent.units)
                event.accepted = true
            }
            onMoved: apply(value)
        }
    }

    component Paint: ColumnLayout {
        id: paint
        required property string field
        required property string label
        Layout.fillWidth: true
        spacing: 4
        Caption { text: paint.label }
        RowLayout {
            Layout.fillWidth: true
            ColorButton {
                objectName: "bibleEditor_" + paint.field
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                label: paint.label
                value: pane.spec[paint.field] || pane.spec.title
                onChosen: color => pane.editor.update(paint.field, color.toString().toUpperCase())
            }
            IconButton {
                visible: paint.field === "number"
                enabled: !!pane.spec.number
                glyph: "reset"
                text: qsTranslate("SidebarDialog", "Restore default")
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
                onClicked: pane.editor.update("number", "")
            }
        }
    }

    component TextStyle: ColumnLayout {
        id: textStyle
        required property bool reference
        readonly property string prefix: reference ? "title_" : ""
        readonly property string label: reference ? qsTranslate("YearTextDialog", "Bible reference")
                                                  : qsTranslate("BiblePicker", "Verses")
        Layout.fillWidth: true
        spacing: 8
        readonly property string summary: pane.describe(pane.spec[prefix + "family"] || pane.fonts[0].label, pane.spec[prefix + "size"].toString())
        Caption { text: qsTranslate("CompositionInspector", "Font") }
        SearchableComboBox {
            readonly property string field: textStyle.prefix + "family"
            objectName: "bibleEditor_" + field
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Accessible.name: qsTranslate("CompositionInspector", "Font")
            Accessible.description: textStyle.label
            model: pane.fonts
            searchCodes: false
            currentValue: pane.spec[field]
            displayText: pane.spec[field] || pane.fonts[0].label
            onChosen: code => pane.editor.update(field, code)
        }
        Measure {
            field: textStyle.prefix + "size"
            label: qsTranslate("DownloadSort", "Size")
            minimum: textStyle.reference ? 40 : 60
            maximum: textStyle.reference ? 120 : 160
        }
        CheckBox {
            readonly property string field: textStyle.prefix + "bold"
            objectName: "bibleEditor_" + field
            text: qsTranslate("CompositionInspector", "Bold")
            Accessible.description: textStyle.label
            checked: pane.spec[field]
            onToggled: pane.editor.update(field, checked)
        }
        Paint {
            field: textStyle.reference ? "title" : "text"
            label: qsTranslate("CompositionInspector", "Text color")
        }
    }

    ColumnLayout {
        id: fields
        spacing: 6
        Group {
            key: "layout"
            title: qsTranslate("BibleThemeEditor", "Layout")
            glyph: "adjustments"
            summary: pane.describe(placement.current, verticalMode.current)
            Choice {
                id: placement
                field: "placement"
                label: qsTranslate("BibleThemeEditor", "Reference position")
                values: ["leading", "center", "footer", "side", "end"]
                labels: [qsTranslate("BibleThemeEditor", "Top"), qsTranslate("BibleThemeEditor", "Top center"),
                         qsTranslate("BibleThemeEditor", "Bottom"), qsTranslate("BibleThemeEditor", "Start side"),
                         qsTranslate("BibleThemeEditor", "End side")]
            }
            Choice {
                id: verticalMode
                field: "vertical"
                label: qsTranslate("BibleThemeEditor", "Vertical alignment")
                values: ["fixed", "group", "body"]
                labels: [qsTranslate("BibleThemeEditor", "Fixed start"), qsTranslate("BibleThemeEditor", "Centered group"),
                         qsTranslate("BibleThemeEditor", "Fixed reference, centered text")]
            }
            Percent {
                id: horizontal
                field: "margin_x"
                label: qsTranslate("BibleThemeEditor", "Horizontal margin")
                minimum: 0.02
                maximum: 0.18
                precise: true
            }
            Percent {
                id: vertical
                field: "margin_y"
                label: qsTranslate("BibleThemeEditor", "Vertical margin")
                minimum: 0.02
                maximum: 0.18
                precise: true
            }
            Percent {
                id: split
                visible: pane.lateral
                field: "split"
                label: qsTranslate("BibleThemeEditor", "Column width")
                minimum: 0.2
                maximum: 0.45
                precise: true
            }
            Measure { field: "gap"; label: qsTranslate("BibleThemeEditor", "Spacing"); maximum: 120 }
            Measure { field: "divider"; label: qsTranslate("BibleThemeEditor", "Divider"); maximum: 12 }
            Paint {
                visible: pane.spec.divider > 0
                field: "divider_color"
                label: qsTranslate("BibleThemeEditor", "Divider color")
            }
            Paint {
                visible: pane.lateral
                field: "band_color"
                label: qsTranslate("BibleThemeEditor", "Band color")
            }
        }
        Group {
            key: "reference"
            title: heading.label
            glyph: "book"
            summary: heading.summary
            swatch: pane.spec.title
            TextStyle { id: heading; reference: true }
        }
        Group {
            key: "verses"
            title: verses.label
            glyph: "section"
            summary: verses.summary
            swatch: pane.spec.text
            TextStyle { id: verses; reference: false }
            Choice {
                field: "alignment"
                label: qsTranslate("CompositionInspector", "Alignment")
                values: ["start", "center", "end"]
                labels: [qsTranslate("BibleThemeEditor", "Start"), qsTranslate("CompositionInspector", "Center"),
                         qsTranslate("BibleThemeEditor", "End")]
            }
            Paint { field: "number"; label: qsTranslate("BibleThemeEditor", "Verse numbers") }
        }
        Group {
            key: "background"
            title: qsTranslate("CompositionInspector", "Background")
            glyph: "image"
            summary: pane.hasImage ? pane.describe(qsTranslate("CompositionInspector", "Image"), fit.current)
                : pane.spec.texture ? texture.current : pane.spec.background
            swatch: pane.hasImage || pane.spec.texture ? "transparent" : pane.spec.background
            RowLayout {
                Layout.fillWidth: true
                EditDialog.ActionButton {
                    objectName: "bibleEditor_image"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: pane.hasImage ? qsTranslate("CompositionInspector", "Replace image")
                                        : qsTranslate("CompositionLayers", "Add image")
                    icon.source: Theme.icon("image")
                    onClicked: images.open()
                }
                IconButton {
                    objectName: "bibleEditorClearImage"
                    visible: pane.hasImage
                    glyph: "trash"
                    text: qsTranslate("AutomationDialog", "Remove")
                    Keys.onReturnPressed: click()
                    Keys.onEnterPressed: click()
                    onClicked: pane.editor.clearImage()
                }
            }
            Choice {
                visible: !pane.hasImage
                id: texture
                field: "texture"
                label: qsTranslate("BibleThemeEditor", "Texture")
                values: ["", "waves", "vellum"]
                labels: [qsTranslate("PlayerOptions", "None"), qsTranslate("BiblePage", "Blue"), qsTranslate("BiblePage", "Paper")]
            }
            Paint {
                visible: pane.hasImage || pane.spec.texture !== "waves"
                field: "background"
                label: qsTranslate("CompositionInspector", "Background color")
            }
            ColumnLayout {
                Layout.fillWidth: true
                visible: pane.hasImage
                spacing: 10
                Choice {
                    id: fit
                    field: "fit"
                    label: qsTranslate("CompositionInspector", "Image fit")
                    values: ["cover", "contain"]
                    labels: [qsTranslate("CompositionInspector", "Fill"), qsTranslate("CompositionInspector", "Fit")]
                }
                Percent { field: "zoom"; label: qsTranslate("CompositionInspector", "Image zoom"); minimum: 0.1; maximum: 10 }
                Percent { field: "offset_x"; label: qsTranslate("CompositionInspector", "Horizontal offset"); minimum: -1 }
                Percent { field: "offset_y"; label: qsTranslate("CompositionInspector", "Vertical offset"); minimum: -1 }
                EditDialog.ActionButton {
                    objectName: "bibleEditorResetFraming"
                    Layout.fillWidth: true
                    text: qsTranslate("CompositionInspector", "Reset framing")
                    enabled: pane.spec.zoom !== 1 || !!pane.spec.offset_x || !!pane.spec.offset_y
                    onClicked: pane.editor.resetFraming()
                }
                Percent { field: "blur"; label: qsTranslate("CompositionInspector", "Blur image") }
            }
            Paint { field: "overlay_color"; label: qsTranslate("CompositionInspector", "Overlay color") }
            Percent { field: "overlay_opacity"; label: qsTranslate("CompositionInspector", "Overlay opacity") }
        }
    }

    Dialogs.FileDialog {
        id: images
        nameFilters: [qsTranslate("CompositionsPage", "Images (*.png *.jpg *.jpeg *.webp)")]
        onAccepted: pane.editor.loadImage(selectedFile)
    }
}
