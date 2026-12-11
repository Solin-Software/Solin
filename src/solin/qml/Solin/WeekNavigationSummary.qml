pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

Rectangle {
    id: summary

    required property string weekLabel
    required property bool currentWeek
    property color surfaceColor: appTheme.surface
    property color outlineColor: appTheme.border_
    property color labelColor: appTheme.textPrimary
    property color warningColor: appTheme.warning
    property bool highlighted: false
    property bool focusRing: false
    property int labelPadding: 10
    property alias labelObjectName: dateLabel.objectName
    property alias noticeObjectName: notice.objectName

    readonly property string noticeText: notice.visible ? notice.text : ""
    readonly property bool truncated: dateLabel.truncated || notice.visible && notice.truncated

    implicitHeight: 40
    radius: 8
    color: currentWeek ? (highlighted ? appTheme.hover : surfaceColor)
        : Qt.rgba(warningColor.r, warningColor.g, warningColor.b, highlighted ? 0.13 : 0.08)
    border.width: focusRing ? 2 : 1
    border.color: focusRing ? appTheme.accent
        : currentWeek ? (highlighted ? appTheme.borderStrong : outlineColor)
        : Qt.rgba(warningColor.r, warningColor.g, warningColor.b, 0.45)

    Behavior on color { ColorAnimation { duration: 150 } }
    Behavior on border.color { ColorAnimation { duration: 150 } }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: summary.labelPadding
        anchors.rightMargin: summary.labelPadding
        spacing: 0

        Item { Layout.fillHeight: true }

        Text {
            id: dateLabel
            Layout.fillWidth: true
            horizontalAlignment: Text.AlignHCenter
            text: summary.weekLabel
            textFormat: Text.PlainText
            color: summary.labelColor
            font.pixelSize: summary.currentWeek ? 13 : 12
            font.weight: Font.DemiBold
            elide: Text.ElideRight
        }

        Text {
            id: notice
            Layout.fillWidth: true
            visible: !summary.currentWeek
            horizontalAlignment: Text.AlignHCenter
            text: qsTranslate("AdvancedTimerPage", "Not the current week")
            color: summary.warningColor
            font.pixelSize: 10
            font.weight: Font.Medium
            elide: Text.ElideRight
        }

        Item { Layout.fillHeight: true }
    }
}
