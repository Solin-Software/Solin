import QtQuick
import QtQuick.Layouts

RowLayout {
    id: header
    objectName: "desktopSettingsHeader"

    required property var theme

    Text {
        Layout.fillWidth: true
        Layout.leftMargin: 12
        Layout.rightMargin: 12
        text: qsTranslate("MainWindow", "Settings")
        color: header.theme.textPrimary
        font.pixelSize: 15
        font.weight: Font.DemiBold
        elide: Text.ElideRight
    }
}
