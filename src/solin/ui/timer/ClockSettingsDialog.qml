pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

AppDialog {
    id: dialog
    required property var output
    readonly property var config: output.config
    readonly property bool digital: config.mode !== "analog"
    readonly property bool editable: output.canToggle
    readonly property bool previewing: visible && tabs.currentIndex === 1

    objectName: "clockSettingsDialog"
    title: qsTr("Timer settings")
    width: Math.min(580, parent.width - 2 * Theme.pageInset)
    height: Math.min(720, parent.height - 2 * Theme.pageInset)
    onPreviewingChanged: output.setPreviewing(previewing)
    Component.onDestruction: if (previewing) output?.setPreviewing(false)
    footer: DialogButtonBox {
        Button {
            text: qsTr("Close")
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
        }
    }

    component Heading: Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        font: Typography.groupTitle
        color: Theme.text
        Accessible.role: Accessible.Heading
    }
    component Detail: Label {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        wrapMode: Text.Wrap
        font: Typography.secondary
        color: Theme.muted
    }
    component Field: Label {
        Layout.preferredWidth: 200
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        wrapMode: Text.Wrap
        color: enabled ? Theme.text : Theme.muted
    }
    component Fields: GridLayout {
        Layout.fillWidth: true
        columns: width < 415 ? 1 : 2
        columnSpacing: 18
        rowSpacing: columns === 2 ? 8 : 6
    }
    component Choice: CommitComboBox {
        required property string key
        required property var values
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.preferredWidth: 238
        Layout.maximumWidth: parent.width < 415 ? Infinity : 252
        currentIndex: values.indexOf(key === "pacing" ? dialog.output.pacing : dialog.config[key])
        wheelEnabled: false
        onCommitted: index => {
            if (key === "pacing")
                dialog.output.setPacing(values[index])
            else
                dialog.output.setClock(key, values[index])
        }
    }

    contentItem: ColumnLayout {
        spacing: 12
        PageTabs {
            id: tabs
            titles: [qsTr("General"), qsTr("Appearance")]
        }
        Detail {
            visible: !!dialog.output.error
            text: dialog.output.error === "assignment" ? qsTr("Display assignment changed. Try again.")
                : dialog.output.error === "output" ? qsTr("Clock unavailable. Turn it off and on to retry.")
                : qsTr("Couldn’t save the change. Try again.")
            color: Theme.recording
            Accessible.role: Accessible.AlertMessage
        }
        TabPanels {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            currentIndex: tabs.currentIndex
            clip: true

            FormScrollPane {
                form: general
                ColumnLayout {
                    id: general
                    spacing: 14
                    Heading { text: qsTr("Pacing") }
                    Fields {
                        enabled: dialog.editable
                        Field { id: mode; text: qsTr("Mode") }
                        Choice {
                            key: "pacing"
                            Accessible.name: mode.text
                            values: ["off", "monitor", "automatic"]
                            model: [qsTr("Off"), qsTr("Monitor only"), qsTr("Monitor and adjust")]
                        }
                    }
                    Detail {
                        Layout.minimumHeight: 52
                        text: dialog.output.pacing === "monitor"
                            ? qsTr("Forecast the finish time without changing part durations.")
                            : dialog.output.pacing === "automatic"
                            ? qsTr("Forecast the finish time and adjust upcoming eligible parts. The current part keeps its target.")
                            : qsTr("Use the planned durations without forecasting the finish time.")
                    }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
                    Heading { text: qsTr("Monitors") }
                    ClockMonitors { output: dialog.output }
                }
            }

            FormScrollPane {
                form: appearance
                ColumnLayout {
                    id: appearance
                    spacing: 8
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 108
                        radius: Theme.radius
                        color: "black"
                        Loader {
                            active: dialog.previewing
                            anchors.fill: parent
                            anchors.margins: 6
                            sourceComponent: ClockFace {
                                digitFamily: dialog.output.digitFamily
                                face: dialog.output.preview
                                scalePercent: dialog.output.displayScale
                            }
                        }
                    }
                    Fields {
                        enabled: dialog.editable
                        Field { id: face; text: qsTr("Clock face") }
                        Choice {
                            key: "mode"
                            Accessible.name: face.text
                            values: ["digital", "analog", "analog_digital"]
                            model: [qsTr("Digital"), qsTr("Analog"), qsTr("Analog + digital")]
                        }
                        Field { id: style; text: qsTr("Analog style"); enabled: dialog.config.mode !== "digital" }
                        Choice {
                            enabled: style.enabled
                            key: "analog_style"
                            Accessible.name: style.text
                            values: ["signature", "classic"]
                            model: [
                                //: "Signature" is the proper name of this clock face. Transliterate it at most.
                                qsTr("Signature"),
                                qsTr("Classic")
                            ]
                        }
                        Field { id: format; text: qsTr("Format"); enabled: dialog.digital }
                        Choice {
                            enabled: dialog.digital
                            key: "hour_format_24h"
                            Accessible.name: format.text
                            values: [true, false]
                            model: [qsTr("24-hour"), qsTr("12-hour")]
                        }
                    }
                    RowLayout {
                        enabled: dialog.editable && dialog.digital
                        Layout.fillWidth: true
                        CheckBox {
                            text: qsTr("Show seconds")
                            checked: dialog.config.show_seconds
                            onToggled: dialog.output.setClock("show_seconds", checked)
                        }
                        CheckBox {
                            text: qsTr("AM / PM")
                            enabled: !dialog.config.hour_format_24h
                            checked: dialog.config.show_ampm
                            onToggled: dialog.output.setClock("show_ampm", checked)
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Label {
                            id: scaleLabel
                            Layout.minimumWidth: 0
                            Layout.maximumWidth: 200
                            text: qsTr("Display size")
                            wrapMode: Text.Wrap
                        }
                        Slider {
                            id: size
                            Layout.fillWidth: true
                            Layout.minimumWidth: 96
                            enabled: dialog.editable
                            Accessible.name: scaleLabel.text
                            from: 10
                            to: 100
                            stepSize: 5
                            snapMode: Slider.SnapAlways
                            value: dialog.output.displayScale
                            onPressedChanged: if (!pressed) dialog.output.commitScale(Math.round(value))
                            onMoved: {
                                if (pressed)
                                    dialog.output.previewScale(Math.round(value))
                                else
                                    dialog.output.commitScale(Math.round(value))
                            }
                        }
                        Label {
                            Layout.preferredWidth: scaleWidth.advanceWidth
                            horizontalAlignment: Text.AlignRight
                            font: Typography.tabular
                            text: qsTr("%1%").arg(size.value)
                            color: Theme.text
                            TextMetrics {
                                id: scaleWidth
                                font: Typography.tabular
                                text: qsTr("%1%").arg(size.to)
                            }
                        }
                    }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
                    Heading { text: qsTr("Part timer") }
                    Fields {
                        enabled: dialog.editable
                        Field { id: display; text: qsTr("During parts") }
                        Choice {
                            key: "part_timer_display"
                            Accessible.name: display.text
                            values: ["timer", "clock", "clock_timer"]
                            model: [qsTr("Timer"), qsTr("Clock"), qsTr("Clock + timer")]
                        }
                        Field { id: direction; text: qsTr("Count direction") }
                        Choice {
                            key: "direction"
                            Accessible.name: direction.text
                            values: ["down", "up"]
                            model: [qsTr("Count down"), qsTr("Count up")]
                        }
                        Field { id: hold; text: qsTr("Hold result after stop (seconds)") }
                        SpinBox {
                            Accessible.name: hold.text
                            from: 0
                            to: 30
                            value: dialog.config.freeze_seconds
                            onValueModified: dialog.output.setClock("freeze_seconds", value)
                        }
                    }
                }
            }
        }
    }
}
