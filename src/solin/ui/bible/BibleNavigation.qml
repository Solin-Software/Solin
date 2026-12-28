pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

RowLayout {
    id: navigation
    required property var catalog
    required property string prefix
    signal chosen()

    spacing: 6

    function focusChapter() {
        chapterChoice.forceActiveFocus(Qt.TabFocusReason)
    }

    function back() {
        if (catalog.chapter) catalog.selectChapter(0)
        else catalog.selectBook(0)
        chosen()
    }

    component Choice: SearchableComboBox {
        required property string label
        Layout.minimumWidth: 0
        enabled: count > 0
        Accessible.name: label
        displayText: currentText || label
        searchPlaceholder: label
        searchCodes: false
        ToolTip.visible: hovered && currentText.length > 0
        ToolTip.delay: 600
        ToolTip.text: currentText
    }

    IconButton {
        objectName: navigation.prefix + "Back"
        Layout.preferredWidth: navigation.width < 300 ? 30 : 36
        text: qsTranslate("WindowHeader", "Back")
        glyph: "back"
        ink: enabled ? Theme.text : palette.buttonText
        enabled: navigation.catalog.book > 0
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        onClicked: navigation.back()
    }
    Choice {
        objectName: navigation.prefix + "Book"
        Layout.fillWidth: true
        label: qsTranslate("BiblePicker", "Book")
        model: navigation.catalog.books.map(item => ({label: item.title, code: String(item.number)}))
        currentValue: String(navigation.catalog.book)
        onChosen: code => {
            navigation.catalog.selectBook(Number(code))
            navigation.chosen()
        }
    }
    Choice {
        id: chapterChoice
        objectName: navigation.prefix + "Chapter"
        Layout.preferredWidth: Math.max(104, navigation.width * 0.31)
        label: qsTranslate("BiblePicker", "Chapter")
        model: navigation.catalog.chapters.map(n => ({label: n.toLocaleString(Qt.locale(), "f", 0), code: String(n)}))
        currentValue: String(navigation.catalog.chapter)
        onChosen: code => {
            navigation.catalog.selectChapter(Number(code))
            navigation.chosen()
        }
    }
}
