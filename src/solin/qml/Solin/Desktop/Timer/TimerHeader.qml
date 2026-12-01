import QtQuick
import QtQuick.Layouts

RowLayout {
    id: header
    objectName: "desktopTimerHeader"

    required property var timerModel
    required property var theme

    spacing: 5

    Text {
        Layout.leftMargin: 12
        Layout.maximumWidth: Math.max(45, header.width * 0.37)
        text: qsTranslate("MainWindow", "Timer")
        color: header.theme.textPrimary
        font.pixelSize: 15
        font.weight: Font.DemiBold
        elide: Text.ElideRight
    }

    Item { Layout.fillWidth: true }

    TimerAction {
        objectName: "desktopTimerPreviousWeek"
        visible: header.timerModel.meetingType !== ""
        Layout.preferredWidth: 32
        Layout.preferredHeight: 30
        theme: header.theme
        text: "‹"
        hint: qsTranslate("AdvancedTimerPage", "Previous week")
        onClicked: header.timerModel.navigateWeek("previous")
    }

    TimerAction {
        objectName: "desktopTimerCurrentWeek"
        visible: header.timerModel.meetingType !== ""
        Layout.maximumWidth: Math.max(70, header.width * 0.56)
        Layout.preferredHeight: 30
        theme: header.theme
        text: header.timerModel.scheduleLabel
        hint: qsTranslate("AdvancedTimerPage", "Current week")
        Accessible.name: text
        Accessible.description: hint
        enabled: !header.timerModel.currentWeek
        selected: header.timerModel.currentWeek
        onClicked: header.timerModel.navigateWeek("current")
    }

    TimerAction {
        objectName: "desktopTimerNextWeek"
        visible: header.timerModel.meetingType !== ""
        Layout.rightMargin: 8
        Layout.preferredWidth: 32
        Layout.preferredHeight: 30
        theme: header.theme
        text: "›"
        hint: qsTranslate("AdvancedTimerPage", "Next week")
        onClicked: header.timerModel.navigateWeek("next")
    }

    Text {
        visible: header.timerModel.meetingType === ""
        Layout.rightMargin: 10
        Layout.maximumWidth: header.width * 0.58
        text: header.timerModel.scheduleLabel
        textFormat: Text.PlainText
        color: header.theme.textPrimary
        font.pixelSize: 13
        elide: Text.ElideRight
    }
}
