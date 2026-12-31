pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

SceneEditDialog {
    id: dialog
    objectName: "windowCaptureDialog"
    readonly property var discovery: editor.windows
    readonly property bool windows: discovery?.platform === "windows"
    property bool adding
    property string target
    property string captureMethod: "auto"
    readonly property bool duplicate: visible && adding && sourceNameUsed(nameField.text.trim())
    readonly property var choices: visible && !discovery.busy && !discovery.failed ? discovery.choices : []
    readonly property var selected: target ? choices.find(item => item.target === target) : null
    title: qsTr("Window capture")
    acceptText: adding ? qsTranslate("SceneSourceDialog", "Add") : qsTranslate("EditDialog", "Save")
    preferredWidth: 500
    height: Math.min(implicitHeight, parent.height - 2 * Theme.pageInset)
    valid: !!selected && method.currentIndex >= 0
           && (adding ? !!nameField.text.trim() && !duplicate : !editor.layer.locked)

    function configure(add: bool) {
        if (visible || !discovery?.platform || !editor.ready || editor.busy || !editor.sceneId)
            return
        if (!add && (editor.layer.kind !== "window" || editor.layer.locked))
            return
        adding = add
        const saved = add ? null : editor.layer.window
        const local = saved?.platform === discovery.platform
        target = local ? saved.target : ""
        priority.currentValue = local && windows ? saved.priority : "title"
        captureMethod = local && windows ? saved.method : "auto"
        clientArea.checked = local && windows ? saved.clientArea : true
        cursor.checked = saved?.cursor ?? false
        // Keep private window titles out of the source list by default.
        nameField.text = add ? suggestSourceName(title) : ""
        pane.resetPosition()
        discovery.refresh()
        open()
    }

    // While discovery runs, let Tab move on without stealing focus back on completion.
    onOpened: {
        const action = requestAccess.visible ? requestAccess : picker.enabled ? picker : refresh
        const initial = discovery.busy ? pane : action
        initial.forceActiveFocus(Qt.TabFocusReason)
    }
    onClosed: {
        target = ""
        discovery.clear()
    }
    onAccepted: {
        if (!canSave)
            return
        const settings = {
            platform: discovery.platform, target: selected.target, label: selected.label,
            priority: priority.currentValue, method: method.currentValue,
            cursor: cursor.checked, clientArea: clientArea.checked
        }
        if (adding)
            editor.execute("addLayer", {kind: "window", name: nameField.text.trim(), window: settings})
        else
            editor.execute("updateLayer", {id: layerId, window: settings})
    }

    component Caption: Label {
        Layout.fillWidth: true
        font: Typography.strong
        color: Theme.text
        wrapMode: Text.Wrap
    }

    component WindowLabel: Label {
        textFormat: Text.PlainText
        elide: Text.ElideMiddle
        verticalAlignment: Text.AlignVCenter
    }

    contentItem: FormScrollPane {
        id: pane
        form: fields

        ColumnLayout {
            id: fields
            spacing: 8

            Caption {
                id: windowLabel
                text: dialog.discovery.screenPermissionRequired
                    ? qsTr("Screen Recording permission required") : qsTr("Choose a window")
            }
            Label {
                id: permissionHint
                Layout.fillWidth: true
                visible: dialog.discovery.screenPermissionRequired
                text: qsTr("Allow Solin to record your screen in System Settings > Privacy & Security. Then refresh the window list. If needed, restart Solin.")
                wrapMode: Text.Wrap
                Accessible.role: Accessible.AlertMessage
                onVisibleChanged: if (visible) Accessible.announce(text)
            }
            RowLayout {
                Layout.fillWidth: true
                EditDialog.ActionButton {
                    id: requestAccess
                    objectName: "requestScreenAccess"
                    Layout.fillWidth: true
                    visible: dialog.discovery.screenPermissionRequired
                    text: qsTr("Request access")
                    Accessible.name: text
                    Accessible.description: permissionHint.text
                    onVisibleChanged: if (visible && pane.activeFocus) forceActiveFocus(Qt.TabFocusReason)
                    onClicked: {
                        dialog.discovery.requestScreenAccess()
                        if (dialog.discovery.busy)
                            pane.forceActiveFocus(Qt.TabFocusReason)
                    }
                }
                ComboBox {
                    id: picker
                    objectName: "windowPicker"
                    visible: !dialog.discovery.screenPermissionRequired
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Accessible.name: windowLabel.text
                    Accessible.description: displayText
                    model: dialog.choices
                    textRole: "label"
                    valueRole: "target"
                    currentValue: dialog.target
                    enabled: count > 0
                    onEnabledChanged: if (enabled && pane.activeFocus) forceActiveFocus(Qt.TabFocusReason)
                    wheelEnabled: false
                    displayText: dialog.discovery.busy ? qsTr("Looking for windows…")
                        : dialog.discovery.failed ? qsTr("Could not load windows")
                        : dialog.selected ? dialog.selected.label
                        : !dialog.adding && dialog.editor.layer.window?.label ? dialog.editor.layer.window.label
                        : !count ? qsTr("No windows found") : windowLabel.text
                    onActivated: index => dialog.target = valueAt(index)
                    contentItem: WindowLabel {
                        text: picker.displayText
                        color: picker.palette.buttonText
                    }
                    delegate: ItemDelegate {
                        id: row
                        required property int index
                        required property var modelData
                        width: ListView.view.width
                        highlighted: picker.highlightedIndex === index
                        Accessible.name: modelData.label
                        contentItem: WindowLabel { text: row.modelData.label }
                    }
                }
                EditDialog.ActionButton {
                    id: refresh
                    objectName: "refreshWindows"
                    text: qsTranslate("CameraDialog", "Refresh")
                    Accessible.name: text
                    Accessible.description: permissionHint.visible ? permissionHint.text
                        : picker.enabled ? "" : picker.displayText
                    enabled: !dialog.discovery.busy
                    onEnabledChanged: {
                        if (enabled && pane.activeFocus && !dialog.discovery.screenPermissionRequired
                                && !dialog.discovery.choices.length)
                            forceActiveFocus(Qt.TabFocusReason)
                    }
                    onClicked: {
                        if (dialog.discovery.screenPermissionRequired)
                            pane.forceActiveFocus(Qt.TabFocusReason)
                        dialog.discovery.refresh()
                    }
                }
            }
            Label {
                Layout.fillWidth: true
                visible: !dialog.discovery.busy && !dialog.discovery.failed && !dialog.selected
                         && (!dialog.adding || !!dialog.target)
                text: qsTr("Window unavailable. Choose another window.")
                Accessible.role: Accessible.AlertMessage
                wrapMode: Text.Wrap
            }
            Caption {
                id: nameLabel
                visible: dialog.adding
                text: qsTranslate("CameraDialog", "Name in this scene")
            }
            AppTextField {
                id: nameField
                objectName: "windowSourceName"
                visible: dialog.adding
                Layout.fillWidth: true
                Accessible.name: nameLabel.text
                maximumLength: 120
                onAccepted: if (dialog.canSave) dialog.accept()
            }
            Label {
                visible: dialog.duplicate
                Layout.fillWidth: true
                text: qsTranslate("SceneSourceDialog", "This name is already in use.")
                wrapMode: Text.Wrap
                Accessible.role: Accessible.AlertMessage
            }
            ColumnLayout {
                Layout.fillWidth: true
                visible: dialog.windows
                spacing: 8
                Caption { id: priorityLabel; text: qsTr("Match priority") }
                ComboBox {
                    id: priority
                    objectName: "windowPriority"
                    Layout.fillWidth: true
                    Accessible.name: priorityLabel.text
                    Accessible.description: risk.visible ? risk.text : ""
                    textRole: "label"
                    valueRole: "value"
                    model: [
                        {value: "title", label: qsTr("Exact title only")},
                        {value: "class", label: qsTr("Same window class")},
                        {value: "exe", label: qsTr("Same application")}
                    ]
                }
                Item {
                    Layout.fillWidth: true
                    implicitHeight: risk.implicitHeight
                    Label {
                        id: risk
                        objectName: "windowMatchWarning"
                        width: parent.width
                        visible: priority.currentValue !== "title"
                        text: qsTr("If the title changes, another window may be captured.")
                        font: Typography.secondaryStrong
                        Accessible.role: Accessible.AlertMessage
                        wrapMode: Text.Wrap
                    }
                }
                Caption { id: methodLabel; text: qsTr("Capture method") }
                ComboBox {
                    id: method
                    objectName: "windowMethod"
                    Layout.fillWidth: true
                    Accessible.name: methodLabel.text
                    textRole: "label"
                    valueRole: "value"
                    currentValue: dialog.captureMethod
                    onActivated: index => dialog.captureMethod = valueAt(index)
                    readonly property var methods: [
                        {value: "auto", label: qsTranslate("CaptureModePicker", "Automatic")},
                        {value: "bitblt", label: qsTr("BitBlt")},
                        {value: "wgc", label: qsTr("Windows Graphics Capture")}
                    ]
                    model: dialog.discovery.wgcAvailable ? methods : methods.slice(0, 2)
                }
            }
            CheckBox {
                id: cursor
                objectName: "windowCursor"
                text: qsTr("Capture cursor")
            }
            CheckBox {
                id: clientArea
                objectName: "windowClientArea"
                visible: dialog.windows
                enabled: dialog.discovery.wgcAvailable && method.currentValue !== "bitblt"
                text: qsTr("Client area only")
            }
        }
    }
}
