pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import Solin.I18n
import "../meetings"
import "../remote"
import "../distribution"
import "../obs"
import "../shell"

SettingsView {
    id: page
    required property SidebarLayout sidebar
    required property var remote
    required property var distribution
    function showCategory(key: string) {
        selectCategory(categories.indexOf(key === "obs" ? obsSettings : updates), true)
    }
    required property var preferences
    required property var linkedFolders
    required property int theme
    readonly property int languagePickerWidth: 244
    required property string language
    required property QtObject meetingLookup
    required property var meetings
    required property var languageCatalog
    required property var zoom
    required property var obs
    required property var sharing
    required property var shortcutKeys
    required property var backgroundSongs
    required property var yearText
    required property string mediaLanguage
    required property list<int> videoQualities
    required property int videoQuality
    required property bool meetingsAutoDownload
    required property var schedule
    signal mediaLanguageChosen(string code)
    signal videoQualityChosen(int height)
    signal meetingsAutoDownloadToggled(bool value)
    signal openShortcuts()
    signal themeChosen(int scheme)
    signal languageChosen(string code)
    signal scheduleEdited(var value)

    categories: [
        SettingsCategory {
            title: qsTr("General")
            glyph: "settings"
            SettingsCategory.Group {
                id: themes
                title: qsTr("Theme")
                standalone: true
                Setting {
                    title: themes.title
                    keywords: [qsTr("System"), qsTr("Light"), qsTr("Dark")].join(" ")
                    ThemePicker {
                        selectedScheme: page.theme
                        onChosen: scheme => page.themeChosen(scheme)
                    }
                }
            }
            SettingsCategory.Group {
                title: qsTr("Language")
                Setting {
                    id: interfaceLanguageRow
                    title: qsTr("Interface")
                    keywords: Languages.keywords
                    LanguagePicker {
                        implicitWidth: page.languagePickerWidth
                        Accessible.name: interfaceLanguageRow.title
                        language: page.language
                        onChosen: code => page.languageChosen(code)
                    }
                }
                Setting {
                    id: mediaLanguageRow
                    title: qsTr("JW media")
                    keywords: qsTr("Sign language")
                    MediaLanguagePicker {
                        controlWidth: page.languagePickerWidth
                        catalog: page.languageCatalog
                        language: page.mediaLanguage
                        label: mediaLanguageRow.title
                        signLanguageLabel: mediaLanguageRow.keywords
                        onChosen: code => page.mediaLanguageChosen(code)
                    }
                }
            }
            SettingsCategory.Group {
                title: qsTr("Navigation")
                Setting {
                    title: qsTr("Side menu")
                    description: qsTr("Change the order of the sections and choose which ones stay in a group.")
                    Button {
                        objectName: "customizeSidebar"
                        text: qsTr("Customize…")
                        Accessible.name: menuEditor.title
                        onClicked: menuEditor.open()
                        Keys.onReturnPressed: click()
                        Keys.onEnterPressed: click()

                        SidebarDialog {
                            id: menuEditor
                            layout: page.sidebar
                            onSaved: order => page.preferences.setSidebarLayout(order)
                        }
                    }
                }
                Setting {
                    id: mediaRail
                    title: qsTr("Show the media panel")
                    description: qsTr("Play meetings and playlists from any page or pin the panel to the right. Turning this off hides the panel without stopping playback.")
                    keywords: qsTranslate("QuickAccessRail", "Quick access")
                    Switch {
                        objectName: "mediaInRail"
                        Accessible.name: mediaRail.title
                        Accessible.description: mediaRail.description
                        checked: page.preferences.mediaInRail
                        onToggled: page.preferences.setMediaInRail(checked)
                    }
                }
                Setting {
                    id: timerRail
                    title: qsTr("Show the timer")
                    description: qsTr("Open the timer from any page or pin it to the right or bottom. Turning this off hides the panel without stopping the timer.")
                    keywords: mediaRail.keywords
                    Switch {
                        objectName: "timerInRail"
                        Accessible.name: timerRail.title
                        Accessible.description: timerRail.description
                        checked: page.preferences.timerInRail
                        onToggled: page.preferences.setTimerInRail(checked)
                    }
                }
            }
            SettingsCategory.Group {
                id: annual
                readonly property string languageLabel: page.languageCatalog.languages
                    .find(entry => entry.code === page.yearText.language)?.vernacular || page.yearText.languageLabel
                title: qsTr("Annual text")
                standalone: true
                Setting {
                    title: annual.title
                    keywords: [qsTranslate("MonitorPanel", "Projection"), qsTranslate("MonitorPanel", "Idle screen"),
                               qsTranslate("YearTextDialog", "Scripture"), qsTranslate("YearTextDialog", "Bible reference"),
                               qsTranslate("YearTextCard", "Refresh"),
                               qsTranslate("YearTextCard", "Edit"), page.yearText.year, annual.languageLabel,
                               page.yearText.quote, page.yearText.reference].join(" ")
                    YearTextCard {
                        yearText: page.yearText
                        languageLabel: annual.languageLabel
                    }
                }
            }
        },
        SettingsCategory {
            title: qsTr("Meetings")
            glyph: "meetings"
            SettingsCategory.Group {
                title: qsTr("Congregation")
                Setting {
                    title: qsTr("Meeting schedule")
                    description: MeetingPreferences.summary(page.schedule)
                    MeetingPicker {
                        lookup: page.meetingLookup
                        schedule: page.schedule
                        onSubmitted: value => page.scheduleEdited(value)
                    }
                }
                Setting {
                    id: songSetting
                    title: qsTr("Background song")
                    description: qsTr("Play songs automatically before scheduled meetings.")
                    Switch {
                        objectName: "backgroundSongEnabled"
                        Accessible.name: songSetting.title
                        Accessible.description: songSetting.description
                        checked: page.backgroundSongs.enabled
                        onToggled: page.backgroundSongs.setEnabled(checked)
                    }
                }
            }
            SettingsCategory.Group {
                title: qsTr("Media")
                Setting {
                    id: downloads
                    title: qsTr("Download media automatically")
                    description: qsTr("Prepare meetings and download audio and video for this week and next week.")
                    Switch {
                        Accessible.name: downloads.title
                        Accessible.description: downloads.description
                        checked: page.meetingsAutoDownload
                        onToggled: page.meetingsAutoDownloadToggled(checked)
                    }
                }
            }
        },
        SettingsCategory {
            title: qsTr("Media and files")
            glyph: "library"
            SettingsCategory.Group {
                id: linkedFolder
                title: qsTr("Linked folder")
                standalone: true
                Setting {
                    id: folderSetting
                    title: linkedFolder.title
                    description: qsTr("Choose a folder for this profile’s meetings and playlists.")
                    keywords: [page.preferences.linkedFolderPath, qsTranslate("RecordingDialog", "Open folder"),
                               qsTranslate("LinkedFolderCard", "Unlink")].join(" ")
                    LinkedFolderCard {
                        preferences: page.preferences
                        folders: page.linkedFolders
                        description: folderSetting.description
                    }
                }
            }
            SettingsCategory.Group {
                title: qsTr("Downloads")
                Setting {
                    id: quality
                    title: qsTr("Preferred video quality")
                    description: qsTr("Applies only to new video downloads from jw.org.")
                    ComboBox {
                        objectName: "videoQuality"
                        Accessible.name: quality.title
                        Accessible.description: quality.description
                        model: page.videoQualities.map(value => ({ label: value + "p", height: value }))
                        textRole: "label"
                        valueRole: "height"
                        currentValue: page.videoQuality
                        onActivated: page.videoQualityChosen(currentValue)
                    }
                }
                Setting {
                    id: sharedFiles
                    title: qsTr("Shared downloads")
                    description: qsTr("Review and delete files downloaded for all profiles.")
                    Button {
                        text: qsTr("Manage")
                        Accessible.name: sharedFiles.title
                        Accessible.description: sharedFiles.description
                        onClicked: downloadsDialog.open()
                        Keys.onReturnPressed: click()
                        Keys.onEnterPressed: click()

                        SharedDownloadsDialog {
                            id: downloadsDialog
                            title: sharedFiles.title
                            downloads: page.meetings.sharedDownloads
                        }
                    }
                }
            }
            SettingsCategory.Group {
                title: qsTr("Playback")
                Setting {
                    id: pauseVideos
                    title: qsTr("Start videos paused")
                    description: qsTr("Show the first frame and wait for you to press Play.")
                    Switch {
                        objectName: "startVideosPaused"
                        Accessible.name: pauseVideos.title
                        Accessible.description: pauseVideos.description
                        checked: page.preferences.startVideosPaused
                        onToggled: page.preferences.setStartVideosPaused(checked)
                    }
                }
                Setting {
                    id: announce
                    title: qsTr("Announce songs")
                    description: qsTr("Show the first 3.5 seconds of a song video without sound, then pause. Press Play to restart from the beginning.")
                    Switch {
                        objectName: "announceSongs"
                        Accessible.name: announce.title
                        Accessible.description: announce.description
                        checked: page.preferences.announceSongs
                        onToggled: page.preferences.setAnnounceSongs(checked)
                    }
                }
                Setting {
                    id: protection
                    title: qsTr("Playback protection")
                    description: qsTr("Pause playback before changing media or seeking.")
                    Switch {
                        objectName: "playbackProtection"
                        Accessible.name: protection.title
                        Accessible.description: protection.description
                        checked: page.preferences.playbackProtection
                        onToggled: page.preferences.setPlaybackProtection(checked)
                    }
                }
            }
        },
        SettingsCategory {
            title: qsTr("Automations")
            glyph: "automation"
            SettingsCategory.Group {
                title: qsTr("Playback")
                Setting {
                    id: shortcuts
                    title: qsTr("Shortcuts and controls")
                    description: qsTr("Control Solin with a keyboard or controller, or send shortcuts and USB relay commands.")
                    Button {
                        text: qsTr("Manage")
                        Accessible.name: shortcuts.title
                        onClicked: page.openShortcuts()
                        Keys.onReturnPressed: click()
                        Keys.onEnterPressed: click()
                    }
                }
            }
            SettingsCategory.Group {
                title: qsTr("Integrations")
                available: !!page.zoom
                Setting {
                    id: zoomSetting
                    title: qsTr("Zoom Meetings")
                    description: qsTr("Control audio, video and participants in Zoom from the quick access panel.")
                    Switch {
                        objectName: "zoomEnabled"
                        Accessible.name: zoomSetting.title
                        Accessible.description: zoomSetting.description
                        checked: !!page.zoom?.enabled
                        onToggled: page.zoom.setEnabled(checked)
                    }
                }
            }
            SettingsCategory.Group {
                id: screenShare
                title: qsTr("Screen sharing in Zoom")
                standalone: true
                Setting {
                    title: screenShare.title
                    keywords: [qsTr("Share automatically"), qsTr("Share shortcut"), qsTr("Share target")].join(" ")
                    ScreenShareCard {
                        preferences: page.preferences
                        service: page.sharing
                        keys: page.shortcutKeys
                    }
                }
            }
        },
        ObsSettings { id: obsSettings; obs: page.obs },
        RemoteSettings { remote: page.remote },
        UpdateSettings { id: updates; delivery: page.distribution },
        AboutSettings { version: page.distribution.updates.currentVersion }
    ]
}
