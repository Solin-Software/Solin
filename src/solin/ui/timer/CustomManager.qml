pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

RowLayout {
    id: manager
    required property var timer
    readonly property var active: timer.summary.schedule ?? ({})
    signal requested(string action, var schedule)
    signal edit()
    signal timing()
    spacing: 4

    SearchableComboBox {
        objectName: "customCatalog"
        Layout.fillWidth: true
        Layout.minimumWidth: 100
        model: manager.timer.catalog
        currentIndex: model.findIndex(item => item.code === manager.active.key)
        Accessible.name: qsTr("Custom schedules")
        onChosen: code => manager.timer.chooseSchedule(code)
    }
    Button {
        objectName: "newCustomSchedule"
        text: qsTr("New schedule")
        icon.source: Theme.icon("add")
        onClicked: manager.requested("create", null)
    }
    IconButton {
        ink: enabled ? Theme.text : palette.buttonText
        glyph: "edit"
        text: qsTr("Edit schedule")
        onClicked: manager.edit()
    }
    IconButton {
        ink: enabled ? Theme.text : palette.buttonText
        glyph: "adjustments"
        text: qsTr("Timing and pacing")
        onClicked: manager.timing()
    }
    IconButton {
        id: more
        ink: enabled ? Theme.text : palette.buttonText
        glyph: "more"
        text: qsTr("Schedule actions")
        onClicked: actions.popup(more, 0, height)
    }
    AppMenu {
        id: actions
        MenuItem { text: qsTr("Rename"); onTriggered: manager.requested("rename", manager.active) }
        MenuItem { text: qsTr("Duplicate"); onTriggered: manager.requested("duplicate", manager.active) }
        MenuSeparator {}
        MenuItem { text: qsTr("Delete"); onTriggered: manager.requested("delete", manager.active) }
    }
    onActiveChanged: if (actions.visible) actions.close()
}
