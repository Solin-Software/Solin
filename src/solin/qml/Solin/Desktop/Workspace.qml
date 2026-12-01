import QtQuick
import Solin.Desktop.Browser
import Solin.Desktop.Timer

Main {
    id: workspace

    required property QtObject desktopSession
    property Item browserPage: null
    property string route: "browser"
    readonly property var routes: ({
        "browser": { header: browserHeader, page: null },
        "timer": { header: timerHeader, page: timerPage }
    })

    selectedDestination: route
    enabledDestinations: Object.keys(routes)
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
        }
    }

    headerComponent: routes[route].header

    Component {
        id: browserHeader
        BrowserHeader {
            page: workspace.browserPage
            theme: workspace.theme
            enabled: !workspace.sidebarActive
            onPreviewRequested: workspace.browserPage.openPreview()
        }
    }
    Component {
        id: timerPage
        TimerPage { timerModel: workspace.desktopSession.timer; theme: workspace.theme }
    }
    Component {
        id: timerHeader
        TimerHeader { timerModel: workspace.desktopSession.timer; theme: workspace.theme }
    }
}
