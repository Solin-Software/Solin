pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

EditDialog {
    id: dialog
    required property var lookup
    property var schedule: null
    property string suggestion
    readonly property bool loading: lookup.status === "loading"
    signal submitted(var value, string suggestion)

    canSave: !loading && midweek.valid && weekend.valid && !!(midweek.value || weekend.value)
    preferredWidth: 536
    title: qsTr("Meeting schedule")

    function loadTimes(value: var) {
        midweek.load(value.midweek)
        weekend.load(value.weekend)
    }

    onAboutToShow: {
        lookup.reset()
        suggestion = ""
        search.text = ""
        loadTimes(MeetingPreferences.validSchedule(schedule) ? schedule
            : { midweek: { day: 3, time: "19:30" }, weekend: { day: 0, time: "09:00" } })
    }
    onOpened: search.forceActiveFocus(Qt.TabFocusReason)
    onAboutToHide: lookup.reset()
    onAccepted: {
        if (!canSave) return
        const times = {}
        if (midweek.value) times.midweek = midweek.value
        if (weekend.value) times.weekend = weekend.value
        submitted(times, suggestion)
    }
    Connections {
        target: dialog.lookup
        enabled: dialog.visible
        function onResolved(name: string, times: var) {
            dialog.suggestion = name
            dialog.loadTimes(times)
        }
    }

    contentItem: ColumnLayout {
        spacing: 6
        Label {
            text: qsTr("Find a congregation on jw.org (optional)")
            font: Typography.strong
        }
        AppSearchField {
            id: search
            Layout.fillWidth: true
            placeholderText: qsTr("Search by congregation name")
            Accessible.name: placeholderText
            Accessible.description: status.text
            live: true
            textRole: "formattedName"
            popup.enter: null
            popup.height: Math.min(220, popup.contentItem.implicitHeight + popup.topPadding + popup.bottomPadding)
            onSearchButtonPressed: {
                if (suggestionCount) popup.open()
                else if (!dialog.loading) dialog.lookup.search(text)
            }
            // Remote suggestions arrive after the edit that triggered the search.
            onSuggestionCountChanged: {
                if (!suggestionCount) popup.close()
                else if (activeFocus) popup.open()
            }
            Keys.onEscapePressed: {
                if (popup.visible) popup.close()
                else dialog.reject()
            }
            suggestionModel: dialog.lookup.suggestions
            onTextEdited: {
                dialog.suggestion = ""
                dialog.lookup.search(text)
            }
            onTextChanged: if (!text) {
                dialog.suggestion = ""
                dialog.lookup.reset()
            }
            onActivated: index => dialog.lookup.select(index)
            delegate: ItemDelegate {
                id: result
                required property int index
                required property var modelData
                width: ListView.view.width
                highlighted: search.highlightedIndex === index
                text: modelData.formattedName
                contentItem: Label {
                    text: result.text
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                }
            }
        }
        Label {
            id: status
            Layout.fillWidth: true
            color: Theme.muted
            font: Typography.secondary
            text: {
                switch (dialog.lookup.status) {
                case "searching": return qsTr("Searching…")
                case "empty": return qsTr("No results. Try a different name.")
                case "loading": return qsTr("Loading meeting times…")
                case "ready": return qsTr("Meeting times filled in. Review them before saving.")
                case "incomplete": return qsTr("Only one meeting time was published. Check both days.")
                case "rateLimited": return qsTr("Too many searches. Try again in a moment.")
                case "unavailable": return qsTr("Search unavailable. You can still set the times below.")
                case "missing": return qsTr("No published times found. The times below are unchanged.")
                default: return qsTr("Type at least 4 characters to fill in the times, or set them below.")
                }
            }
            wrapMode: Text.WordWrap
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.topMargin: 12
            Layout.bottomMargin: 12
            implicitHeight: 1
            color: dialog.palette.mid
        }
        MeetingTime {
            id: midweek
            enabled: !dialog.loading
            Layout.fillWidth: true
            title: qsTr("Midweek")
        }
        MeetingTime {
            id: weekend
            enabled: !dialog.loading
            Layout.fillWidth: true
            title: qsTr("Weekend")
        }
    }
}
