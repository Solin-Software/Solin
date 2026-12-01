import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Page {
    id: page
    objectName: "desktopSettingsPage"

    required property var settingsModel
    required property var theme

    background: null
    palette.window: theme.surfaceChrome
    palette.windowText: theme.textPrimary
    palette.base: theme.bg
    palette.text: theme.textPrimary
    palette.button: theme.surfaceAlt
    palette.buttonText: theme.textPrimary
    palette.mid: theme.borderChrome
    palette.highlight: theme.accentMuted
    palette.highlightedText: theme.textPrimary
    palette.accent: theme.accent
    palette.placeholderText: theme.textSecondary

    Component.onCompleted: settingsModel.activate()

    ScrollView {
        id: view
        objectName: "desktopSettingsScroll"
        anchors.fill: parent
        clip: true
        contentWidth: availableWidth
        contentHeight: settings.implicitHeight + 2 * settings.margin
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

        ColumnLayout {
            id: settings
            readonly property int margin: 14
            x: (view.availableWidth - width) / 2
            y: margin
            width: Math.max(0, Math.min(724, view.availableWidth - 2 * margin))
            spacing: 10

            SettingsGroup {
                Layout.fillWidth: true
                theme: page.theme
                title: qsTranslate("SettingsWidget", "Appearance")

                Label { text: qsTranslate("SettingsWidget", "Theme") }
                SettingsChoice {
                    objectName: "desktopSettingsTheme"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    label: qsTranslate("SettingsWidget", "Theme")
                    options: page.settingsModel.themeOptions
                    selected: page.settingsModel.themeId
                    onChosen: value => page.settingsModel.setTheme(value)
                }
            }

            SettingsGroup {
                Layout.fillWidth: true
                theme: page.theme
                title: qsTranslate("SettingsWidget", "Language")

                Label { text: qsTranslate("SettingsWidget", "Interface") }
                SettingsChoice {
                    objectName: "desktopSettingsInterfaceLanguage"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    label: qsTranslate("SettingsWidget", "Interface")
                    options: page.settingsModel.interfaceLanguageOptions
                    selected: page.settingsModel.interfaceLanguage
                    onChosen: value => page.settingsModel.setInterfaceLanguage(value)
                }

                Label { text: qsTranslate("SettingsWidget", "JW Media") }
                SettingsLanguageChoice {
                    objectName: "desktopSettingsMediaLanguage"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    theme: page.theme
                    label: qsTranslate("SettingsWidget", "JW Media")
                    options: page.settingsModel.mediaLanguageOptions
                    selected: page.settingsModel.mediaLanguage
                    onChosen: code => page.settingsModel.setMediaLanguage(code)
                }

                Label {
                    objectName: "desktopSettingsMediaStatus"
                    Layout.fillWidth: true
                    visible: page.settingsModel.mediaLanguagesLoading || page.settingsModel.mediaLanguagesFailed
                    text: page.settingsModel.mediaLanguagesLoading
                        ? qsTranslate("_JWLanguagePicker", "Loading languages…")
                        : qsTranslate("_JWLanguagePicker", "Could not load languages.")
                    color: page.theme.textSecondary
                    wrapMode: Text.WordWrap
                }
                Button {
                    objectName: "desktopSettingsMediaRetry"
                    Layout.fillWidth: true
                    visible: page.settingsModel.mediaLanguagesFailed
                    enabled: !page.settingsModel.mediaLanguagesLoading
                    text: qsTranslate("SettingsWidget", "Update languages")
                    onClicked: page.settingsModel.refreshMediaLanguages()
                }
            }

            SettingsGroup {
                Layout.fillWidth: true
                theme: page.theme
                title: qsTr("Layout")

                CheckBox {
                    objectName: "desktopSettingsReduceMotion"
                    Layout.fillWidth: true
                    text: qsTr("Reduce sidebar motion")
                    checked: page.settingsModel.reduceMotion
                    onToggled: {
                        page.settingsModel.setReduceMotion(checked)
                        checked = Qt.binding(() => page.settingsModel.reduceMotion)
                    }
                }
            }

            SettingsGroup {
                Layout.fillWidth: true
                theme: page.theme
                title: qsTranslate("SettingsWidget", "Meeting schedule")

                SettingsMeetingRow {
                    Layout.fillWidth: true
                    settingsModel: page.settingsModel
                    kind: "midweek"
                    label: qsTranslate("SettingsWidget", "Midweek meeting")
                }
                SettingsMeetingRow {
                    Layout.fillWidth: true
                    settingsModel: page.settingsModel
                    kind: "weekend"
                    label: qsTranslate("SettingsWidget", "Weekend meeting")
                }
            }

            SettingsGroup {
                Layout.fillWidth: true
                theme: page.theme
                title: qsTranslate("SettingsWidget", "About")

                Label {
                    Layout.fillWidth: true
                    text: qsTranslate("MainWindow", "Solin") + " " + page.settingsModel.version
                    textFormat: Text.PlainText
                    wrapMode: Text.WordWrap
                }
            }
        }
    }

    footer: Frame {
        padding: 10
        visible: page.settingsModel.error !== ""
        height: visible ? implicitHeight : 0

        background: Rectangle {
            color: page.theme.surfaceChrome
            border.color: page.theme.borderChrome
        }

        contentItem: Label {
            objectName: "desktopSettingsError"
            color: page.theme.dangerText
            text: page.settingsModel.error === "invalidTime"
                ? qsTr("Enter a time in HH:mm format.")
                : qsTranslate("TimerBridge", "Could not save changes. Try again.")
            wrapMode: Text.WordWrap
            Accessible.role: Accessible.AlertMessage
        }
    }
}
