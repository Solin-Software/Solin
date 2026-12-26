pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

CustomDialog {
    id: dialog
    objectName: "customTiming"
    title: qsTr("Timing and pacing")
    preferredWidth: 660
    bodyHeight: 392
    canSave: !editor.running && !editor.needsReload && problem !== "schedule_stale"
    onProblemChanged: {
        if (problem === "window" || problem === "duration_budget")
            tabs.currentIndex = 0
    }
    readonly property bool estimates: tabs.currentIndex === 2
    readonly property int duration: schedule.checked ? editor.windowSeconds(start, end) : 0
    readonly property int balance: duration - editor.total
    property string start
    property string end
    onAboutToShow: {
        const window = editor.window
        schedule.checked = window.configured
        start = window.start
        end = window.end
        outside.text = window.outside
        closing.text = window.closing
    }
    onOpened: schedule.forceActiveFocus(Qt.TabFocusReason)
    onSubmitted: editor.saveTiming(schedule.checked ? start : "", schedule.checked ? end : "",
                                  outside.text, closing.text)

    Connections {
        target: dialog.editor
        function onInvalidEstimate(index: int) {
            tabs.currentIndex = 2
            if (index < 0)
                (index === -2 ? outside : closing).forceActiveFocus(Qt.TabFocusReason)
            else {
                list.currentIndex = index
                list.positionViewAtIndex(index, ListView.Contain)
                list.forceLayout()
                list.forceActiveFocus(Qt.TabFocusReason)
            }
        }
    }

    component Estimate: AppTextField {
        Layout.preferredWidth: 100
        placeholderText: qsTr("Auto")
        maximumLength: 10
        font: Typography.tabular
        selectByMouse: true
        onTextEdited: dialog.editor.clearError()
    }
    component Note: Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        color: Theme.muted
        font: Typography.secondary
    }

    component Metric: ColumnLayout {
        required property string caption
        required property string value
        property bool warning: false
        id: metric
        Layout.fillWidth: true
        spacing: 4
        Note { text: metric.caption }
        Label {
            text: metric.value
            font: Typography.groupTitle
            color: metric.warning ? Theme.recording : Theme.text
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 10
        CustomSummary { editor: dialog.editor }
        PageTabs {
            id: tabs
            objectName: "customTimingTabs"
            titles: [qsTr("Times"), qsTr("Weights"), qsTr("Breaks")]
            disabledIndices: schedule.checked ? [] : [2]
        }
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            transform: IndexSlide { currentIndex: tabs.currentIndex; viewVisible: dialog.opened }

            FormScrollPane {
                anchors.fill: parent
                visible: tabs.currentIndex === 0
                form: hours
                ColumnLayout {
                    id: hours
                    spacing: 14
                    DialogOption {
                        id: windowOption
                        title: qsTr("Set start and end times")
                        detail: qsTr("Track delays and plan breaks between parts.")
                        Switch {
                            id: schedule
                            objectName: "customWindow"
                            Accessible.name: windowOption.title
                            Accessible.description: windowOption.detail
                            onToggled: dialog.editor.clearError()
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        uniformCellSizes: true
                        spacing: 12
                        enabled: schedule.checked
                        ColumnLayout {
                            Layout.fillWidth: true
                            Label { id: startLabel; text: qsTr("Start") }
                            TimePicker {
                                value: dialog.start
                                Accessible.name: startLabel.text
                                onTimeEdited: time => {
                                    dialog.start = time
                                    dialog.editor.clearError()
                                }
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            Label {
                                id: endLabel
                                text: schedule.checked && dialog.end < dialog.start ? qsTr("End (next day)") : qsTr("End")
                            }
                            TimePicker {
                                value: dialog.end
                                Accessible.name: endLabel.text
                                onTimeEdited: time => {
                                    dialog.end = time
                                    dialog.editor.clearError()
                                }
                            }
                        }
                    }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
                    RowLayout {
                        Layout.fillWidth: true
                        uniformCellSizes: true
                        spacing: 12
                        Metric {
                            caption: qsTr("Available time")
                            value: dialog.duration ? Duration.format(dialog.duration) : "—"
                        }
                        Metric {
                            caption: qsTr("Planned parts")
                            value: Duration.format(dialog.editor.total)
                        }
                        Metric {
                            warning: dialog.duration > 0 && dialog.balance < 0
                            caption: warning ? qsTr("Over by") : qsTr("Time for breaks")
                            value: dialog.duration ? Duration.format(Math.abs(dialog.balance)) : "—"
                        }
                    }
                    Note {
                        visible: !schedule.checked && !!dialog.editor.window.configured
                        text: qsTr("Saving will clear the times and break estimates. Weights are kept.")
                    }
                    Note {
                        visible: !!dialog.editor.window.frozen
                        text: qsTr("Reset all results to use the new times for this run.")
                    }
                }
            }

            ColumnLayout {
                anchors.fill: parent
                visible: tabs.currentIndex > 0
                spacing: 8
                Note {
                    visible: !dialog.estimates && list.count > 0
                    text: qsTr("Select the parts that can change length. The higher the weight, the greater the share of the automatic adjustment. With no selection, parts of at least one minute share adjustments equally.")
                }
                Note {
                    visible: dialog.estimates && dialog.problem !== "estimate"
                    text: qsTr("Enter seconds or min:sec. Leave breaks blank to split the remaining time equally. Enter 0 for no break.")
                }
                RowLayout {
                    visible: dialog.estimates
                    Layout.fillWidth: true
                    Layout.rightMargin: ScrollPolicy.gutter
                    spacing: 12
                    ColumnLayout {
                        Layout.fillWidth: true
                        Note { id: outsideLabel; text: qsTr("Total for breaks") }
                        Estimate {
                            id: outside
                            Layout.fillWidth: true
                            placeholderText: dialog.duration ? qsTr("Auto (%1)").arg(Duration.format(Math.max(0, dialog.balance))) : qsTr("Auto")
                            Accessible.name: outsideLabel.text
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Note { id: closingLabel; text: qsTr("After the last part") }
                        Estimate {
                            id: closing
                            Layout.fillWidth: true
                            Accessible.name: closingLabel.text
                        }
                    }
                }
                RowLayout {
                    visible: list.count > 0
                    Layout.fillWidth: true
                    Layout.rightMargin: ScrollPolicy.gutter + 4
                    Label { Layout.fillWidth: true; text: qsTr("Part"); font: Typography.bodyStrong }
                    Label {
                        Layout.preferredWidth: dialog.estimates ? 100 : 116
                        text: dialog.estimates ? qsTr("Break before") : qsTr("Weight")
                        font: Typography.secondaryStrong
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                    }
                }
                AppListView {
                    id: list
                    objectName: "customTimingRows"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    model: dialog.editor.rows
                    framedDelegates: true
                    activeFocusOnTab: count > 0
                    delegate: PartSlot {}
                    Label {
                        anchors.centerIn: parent
                        width: list.availableWidth
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                        visible: !list.count
                        color: Theme.muted
                        text: qsTr("Add parts in the schedule editor first.")
                    }
                }
            }
        }
    }
    component PartSlot: FocusScope {
        id: row
        required property int index
        required property var entry
        width: list.availableWidth
        height: 54
        function reveal() {
            list.currentIndex = index
            list.positionViewAtIndex(index, ListView.Contain)
        }
        function update(weight: int) {
            dialog.editor.setAdjustment(index, weight, before.text)
        }
        Rectangle {
            visible: row.index > 0
            width: parent.width
            height: 1
            color: Theme.line
        }
        RowLayout {
            anchors.fill: parent
            anchors.rightMargin: 4
            spacing: 10
            CheckBox {
                id: allowed
                objectName: "customAdjustable"
                Layout.preferredWidth: 32
                visible: !dialog.estimates
                enabled: row.entry.eligible || row.entry.weight > 0
                checked: row.entry.weight > 0
                focus: visible
                Accessible.name: row.entry.title
                onActiveFocusChanged: if (activeFocus) row.reveal()
                onClicked: row.update(checked ? 1 : 0)
            }
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: row.entry.title
                textFormat: Text.PlainText
                elide: Text.ElideRight
                TapHandler {
                    enabled: allowed.visible && allowed.enabled
                    onTapped: allowed.click()
                }
            }
            Label {
                text: row.entry.eligible || dialog.estimates ? Duration.format(row.entry.seconds) : qsTr("Under 1 min")
                color: Theme.muted
                font: Typography.secondary
            }
            SpinBox {
                visible: !dialog.estimates
                Layout.preferredWidth: 116
                from: 0
                to: dialog.editor.weightLimit
                value: row.entry.weight
                enabled: row.entry.eligible
                editable: true
                Accessible.name: qsTr("Weight for %1").arg(row.entry.title)
                onActiveFocusChanged: if (activeFocus) row.reveal()
                onValueModified: row.update(value)
            }
            Estimate {
                id: before
                objectName: "customBefore"
                visible: dialog.estimates
                focus: visible
                text: row.entry.before
                Accessible.name: qsTr("Break before %1 in seconds").arg(row.entry.title)
                onActiveFocusChanged: if (activeFocus) row.reveal()
                onTextEdited: row.update(row.entry.weight)
            }
        }
    }
}
