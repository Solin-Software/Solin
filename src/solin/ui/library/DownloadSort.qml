pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Button {
    id: button
    required property var offline
    readonly property string field: offline.sortOrder.replace("-", "")
    readonly property bool descending: offline.sortOrder.startsWith("-")
    objectName: "sortDownloads"
    icon.source: Theme.icon("sort")
    icon.width: 16
    icon.height: 16
    text: qsTr("Sort")
    Accessible.description: (field === "name" ? byName.text : field === "date" ? byDate.text : bySize.text)
                            + ", " + (descending ? desc.text : asc.text)
    onClicked: options.popup(button, 0, height)
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()
    ButtonGroup { id: fields }
    ButtonGroup { id: directions }
    AppMenu {
        id: options
        MenuItem {
            id: byName
            text: qsTr("Name")
            checkable: true
            ButtonGroup.group: fields
            checked: button.field === "name"
            onTriggered: if (button.field !== "name") button.offline.setSortOrder("name")
        }
        MenuItem {
            id: byDate
            objectName: "sortByDate"
            text: qsTr("Date modified")
            checkable: true
            ButtonGroup.group: fields
            checked: button.field === "date"
            onTriggered: if (button.field !== "date") button.offline.setSortOrder("-date")
        }
        MenuItem {
            id: bySize
            text: qsTr("Size")
            checkable: true
            ButtonGroup.group: fields
            checked: button.field === "size"
            onTriggered: if (button.field !== "size") button.offline.setSortOrder("-size")
        }
        MenuSeparator {}
        MenuItem {
            id: asc
            text: qsTr("Ascending")
            checkable: true
            ButtonGroup.group: directions
            checked: !button.descending
            onTriggered: button.offline.setSortOrder(button.field)
        }
        MenuItem {
            id: desc
            text: qsTr("Descending")
            checkable: true
            ButtonGroup.group: directions
            checked: button.descending
            onTriggered: button.offline.setSortOrder("-" + button.field)
        }
    }
}
