pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Shapes
import "../design"

FocusScope {
    id: workspaceRoot
    // Complete only in-flight loaders while their session context is still valid.
    // Cancelling midway can leave deferred controls pending at engine destruction.
    property bool retiring: false
    Component.onDestruction: retiring = true
    // Reordering the menu later must not replace the open page.
    Component.onCompleted: pages.currentIndex = sections.indexOf(sidebar.first)
    required property bool navigationBlocked
    required property bool shortcutsBlocked
    readonly property StackView stack: pages.currentStack
    readonly property bool busy: stack?.busy ?? false
    required property string footerDescription
    required property string footerText
    signal footerRequested(Item button)
    required property Component footerIcon
    required property list<Section> sections
    property list<string> sidebarOrder
    readonly property SidebarLayout sidebar: SidebarLayout {
        sections: workspaceRoot.sections
        saved: workspaceRoot.sidebarOrder
    }
    property list<WorkspaceTool> tools
    property alias bottomBar: dock.sourceComponent
    readonly property AppPage activePage: pages.currentPage
    property alias rightPanelWidth: sideDock.preferredExtent
    property alias bottomPanelHeight: lowerDock.preferredExtent
    signal rightPanelWidthChosen(int width)
    signal bottomPanelHeightChosen(int height)
    property alias rightPanelTool: sideDock.chosen
    property alias bottomPanelTool: lowerDock.chosen
    signal rightPanelToolChosen(string key)
    signal bottomPanelToolChosen(string key)
    property list<string> panelOrder
    signal panelOrderChosen(list<string> keys)

    function pinTool(tool: WorkspaceTool, destination: int) {
        quick.pin(tool, destination)
    }

    function dismissTool() {
        quick.dismissTemporary()
    }

    function revealTool(tool: WorkspaceTool) {
        quick.reveal(tool, true)
    }

    function selectSection(index: int, keyboard: bool) {
        if (navigationBlocked)
            return
        rail.expanded = false
        if (index === pages.currentIndex) {
            pages.returnToRoot(index)
            activePage?.resetRequested()
        } else {
            if (activePage && !activePage.retainOnSectionChange)
                dismiss(activePage)
            pages.currentIndex = index
        }
        if (!keyboard)
            stack.forceActiveFocus(Qt.MouseFocusReason)
    }

    function returnToSection(index: int) {
        if (navigationBlocked) return
        pages.returnToRoot(index)
        if (index !== pages.currentIndex)
            selectSection(index, false)
    }

    // An explicit destination replaces the section's previous detail.
    function openSectionDetail(index: int, page: Component, properties) {
        if (navigationBlocked)
            return
        returnToSection(index)
        push(page, properties)
    }

    readonly property bool menuOpen: rail.expanded
    readonly property bool overlayActive: shortcutsBlocked || rail.reveal > 0
    readonly property ToolDock historyDock: sideDock.canGoBack ? sideDock : lowerDock.canGoBack ? lowerDock : null
    readonly property bool hasHistory: !!historyDock || (stack?.depth ?? 0) > 1 || (activePage?.canGoBack ?? false)

    function push(page: Component, properties = {}, transition = StackView.PushTransition) {
        if (!navigationBlocked)
            stack.pushItem(page, properties, transition)
    }

    function dismiss(page: AppPage) {
        if (stack.currentItem === page && stack.depth > 1)
            stack.popCurrentItem(StackView.Immediate)
    }

    function back(reason: int) {
        if (navigationBlocked)
            return
        if (rail.expanded)
            rail.expanded = false
        else if (historyDock)
            historyDock.back(reason)
        else if (activePage?.canGoBack)
            activePage.backRequested(reason)
        else if (stack.depth > 1)
            stack.popCurrentItem()
    }

    Rectangle {
        id: workspace
        anchors.fill: parent
        color: Theme.frame

        Rectangle {
            id: pageArea
            anchors.left: rail.right
            anchors.right: sideDock.left
            anchors.top: parent.top
            anchors.bottom: lowerDock.top
            topLeftRadius: Theme.radius
            color: Theme.surface
        }
        SideBar {
            id: rail
            overlayReady: workspaceRoot.activePage?.overlayReady ?? true
            z: 2
            footerDescription: workspaceRoot.footerDescription
            footerText: workspaceRoot.footerText
            onFooterRequested: button => workspaceRoot.footerRequested(button)
            footerIcon: workspaceRoot.footerIcon
            height: parent.height
            sections: workspaceRoot.sections
            layout: workspaceRoot.sidebar
            selected: pages.currentIndex
            onNavigate: (index, keyboard) => workspaceRoot.selectSection(index, keyboard)
        }

        SectionHost {
            id: pages
            retiring: workspaceRoot.retiring
            anchors.fill: pageArea
            anchors.bottomMargin: dock.height
            focus: true
            clip: true
            sections: workspaceRoot.sections
        }

        Loader {
            id: dock
            asynchronous: !workspaceRoot.retiring
            anchors.left: pageArea.left
            anchors.right: pageArea.right
            anchors.bottom: pageArea.bottom
            height: (item as Item)?.implicitHeight ?? 0
        }

        // Round the workspace edge even when page content or the player paints over the background.
        component PageCorner: Shape {
            width: Theme.radius
            height: width
            preferredRendererType: Shape.CurveRenderer
            Accessible.ignored: true

            ShapePath {
                strokeColor: "transparent"
                fillColor: Theme.frame
                PathArc {
                    x: Theme.radius
                    y: Theme.radius
                    radiusX: Theme.radius
                    radiusY: Theme.radius
                    direction: PathArc.Counterclockwise
                }
                PathLine { x: 0; y: Theme.radius }
            }
        }
        PageCorner {
            visible: lowerDock.visible
            anchors.left: pageArea.left
            anchors.bottom: pageArea.bottom
        }
        PageCorner {
            visible: lowerDock.visible
            anchors.right: pageArea.right
            anchors.bottom: pageArea.bottom
            rotation: -90
        }
        PageCorner {
            visible: sideDock.visible
            anchors.right: pageArea.right
            anchors.top: pageArea.top
            rotation: 180
        }

        QuickAccessRail {
            id: quick
            anchors.right: parent.right
            height: parent.height
            tools: workspaceRoot.tools
            order: workspaceRoot.panelOrder
            onOrderChosen: keys => workspaceRoot.panelOrderChosen(keys)
            rightDock: sideDock
            bottomDock: lowerDock
            overlayReady: workspaceRoot.activePage?.overlayReady ?? true
        }
        ToolDock {
            id: sideDock
            placement: WorkspaceTool.Right
            covered: quick.coveringRight
            anchors.right: quick.left
            width: thickness
            height: parent.height
            minimumExtent: 288
            maximumExtent: Theme.panelMaxWidth
            // Leave the page the space it has in the smallest window.
            availableExtent: workspace.width - gap - (workspace.Window.window?.minimumWidth ?? 0)
            onExtentChosen: extent => workspaceRoot.rightPanelWidthChosen(extent)
            onToolChosen: key => workspaceRoot.rightPanelToolChosen(key)
            onMoveRequested: (tool, destination, keyboard) => quick.move(tool, destination, keyboard)
            onReturnRequested: tool => quick.focusTool(tool)
        }
        ToolDock {
            id: lowerDock
            placement: WorkspaceTool.Bottom
            canPinRight: sideDock.fits
            anchors.left: rail.right
            anchors.right: sideDock.left
            anchors.bottom: parent.bottom
            height: thickness
            minimumExtent: 168
            maximumExtent: 220
            availableExtent: Math.max(184, Math.round(workspace.height * 0.28))
            onExtentChosen: extent => workspaceRoot.bottomPanelHeightChosen(extent)
            onToolChosen: key => workspaceRoot.bottomPanelToolChosen(key)
            onMoveRequested: (tool, destination, keyboard) => quick.move(tool, destination, keyboard)
            onReturnRequested: tool => quick.focusTool(tool)
        }

        // Block the page and its bottom bar while the menu is open.
        MouseArea {
            anchors.fill: parent
            anchors.leftMargin: rail.width
            opacity: rail.expanded && rail.overlayReady ? 1 : 0
            visible: rail.expanded || opacity > 0
            hoverEnabled: true
            acceptedButtons: Qt.AllButtons
            onClicked: rail.expanded = false
            onWheel: event => event.accepted = true
            Behavior on opacity { NumberAnimation { duration: Theme.fast } }

            Rectangle {
                anchors.fill: parent
                color: Theme.overlayScrim
            }
        }
    }
}
