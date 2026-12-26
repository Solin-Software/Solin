pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: group
    required property SettingsCategory.Group section
    required property string categoryName
    required property bool selected
    required property SearchQuery filter
    signal reveal(Item item)
    readonly property list<bool> matches: section.entries.map(entry => !filter.active
        || filter.matches([categoryName, section.title, entry.title, entry.description, entry.keywords].join(" ")))
    readonly property int firstMatch: matches.indexOf(true)
    readonly property bool shown: filter.active ? firstMatch >= 0 : selected

    Layout.fillWidth: true
    visible: shown
    spacing: 10

    Label {
        Layout.fillWidth: true
        text: group.filter.active ? group.categoryName + "  /  " + group.section.title : group.section.title
        font: Typography.groupTitle
        color: Theme.text
        elide: Text.ElideRight
        Accessible.role: Accessible.Heading
    }

    Rectangle {
        Layout.fillWidth: true
        implicitHeight: fields.implicitHeight
        color: group.section.standalone ? "transparent" : Theme.card
        border.color: group.section.standalone ? "transparent" : Theme.line
        radius: Theme.radius

        ColumnLayout {
            id: fields
            width: parent.width
            spacing: 0
            Repeater {
                model: group.section.entries
                delegate: FocusScope {
                    id: row
                    required property Setting modelData
                    required property int index
                    visible: group.matches[index]
                    onActiveFocusChanged: if (activeFocus) group.reveal(row)
                    Layout.fillWidth: true
                    implicitHeight: group.section.standalone ? line.implicitHeight : Math.max(66, line.implicitHeight + 24)

                    Rectangle {
                        visible: row.index !== group.firstMatch
                        width: parent.width
                        height: 1
                        color: Theme.line
                    }
                    RowLayout {
                        id: line
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.margins: group.section.standalone ? 0 : 20
                        spacing: 18
                        ColumnLayout {
                            visible: !group.section.standalone
                            Layout.fillWidth: true
                            spacing: 4
                            Label {
                                Layout.fillWidth: true
                                text: row.modelData.title
                                color: Theme.text
                                font: Typography.row
                                wrapMode: Text.WordWrap
                            }
                            Label {
                                Layout.fillWidth: true
                                visible: text.length > 0
                                text: row.modelData.description
                                textFormat: Text.PlainText
                                color: Theme.muted
                                font: Typography.secondary
                                wrapMode: Text.Wrap
                            }
                        }
                        Loader {
                            Layout.fillWidth: group.section.standalone
                            active: row.visible || item !== null
                            sourceComponent: row.modelData.editor
                        }
                    }
                }
            }
        }
    }
}
