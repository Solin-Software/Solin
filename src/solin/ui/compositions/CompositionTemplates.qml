pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: root
    required property var editor
    signal create()
    signal importFile()
    signal deleteRequested(string key, string name)
    enabled: !editor.busy
    spacing: 6

    RowLayout {
        Layout.fillWidth: true
        Layout.leftMargin: 8
        Layout.rightMargin: 8
        Button {
            Layout.fillWidth: true
            text: qsTr("New composition")
            onClicked: root.create()
        }
        IconButton {
            text: qsTr("Import template…")
            glyph: "open"
            onClicked: root.importFile()
        }
    }

    AppListView {
        id: list
        objectName: "compositionTemplates"
        Layout.fillWidth: true
        Layout.leftMargin: 8
        Layout.fillHeight: true
        Layout.minimumHeight: 0
        spacing: 8
        framedDelegates: true
        activeFocusOnTab: count > 0
        keyNavigationEnabled: true
        model: root.editor.templates
        currentIndex: root.editor.templates.findIndex(row => row.id === root.editor.active)
        Accessible.name: qsTr("Templates")
        Keys.onReturnPressed: (currentItem as ItemDelegate)?.click()
        Keys.onEnterPressed: (currentItem as ItemDelegate)?.click()
        Keys.onSpacePressed: (currentItem as ItemDelegate)?.click()
        Keys.onDeletePressed: {
            const row = root.editor.templates[currentIndex]
            if (row?.personal)
                root.deleteRequested(row.id, row.name)
        }
        delegate: ItemDelegate {
            id: entry
            required property int index
            required property var modelData
            readonly property var preview: root.editor.thumbnail(modelData.id)
            width: list.availableWidth
            height: Math.round(width * 9 / 16) + 38
            padding: 4
            activeFocusOnTab: false
            text: modelData.name
            readonly property bool selected: modelData.id === root.editor.active
            Accessible.selected: selected
            onClicked: root.editor.choose(modelData.id)
            background: Rectangle {
                radius: 6
                color: entry.selected ? Theme.tint : entry.hovered ? Theme.hover : "transparent"
                border.color: entry.selected || (entry.ListView.isCurrentItem && list.activeFocus)
                              ? Theme.accent : Theme.line
                border.width: entry.ListView.isCurrentItem && list.activeFocus ? 2 : 1
            }
            contentItem: ColumnLayout {
                spacing: 2
                Item {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    CompositionArt {
                        anchors.centerIn: parent
                        width: Math.min(parent.width, parent.height * (entry.preview.width || 16) / (entry.preview.height || 9))
                        height: width * (entry.preview.height || 9) / (entry.preview.width || 16)
                        preview: true
                        designWidth: entry.preview.width || 1920
                        designHeight: entry.preview.height || 1080
                        layers: entry.preview.layers ?? []
                        baseColor: entry.preview.color ?? "#000000"
                    }
                }
                Label {
                    Layout.fillWidth: true
                    Layout.leftMargin: 6
                    Layout.rightMargin: 6
                    Layout.preferredHeight: 28
                    verticalAlignment: Text.AlignVCenter
                    text: entry.text
                    textFormat: Text.PlainText
                    color: Theme.text
                    font: Typography.secondaryStrong
                    elide: Text.ElideRight
                }
            }
        }
    }
    Button {
        Layout.fillWidth: true
        Layout.leftMargin: 8
        Layout.rightMargin: 8
        visible: root.editor.personal
        text: qsTr("Delete template…")
        onClicked: root.deleteRequested(root.editor.active, root.editor.name)
    }
}
