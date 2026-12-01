import QtQuick
import SideView 1.0

Window {
    id: preview
    objectName: "desktopBrowserPreviewWindow"

    required property Item browser
    required property var theme

    width: 760
    height: 480
    minimumWidth: 320
    minimumHeight: 200
    color: theme.bg
    title: qsTranslate("MainWindow", "Browser") + " — "
        + qsTranslate("MonitorManagerPopup", "Windowed Preview")

    function present() {
        if (visibility === Window.Minimized)
            showNormal()
        else
            show()
        raise()
        requestActivate()
    }

    // This is a local view of the browser's existing frame producer.
    // SideView owns capture demand, platform capabilities and last-frame retention.
    SideViewProjection {
        objectName: "desktopBrowserPreviewSurface"
        anchors.fill: parent
        source: preview.browser
    }
}
