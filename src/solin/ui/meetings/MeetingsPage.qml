pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import "../design"
import "../design/TimeOfDay.js" as Time
import "../shell"

AppPage {
    id: page
    required property var weeks
    required property var schedule
    required property var meetings
    readonly property date monday: weeks.mondays[weeks.selectedIndex]
    readonly property var entries: meetings.cards
    onEntriesChanged: {
        if (memorial.activeFocus && !entries.some(item => item.kind === "memorial")) {
            const next = [midweek, weekend].find(card => card.visible && card.enabled)
            next?.forceActiveFocus(Qt.TabFocusReason)
        }
    }
    maximumContentWidth: Theme.formMaxWidth
    trailingGutter: ScrollPolicy.gutter

    onResetRequested: {
        weeks.select(weeks.currentIndex)
        viewport.resetPosition()
    }

    function meetingTime(meeting: var): string {
        if (!meeting) return ""
        const calendar = MeetingDates.calendar
        const clock = Time.display(meeting.time, calendar, Time.usesPeriod(calendar))
        return MeetingDates.dayLabel(MeetingDates.meetingDay(monday, meeting)) + "  ·  " + clock
    }

    // Re-anchor after suspend or a local clock change, even if no timer fired.
    Connections {
        target: page.Window.window
        function onActiveChanged() {
            if (page.Window.active) page.weeks.refresh()
        }
    }

    headerControls: WeekPicker {
        mondays: page.weeks.mondays
        selected: page.weeks.selectedIndex
        current: page.weeks.currentIndex
        onPicked: index => page.weeks.select(index)
        compact: page.width < 820
    }

    ButtonNavigation {
        id: navigation
        buttons: [midweek, weekend, memorial]
        columns: 2
    }

    // Bind by identity so progress updates never replace buttons or lose keyboard focus.
    component Publication: MeetingCard {
        id: publication
        required property string kind
        entry: page.entries.find(item => item.kind === kind)
        visible: !!entry
        Layout.fillWidth: true
        Layout.fillHeight: true
        title: entry?.title || MeetingDates.publicationFor(kind)
        focusPolicy: navigation.tabStop === publication ? Qt.TabFocus : Qt.NoFocus
        onVisualFocusChanged: if (visualFocus) viewport.positionViewAtChild(publication, Flickable.Contain)
        onActionFocused: button => viewport.positionViewAtChild(button, Flickable.Contain)
        Keys.onPressed: event => {
            // The last row spans both columns.
            if (event.modifiers & ~Qt.KeypadModifier) return
            if (event.key === Qt.Key_Down && publication === weekend && memorial.visible && memorial.enabled) {
                memorial.forceActiveFocus(Qt.TabFocusReason)
                event.accepted = true
            } else if (event.key === Qt.Key_Up && publication === memorial && !midweek.enabled && weekend.enabled) {
                weekend.forceActiveFocus(Qt.BacktabFocusReason)
                event.accepted = true
            } else {
                navigation.handle(event)
            }
        }
        onClicked: page.meetings.activate(kind)
        onUpdateRequested: page.meetings.update(kind)
        onRepairRequested: page.meetings.repair(kind)
    }

    ScrollPane {
        id: viewport
        anchors.fill: parent
        contentHeight: cards.implicitHeight + 2 * Theme.pageSpacing

        GridLayout {
            id: cards
            transform: IndexSlide {
                currentIndex: page.weeks.selectedIndex
                viewVisible: cards.visible
            }
            y: Theme.pageSpacing
            x: page.viewportLeftInset
            width: viewport.availableWidth - page.viewportLeftInset - page.viewportRightInset
            columns: 2
            columnSpacing: 16
            rowSpacing: 16
            uniformCellWidths: true

            Publication {
                id: midweek
                kind: "mwb"
                category: qsTr("Midweek meeting")
                artwork: "artwork/evening.svg"
                when: page.meetingTime(page.schedule.midweek)
            }
            Publication {
                id: weekend
                kind: "wt"
                category: qsTr("Weekend meeting")
                artwork: "artwork/morning.svg"
                when: page.meetingTime(page.schedule.weekend)
            }
            Publication {
                id: memorial
                kind: "memorial"
                Layout.columnSpan: 2
                horizontal: true
                category: qsTr("Special event")
                artwork: "artwork/memorial.svg"
                when: entry?.date ? MeetingDates.dayLabel(MeetingDates.civilDate(entry.date)) : ""
            }
        }
    }
}
