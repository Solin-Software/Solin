pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ScrollPane {
    id: details
    required property string profileName
    required property list<string> skipped

    contentHeight: summary.implicitHeight
    activeFocusOnTab: contentHeight > height

    // Newer versions can name settings that have no label in the installed catalog.
    function label(key: string): string {
        switch (key) {
        case "automation": return qsTranslate("SettingsPage", "Automations")
        case "background_song": return qsTranslate("SettingsPage", "Background song")
        case "bible_fonts": return qsTranslate("BibleAppearance", "Theme font")
        case "bible_themes": return qsTranslate("BibleAppearance", "My themes")
        case "compositions": return qsTranslate("Workspace", "Compositions")
        case "monitor_allocations": return qsTranslate("Workspace", "Monitors")
        case "obs": return qsTranslate("ObsSettings", "OBS Studio")
        case "options": return qsTranslate("Workspace", "Settings")
        case "options.language": return qsTranslate("SettingsPage", "Language")
        case "options.linked_folder_path": return qsTranslate("SettingsPage", "Linked folder")
        case "options.media_language": return qsTranslate("ProfileSetup", "JW media language")
        case "options.play_order": return qsTranslate("PlayerOptions", "Playback order")
        case "options.rate": return qsTranslate("PlayerOptions", "Playback speed")
        case "options.theme": return qsTranslate("SettingsPage", "Theme")
        case "options.video_quality": return qsTranslate("SettingsPage", "Preferred video quality")
        case "options.volume": return qsTranslate("VolumeControl", "Volume")
        case "remote": return qsTranslate("RemoteSettings", "Remote control")
        case "room": return qsTranslate("RoomSettings", "Room settings")
        case "scenes": return qsTranslate("Workspace", "Scenes")
        case "schedule": return qsTranslate("SettingsPage", "Meeting schedule")
        case "timer": return qsTranslate("Workspace", "Timer")
        case "yeartext": return qsTranslate("SettingsPage", "Annual text")
        case "zoom": return qsTranslate("SettingsPage", "Zoom Meetings")
        }
        const dot = key.indexOf(".")
        const field = key.slice(dot + 1).replace(/_/g, " ")
        return dot < 0 || key.startsWith("options.") ? field : label(key.slice(0, dot)) + " · " + field
    }

    ColumnLayout {
        id: summary
        width: details.availableWidth
        spacing: 12
        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            font: Typography.rowStrong
            color: Theme.text
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            text: details.profileName
        }
        DialogMessage {
            Layout.fillWidth: true
            text: qsTr("The file includes theme and composition images, even in hidden layers. Playlists, playback files and credentials are excluded.")
        }
        DialogMessage {
            Layout.fillWidth: true
            visible: details.skipped.length > 0
            text: qsTr("These settings won’t be imported.") + "\n•\u00a0"
                + details.skipped.map(key => details.label(key)).join("\n•\u00a0")
        }
    }
}
