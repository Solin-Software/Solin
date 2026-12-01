import QtQuick
import QtQuick.Controls.Basic

FocusScope {
    id: page
    objectName: "desktopBrowserPage"

    required property QtObject session
    required property var theme
    required property int coverRequest

    readonly property Item browser: surface.item
    readonly property bool unavailable: !session.registered || surface.status === Loader.Error
        || (browser !== null && browser.initializationState === "error")
    readonly property int readyCoverRequest: coverRequest > 0 && (
        browser === null || (!browser.nativeHostVisible
            && (browser.overlayState === "snapshot" || browser.overlayState === "placeholder"))
    ) ? coverRequest : 0

    property string navigationError: ""

    function navigate(text: string) {
        if (!browser || unavailable)
            return
        const address = session.resolveAddress(text)
        if (address.toString() === "") {
            navigationError = qsTr("Enter a valid URL.")
            return
        }
        navigationError = ""
        browser.url = address
    }

    function openPreview() {
        if (!browser || !browser.capabilities.snapshotStreaming)
            return
        if (!previewWindow.item) {
            previewWindow.setSource(Qt.resolvedUrl("BrowserPreviewWindow.qml"), {
                browser: page.browser,
                theme: Qt.binding(() => page.theme),
                transientParent: page.Window.window
            })
        }
        if (previewWindow.item)
            previewWindow.item.present()
    }

    function closePreview() {
        if (previewWindow.item)
            previewWindow.item.close()
    }

    Loader { id: previewWindow }

    Connections {
        target: page.browser
        function onNavigationStarted() { page.navigationError = "" }
        function onNavigationFailed() { page.navigationError = qsTr("Could not load this page.") }
    }

    Loader {
        id: surface
        anchors.fill: parent
        // Keep the optional import out of the browser page and the workspace.
        Component.onCompleted: {
            if (page.session.registered) {
                setSource(Qt.resolvedUrl("BrowserSurface.qml"), {
                    session: page.session,
                    covered: Qt.binding(() => page.coverRequest > 0)
                })
            }
        }
    }

    Rectangle {
        anchors.fill: parent
        visible: page.unavailable
        color: page.theme.bg

        Label {
            anchors.centerIn: parent
            width: Math.min(420, parent.width - 32)
            text: qsTr("Browser unavailable")
            color: page.theme.textPrimary
            font.pixelSize: 18
            font.weight: Font.DemiBold
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
        }
    }
}
