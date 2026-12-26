pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: panel
    required property var store
    required property bool incoming
    required property AutomationLabels strings
    required property SearchQuery filter
    signal clearSearch()
    spacing: 12

    readonly property var options: incoming ? strings.actions(store.actions, store.scenes)
                                            : strings.events(store.events)
    readonly property var rows: {
        const groups = new Map(options.map(option => [option.code, {option, rows: []}]))
        for (const row of incoming ? store.bindings : store.rules) {
            const key = incoming ? row.action : row.event
            if (!groups.has(key)) {
                // A saved rule can refer to an event unavailable on this platform.
                const option = incoming ? {label: qsTr("Unavailable scene")} : strings.events([key])[0]
                groups.set(key, {option, rows: []})
            }
            const {option, rows} = groups.get(key)
            const label = strings.label(row)
            if (!filter.active || filter.matches([option.group, option.label, label].join(" ")))
                rows.push({key, row, label, title: option.label, first: !rows.length})
        }
        const result = []
        for (const group of groups.values())
            result.push(...group.rows)
        return result
    }

    AutomationDialog {
        id: editor
        store: panel.store
        incoming: panel.incoming
        strings: panel.strings
        options: panel.options
        onSaved: key => {
            if (panel.filter.active && !panel.rows.some(item => item.row.id === key))
                panel.clearSearch()
            const index = panel.rows.findIndex(item => item.row.id === key)
            if (index >= 0) {
                list.currentIndex = index
                list.positionViewAtIndex(index, ListView.Contain)
            }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        Layout.rightMargin: ScrollPolicy.gutter
        spacing: 16
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 4
            Label {
                Layout.fillWidth: true
                id: masterLabel
                text: panel.incoming
                    ? (panel.store.windows ? qsTr("Listen for shortcuts in the background") : qsTr("Control Solin"))
                    : qsTr("Send commands automatically")
                wrapMode: Text.WordWrap
                font: Typography.bodyStrong
                color: Theme.text
            }
            Label {
                Layout.fillWidth: true
                text: panel.incoming
                    ? (panel.store.windows ? qsTr("Control Solin with the keyboard even when another app is active.")
                                           : qsTr("Keyboard shortcuts work while Solin is active."))
                    : qsTr("An event can send several shortcuts or switch USB relays.")
                color: Theme.muted
                wrapMode: Text.WordWrap
            }
        }
        Switch {
            id: master
            visible: !panel.incoming || panel.store.windows
            Accessible.name: masterLabel.text
            checked: panel.incoming ? panel.store.background : panel.store.enabled
            onToggled: {
                if (panel.incoming)
                    panel.store.setBackground(checked)
                else
                    panel.store.setEnabled(checked)
            }
        }
    }
    RowLayout {
        Layout.fillWidth: true
        Layout.rightMargin: ScrollPolicy.gutter
        Label {
            Layout.fillWidth: true
            visible: panel.incoming && panel.store.windows
            text: qsTr("Assign keyboard shortcuts or controller buttons to actions.")
            wrapMode: Text.WordWrap
            color: Theme.muted
        }
        Item { Layout.fillWidth: true; visible: !panel.incoming || !panel.store.windows }
        Button {
            objectName: panel.incoming ? "addBinding" : "addRule"
            text: panel.incoming ? qsTr("Add shortcut") : qsTr("Add action")
            highlighted: true
            icon.source: Theme.icon("add")
            icon.width: 16
            icon.height: 16
            onClicked: editor.edit(null)
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
        }
    }

    AppListView {
        id: list
        Layout.fillWidth: true
        Layout.fillHeight: true
        model: panel.rows.length
        keyNavigationEnabled: true
        activeFocusOnTab: count > 0
        spacing: 6
        framedDelegates: true
        bottomMargin: Theme.pageSpacing
        Column {
            anchors.centerIn: parent
            visible: list.count === 0
            width: list.availableWidth
            spacing: 8
            Label {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                font: Typography.bodyLargeStrong
                color: Theme.text
                text: panel.filter.active ? qsTr("No matches")
                     : panel.incoming ? qsTr("No shortcuts yet") : qsTr("No actions yet")
            }
            Label {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                color: Theme.muted
                wrapMode: Text.WordWrap
                text: panel.filter.active ? qsTr("Try another search.")
                    : panel.incoming ? qsTr("Try a shortcut to play or pause a video.")
                                     : qsTr("Choose what happens when a video starts or ends.")
            }
        }
        delegate: FocusScope {
            id: item
            required property int index
            readonly property var entry: panel.rows[index]
            readonly property var row: entry?.row
            readonly property string issue: panel.strings.issue(row?.status ?? "")
            width: list.availableWidth
            height: line.y + line.height

            RowLayout {
                id: heading
                visible: item.entry?.first ?? false
                width: parent.width
                y: item.index > 0 ? 10 : 0
                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    font: Typography.leadStrong
                    text: item.entry?.title ?? ""
                    elide: Text.ElideRight
                    Accessible.role: Accessible.Heading
                    color: Theme.text
                }
                IconButton {
                    id: add
                    visible: panel.options.some(option => option.code === item.entry?.key)
                    glyph: "add"
                    text: qsTr("Add to %1").arg(item.entry?.title ?? "")
                    focusPolicy: Qt.NoFocus
                    KeyNavigation.left: toggle
                    onClicked: editor.edit(null, item.entry.key)
                    Keys.onReturnPressed: click()
                    Keys.onEnterPressed: click()
                }
            }
            ItemDelegate {
                id: line
                y: heading.visible ? heading.y + heading.height + 6 : 0
                width: parent.width
                height: Math.max(56, contentItem.implicitHeight + 16)
                focus: true
                focusPolicy: Qt.NoFocus
                Accessible.name: qsTr("Edit %1 for %2").arg(item.entry?.label ?? "").arg(item.entry?.title ?? "")
                Accessible.description: item.issue
                KeyNavigation.right: toggle
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
                onClicked: {
                    list.currentIndex = item.index
                    editor.edit(item.row)
                }
                background: HoverSurface {
                    radius: Theme.radius
                    hovered: line.hovered
                    highlighted: line.down
                    baseColor: Theme.card
                    border.color: line.activeFocus ? Theme.accent : Theme.line
                }
                contentItem: RowLayout {
                    spacing: 14
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: 6
                        Label {
                            Layout.fillWidth: true
                            text: item.entry?.label ?? ""
                            font: Typography.rowStrong
                            color: toggle.checked ? Theme.text : Theme.muted
                            elide: Text.ElideRight
                        }
                        Label {
                            Layout.fillWidth: true
                            visible: !!text
                            text: item.issue
                            color: Theme.muted
                            wrapMode: Text.WordWrap
                        }
                    }
                    Label { text: qsTr("Edit"); color: Theme.accent; font: Typography.strong }
                    Rectangle { implicitHeight: 22; implicitWidth: 1; color: Theme.line }
                    Switch {
                        id: toggle
                        checked: !!item.row?.enabled
                        focusPolicy: Qt.NoFocus
                        Accessible.name: item.entry?.label ?? ""
                        KeyNavigation.right: heading.visible && add.visible ? add : null
                        onToggled: {
                            if (!panel.store.setRowEnabled(panel.incoming, item.row.id, checked)) {
                                checked = Qt.binding(() => !!item.row?.enabled)
                                editor.edit(item.row, "", true)
                            }
                        }
                    }
                }
            }
        }
    }
}
