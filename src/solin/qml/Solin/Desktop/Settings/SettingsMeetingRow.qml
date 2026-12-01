import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

ColumnLayout {
    id: row

    required property var settingsModel
    required property string kind
    required property string label
    readonly property var meeting: settingsModel.meetings[kind]

    spacing: 4

    Label {
        Layout.fillWidth: true
        text: row.label
        wrapMode: Text.WordWrap
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 8

        SettingsChoice {
            objectName: "desktopSettingsDay_" + row.kind
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            label: row.label
            options: row.settingsModel.weekdayOptions
            selected: row.meeting.day
            onChosen: value => row.settingsModel.setMeetingDay(row.kind, value)
        }

        TextField {
            id: time
            objectName: "desktopSettingsTime_" + row.kind
            Layout.preferredWidth: 75
            Layout.preferredHeight: 36
            enabled: row.meeting.day >= 0
            text: enabled ? row.meeting.time : ""
            placeholderText: qsTranslate("SettingsWidget", "HH:mm")
            maximumLength: 5
            horizontalAlignment: Text.AlignHCenter
            inputMethodHints: Qt.ImhPreferNumbers
            selectByMouse: true
            Accessible.name: row.label
            Accessible.description: qsTranslate("SettingsWidget", "Time")
            onEditingFinished: {
                if (enabled && row.settingsModel.setMeetingTime(row.kind, text))
                    text = Qt.binding(() => enabled ? row.meeting.time : "")
            }
        }
    }
}
