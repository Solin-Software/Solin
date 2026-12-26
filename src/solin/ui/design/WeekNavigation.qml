pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

RowLayout {
    id: navigation
    required property bool currentWeek
    required property Component dateControl
    required property int dateWidth
    property int minimumDateWidth: 174
    property bool canGoBack: true
    property bool canGoForward: true
    readonly property string currentWeekLabel: qsTr("Current week")
    signal previous()
    signal next()
    signal returnToCurrent()
    spacing: 2

    IconButton {
        objectName: "previousWeek"
        text: qsTr("Previous week")
        glyph: "chevron-left"
        enabled: navigation.canGoBack
        ink: enabled ? Theme.text : palette.buttonText
        onClicked: navigation.previous()
        Keys.onReturnPressed: click()
    }
    Loader {
        Layout.preferredWidth: navigation.dateWidth
        Layout.minimumWidth: navigation.minimumDateWidth
        Layout.fillWidth: true
        focus: true
        sourceComponent: navigation.dateControl
    }
    IconButton {
        objectName: "nextWeek"
        text: qsTr("Next week")
        glyph: "chevron-right"
        enabled: navigation.canGoForward
        ink: enabled ? Theme.text : palette.buttonText
        onClicked: navigation.next()
        Keys.onReturnPressed: click()
    }
    IconButton {
        objectName: "currentWeek"
        text: navigation.currentWeekLabel
        glyph: "calendar-today"
        enabled: !navigation.currentWeek
        ink: enabled ? Theme.text : palette.buttonText
        onClicked: navigation.returnToCurrent()
        Keys.onReturnPressed: click()
    }
}
