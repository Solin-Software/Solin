pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

CustomDialog {
    id: dialog
    objectName: "customEntry"
    property var schedule: null
    property var entry: ({})
    property bool section
    property bool moving
    readonly property bool adding: !entry.key
    readonly property bool choosing: local && !section && (adding || moving)

    function show(row: var, group: bool, move: bool) {
        prepare(row, group, move)
        open()
    }
    function prepare(row: var, group: bool, move: bool) {
        if (local) problem = ""
        entry = row
        section = group
        moving = move
        heading.text = row.title ?? ""
        duration.text = row.seconds ? Duration.format(row.seconds) : "5:00"
        appearance.icon = row.icon || "default"
        appearance.hue = row.color || ""
        if (!local) return
        destination.options = editor.rows.sections()
        destination.currentIndex = Math.max(0, destination.indexOfValue(row.parentKey || ""))
        positions()
    }
    function positions() {
        if (!moving)
            return
        position.options = editor.rows.choices(section ? "" : destination.currentValue || "", entry.key)
        position.currentIndex = 0
    }
    local: !schedule
    preferredWidth: section && !moving ? 490 : 440
    title: moving ? qsTr("Move “%1”").arg(entry.title)
        : section ? (adding ? qsTr("Add section") : qsTr("Edit section"))
                  : (adding ? qsTr("Add part") : qsTr("Edit part"))
    acceptText: moving ? qsTr("Move") : adding ? qsTr("Add") : qsTr("Save")
    canSave: !editor.running && !editor.needsReload && problem !== "schedule_stale"
             && (moving || (editor.validTitle(heading.text) && (section ? appearance.valid : duration.valid)))
    onOpened: {
        if (!moving) {
            heading.forceActiveFocus(Qt.TabFocusReason)
            heading.selectAll()
        } else {
            (section ? position : destination).forceActiveFocus(Qt.TabFocusReason)
        }
    }
    onSubmitted: {
        const key = entry.key || ""
        const parentKey = choosing ? destination.currentValue || "" : entry.parentKey || ""
        if (!local) {
            if (section)
                editor.updateSection(schedule.key, schedule.revision, key, heading.text, appearance.icon, appearance.hue)
            else
                editor.addSectionPart(schedule.key, schedule.revision, parentKey, heading.text, duration.text)
            return
        }
        const ok = moving ? editor.rows.move(key, parentKey, position.currentValue || "")
            : section ? editor.putSection(key, heading.text, appearance.icon, appearance.hue)
                      : editor.putPart(key, heading.text, duration.text, parentKey)
        if (ok)
            close()
        else
            problem = "invalid"
    }

    component Picker: ComboBox {
        required property string fallback
        property var options: []
        Layout.fillWidth: true
        textRole: "title"
        valueRole: "key"
        model: [{ key: "", title: fallback }].concat(options.map((item, i) =>
            ({ key: item.key, title: (i + 1) + ". " + item.title })))
    }

    FormScrollPane {
        anchors.fill: parent
        form: fields
        ColumnLayout {
            id: fields
            spacing: 8
            Label {
                id: nameLabel
                visible: !dialog.moving
                text: dialog.section ? qsTr("Section name") : qsTr("Part name")
            }
            AppTextField {
                id: heading
                objectName: "customEntryName"
                visible: !dialog.moving
                Layout.fillWidth: true
                maximumLength: dialog.editor.titleLimit
                Accessible.name: nameLabel.text
                onAccepted: if (dialog.canSave) dialog.submitted()
            }
            CustomDuration {
                id: duration
                visible: !dialog.section && !dialog.moving
                enabled: !dialog.entry.locked
                editor: dialog.editor
                onAccepted: if (dialog.canSave) dialog.submitted()
            }
            Label {
                Layout.fillWidth: true
                visible: !!dialog.entry.locked && !dialog.moving
                wrapMode: Text.Wrap
                color: Theme.muted
                text: qsTr("Reset this part in the timer to change its duration.")
            }
            CustomAppearance {
                id: appearance
                Layout.fillWidth: true
                Layout.topMargin: 8
                visible: dialog.section && !dialog.moving
                editor: dialog.editor
            }
            Label {
                id: sectionLabel
                visible: dialog.choosing
                text: qsTr("Section")
            }
            Picker {
                id: destination
                visible: dialog.choosing
                fallback: qsTr("No section")
                Accessible.name: sectionLabel.text
                onActivated: dialog.positions()
            }
            Label {
                id: positionLabel
                visible: dialog.moving
                text: qsTr("Insert before")
            }
            Picker {
                id: position
                visible: dialog.moving
                fallback: qsTr("At the end")
                Accessible.name: positionLabel.text
            }
        }
    }
}
