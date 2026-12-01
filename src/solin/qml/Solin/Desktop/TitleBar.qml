import QtQuick

Rectangle {
    id: bar

    required property Window window
    required property var theme
    required property bool extended
    required property bool backEnabled
    required property int buttonWidth
    required property int iconSize
    property Item nextTabItem
    readonly property bool fullScreen: window.visibility === Window.FullScreen
    readonly property bool maximized: window.visibility === Window.Maximized
    readonly property bool windowsCaption: extended && Qt.platform.os === "windows" && !fullScreen
    // Cocoa's traffic lights are at the leading edge. Win32's caption buttons trail.
    readonly property real leadingInset: Math.max(SafeArea.margins.left,
        extended && Qt.platform.os === "osx" && !fullScreen ? 78 : 0)
    readonly property real trailingInset: Math.max(SafeArea.margins.right,
        extended && Qt.platform.os === "windows" && !fullScreen
            ? Math.ceil(bar.height * 4.5) + 8 : 0)
    signal backRequested()

    height: Math.max(36, SafeArea.margins.top)
    color: theme.titlebar

    function toggleMaximized() {
        if (maximized)
            window.showNormal()
        else
            window.showMaximized()
    }

    Item {
        anchors.left: parent.left
        anchors.leftMargin: bar.windowsCaption ? 96 : back.x + back.width
        anchors.right: parent.right
        anchors.rightMargin: bar.windowsCaption ? bar.width - back.x : bar.trailingInset
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        enabled: bar.extended && !bar.fullScreen
        DragHandler {
            target: null
            onActiveChanged: {
                if (active)
                    bar.window.startSystemMove()
            }
        }
        TapHandler { onDoubleTapped: bar.toggleMaximized() }
    }

    ChromeButton {
        id: back
        objectName: "desktopBack"
        x: bar.windowsCaption ? bar.width - bar.trailingInset - width : bar.leadingInset
        width: bar.buttonWidth
        height: parent.height
        glyph: "back"
        text: qsTranslate("MediaDestinationDialog", "Back")
        theme: bar.theme
        iconSize: bar.iconSize
        enabled: bar.backEnabled
        KeyNavigation.priority: KeyNavigation.BeforeItem
        KeyNavigation.tab: bar.nextTabItem
        onClicked: bar.backRequested()
    }

    Text {
        visible: !bar.windowsCaption
        anchors.left: back.right
        anchors.right: parent.right
        anchors.rightMargin: bar.trailingInset + 12
        anchors.verticalCenter: parent.verticalCenter
        text: bar.window.title
        textFormat: Text.PlainText
        elide: Text.ElideRight
        font.pixelSize: 13
        font.weight: Font.DemiBold
        color: bar.theme.textPrimary
    }

    Rectangle {
        anchors.bottom: parent.bottom
        width: parent.width
        height: 1
        color: bar.theme.borderChrome
    }
}
