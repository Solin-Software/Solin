import QtQuick
import SideView

// One native session view per visited tab. A pending reload belongs to this document.
SideView {
    id: view
    required property var owner
    required property string tabKey
    required property string initialUrl
    readonly property bool pinned: owner.browser.pinned === tabKey
    readonly property bool available: initializationState === "ready"
    readonly property string caption: title || url.toString()
    property int pendingClear: 0
    property string clearingUrl
    property bool highlight: false
    property bool spotlight: false
    property string warning

    sessionId: owner.browser.sessionId
    sessionDataRoot: owner.browser.sessionRoot
    reloadShortcutsEnabled: true
    projectionMaxWidth: 1920
    projectionMaxHeight: 1080
    projectionMaxFps: 30
    overlayRequested: visible && (owner.occluded || owner.cropping || owner.browser.media.active)
    zoomFactor: owner.preferences.browserZoom
    onZoomFactorChanged: factor => {
        if (visible && available)
            owner.preferences.setBrowserZoom(factor)
    }
    Component.onCompleted: url = initialUrl
    function refresh(clearSite: bool) {
        if (!available || pendingClear)
            return
        warning = ""
        if (!clearSite) {
            reload()
            return
        }
        clearingUrl = url.toString()
        pendingClear = clearSiteCookies()
        if (!pendingClear)
            warning = qsTr("Could not clear cookies for this site.")
    }
    onReloadRequested: clearSite => {
        if (visible && owner.interactive)
            refresh(clearSite)
    }
    onSiteCookiesCleared: requestId => {
        if (requestId !== pendingClear)
            return
        pendingClear = 0
        if (url.toString() === clearingUrl)
            reload()
    }
    onSiteCookiesFailed: requestId => {
        if (requestId === pendingClear) {
            pendingClear = 0
            warning = qsTr("Could not clear cookies for this site.")
        }
    }
    onNavigationStarted: {
        spotlight = false
        pendingClear = 0
        warning = ""
    }
    readonly property var actionLabels: [qsTr("Image"), qsTr("Video")]
    function updateDocument() {
        if (available && !loading)
            runJavaScript(owner.browser.script(highlight, spotlight, pinned, actionLabels[0], actionLabels[1]))
    }
    onActionLabelsChanged: updateDocument()
    onPinnedChanged: updateDocument()
    onHighlightChanged: updateDocument()
    onSpotlightChanged: updateDocument()
    onNavigationFinished: updateDocument()
    onNavigationFailed: warning = qsTr("Page could not be loaded.")
    onScriptMessageReceived: message => {
        if (!visible || !owner.interactive || owner.web !== view)
            return
        // A document can only request the visual effect on its own surface.
        if (message === "solin.pointer.control")
            owner.controlTapped()
        else if (message === "solin.pointer.cancel")
            owner.cancelControlTap()
        else
            owner.browser.offerFromPage(message)
    }
    onNewWindowRequested: target => {
        if (visible && owner.interactive && /^https?:\/\//i.test(target))
            owner.openTab(owner.browser.resolve(target))
    }
    onDownloadRequested: target => {
        if (visible && owner.interactive && !owner.browser.media.offer(target, "", ""))
            warning = qsTr("This download is unavailable.")
    }
    onProjectionFailed: if (pinned) owner.browser.captureError()
    onCaptionChanged: if (caption) owner.renameTab(tabKey, caption)
    onOverlayStateChanged: {
        if (overlayState === "placeholder" && visible && owner.cropping)
            owner.cancelCrop(true)
    }
    onNativeHostVisibleChanged: {
        if (!nativeHostVisible && pinned && !capabilities.hiddenCapture && !owner.cropping)
            owner.browser.captureError()
    }
}
