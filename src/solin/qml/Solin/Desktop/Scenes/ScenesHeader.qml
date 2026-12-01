import QtQuick
import QtQuick.Layouts

RowLayout {
    id: header
    required property Item page
    required property var theme
    objectName: "desktopScenesHeader"

    spacing: 4

    Text {
        Layout.fillWidth: true
        Layout.leftMargin: 12
        text: qsTranslate("MainWindow", "Scenes")
        color: header.theme.textPrimary
        font.pixelSize: 13
        font.weight: Font.DemiBold
        elide: Text.ElideRight
    }

    ScenesButton {
        Layout.rightMargin: 8
        objectName: "desktopScenesNew"
        theme: header.theme
        primary: true
        text: qsTranslate("ScenesEditorView", "New scene")
        enabled: header.page !== null && header.page.available
        onClicked: header.page.openCreate()
    }
}
