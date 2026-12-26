pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import QtCore
import "../design"
import "../shell"
import "../meetings"

AppPage {
    id: page
    objectName: "timerPage"
    required property var workspace
    required property var preferences
    required property QtObject meetingLookup
    readonly property var timer: workspace.parts
    readonly property var summary: timer.summary
    readonly property bool ready: !!summary.meeting
    enum View { Meetings, Schedules, Countdown }
    readonly property int activeSchedule: summary.custom ? TimerPage.Schedules : TimerPage.Meetings
    readonly property bool showingSchedule: ready && tabs.currentIndex === activeSchedule
    readonly property bool partsVisible: visible && showingSchedule
    readonly property bool emptySchedules: ready && tabs.currentIndex === TimerPage.Schedules
                                           && !summary.custom && !timer.catalog.length
    readonly property bool canSwitch: ready && !summary.running && !timer.busy && !notice.stale
    readonly property bool scheduleActions: tabs.currentIndex !== TimerPage.Countdown && !emptySchedules
    readonly property bool drafting: edits.opened || schedules.opened
    property bool mounted: false
    maximumContentWidth: Theme.formMaxWidth
    Component.onCompleted: {
        mounted = true
        syncTab()
    }
    TimerObserver {
        timer: page.timer
        active: page.partsVisible
        drafting: page.drafting
    }

    // Only a committed selection can drive the shared clock, report and part list.
    function syncTab() {
        if (ready && tabs.count === tabs.titles.length && tabs.currentIndex !== TimerPage.Countdown && !emptySchedules)
            tabs.setCurrentIndex(activeSchedule)
    }

    function showSchedule(keyboard: bool) {
        tabs.setCurrentIndex(activeSchedule)
        if (keyboard)
            pane.focusPanel()
    }

    function configureTime() {
        if (summary.custom) schedules.timing()
        else meeting.open()
    }

    function editSchedule() {
        schedules.edit()
    }

    function switchTab(index: int) {
        if (!mounted || index < 0 || index === TimerPage.Countdown || index === activeSchedule)
            return
        if (!canSwitch) {
            tabs.setCurrentIndex(activeSchedule)
            return
        }
        if (index === TimerPage.Schedules)
            timer.restoreSchedule()
        else
            timer.chooseMeeting(summary.meeting)
    }

    Action {
        id: settings
        text: qsTr("Settings")
        icon.source: Theme.icon("settings")
        enabled: page.ready
        onTriggered: options.open()
    }
    Action {
        id: pdf
        text: qsTr("Export PDF")
        icon.source: Theme.icon("export-pdf")
        enabled: page.showingSchedule && !!page.summary.count && !page.timer.busy && !page.workspace.report.busy
        onTriggered: {
            save.selectedFile = StandardPaths.writableLocation(StandardPaths.DocumentsLocation)
                + "/" + encodeURIComponent(page.workspace.report.suggestedFilename())
            save.open()
        }
    }
    Action {
        id: resetAll
        text: qsTr("Reset all results")
        icon.source: Theme.icon("reset")
        enabled: page.showingSchedule && page.canSwitch && !!page.summary.completed
        onTriggered: edits.confirm("reset_all", null)
    }
    actions: scheduleActions ? [pdf, settings] : []
    secondaryActions: scheduleActions ? [resetAll] : []
    subheader: PageTabs {
        id: tabs
        objectName: "timerTabs"
        titles: [qsTranslate("Workspace", "Meetings"), qsTr("Schedules"), qsTr("Countdown")]
        disabledIndices: page.canSwitch ? [] : [page.activeSchedule === TimerPage.Schedules
                                               ? TimerPage.Meetings : TimerPage.Schedules]
        // TabBar also changes its index while incubating delegates. Only activation is a command.
        onActivated: index => page.switchTab(index)
        onPopulated: page.syncTab()
    }

    Connections {
        target: page.workspace.report
        function onFinished(success: bool) {
            notice.show(success ? qsTr("Report saved.") : qsTr("Could not save the report. Check the destination and try again."), success)
        }
    }
    Connections {
        target: page.timer
        function onPlanChanged() { page.syncTab() }
        function onFailed() { page.syncTab() }
    }
    Dialogs.FileDialog {
        id: save
        title: pdf.text
        nameFilters: ["PDF (*.pdf)"]
        defaultSuffix: "pdf"
        fileMode: Dialogs.FileDialog.SaveFile
        onAccepted: page.workspace.report.export(selectedFile)
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: page.viewportLeftInset
        anchors.rightMargin: page.viewportRightInset
        spacing: 0
        TimerNotice {
            id: notice
            timer: page.timer
            listening: page.visible
            Layout.fillWidth: true
            Layout.topMargin: 8
        }
        StackLayout {
            currentIndex: tabs.currentIndex === TimerPage.Countdown ? 1 : 0
            transform: IndexSlide {
                currentIndex: tabs.currentIndex
                viewVisible: page.visible
            }
            Layout.fillHeight: true
            Layout.fillWidth: true
            Item {
                SchedulePane {
                    id: pane
                    anchors.fill: parent
                    visible: page.showingSchedule
                    timer: page.timer
                    output: page.workspace.clock
                    onConfigureTime: page.configureTime()
                    onManageSchedule: (action, schedule) => schedules.showAction(action, schedule)
                    onEditSchedule: page.editSchedule()
                    onSectionAction: (action, section) => schedules.showForm(action, page.summary.schedule, section)
                    onEditPart: row => edits.edit(row)
                    onConfirm: (action, row) => edits.confirm(action, row)
                }
                BusyIndicator {
                    anchors.centerIn: parent
                    running: !page.showingSchedule && !page.emptySchedules && page.timer.busy
                }
                ColumnLayout {
                    visible: page.emptySchedules
                    anchors.centerIn: parent
                    width: Math.min(420, parent.width)
                    spacing: 16
                    Label {
                        Layout.fillWidth: true
                        text: qsTranslate("CustomManager", "Create a schedule to organize parts and set their timing.")
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                        color: Theme.muted
                    }
                    Button {
                        Layout.alignment: Qt.AlignHCenter
                        objectName: "newCustomSchedule"
                        enabled: page.canSwitch
                        text: qsTranslate("CustomManager", "New schedule")
                        icon.source: Theme.icon("add")
                        highlighted: true
                        onClicked: schedules.showAction("create", null)
                    }
                }
            }
            CountdownPanel {
                countdown: page.workspace.countdown
                onConfigureMeetingsRequested: meeting.open()
            }
        }
    }

    TimerSchedules {
        id: schedules
        editor: page.workspace.editor
    }
    ClockSettingsDialog {
        id: options
        output: page.workspace.clock
    }
    PartDialogs { id: edits; timer: page.timer; editor: page.workspace.editor }
    MeetingDialog {
        id: meeting
        lookup: page.meetingLookup
        schedule: page.preferences.schedule
        onSubmitted: value => page.preferences.setSchedule(value)
    }
}
