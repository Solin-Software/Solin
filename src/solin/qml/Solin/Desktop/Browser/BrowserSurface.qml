import QtQuick
import SideView 1.0

SideView {
    objectName: "desktopBrowserSurface"
    required property QtObject session
    required property bool covered

    sessionId: session.sessionId
    sessionDataRoot: session.sessionDataRoot
    url: "about:blank"
    overlayRequested: covered
}
