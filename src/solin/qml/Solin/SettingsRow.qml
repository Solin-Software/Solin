pragma Translator: "SettingsWidget"
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

FocusScope {
    id: root
    required property var spec
    required property var domain
    property var state: domain ? domain.state : ({})
    property bool narrow: width < 480
    property bool highlighted: false
    readonly property var value: state[spec.key]
    readonly property bool available: !spec.enabledWhen || !!state[spec.enabledWhen]
    readonly property bool secondaryAvailable: !spec.secondaryEnabledWhen || !!state[spec.secondaryEnabledWhen]
    readonly property string help: spec.descriptionKey ? String(state[spec.descriptionKey] || "") : spec.description
    readonly property bool fullWidthEditor: ["multiline", "screens", "shortcuts"].indexOf(spec.kind) >= 0
    signal choose(var row, var owner)
    implicitHeight: content.implicitHeight + 24
    visible: !spec.visibleWhen || !!state[spec.visibleWhen]
    objectName: "setting_" + spec.key
    Accessible.name: spec.label
    Accessible.description: help

    function focusControl() {
        forceActiveFocus(Qt.TabFocusReason)
        if (editor.item && editor.item.focusControl)
            editor.item.focusControl()
    }

    Rectangle {
        anchors.fill: parent
        color: root.highlighted ? appTheme.accentTint : "transparent"
        border.width: root.activeFocus ? 2 : 0
        border.color: appTheme.accent
    }

    GridLayout {
        id: content
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 12
        columns: (root.narrow && root.spec.kind !== "toggle") || root.fullWidthEditor ? 1 : 2
        columnSpacing: 24
        rowSpacing: 12

        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            spacing: 4
            Text {
                Layout.fillWidth: true
                text: root.spec.label
                visible: root.spec.kind !== "shortcuts"
                color: appTheme.textPrimary
                font.pixelSize: 15
                font.weight: Font.Medium
                wrapMode: Text.Wrap
            }
            Text {
                Layout.fillWidth: true
                visible: text.length > 0
                text: root.help
                color: appTheme.textMuted
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
        }

        Loader {
            id: editor
            Layout.fillWidth: root.narrow || root.fullWidthEditor
            Layout.preferredWidth: root.narrow || root.fullWidthEditor ? -1 : 252
            Layout.minimumWidth: root.narrow || root.fullWidthEditor ? 0 : 220
            Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
            sourceComponent: {
                switch (root.spec.kind) {
                case "toggle": return toggleComponent
                case "input": case "password": return fieldComponent
                case "multiline": return multilineComponent
                case "select": case "time": return selectComponent
                case "combo": return comboComponent  // a short list: inline, no searchable picker
                case "congregation": return congregationComponent
                case "folder": return folderComponent
                case "screens": return screensComponent
                case "shortcuts": return shortcutsComponent
                default: return actionComponent
                }
            }
        }
    }

    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.leftMargin: 12
        anchors.rightMargin: 12
        height: 1
        color: appTheme.border_
        opacity: 0.72
    }

    Component {
        id: toggleComponent
        Item {
            implicitWidth: 48
            implicitHeight: 44
            function focusControl() { toggle.forceActiveFocus() }
            Switch {
                id: toggle
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                enabled: root.available
                implicitWidth: 48
                implicitHeight: 44
                Accessible.name: root.spec.label
                Accessible.description: root.help
                AppPointerCursor {}
                onClicked: {
                    root.domain.setValue(root.spec.key, checked)
                    checked = !!root.domain.state[root.spec.key]
                }
                Binding {
                    target: toggle
                    property: "checked"
                    value: !!root.value
                }
                indicator: Rectangle {
                    x: toggle.width - width
                    y: (toggle.height - height) / 2
                    width: 46; height: 26; radius: 13
                    opacity: toggle.enabled ? 1 : 0.55
                    color: toggle.checked ? appTheme.accent : appTheme.secondaryControl
                    border.color: toggle.visualFocus ? appTheme.textPrimary : "transparent"
                    border.width: 2
                    Rectangle {
                        x: toggle.checked ? 23 : 3
                        y: 3; width: 20; height: 20; radius: 10
                        color: appTheme.white
                        Behavior on x { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
                    }
                }
            }
        }
    }

    Component {
        id: fieldComponent
        ColumnLayout {
            spacing: 4
            function focusControl() { field.forceActiveFocus() }

            AppTextField {
                id: field
                Layout.fillWidth: true
                enabled: root.available
                text: String(root.value === undefined ? "" : root.value)
                echoMode: root.spec.kind === "password" ? TextInput.Password : TextInput.Normal
                Accessible.name: root.spec.label
                Accessible.description: root.help
                inputMethodHints: root.spec.kind === "password" ? Qt.ImhSensitiveData | Qt.ImhNoPredictiveText : Qt.ImhNone
                onTextEdited: root.domain.setValue(root.spec.key, text)
            }

            Text {
                Layout.fillWidth: true
                visible: text.length > 0
                text: root.spec.previewKey ? (root.state[root.spec.previewKey] || []).join("\n") : ""
                textFormat: Text.PlainText
                color: appTheme.textMuted
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
        }
    }

    Component {
        id: multilineComponent
        TextArea {
            text: String(root.value || "")
            implicitHeight: Math.max(96, contentHeight + 24)
            wrapMode: TextEdit.Wrap
            selectByMouse: true
            padding: 12
            font.pixelSize: 15
            color: appTheme.textPrimary
            selectionColor: appTheme.accentSelection
            selectedTextColor: appTheme.textOnAccent
            Accessible.name: root.spec.label
            onTextChanged: if (activeFocus && text !== root.value) root.domain.setValue(root.spec.key, text)
            background: Rectangle {
                radius: 8
                color: appTheme.surfaceChrome
                border.color: parent.activeFocus ? appTheme.accent : appTheme.border
                border.width: parent.activeFocus ? 2 : 1
            }
            function focusControl() { forceActiveFocus() }
        }
    }

    Component {
        id: selectComponent
        SettingsButton {
            enabled: root.available
            text: {
                if (root.spec.kind === "time") return String(root.value || "00:00")
                const options = root.state[root.spec.options] || []
                for (let i = 0; i < options.length; i++)
                    if (String(options[i].value) === String(root.value)) return options[i].label
                return root.value ? String(root.value) : qsTr("Select…")
            }
            trailingIcon: root.spec.kind === "time" ? "clock" : "down"
            Accessible.name: root.spec.label + ": " + text
            onClicked: root.choose(root.spec, root.domain)
            function focusControl() { forceActiveFocus() }
        }
    }

    component ComboLabel: RowLayout {
        id: comboLabel
        required property string label
        required property string badge
        spacing: 8

        Text {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: comboLabel.label
            font.pixelSize: 14
            color: enabled ? appTheme.textPrimary : appTheme.textMuted
            elide: Text.ElideRight
        }
        Rectangle {
            visible: badgeText.text.length > 0
            implicitWidth: badgeText.implicitWidth + 14
            implicitHeight: badgeText.implicitHeight + 6
            radius: 5
            color: appTheme.accentTint
            Text {
                id: badgeText
                anchors.centerIn: parent
                text: comboLabel.badge
                color: appTheme.textPrimary
                font.pixelSize: 12
                font.weight: Font.DemiBold
            }
        }
    }

    Component {
        id: comboComponent
        ComboBox {
            id: combo
            enabled: root.available
            implicitHeight: 44
            font.pixelSize: 14
            model: root.state[root.spec.options] || []
            textRole: "label"
            valueRole: "value"
            currentIndex: {
                const options = root.state[root.spec.options] || []
                for (let i = 0; i < options.length; i++)
                    if (String(options[i].value) === String(root.value)) return i
                return -1
            }
            displayText: currentIndex >= 0 ? currentText : (root.value ? String(root.value) : qsTr("Select…"))
            readonly property string currentBadge: currentIndex >= 0 && model[currentIndex] ? model[currentIndex].badge || "" : ""
            Accessible.name: root.spec.label + ": " + displayText + (currentBadge ? ", " + currentBadge : "")
            onActivated: function(index) { root.domain.setValue(root.spec.key, (root.state[root.spec.options] || [])[index].value) }
            function focusControl() { forceActiveFocus() }
            leftPadding: 14
            rightPadding: 36
            contentItem: ComboLabel {
                label: combo.displayText
                badge: combo.currentBadge
            }
            indicator: SettingsIcon {
                x: combo.width - width - 12
                anchors.verticalCenter: parent.verticalCenter
                name: "down"
                width: 17; height: 17
                tint: combo.enabled ? appTheme.textSecondary : appTheme.textMuted
            }
            background: Rectangle {
                radius: 8
                color: combo.hovered ? appTheme.hover : appTheme.surfaceChrome
                border.color: combo.visualFocus || combo.popup.visible ? appTheme.accent : appTheme.border
            }
            delegate: ItemDelegate {
                id: option
                required property int index
                required property var modelData
                width: combo.width - 8
                height: 40
                highlighted: combo.highlightedIndex === index
                readonly property string badge: modelData.badge || ""
                Accessible.name: modelData.label + (badge ? ", " + badge : "")
                contentItem: ComboLabel {
                    label: option.modelData.label
                    badge: option.badge
                }
                background: Rectangle { radius: 6; color: option.highlighted ? appTheme.hover : "transparent" }
            }
            popup: Popup {
                y: combo.height + 4
                width: combo.width
                implicitHeight: contentItem.implicitHeight + 8
                padding: 4
                contentItem: ListView {
                    clip: true
                    implicitHeight: contentHeight
                    model: combo.popup.visible ? combo.delegateModel : null
                    currentIndex: combo.highlightedIndex
                    boundsBehavior: Flickable.StopAtBounds
                }
                background: Rectangle { radius: 10; color: appTheme.surface; border.color: appTheme.border }
            }
        }
    }

    Component {
        id: actionComponent
        ColumnLayout {
            spacing: 8
            Text {
                Layout.fillWidth: true
                visible: typeof root.value === "string" && root.value.length > 0
                text: typeof root.value === "string" ? root.value : ""
                color: appTheme.textMuted
                font.pixelSize: 13
                wrapMode: Text.WrapAnywhere
                horizontalAlignment: root.narrow ? Text.AlignLeft : Text.AlignRight
            }
            Flow {
                Layout.fillWidth: true
                spacing: 8
                layoutDirection: root.narrow ? Qt.LeftToRight : Qt.RightToLeft
                SettingsButton {
                    id: actionButton
                    objectName: "settingsPrimaryAction"
                    width: root.narrow ? parent.width : Math.min(parent.width, implicitWidth)
                    text: root.spec.label
                    enabled: root.available
                    confirmationText: root.spec.kind === "copy" ? qsTr("Copied") : ""
                    primary: ["saveMediaCredentials", "saveTimerCredentials", "saveYeartext"].indexOf(root.spec.action) >= 0
                    onClicked: {
                        if (root.spec.kind !== "copy") {
                            root.domain.invoke(root.spec.action)
                        } else if (root.domain.copyAddress(root.spec.key)) {
                            showConfirmation()
                        } else {
                            clearConfirmation()
                        }
                    }
                    Connections {
                        target: root
                        enabled: root.spec.kind === "copy"
                        function onValueChanged() { actionButton.clearConfirmation() }
                    }
                }
                SettingsButton {
                    objectName: "settingsSecondaryAction"
                    width: root.narrow ? parent.width : Math.min(parent.width, implicitWidth)
                    visible: !!root.spec.secondaryAction
                    enabled: root.secondaryAvailable
                    text: root.spec.secondaryLabel
                    onClicked: root.domain.invoke(root.spec.secondaryAction)
                }
            }
        }
    }

    Component {
        id: congregationComponent
        SettingsButton {
            enabled: root.available
            text: qsTr("Search…")
            Accessible.name: root.spec.label
            Accessible.description: root.help
            onClicked: root.choose(root.spec, root.domain)
            function focusControl() { forceActiveFocus() }
        }
    }

    Component {
        id: folderComponent
        ColumnLayout {
            spacing: 8
            Text {
                Layout.fillWidth: true
                text: root.value || qsTr("No folder selected")
                color: appTheme.textSecondary
                font.pixelSize: 13
                wrapMode: Text.WrapAnywhere
                horizontalAlignment: root.narrow ? Text.AlignLeft : Text.AlignRight
            }
            Flow {
                Layout.fillWidth: true
                spacing: 8
                layoutDirection: root.narrow ? Qt.LeftToRight : Qt.RightToLeft
                SettingsButton {
                    width: root.narrow ? parent.width : implicitWidth
                    text: qsTr("Choose…")
                    onClicked: root.domain.invoke(root.spec.action)
                }
                SettingsButton {
                    width: root.narrow ? parent.width : implicitWidth
                    visible: !!root.value
                    enabled: root.secondaryAvailable
                    text: root.spec.secondaryLabel
                    onClicked: root.domain.invoke(root.spec.secondaryAction)
                }
            }
        }
    }

    Component {
        id: screensComponent
        ColumnLayout {
            spacing: 8
            Repeater {
                model: root.value || []
                delegate: RowLayout {
                    required property var modelData
                    Layout.fillWidth: true
                    spacing: 12
                    SettingsIcon { name: "projection" }
                    Text {
                        Layout.fillWidth: true
                        text: modelData.label + "\n" + modelData.name + " · " + modelData.width + " × " + modelData.height
                        color: appTheme.textSecondary
                        font.pixelSize: 14
                        wrapMode: Text.Wrap
                    }
                }
            }
            Text {
                Layout.fillWidth: true
                visible: (root.value || []).length < 2
                text: qsTr("No secondary screen detected. Connect an external monitor.")
                color: appTheme.textMuted
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
        }
    }

    Component {
        id: shortcutsComponent
        ColumnLayout {
            spacing: 10
            function focusControl() { addShortcut.forceActiveFocus(Qt.TabFocusReason) }
            Repeater {
                model: root.value || []
                delegate: RowLayout {
                    required property var modelData
                    Layout.fillWidth: true
                    spacing: 8
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 3
                        Text {
                            Layout.fillWidth: true
                            opacity: modelData.enabled && modelData.available ? 1 : 0.5
                            text: modelData.eventLabel + " · " + (modelData.actionLabel || modelData.sequence)
                            color: appTheme.textSecondary
                            font.pixelSize: 14
                            wrapMode: Text.Wrap
                        }
                        Text {
                            Layout.fillWidth: true
                            visible: text.length > 0
                            text: modelData.statusText !== undefined ? String(modelData.statusText)
                                : !modelData.available ? String(root.domain.state.shortcutUnavailableReason || "") : ""
                            color: appTheme.textMuted
                            font.pixelSize: 12
                            wrapMode: Text.Wrap
                        }
                    }
                    SettingsButton { text: qsTr("Edit"); onClicked: root.domain.invoke(modelData.editAction || ("editShortcut:" + modelData.id)) }
                    SettingsButton { text: qsTr("Delete"); destructive: true; onClicked: root.domain.invoke(modelData.deleteAction || ("deleteShortcut:" + modelData.id)) }
                }
            }
            Text {
                Layout.fillWidth: true
                visible: !(root.value || []).length
                text: root.spec.action === "addShortcut" ? qsTr("No actions configured.") : qsTr("No shortcuts configured.")
                color: appTheme.textMuted
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
            SettingsButton {
                id: addShortcut
                objectName: "settingsAddShortcut"
                text: root.spec.label
                onClicked: root.domain.invoke(root.spec.action)
            }
        }
    }
}
