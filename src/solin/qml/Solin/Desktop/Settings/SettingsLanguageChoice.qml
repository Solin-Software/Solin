pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Button {
    id: choice

    required property string label
    required property string selected
    required property var options
    required property var theme
    signal chosen(code: string)

    implicitHeight: 36
    text: options.find(option => option.value === selected)?.label ?? selected
    Accessible.name: label + " · " + text
    onClicked: {
        search.clear()
        picker.open()
    }

    contentItem: RowLayout {
        Label {
            Layout.fillWidth: true
            text: choice.text
            textFormat: Text.PlainText
            color: choice.theme.textPrimary
            elide: Text.ElideRight
        }
        Label { text: "▾"; color: choice.theme.textSecondary }
    }

    Dialog {
        id: picker
        objectName: "desktopSettingsMediaPicker"
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(480, parent.width - 24)
        height: Math.min(470, parent.height - 24)
        modal: true
        focus: true
        padding: 14
        title: choice.label
        palette: choice.palette
        standardButtons: Dialog.Cancel
        onOpened: search.forceActiveFocus()

        contentItem: ColumnLayout {
            spacing: 8

            TextField {
                id: search
                objectName: "desktopSettingsMediaSearch"
                Layout.fillWidth: true
                placeholderText: qsTranslate("SettingsWidget", "Search…")
                Accessible.name: placeholderText
                onAccepted: if (optionsList.count === 1) {
                    choice.chosen(optionsList.model[0].value)
                    picker.accept()
                }
            }

            ListView {
                id: optionsList
                objectName: "desktopSettingsMediaOptions"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                reuseItems: true
                model: {
                    const query = search.text.trim().toLocaleLowerCase()
                    return query === "" ? choice.options : choice.options.filter(option =>
                         option.label.toLocaleLowerCase().includes(query)
                         || option.value.toLocaleLowerCase().includes(query)
                         || (option.description ?? "").toLocaleLowerCase().includes(query))
                }
                ScrollBar.vertical: ScrollBar { }

                delegate: ItemDelegate {
                    id: entry
                    required property var modelData
                    width: optionsList.width
                    text: modelData.label
                    highlighted: modelData.value === choice.selected
                    Accessible.checkable: true
                    Accessible.checked: highlighted
                    contentItem: Label {
                        rightPadding: 7
                        text: entry.text
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        color: choice.theme.textPrimary
                    }
                    onClicked: {
                        choice.chosen(modelData.value)
                        picker.accept()
                    }
                }

                Label {
                    anchors.centerIn: parent
                    width: Math.max(0, optionsList.width - 12)
                    visible: optionsList.count === 0
                    text: qsTranslate("SettingsWidget", "No results found.")
                    wrapMode: Text.WordWrap
                    horizontalAlignment: Text.AlignHCenter
                }
            }
        }
    }
}
