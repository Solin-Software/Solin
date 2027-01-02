pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../meetings"
import "../settings"

FocusScope {
    id: setup
    Component.onCompleted: next.forceActiveFocus(Qt.OtherFocusReason)
    required property var controller
    required property QtObject meetingLookup
    required property bool first
    required property string language
    required property int theme
    property bool details: false
    property string mediaLanguage: ""
    property var schedule: null
    signal languageChosen(string code)
    signal themeChosen(int scheme)
    signal canceled()
    signal importRequested()
    signal submitted(string name, var values)

    function back(reason: int) {
        details = false
        pane.resetPosition()
        next.forceActiveFocus(reason)
    }

    function advance() {
        details = true
        pane.resetPosition()
        nameField.focusName()
    }

    function submit() {
        if (!details || !nameField.canSubmit)
            return
        if (!mediaLanguage) {
            media.focusPicker()
            return
        }
        submitted(nameField.name, {
            language: language,
            mediaLanguage: mediaLanguage,
            theme: theme,
            meetingsAutoDownload: downloads.checked,
            schedule: schedule
        })
    }

    component FieldTitle: Label {
        Layout.fillWidth: true
        font: Typography.bodyStrong
        color: Theme.text
        wrapMode: Text.Wrap
    }

    ColumnLayout {
        anchors.centerIn: parent
        width: Math.min(480, setup.width - 2 * Theme.gutter)
        height: Math.min(implicitHeight, setup.height - 2 * Theme.pageInset)
        spacing: 24

        FormScrollPane {
            id: pane
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            Layout.leftMargin: -4
            Layout.rightMargin: -4 - ScrollPolicy.gutter
            form: fields

            ColumnLayout {
                id: fields
                spacing: 24

                ColumnLayout {
                    spacing: 4
                    Label {
                        text: qsTr("Step %1 of 2").arg(setup.details ? 2 : 1)
                        font: Typography.secondaryStrong
                        color: Theme.accent
                    }
                    Label {
                        Layout.fillWidth: true
                        text: setup.details ? qsTr("Set up your profile")
                                            : setup.first ? qsTr("Welcome to Solin") : qsTr("New profile")
                        font: Typography.title
                        color: Theme.text
                        wrapMode: Text.Wrap
                        Accessible.role: Accessible.Heading
                    }
                }

                StackLayout {
                    currentIndex: setup.details ? 1 : 0
                    ColumnLayout {
                        spacing: 24
                        ColumnLayout {
                            spacing: 6
                            FieldTitle {
                                id: interfaceLabel
                                text: qsTr("Interface language")
                            }
                            LanguagePicker {
                                Layout.fillWidth: true
                                Accessible.name: interfaceLabel.text
                                language: setup.language
                                onChosen: code => setup.languageChosen(code)
                            }
                        }
                        ColumnLayout {
                            spacing: 8
                            FieldTitle { text: qsTranslate("SettingsPage", "Theme") }
                            ThemePicker {
                                Layout.fillWidth: true
                                selectedScheme: setup.theme
                                onChosen: scheme => setup.themeChosen(scheme)
                            }
                        }
                        Item { Layout.fillHeight: true }
                    }

                    ColumnLayout {
                        spacing: 16
                        ProfileNameField {
                            id: nameField
                            Layout.fillWidth: true
                            controller: setup.controller
                            onSubmitted: setup.submit()
                        }
                        RowLayout {
                            spacing: 12
                            Label {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                color: Theme.text
                                textFormat: Text.PlainText
                                text: setup.schedule ? MeetingPreferences.summary(setup.schedule)
                                                     : qsTr("Congregation and meeting times (optional)")
                                wrapMode: Text.Wrap
                            }
                            MeetingPicker {
                                lookup: setup.meetingLookup
                                schedule: setup.schedule
                                onSubmitted: (value, suggestion) => {
                                    setup.schedule = value
                                    if (suggestion) nameField.suggest(suggestion)
                                }
                            }
                            IconButton {
                                visible: !!setup.schedule
                                text: qsTr("Remove schedule")
                                glyph: "close"
                                onClicked: setup.schedule = null
                            }
                        }
                        ColumnLayout {
                            spacing: 6
                            FieldTitle {
                                id: mediaLabel
                                text: qsTr("JW media language")
                            }
                            MediaLanguagePicker {
                                id: media
                                Layout.fillWidth: true
                                controlWidth: 244
                                catalog: setup.controller.languageCatalog
                                label: mediaLabel.text
                                language: setup.mediaLanguage
                                signLanguageLabel: qsTranslate("SettingsPage", "Sign language")
                                onChosen: code => setup.mediaLanguage = code
                            }
                        }
                        ColumnLayout {
                            spacing: 0
                            CheckBox {
                                id: downloads
                                objectName: "setupAutoDownload"
                                text: qsTranslate("SettingsPage", "Download media automatically")
                                Accessible.description: detail.text
                            }
                            Label {
                                id: detail
                                Layout.leftMargin: downloads.leftPadding + downloads.indicator.width + downloads.spacing
                                Layout.fillWidth: true
                                font: Typography.secondary
                                color: Theme.muted
                                wrapMode: Text.Wrap
                                text: qsTranslate("SettingsPage", "Prepare meetings and download audio and video for this week and next week.")
                            }
                        }
                        Item { Layout.fillHeight: true }
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            EditDialog.ActionButton {
                objectName: "setupImport"
                visible: setup.first && !setup.details
                text: qsTranslate("ProfileFlow", "Import profile")
                onClicked: setup.importRequested()
            }
            EditDialog.ActionButton {
                visible: setup.details
                text: qsTranslate("WindowHeader", "Back")
                onClicked: setup.back(Qt.OtherFocusReason)
            }
            Item { Layout.fillWidth: true }
            EditDialog.ActionButton {
                id: next
                objectName: "setupNext"
                visible: !setup.details
                text: qsTr("Continue")
                highlighted: true
                onClicked: setup.advance()
            }
            EditDialog.ActionButton {
                visible: setup.details
                text: qsTr("Create profile")
                highlighted: enabled
                enabled: nameField.canSubmit && !!setup.mediaLanguage
                onClicked: setup.submit()
            }
            EditDialog.ActionButton {
                visible: !setup.first
                text: qsTr("Cancel")
                onClicked: setup.canceled()
            }
        }
    }
}
