pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

RowLayout {
    id: picker
    required property int controlWidth
    required property var catalog
    required property string language
    required property string label
    required property string signLanguageLabel
    signal chosen(string code)

    function focusPicker() {
        languages.forceActiveFocus(Qt.TabFocusReason)
    }

    // A stored code remains visible even offline.
    Component.onCompleted: if (catalog.languageStatus === "idle") catalog.loadLanguages()

    BusyIndicator {
        Layout.preferredWidth: 24
        Layout.preferredHeight: 24
        running: picker.catalog.languageStatus === "loading"
        visible: running
        Accessible.name: qsTr("Loading languages…")
    }
    IconButton {
        visible: picker.catalog.languageStatus === "error"
        glyph: "cloud-download"
        text: qsTr("Could not load languages. Try again.")
        onClicked: picker.catalog.retryLanguages()
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
    }
    SearchableComboBox {
        id: languages
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.preferredWidth: picker.controlWidth
        minimumPopupWidth: 384
        Accessible.name: picker.label
        currentValue: picker.language
        displayText: picker.language ? currentText || picker.language : qsTr("Choose a language")
        ToolTip.visible: hovered
        ToolTip.delay: 600
        ToolTip.text: displayText
        model: picker.catalog.languages.map(item => {
            const name = item.vernacular || item.name
            const kind = item.isSignLanguage ? picker.signLanguageLabel : ""
            return { label: name, code: item.code, aliases: [item.name, item.locale, kind].join(" ") }
        })
        onChosen: code => picker.chosen(code)
    }
}
