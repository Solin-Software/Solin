pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

FormScrollPane {
    id: pane
    required property var catalog
    readonly property bool compact: height < 360
    readonly property var themes: catalog.themes
    form: column

    component Caption: Label {
        font: Typography.bodyStrong
        color: Theme.highContrast ? palette.text : Theme.text
    }

    ColumnLayout {
        id: column
        spacing: pane.compact ? 2 : 8

        component Gallery: GridLayout {
            id: gallery
            required property var entries
            Layout.fillWidth: true
            columns: 3
            uniformCellWidths: true
            columnSpacing: 4
            rowSpacing: 4

            ButtonNavigation {
                id: movement
                columns: gallery.columns
                // Asynchronous page incubation can complete delegates out of order.
                buttons: gallery.children.filter(item => item instanceof AbstractButton).sort((a, b) => a.index - b.index)
                preferredIndex: gallery.entries.findIndex(theme => theme.key === pane.catalog.theme)
            }

            Repeater {
                model: gallery.entries.length
                AbstractButton {
                    id: tile
                    required property int index
                    readonly property var modelData: gallery.entries[index]
                    readonly property bool selected: pane.catalog.theme === modelData.key
                    objectName: "bibleTheme"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredHeight: Math.round((width - 10) * 9 / 16) + label.implicitHeight + 14
                    padding: 5
                    text: modelData.label
                    hoverEnabled: true
                    focusPolicy: movement.tabStop === tile ? Qt.TabFocus : Qt.NoFocus
                    Keys.onPressed: event => movement.handle(event)
                    Accessible.checkable: true
                    Accessible.checked: selected
                    Accessible.name: text
                    ToolTip.visible: (hovered || visualFocus) && label.truncated
                    ToolTip.text: text
                    onClicked: pane.catalog.setTheme(modelData.key)

                    background: HoverSurface {
                        hovered: tile.hovered
                        highlighted: tile.selected || tile.down
                        highlightColor: Theme.highContrast ? tile.palette.highlight : Theme.tint
                        radius: Theme.radius
                        border.color: tile.visualFocus ? (Theme.highContrast ? tile.palette.text : Theme.text)
                            : tile.selected ? (Theme.highContrast ? tile.palette.highlight : Theme.accent) : "transparent"
                        border.width: 2
                    }
                    contentItem: ColumnLayout {
                        spacing: 4
                        Image {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.minimumWidth: 0
                            Layout.minimumHeight: 0
                            source: tile.modelData.preview
                            cache: false
                            mipmap: true
                            fillMode: Image.PreserveAspectFit
                            Accessible.ignored: true
                            Rectangle {
                                anchors.fill: parent
                                color: "transparent"
                                border.color: Theme.line
                            }
                        }
                        Label {
                            id: label
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            text: tile.text
                            font: tile.selected ? Typography.captionStrong : Typography.caption
                            color: Theme.highContrast ? (tile.selected ? tile.palette.highlightedText : tile.palette.text)
                                : tile.selected ? Theme.accent : Theme.text
                            horizontalAlignment: Text.AlignHCenter
                            elide: Text.ElideRight
                            Accessible.ignored: true
                        }
                    }
                }
            }

            // GridLayout shares the width only among occupied columns.
            Repeater {
                model: Math.max(0, gallery.columns - gallery.entries.length)
                Item { Layout.fillWidth: true }
            }
        }

        Caption {
            text: qsTr("Solin themes")
            Accessible.role: Accessible.Heading
        }
        Gallery {
            entries: pane.themes.filter(theme => !theme.personal)
        }
        Caption {
            visible: personal.visible
            text: qsTr("My themes")
            Accessible.role: Accessible.Heading
        }
        Gallery {
            id: personal
            entries: pane.themes.filter(theme => theme.personal)
            visible: entries.length > 0
        }

        Caption {
            id: fontLabel
            Layout.topMargin: pane.compact ? 2 : 12
            text: qsTranslate("CompositionInspector", "Font")
        }
        SearchableComboBox {
            objectName: "bibleFont"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Accessible.name: fontLabel.text
            searchCodes: false
            readonly property var families: Qt.fontFamilies().map(name => ({label: name, code: name}))
            model: [{label: qsTr("Theme font"), code: ""}, ...families]
            currentValue: families.some(entry => entry.code === pane.catalog.family) ? pane.catalog.family : ""
            onChosen: code => pane.catalog.setFamily(code)
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: pane.compact ? 2 : 12
            Caption {
                id: sizeLabel
                Layout.fillWidth: true
                text: qsTranslate("DownloadSort", "Size")
            }
            Label {
                id: percent
                font.features: Typography.tabular.features
                text: qsTranslate("ClockSettingsDialog", "%1%").arg(size.value)
            }
        }
        Slider {
            id: size
            objectName: "bibleScale"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Accessible.name: sizeLabel.text
            Accessible.description: percent.text
            from: pane.catalog.minimumScale
            to: pane.catalog.maximumScale
            stepSize: 5
            snapMode: Slider.SnapAlways
            value: pane.catalog.scale
            onMoved: pane.catalog.setScale(value)
        }

        Caption {
            id: referenceLabel
            Layout.topMargin: pane.compact ? 2 : 12
            text: qsTr("Reference")
        }
        ComboBox {
            id: reference
            objectName: "bibleReference"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Accessible.name: referenceLabel.text
            wheelEnabled: false
            textRole: "label"
            valueRole: "key"
            model: [
                {key: "selection", label: qsTr("Full selection")},
                {key: "visible", label: qsTr("Visible verses")},
                {key: "chapter", label: qsTr("Book and chapter")}
            ]
            currentIndex: model.findIndex(row => row.key === pane.catalog.reference)
            onActivated: pane.catalog.setReference(currentValue)
        }
        Button {
            objectName: "resetBibleStyle"
            Layout.fillWidth: true
            Layout.topMargin: pane.compact ? 2 : 8
            text: qsTranslate("CameraImageDialog", "Restore defaults")
            enabled: !!pane.catalog.family || pane.catalog.scale !== 100 || pane.catalog.reference !== "selection"
            onClicked: pane.catalog.resetStyle()
        }
    }
}
