pragma Singleton
import QtQml
import "../design/TimeOfDay.js" as Time

QtObject {
    readonly property list<int> days: [1, 2, 3, 4, 5, 6, 0]

    function summary(schedule: var): string {
        if (!validSchedule(schedule))
            return qsTr("Set meeting times or find them on jw.org.")

        const calendar = MeetingDates.calendar
        return [schedule.midweek, schedule.weekend].filter(meeting => !!meeting).map(meeting =>
            calendar.standaloneDayName(meeting.day, Locale.ShortFormat)
                + " " + Time.display(meeting.time, calendar, Time.usesPeriod(calendar))
        ).join(" · ")
    }

    function validMeeting(meeting: var): bool {
        return days.includes(meeting?.day) && Time.valid(meeting.time)
    }

    function validSchedule(schedule: var): bool {
        return !!(schedule?.midweek || schedule?.weekend)
            && (!schedule.midweek || validMeeting(schedule.midweek))
            && (!schedule.weekend || validMeeting(schedule.weekend))
    }
}
