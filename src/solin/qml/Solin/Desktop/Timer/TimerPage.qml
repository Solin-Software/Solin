pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Rectangle {
    id: page
    objectName: "desktopTimerPage"

    required property var timerModel
    required property var theme

    readonly property var part: timerModel.selectedPart
    readonly property string selectedId: part.id || ""
    readonly property bool hasPart: selectedId !== ""
    readonly property bool running: part.state === "running"
    readonly property bool wide: width >= 730

    color: theme.bg

    GridLayout {
        anchors.fill: parent
        anchors.margins: page.wide ? 20 : 12
        columns: page.wide ? 2 : 1
        columnSpacing: 16
        rowSpacing: 12

        Rectangle {
            Layout.row: page.wide ? 0 : 1
            Layout.column: 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: page.wide ? 330 : 0
            Layout.minimumHeight: 60
            color: page.theme.surface
            border.color: page.theme.borderChrome
            radius: 10

            ColumnLayout {
                anchors.fill: parent
                spacing: 0

                RowLayout {
                    Layout.fillWidth: true
                    Layout.margins: 10
                    spacing: 6

                    Text {
                        Layout.fillWidth: true
                        text: qsTranslate("TimerView", "Schedule")
                        color: page.theme.textPrimary
                        font.pixelSize: 15
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }

                    Repeater {
                        model: [
                            { value: "midweek", label: qsTranslate("AdvancedTimerPage", "Midweek") },
                            { value: "weekend", label: qsTranslate("AdvancedTimerPage", "Weekend") }
                        ]

                        TimerAction {
                            required property var modelData

                            objectName: "desktopTimer-" + modelData.value
                            theme: page.theme
                            text: modelData.label
                            visible: page.timerModel.meetingType !== ""
                            selected: page.timerModel.meetingType === modelData.value
                            onClicked: page.timerModel.selectMeetingType(modelData.value)
                        }
                    }
                }

                ListView {
                    id: agenda
                    objectName: "desktopTimerAgenda"

                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.bottomMargin: 5
                    clip: true
                    activeFocusOnTab: true
                    keyNavigationEnabled: false
                    boundsBehavior: Flickable.StopAtBounds
                    model: page.timerModel.parts
                    ScrollBar.vertical: ScrollBar {}
                    Accessible.role: Accessible.List
                    Accessible.name: qsTranslate("TimerView", "Schedule")

                    function revealSelection() {
                        const index = (page.part.displayNumber || 0) - 1
                        if (index >= 0 && index < count)
                            positionViewAtIndex(index, ListView.Contain)
                    }

                    Component.onCompleted: Qt.callLater(revealSelection)
                    Connections {
                        target: page
                        function onSelectedIdChanged() {
                            Qt.callLater(agenda.revealSelection)
                        }
                    }

                    function moveSelection(step) {
                        if (count === 0)
                            return
                        const rows = page.timerModel.parts
                        const current = (page.part.displayNumber || 0) - 1
                        const target = Math.max(0, Math.min(count - 1, current + step))
                        page.timerModel.selectPart(rows[target].id)
                    }

                    Keys.onUpPressed: moveSelection(-1)
                    Keys.onDownPressed: moveSelection(1)
                    Keys.onPressed: event => {
                        if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
                            moveSelection(event.key === Qt.Key_Home ? -count : count)
                            event.accepted = true
                        }
                    }

                    delegate: Column {
                        id: entry

                        required property var modelData

                        width: ListView.view.width - 12
                        x: 5

                        Text {
                            visible: entry.modelData.firstOfSection && entry.modelData.showSectionHeader
                            width: parent.width - 24
                            leftPadding: 11
                            topPadding: 13
                            bottomPadding: 5
                            text: entry.modelData.sectionTitle
                            textFormat: Text.PlainText
                            elide: Text.ElideRight
                            color: page.theme.textSecondary
                            font.pixelSize: 11
                            font.weight: Font.DemiBold
                        }

                        AbstractButton {
                            id: row
                            objectName: "desktopTimerPart-" + entry.modelData.id

                            readonly property bool selected: entry.modelData.id === page.part.id

                            width: parent.width
                            height: 40
                            focusPolicy: Qt.NoFocus
                            hoverEnabled: true
                            text: entry.modelData.title
                            Accessible.role: Accessible.ListItem
                            Accessible.name: text
                            Accessible.description: duration.text
                            Accessible.selected: selected
                            Accessible.onPressAction: click()
                            onClicked: {
                                page.timerModel.selectPart(entry.modelData.id)
                                agenda.forceActiveFocus(Qt.MouseFocusReason)
                            }

                            background: Rectangle {
                                radius: 5
                                color: row.down ? page.theme.hoverStrong : row.selected
                                    ? page.theme.accentTint : row.hovered ? page.theme.hover : "transparent"
                                border.width: row.selected && agenda.activeFocus ? 2 : 0
                                border.color: page.theme.accent
                            }

                            contentItem: RowLayout {
                                spacing: 9

                                Rectangle {
                                    Layout.preferredWidth: 6
                                    Layout.preferredHeight: 6
                                    radius: 3
                                    color: entry.modelData.state === "running" ? page.theme.success
                                        : row.selected ? page.theme.accent : "transparent"
                                }

                                Text {
                                    Layout.fillWidth: true
                                    text: row.text
                                    textFormat: Text.PlainText
                                    elide: Text.ElideRight
                                    color: row.selected ? page.theme.accentText : page.theme.textPrimary
                                    font.pixelSize: 13
                                }

                                Text {
                                    id: duration
                                    objectName: "desktopTimerPartDuration"

                                    text: entry.modelData.resultLabel || entry.modelData.plannedLabel
                                    color: entry.modelData.overTarget ? page.theme.dangerText : page.theme.textSecondary
                                    font.pixelSize: 13
                                    font.features: { "tnum": 1 }
                                }
                            }
                        }
                    }

                    Text {
                        anchors.centerIn: parent
                        width: parent.width - 24
                        visible: agenda.count === 0
                        text: qsTranslate("AdvancedTimerPage", "No parts in this schedule")
                        color: page.theme.textSecondary
                        wrapMode: Text.WordWrap
                        horizontalAlignment: Text.AlignHCenter
                    }
                }
            }
        }

        Rectangle {
            Layout.row: 0
            Layout.column: page.wide ? 1 : 0
            Layout.fillWidth: true
            Layout.preferredWidth: page.wide ? 302 : -1
            Layout.maximumWidth: page.wide ? 340 : Infinity
            Layout.preferredHeight: operatorPanel.implicitHeight + 28
            Layout.alignment: Qt.AlignTop
            color: page.theme.surface
            border.color: page.theme.borderChrome
            radius: 10

            ColumnLayout {
                id: operatorPanel
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 14
                spacing: 7

                Text {
                    Layout.fillWidth: true
                    text: qsTranslate("AdvancedTimerPage", "Selected part")
                    color: page.theme.textSecondary
                    font.pixelSize: 12
                    elide: Text.ElideRight
                }

                Text {
                    Layout.fillWidth: true
                    text: page.part.title || qsTranslate("AdvancedTimerPage", "No parts in this schedule")
                    textFormat: Text.PlainText
                    color: page.theme.textPrimary
                    font.pixelSize: 18
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                    Accessible.name: text
                }

                Text {
                    objectName: "desktopTimerClock"
                    Layout.fillWidth: true
                    text: page.timerModel.clockLabel || "—"
                    elide: Text.ElideRight
                    color: page.timerModel.overrun ? page.theme.dangerText
                        : page.running ? page.theme.accentText : page.theme.textPrimary
                    font.pixelSize: page.wide ? 46 : 32
                    font.weight: Font.DemiBold
                    font.features: { "tnum": 1 }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 5

                    TimerAction {
                        objectName: "desktopTimerToggle"
                        Layout.fillWidth: true
                        theme: page.theme
                        prominent: true
                        enabled: page.hasPart
                        text: page.running ? qsTranslate("AdvancedTimerPage", "Stop")
                            : page.part.state === "stopped" ? qsTranslate("AdvancedTimerPage", "Restart")
                            : qsTranslate("AdvancedTimerPage", "Start")
                        onClicked: page.timerModel.toggleSelectedPart()
                    }

                    Repeater {
                        model: [-1, 1]

                        TimerAction {
                            required property int modelData

                            objectName: modelData < 0 ? "desktopTimerDecrease" : "desktopTimerIncrease"
                            theme: page.theme
                            text: modelData < 0 ? "−1 min" : "+1 min"
                            hint: qsTranslate("AdvancedTimerPage", "Adjust time") + " " + text
                            enabled: page.running || !!page.part.durationEditable
                            onClicked: page.timerModel.adjustSelectedPart(modelData)
                        }
                    }
                }

                Text {
                    objectName: "desktopTimerFeedback"
                    Layout.fillWidth: true
                    Layout.minimumHeight: font.pixelSize + 4
                    text: page.timerModel.feedback
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    color: page.theme.warning
                    font.pixelSize: 12
                    Accessible.role: Accessible.AlertMessage
                    Accessible.name: text
                }
            }
        }
    }
}
