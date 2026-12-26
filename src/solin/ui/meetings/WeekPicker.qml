pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

WeekNavigation {
    id: picker
    required property var mondays
    required property int selected
    required property int current
    signal picked(int index)
    required property bool compact
    readonly property list<string> labels: mondays.map(monday => MeetingDates.weekRange(monday, true))
    currentWeek: selected === current
    canGoBack: selected > 0
    canGoForward: selected < labels.length - 1
    onPrevious: picked(selected - 1)
    onNext: picked(selected + 1)
    onReturnToCurrent: picked(current)
    dateWidth: compact ? 228 : 256

    dateControl: ComboBox {
        id: dates
        Accessible.name: qsTr("Meeting week")
        // Keep stable indices when a new locale or Monday changes all the labels.
        model: picker.labels.length
        displayText: picker.labels[picker.selected] ?? ""
        currentIndex: picker.selected
        wheelEnabled: false
        onActivated: index => picker.picked(index)
        Keys.enabled: !popup.visible
        Keys.onDownPressed: popup.open()
        Keys.onUpPressed: popup.open()
        // ComboBox commits an open popup on Enter release.
        Keys.onReleased: event => {
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                event.accepted = true
                popup.open()
            }
        }
        InteractionWindow.PopupGuard { popup: dates.popup }
        delegate: ItemDelegate {
            id: option
            required property int index
            width: ListView.view.width
            text: picker.labels[index]
            highlighted: dates.highlightedIndex === index
            font: index === dates.currentIndex ? Typography.bodyStrong : Typography.body
            Accessible.selected: index === dates.currentIndex
            Accessible.description: index === picker.current ? picker.currentWeekLabel : ""
            rightPadding: 22
            Rectangle {
                visible: option.index === picker.current
                anchors.verticalCenter: parent.verticalCenter
                anchors.right: parent.right
                anchors.rightMargin: 9
                width: 6
                height: width
                radius: width / 2
                color: Theme.accent
            }
        }
    }
}
