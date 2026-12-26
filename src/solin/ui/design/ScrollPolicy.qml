pragma Singleton
import QtQuick

QtObject {
    readonly property int dragButtons: Qt.LeftButton
    readonly property int barWidth: 16
    readonly property int contentGap: 8
    readonly property int gutter: barWidth + contentGap
    readonly property int minimumThumbLength: 32
}
