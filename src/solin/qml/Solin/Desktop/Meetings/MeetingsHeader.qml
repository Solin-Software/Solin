import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

RowLayout {
    id: header
    objectName: "desktopMeetingsHeader"

    required property var meetingsModel
    required property var theme

    spacing: 3

    Text {
        Layout.leftMargin: 12
        Layout.fillWidth: true
        text: qsTranslate("MainWindow", "Meetings")
        color: header.theme.textPrimary
        font.pixelSize: 15
        font.weight: Font.DemiBold
        elide: Text.ElideRight
    }

    Text {
        visible: header.meetingsModel.canGoBack
        Layout.rightMargin: 12
        Layout.maximumWidth: header.width * 0.52
        text: header.meetingsModel.weekLabel
        color: header.theme.textSecondary
        font.pixelSize: 13
        elide: Text.ElideRight
    }

    MeetingButton {
        objectName: "desktopMeetingsPreviousWeek"
        visible: !header.meetingsModel.canGoBack
        enabled: header.meetingsModel.canGoPreviousWeek
        theme: header.theme
        text: "‹"
        font.pixelSize: 19
        Accessible.name: qsTranslate("WeekNavBar", "Previous week")
        ToolTip.visible: hovered
        ToolTip.text: Accessible.name
        onClicked: header.meetingsModel.stepWeek(-1)
    }

    ComboBox {
        id: weekPicker
        objectName: "desktopMeetingsWeekPicker"
        visible: !header.meetingsModel.canGoBack
        Layout.preferredWidth: Math.min(195, header.width * 0.50)
        Layout.minimumWidth: 70
        Layout.preferredHeight: 32
        hoverEnabled: true
        model: header.meetingsModel.weeks
        textRole: "label"
        valueRole: "key"
        currentValue: header.meetingsModel.selectedWeek
        Accessible.name: qsTranslate("WeekPicker", "Jump to week")
        onActivated: index => {
            header.meetingsModel.selectWeek(valueAt(index))
            currentValue = Qt.binding(() => header.meetingsModel.selectedWeek)
        }

        palette.button: header.theme.surfaceAlt
        palette.buttonText: header.theme.textPrimary
        palette.base: header.theme.surface
        palette.text: header.theme.textPrimary
        palette.window: header.theme.surface
        palette.windowText: header.theme.textPrimary
        palette.highlight: header.theme.accentMuted
        palette.highlightedText: header.theme.textPrimary
        palette.mid: header.theme.border
    }

    MeetingButton {
        objectName: "desktopMeetingsNextWeek"
        visible: !header.meetingsModel.canGoBack
        enabled: header.meetingsModel.canGoNextWeek
        Layout.rightMargin: 6
        theme: header.theme
        text: "›"
        font.pixelSize: 19
        Accessible.name: qsTranslate("WeekNavBar", "Next week")
        ToolTip.visible: hovered
        ToolTip.text: Accessible.name
        onClicked: header.meetingsModel.stepWeek(1)
    }
}
