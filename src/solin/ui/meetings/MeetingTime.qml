import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

RowLayout {
    id: row
    required property string title
    readonly property list<int> days: MeetingPreferences.days
    property string draft: "00:00"
    readonly property var value: days[day.currentIndex] === undefined ? null
        : ({ day: days[day.currentIndex], time: draft })
    readonly property bool valid: !value || MeetingPreferences.validMeeting(value)

    function load(meeting: var) {
        day.currentIndex = meeting ? days.indexOf(meeting.day) : days.length
        draft = meeting?.time ?? "00:00"
    }

    spacing: 12
    Label {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        text: row.title
        font: Typography.strong
        wrapMode: Text.WordWrap
    }
    ComboBox {
        id: day
        Layout.preferredWidth: 200
        model: row.days.map(number => MeetingDates.calendar.standaloneDayName(number)).concat([qsTr("Not set")])
        Accessible.name: qsTr("%1 meeting day").arg(row.title)
    }
    TimePicker {
        enabled: !!row.value
        value: row.draft
        locale: MeetingDates.calendar
        Accessible.name: qsTr("%1 meeting time").arg(row.title)
        onTimeEdited: time => row.draft = time
    }
}
