pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

CheckBox {
    id: toggle
    required property var catalog

    text: qsTranslate("PublicationDialog", "Select all")
    checkState: toggle.catalog.whole ? Qt.Checked
        : toggle.catalog.selected.length ? Qt.PartiallyChecked : Qt.Unchecked
    nextCheckState: () => checkState
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()
    onClicked: {
        if (toggle.catalog.whole) toggle.catalog.clearSelection()
        else toggle.catalog.selectAll()
    }
}
