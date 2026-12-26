import QtQuick
import QtQuick.Controls

Button {
    id: picker
    required property var schedule
    required property QtObject lookup
    signal submitted(var value, string suggestion)
    readonly property bool configured: MeetingPreferences.validSchedule(schedule)

    text: configured ? qsTr("Change") : qsTr("Choose")
    Accessible.name: configured ? qsTr("Change meeting times")
                                : qsTr("Choose meeting times")
    Accessible.description: MeetingPreferences.summary(schedule)
    onClicked: dialog.open()
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()

    MeetingDialog {
        id: dialog
        lookup: picker.lookup
        schedule: picker.schedule
        onSubmitted: (value, suggestion) => picker.submitted(value, suggestion)
    }
}
