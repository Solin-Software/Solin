import QtQuick
import QtQuick.Controls.Basic

Window {
    id: root
    objectName: "desktopMain"

    width: 1100
    height: 720
    minimumWidth: 360
    minimumHeight: 400
    visible: true
    title: qsTranslate("MainWindow", "Solin")
    flags: Qt.Window | Qt.WindowTitleHint | Qt.WindowSystemMenuHint
        | Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint | Qt.WindowCloseButtonHint
        | (extendedTitleBar ? Qt.ExpandedClientAreaHint | Qt.NoTitleBarBackgroundHint : 0)
    color: theme.bg

    // A composition may bind selectedDestination to its router and supply the
    // active page and header. Standalone navigation uses the internal selection.
    property string selectedDestination: drawer.destination
    property list<string> enabledDestinations: destinations.map(destination => destination.route)
    property bool profileEnabled: true
    property string profileName: ""
    property Component pageComponent
    property Component headerComponent
    property bool pageCanGoBack: false
    property bool navigationEnabled: true
    property bool reduceMotion: false
    property bool extendedTitleBar: Qt.platform.os === "windows" || Qt.platform.os === "osx"
    // A bare engine follows the system palette. The app supplies its Solin tokens.
    property var theme: ({
        bg: systemPalette.base,
        surfaceChrome: systemPalette.window,
        titlebar: systemPalette.window,
        borderChrome: systemPalette.mid,
        hover: Qt.tint(systemPalette.window, Qt.alpha(systemPalette.windowText, 0.08)),
        hoverStrong: Qt.tint(systemPalette.window, Qt.alpha(systemPalette.windowText, 0.16)),
        textPrimary: systemPalette.windowText,
        textSecondary: systemPalette.windowText,
        accent: systemPalette.highlight,
        accentText: systemPalette.windowText,
        accentMuted: Qt.tint(systemPalette.window, Qt.alpha(systemPalette.highlight, 0.30)),
        accentTint: Qt.tint(systemPalette.window, Qt.alpha(systemPalette.highlight, 0.14))
    })

    // Native hosts set this before opening. Acknowledge the current request after
    // installing a snapshot or placeholder. Request zero releases the cover.
    property bool overlayCoverRequired: false
    readonly property int overlayCoverRequest: drawer.active ? drawer.coverRequest : 0
    function acknowledgeOverlayCover(request: int) {
        if (request > 0 && request === overlayCoverRequest)
            drawer.coverReady = true
    }

    readonly property bool sidebarOpen: drawer.open
    readonly property bool sidebarActive: drawer.active
    readonly property int railWidth: 52
    readonly property int drawerWidth: 208
    readonly property int iconSize: 18
    readonly property int rowHeight: 40
    readonly property var destinations: [
        { route: "meetings", label: qsTranslate("MainWindow", "Meetings") },
        { route: "browser", label: qsTranslate("MainWindow", "Browser") },
        { route: "scenes", label: qsTranslate("MainWindow", "Scenes") },
        { route: "timer", label: qsTranslate("MainWindow", "Timer") },
        { route: "playlists", label: qsTranslate("MainWindow", "Playlists") },
        { route: "library", label: qsTranslate("MainWindow", "Library") },
        { route: "talk-theme", label: qsTranslate("MainWindow", "Talk theme") },
        { route: "wifi", label: qsTranslate("MainWindow", "Receive via Wi-Fi") },
        { route: "settings", label: qsTranslate("MainWindow", "Settings"), footer: true }
    ]
    readonly property bool canGoBack: sidebarActive || (navigationEnabled && pageCanGoBack)
    // The launcher can supply the platform bindings with bare Backspace removed.
    property var backShortcuts: Qt.platform.os === "osx"
        ? ["Ctrl+[", "Back"] : ["Alt+Left", "Back"]

    signal destinationRequested(string destination)
    signal profileRequested()
    signal backRequested()

    SystemPalette { id: systemPalette }

    function openSidebar() {
        if (!navigationEnabled || drawer.open || drawer.afterClose)
            return
        if (!drawer.active) {
            drawer.coverReady = false
            drawer.coverRequest = overlayCoverRequired ? ++drawer.generation : 0
        }
        menu.forceActiveFocus(Qt.OtherFocusReason)
        drawer.open = true
    }

    function closeSidebar() {
        if (!drawer.open)
            return
        menu.forceActiveFocus(Qt.OtherFocusReason)
        drawer.open = false
    }

    function goBack() {
        if (sidebarActive)
            closeSidebar()
        else if (canGoBack)
            backRequested()
    }

    onNavigationEnabledChanged: if (!navigationEnabled) closeSidebar()

    QtObject {
        id: drawer
        property string destination: "meetings"
        property bool open: false
        property int generation: 0
        property int coverRequest: 0
        property bool coverReady: false
        property var afterClose: null
        readonly property bool active: open || animation.running || progress > 0
        readonly property bool reveal: open && (coverRequest === 0 || coverReady)
        property real progress: reveal ? 1 : 0

        function runAfterClose(action: var) {
            if (afterClose)
                return
            if (!active) {
                action()
                return
            }
            afterClose = action
            root.closeSidebar()
        }

        function dispatchAfterClose() {
            if (!active && afterClose) {
                const action = afterClose
                afterClose = null
                action()
            }
        }
        // Propagate the zero cover request to the old page before changing routes.
        onActiveChanged: if (!active && afterClose) Qt.callLater(dispatchAfterClose)
        onRevealChanged: {
            if (reveal)
                sidebar.focusCurrent()
        }

        Behavior on progress {
            enabled: !root.reduceMotion
            NumberAnimation {
                id: animation
                duration: 180
                easing.type: Easing.OutCubic
            }
        }
    }

    Shortcut {
        sequences: root.backShortcuts
        enabled: root.canGoBack
        autoRepeat: false
        onActivated: root.goBack()
    }

    Shortcut {
        sequence: "Escape"
        enabled: root.sidebarActive
        onActivated: root.closeSidebar()
    }

    Item {
        id: shell
        anchors.fill: parent

        TitleBar {
            id: titleBar
            width: parent.width
            window: root
            theme: root.theme
            extended: root.extendedTitleBar
            backEnabled: root.canGoBack
            buttonWidth: root.railWidth
            iconSize: root.iconSize
            nextTabItem: menu
            onBackRequested: root.goBack()
        }

        Rectangle {
            anchors.top: titleBar.bottom
            width: parent.width
            height: root.rowHeight
            color: root.theme.surfaceChrome
        }

        Loader {
            id: header
            objectName: "desktopHeader"
            x: root.railWidth
            y: titleBar.height
            width: shell.width - x
            height: root.rowHeight
            clip: true
            sourceComponent: root.headerComponent
        }

        Loader {
            id: page
            objectName: "desktopPage"
            x: header.x
            y: header.y + header.height
            width: header.width
            height: shell.height - y
            clip: true
            sourceComponent: root.pageComponent
        }

        Rectangle {
            x: header.x
            y: page.y - 1
            width: header.width
            height: 1
            color: root.theme.borderChrome
        }

        // This sibling intercepts Quick events over both slots without changing
        // their geometry or asking the active page to disable its controls.
        MouseArea {
            anchors.top: header.top
            anchors.left: header.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            visible: root.sidebarActive
            acceptedButtons: Qt.AllButtons
            preventStealing: true
            property point pressPosition
            property bool dragged: false
            onPressed: mouse => {
                pressPosition = Qt.point(mouse.x, mouse.y)
                dragged = false
            }
            onPositionChanged: mouse => {
                if (pressed && Math.hypot(mouse.x - pressPosition.x, mouse.y - pressPosition.y)
                    >= Qt.styleHints.startDragDistance)
                    dragged = true
            }
            onClicked: mouse => {
                if (!dragged && mouse.button === Qt.LeftButton)
                    root.closeSidebar()
            }
            onWheel: wheel => { wheel.accepted = true }
        }

        Sidebar {
            id: sidebar
            objectName: "desktopSidebar"
            anchors.top: page.top
            anchors.bottom: parent.bottom
            width: root.railWidth + (root.drawerWidth - root.railWidth) * drawer.progress
            railWidth: root.railWidth
            rowHeight: root.rowHeight
            iconSize: root.iconSize
            theme: root.theme
            destinations: root.destinations
            selectedDestination: root.selectedDestination
            enabledDestinations: root.enabledDestinations
            profileEnabled: root.profileEnabled
            profileName: root.profileName
            expanded: drawer.progress > 0
            trapFocus: root.sidebarActive
            menuButton: menu
            enabled: root.navigationEnabled
            onDestinationRequested: destination => {
                drawer.runAfterClose(() => {
                    drawer.destination = destination
                    root.destinationRequested(destination)
                })
            }
            onProfileRequested: drawer.runAfterClose(() => root.profileRequested())
        }

        ChromeButton {
            id: menu
            objectName: "desktopMenu"
            y: header.y
            width: root.railWidth
            height: root.rowHeight
            text: root.sidebarOpen ? qsTranslate("MainWindow", "Collapse sidebar")
                : qsTranslate("MainWindow", "Expand sidebar")
            glyph: "menu"
            theme: root.theme
            iconSize: root.iconSize
            enabled: root.navigationEnabled
            KeyNavigation.priority: KeyNavigation.BeforeItem
            KeyNavigation.tab: root.sidebarActive ? sidebar.nextAction(-1, 1) : null
            KeyNavigation.backtab: root.sidebarActive ? sidebar.nextAction(sidebar.actionCount, -1) : null
            onClicked: {
                if (root.sidebarOpen)
                    root.closeSidebar()
                else
                    root.openSidebar()
            }
        }

    }
}
