import QtQuick
import Solin.Desktop.Browser

Main {
    id: workspace

    required property QtObject browserSession
    property Item browserPage: null

    selectedDestination: "browser"
    enabledDestinations: ["browser"]
    profileEnabled: false
    overlayCoverRequired: browserPage !== null
    onClosing: if (browserPage) browserPage.closePreview()

    pageComponent: BrowserPage {
        id: page
        session: workspace.browserSession
        theme: workspace.theme
        coverRequest: workspace.overlayCoverRequest
        onReadyCoverRequestChanged: workspace.acknowledgeOverlayCover(readyCoverRequest)
        Component.onCompleted: workspace.browserPage = page
    }

    headerComponent: BrowserHeader {
        page: workspace.browserPage
        theme: workspace.theme
        enabled: !workspace.sidebarActive
        onPreviewRequested: workspace.browserPage.openPreview()
    }
}
