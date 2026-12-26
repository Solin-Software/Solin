pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../meetings"

Item {
    id: pane
    required property var timer
    required property var output
    readonly property var summary: timer.summary
    readonly property bool compact: width < 780 || height < 348
    readonly property bool custom: !!summary.custom
    signal manageSchedule(string action, var schedule)
    signal sectionAction(string action, var section)
    signal editSchedule()
    signal configureTime()
    signal editPart(var row)
    signal confirm(string action, var row)

    function focusPanel() { clock.focusEntry() }

    RowLayout {
        id: controls
        width: list.width - (pane.compact ? outputControls.width + 6 : ScrollPolicy.gutter)
        height: 54
        spacing: 0
        enabled: !pane.summary.running && !pane.timer.busy

        CommitComboBox {
            id: choice
            objectName: "timerMeeting"
            visible: !pane.custom
            Layout.preferredWidth: 212
            Layout.minimumWidth: 160
            Layout.fillWidth: true
            Layout.maximumWidth: Layout.preferredWidth
            Accessible.name: qsTranslate("Workspace", "Meetings")
            textRole: "title"
            valueRole: "key"
            model: pane.summary.meetings ?? []
            currentIndex: model.findIndex(item => item.key === pane.summary.meeting)
            wheelEnabled: false
            onCommitted: index => pane.timer.chooseMeeting(valueAt(index))
            InteractionWindow.PopupGuard { popup: choice.popup }
        }

        Item { visible: !pane.custom; Layout.fillWidth: true }
        WeekNavigation {
            visible: !pane.custom
            Layout.leftMargin: 2
            Layout.maximumWidth: implicitWidth
            currentWeek: !!pane.summary.currentWeek
            onPrevious: pane.timer.shift(-1)
            onNext: pane.timer.shift(1)
            onReturnToCurrent: pane.timer.shift(0)
            dateWidth: 198
            dateControl: Label {
                readonly property date monday: MeetingDates.civilDate(pane.summary.week || "2000-01-03")
                text: MeetingDates.weekRange(monday, true)
                font: Typography.bodyStrong
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                wrapMode: Text.WordWrap
            }
        }

        CustomManager {
            visible: pane.custom
            Layout.fillWidth: true
            timer: pane.timer
            onEdit: pane.editSchedule()
            onTiming: pane.configureTime()
            onRequested: (action, schedule) => pane.manageSchedule(action, schedule)
        }
    }

    Row {
        id: outputControls
        anchors.right: parent.right
        anchors.verticalCenter: controls.verticalCenter
        spacing: 4

        HandAlertButton {
            objectName: "timerManualHandButton"
            clock: pane.output
        }
        IconButton {
            objectName: "timerOutput"
            enabled: pane.output.canToggle
            glyph: "monitors"
            checked: pane.output.showing
            text: checked ? qsTr("Hide clock") : qsTr("Show clock")
            ink: checked ? Theme.accent : Theme.text
            onClicked: pane.output.toggle()
        }
    }

    Item {
        id: body
        anchors.fill: parent
        anchors.topMargin: controls.height
        anchors.bottomMargin: 12
        clip: true

        PartList {
            id: list
            timer: pane.timer
            anchors.left: parent.left
            anchors.top: pane.compact ? clock.bottom : parent.top
            anchors.topMargin: pane.compact ? 8 : 0
            anchors.right: pane.compact ? parent.right : clock.left
            anchors.bottom: parent.bottom
            onConfirm: (action, row) => pane.confirm(action, row)
            onEditPart: row => pane.editPart(row)
            onConfigure: pane.editSchedule()
            onSectionAction: (action, section) => pane.sectionAction(action, section)
        }

        PartPanel {
            id: clock
            objectName: "partPanel"
            digitFamily: pane.output.digitFamily
            anchors.top: parent.top
            anchors.right: parent.right
            compact: pane.compact
            width: compact ? body.width : Math.max(306, Math.round(body.width * 0.348))
            height: compact ? Math.min(body.height, implicitHeight) : body.height
            timer: pane.timer
            onConfirm: (action, row) => pane.confirm(action, row)
            onEditPart: row => pane.editPart(row)
            onConfigureTime: pane.configureTime()
        }
    }
}
