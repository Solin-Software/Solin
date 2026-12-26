pragma Singleton
import QtQml

QtObject {
    readonly property var calendar: Qt.locale(Qt.uiLanguage)

    function titleFor(kind: string): string {
        switch (kind) {
        case "mwb": return qsTranslate("MeetingsPage", "Midweek meeting")
        case "wt": return qsTranslate("MeetingsPage", "Weekend meeting")
        case "memorial": return qsTranslate("MeetingsPage", "Memorial of Jesus’ Death")
        default: return ""
        }
    }

    function publicationFor(kind: string): string {
        switch (kind) {
        case "mwb": return qsTranslate("MeetingsPage", "Life & Ministry")
        case "wt": return qsTranslate("MeetingsPage", "Watchtower Study")
        default: return titleFor(kind)
        }
    }

    // Weekdays start on Sunday, while a meeting week starts on Monday.
    function meetingDay(monday: date, meeting: var): date {
        const day = new Date(monday)
        day.setDate(day.getDate() + (meeting.day + 6) % 7)
        return day
    }

    function civilDate(iso: string): date {
        // Use local noon, like MeetingWeeks, so a civil date never shifts to the previous day.
        const parts = iso.split("-").map(Number)
        return new Date(parts[0], parts[1] - 1, parts[2], 12)
    }

    function dayLabel(day: date): string {
        return day.toLocaleDateString(calendar, qsTr("dddd, MMMM d"))
    }

    function shortDayLabel(day: date): string {
        return day.toLocaleDateString(calendar, qsTr("ddd, MMM d"))
    }

    function weekRange(start: date, compact: bool): string {
        const end = new Date(start)
        end.setDate(start.getDate() + 6)
        if (!compact && start.getFullYear() !== end.getFullYear()) {
            const pattern = qsTr("MMMM d, yyyy")
            //: Range between two complete dates, as in "December 28, 2026 – January 3, 2027".
            return qsTr("%1 – %2").arg(start.toLocaleDateString(calendar, pattern))
                .arg(end.toLocaleDateString(calendar, pattern))
        }

        //: Month name on its own in a week range, as in "June 29 – July 5".
        const month = compact ? "MMM" : qsTr("MMMM")
        const from = start.toLocaleDateString(calendar, month)
        const to = end.toLocaleDateString(calendar, month)
        if (start.getFullYear() !== end.getFullYear())
            return qsTr("%1 %2, %3 – %4 %5, %6").arg(from).arg(start.getDate()).arg(start.getFullYear())
                .arg(to).arg(end.getDate()).arg(end.getFullYear())

        if (start.getMonth() === end.getMonth()) {
            const range = compact ? qsTr("%1 %2–%3, %4") : qsTr("%1 %2–%3")
            const days = range.arg(from).arg(start.getDate()).arg(end.getDate())
            return compact ? days.arg(end.getFullYear()) : days
        }
        const range = compact ? qsTr("%1 %2 – %3 %4, %5") : qsTr("%1 %2 – %3 %4")
        const days = range.arg(from).arg(start.getDate()).arg(to).arg(end.getDate())
        return compact ? days.arg(end.getFullYear()) : days
    }
}
