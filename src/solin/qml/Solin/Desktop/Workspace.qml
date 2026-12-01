import QtQuick
import Solin.Desktop.Browser
import Solin.Desktop.Library
import Solin.Desktop.Meetings
import Solin.Desktop.Playlists
import Solin.Desktop.Scenes
import Solin.Desktop.Settings
import Solin.Desktop.Theme
import Solin.Desktop.Timer

Main {
    id: workspace

    required property QtObject desktopSession
    theme: desktopSession.settings.palette
    reduceMotion: desktopSession.settings.reduceMotion
    property Item browserPage: null
    property Item currentPage: null
    property QtObject projectionCommand: null
    property string route: "browser"
    readonly property var routes: ({
        "browser": { header: browserHeader, page: null },
        "library": { header: libraryHeader, page: libraryPage },
        "meetings": { header: meetingsHeader, page: meetingsPage },
        "playlists": { header: playlistsHeader, page: playlistsPage },
        "scenes": { header: scenesHeader, page: scenesPage },
        "settings": { header: settingsHeader, page: settingsPage },
        "talk-theme": { header: themeHeader, page: themePage },
        "timer": { header: timerHeader, page: timerPage }
    })

    selectedDestination: route
    enabledDestinations: Object.keys(routes)
    pageCanGoBack: currentPage?.canGoBack === true
    onBackRequested: if (pageCanGoBack) currentPage.goBack()
    onDestinationRequested: destination => route = destination
    profileEnabled: false
    overlayCoverRequired: route === "browser" && browserPage !== null
    onClosing: if (browserPage) browserPage.closePreview()

    pageComponent: Item {
        // The native browser owns an interactive document and may be feeding an output.
        // Keep its viewport and session alive across destination changes.
        BrowserPage {
            id: browser
            anchors.fill: parent
            visible: workspace.route === "browser"
            session: workspace.desktopSession.browser
            theme: workspace.theme
            coverRequest: visible ? workspace.overlayCoverRequest : 0
            onReadyCoverRequestChanged: workspace.acknowledgeOverlayCover(readyCoverRequest)
            Component.onCompleted: workspace.browserPage = browser
        }
        Loader {
            anchors.fill: parent
            sourceComponent: workspace.routes[workspace.route].page
            onItemChanged: workspace.currentPage = item
        }
    }

    headerComponent: routes[route].header

    Component {
        id: browserHeader
        BrowserHeader {
            page: workspace.browserPage
            theme: workspace.theme
            projection: workspace.projectionCommand
            enabled: !workspace.sidebarActive
            onPreviewRequested: workspace.browserPage.openPreview()
            onProjectionRequested: browser => {
                workspace.projectionCommand = workspace.desktopSession.browserProgram
                acquisitionFailed = !workspace.projectionCommand
                if (workspace.projectionCommand)
                    workspace.projectionCommand.start(browser)
            }
        }
    }
    Component {
        id: meetingsPage
        MeetingsPage {
            meetingsModel: workspace.desktopSession.meetings
            theme: workspace.theme
            readonly property bool canGoBack: meetingsModel.canGoBack
            function goBack() { meetingsModel.goBack() }
        }
    }
    Component {
        id: meetingsHeader
        MeetingsHeader { meetingsModel: workspace.desktopSession.meetings; theme: workspace.theme }
    }
    Component {
        id: playlistsPage
        PlaylistsPage { playlistModel: workspace.desktopSession.playlists; theme: workspace.theme }
    }
    Component {
        id: playlistsHeader
        PlaylistsHeader { page: workspace.currentPage; theme: workspace.theme }
    }
    Component {
        id: settingsPage
        SettingsPage { settingsModel: workspace.desktopSession.settings; theme: workspace.theme }
    }
    Component {
        id: settingsHeader
        SettingsHeader { theme: workspace.theme }
    }
    Component {
        id: timerPage
        TimerPage { timerModel: workspace.desktopSession.timer; theme: workspace.theme }
    }
    Component {
        id: timerHeader
        TimerHeader { timerModel: workspace.desktopSession.timer; theme: workspace.theme }
    }
    Component {
        id: libraryPage
        LibraryPage { library: workspace.desktopSession.library; theme: workspace.theme }
    }
    Component {
        id: libraryHeader
        LibraryHeader { library: workspace.desktopSession.library; theme: workspace.theme }
    }
    Component {
        id: scenesPage
        ScenesPage { sceneModel: workspace.desktopSession.scenes; theme: workspace.theme }
    }
    Component {
        id: scenesHeader
        ScenesHeader { page: workspace.currentPage; theme: workspace.theme }
    }
    Component {
        id: themePage
        ThemePage { session: workspace.desktopSession.talkTheme; theme: workspace.theme }
    }
    Component {
        id: themeHeader
        ThemeHeader {
            session: workspace.desktopSession.talkTheme
            theme: workspace.theme
            actionsEnabled: workspace.currentPage !== null && !workspace.sidebarActive
            onSaveAsRequested: workspace.currentPage.openSaveAs()
            onExportRequested: workspace.currentPage.openExport()
            onProjectRequested: workspace.currentPage.projectImage()
        }
    }
}
