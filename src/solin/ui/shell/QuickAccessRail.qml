pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Shapes
import QtQuick.Layouts
import "../design"

Item {
    id: rail
    required property list<WorkspaceTool> tools
    required property ToolDock rightDock
    required property ToolDock bottomDock
    required property bool overlayReady
    readonly property bool coveringRight: temporary.visible && overlayReady
    implicitWidth: tools.some(tool => tool.available) ? 48 : 0
    visible: width > 0
    Accessible.role: Accessible.ToolBar
    Accessible.name: qsTr("Quick access")

    // Tools load at their own pace, so only the saved order decides where each tab goes.
    // It covers every tool, including those that are unavailable or still loading.
    required property list<string> order
    signal orderChosen(list<string> keys)
    readonly property list<WorkspaceTool> arranged: {
        const known = order.map(key => tools.find(tool => tool.key === key)).filter(tool => !!tool)
        return [...known, ...tools.filter(tool => !known.includes(tool))]
    }
    readonly property list<WorkspaceTool> pinnedRight: pinned(WorkspaceTool.Right)
    readonly property list<WorkspaceTool> pinnedBottom: pinned(WorkspaceTool.Bottom)
    onPinnedRightChanged: fill(rightDock, pinnedRight)
    onPinnedBottomChanged: fill(bottomDock, pinnedBottom)

    function pinned(placement: int): list<WorkspaceTool> {
        return arranged.filter(tool => tool.available && !tool.embedded && tool.savedDock === placement
                                       && !!(tool.allowedDocks & placement))
    }

    function fill(dock: ToolDock, content: list<WorkspaceTool>) {
        const lostFocus = dock.containsFocus && !!dock.current && !dock.current.available
        dock.tools = content
        if (lostFocus)
            navigation.tabStop?.forceActiveFocus(Qt.TabFocusReason)
    }

    // A newly pinned tool becomes the last tab and the current one.
    function pin(tool: WorkspaceTool, destination: int) {
        for (const dock of [rightDock, bottomDock]) {
            if (dock.placement === destination)
                dock.toolChosen(tool.key)
            else
                dock.release(tool)
        }
        if (destination)
            orderChosen([...arranged.filter(other => other !== tool), tool].map(other => other.key))
        tool.dockRequested(destination)
    }

    function dismissTemporary() {
        temporary.close()
    }

    function focusTool(tool: WorkspaceTool) {
        const entry = column.children.find(item => item instanceof RailEntry && item.modelData === tool)
        entry?.forceActiveFocus(Qt.TabFocusReason)
    }

    function focusDock(tool: WorkspaceTool) {
        for (const dock of [rightDock, bottomDock]) {
            if (dock.visible && dock.current === tool) {
                dock.focusPanel()
                return
            }
        }
        focusTool(tool)
    }

    function move(tool: WorkspaceTool, destination: int, keyboard: bool) {
        if (!tool?.available || tool.embedded || (destination && !(tool.allowedDocks & destination))
                || (destination === WorkspaceTool.Right && !rightDock.fits))
            return
        pin(tool, destination)
        if (temporary.visible) {
            temporary.focusAfterClose = keyboard
            temporary.close()
        } else if (keyboard) {
            focusDock(tool)
        }
    }

    function reveal(tool: WorkspaceTool, keyboard: bool) {
        if (!tool.available) return
        temporary.revealAfterClose = null
        const dock = [rightDock, bottomDock].find(item => item.visible && item.tools.includes(tool))
        // A covered dock cannot accept focus until the flyout has released it.
        if (temporary.visible && keyboard && (tool.embedded || dock)) {
            temporary.revealAfterClose = tool
            temporary.close()
            return
        }
        if (tool.embedded) {
            temporary.close()
            tool.embeddedRequested(keyboard)
            return
        }
        if (dock) {
            dock.toolChosen(tool.key)
            temporary.close()
            if (keyboard) dock.focusPanel()
            return
        }
        temporary.tool = tool
        temporary.open()
        if (temporary.returnButton)
            temporary.forceActiveFocus(Qt.PopupFocusReason)
        if (keyboard)
            temporaryFrame.focusPanel()
    }

    ButtonNavigation {
        id: navigation
        buttons: column.children.filter(item => item instanceof IconButton)
    }
    ColumnLayout {
        id: column
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.margins: 8
        spacing: 4

        Repeater {
            model: rail.tools.filter(tool => !tool.bottom)
            RailEntry {}
        }
        Item { Layout.fillHeight: true }
        Repeater {
            model: rail.tools.filter(tool => tool.bottom)
            RailEntry {}
        }
    }

    component RailEntry: IconButton {
        id: toolButton
        required property WorkspaceTool modelData
        readonly property bool available: modelData.available
        readonly property bool embedded: modelData.embedded
        onEmbeddedChanged: if (embedded && temporary.tool === modelData) temporary.close()
        visible: available
        enabled: available
        onAvailableChanged: {
            if (available || (!activeFocus && temporary.tool !== modelData))
                return
            if (temporary.tool === modelData)
                temporary.close()
            navigation.tabStop?.forceActiveFocus(Qt.TabFocusReason)
        }
        objectName: "quick_" + modelData.glyph
        Layout.preferredWidth: 40
        Layout.preferredHeight: 40
        size: 21
        glyph: modelData.glyph
        readonly property string status: modelData.attention || modelData.activity
        text: status ? modelData.title + " · " + status : modelData.title
        // Accent marks the panel over the workspace. A panel with its own place only
        // needs a quiet reminder, which stays while another panel covers it.
        checked: temporary.visible && temporary.tool === modelData
        readonly property bool inPlace: modelData.embeddedVisible
              || [rail.rightDock, rail.bottomDock].some(dock => dock.visible && dock.tools.includes(modelData))
        readonly property bool showing: checked || modelData.embeddedVisible
              || (!rail.coveringRight && rail.rightDock.visible && rail.rightDock.current === modelData)
              || (rail.bottomDock.visible && rail.bottomDock.current === modelData)
        ink: checked || modelData.activity ? Theme.accent : hovered || visualFocus ? Theme.text : Theme.muted
        focusPolicy: navigation.tabStop === toolButton ? Qt.TabFocus : Qt.NoFocus
        Keys.onPressed: event => {
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space)
                focusReason = Qt.ShortcutFocusReason
            navigation.handle(event)
        }
        Rectangle {
            objectName: "inPlaceMark"
            visible: toolButton.inPlace
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            width: 3
            height: 16
            radius: width / 2
            color: Theme.muted
        }
        Rectangle {
            visible: !!toolButton.modelData.attention
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.margins: 3
            width: 10
            height: 10
            radius: 5
            color: Theme.recording
            border.color: Theme.frame
        }
        Rectangle {
            visible: toolButton.modelData.badge > 0
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            width: Math.max(height, count.implicitWidth + 6)
            height: count.implicitHeight + 2
            radius: height / 2
            color: Theme.accent
            border.color: Theme.frame
            Label {
                id: count
                anchors.centerIn: parent
                text: toolButton.modelData.badge > 99 ? "99+" : toolButton.modelData.badge
                font: Typography.captionStrong
                color: Theme.accentText
                Accessible.ignored: true
            }
        }
        Accessible.expanded: showing
        Accessible.expandable: true
        onClicked: {
            if (temporary.visible)
                temporary.returnButton = toolButton
            forceActiveFocus(visualFocus ? Qt.TabFocusReason : Qt.MouseFocusReason)
            if (checked)
                temporary.close()
            else
                rail.reveal(modelData, visualFocus)
        }
    }

    PanelFlyout {
        id: temporary
        // The same outline defines shading, modal blocking and outside dismissal.
        Overlay.modal: Shape {
            id: scrim
            containsMode: Shape.FillContains
            ShapePath {
                strokeWidth: -1
                fillColor: temporary.scrimColor
                PathRectangle {
                    y: scrim.height - rail.height
                    width: scrim.width - rail.width
                    height: rail.height
                }
            }
        }
        property WorkspaceTool tool
        // Anchor to the rail even when the panel beneath it is already docked.
        x: -width
        y: 0
        width: Math.min(Theme.panelMaxWidth, rail.x)
        height: rail.height
        // Qt remembers the original opener even after switching tools in place.
        property Item returnButton
        property WorkspaceTool revealAfterClose
        property bool focusAfterClose: false
        onClosed: {
            const previous = tool
            const next = revealAfterClose
            tool = null
            revealAfterClose = null
            if (next)
                rail.reveal(next, true)
            else if (focusAfterClose && previous)
                rail.focusDock(previous)
            else if (returnButton?.enabled && navigation.focusedIndex >= 0)
                returnButton.forceActiveFocus(Qt.MouseFocusReason)
            returnButton = null
            focusAfterClose = false
        }
        closePolicy: Popup.CloseOnPressOutside | (temporaryFrame.canGoBack ? 0 : Popup.CloseOnEscape)
        background: Rectangle {
            color: Theme.surface
            Rectangle { height: parent.height; width: 1; color: Theme.line }
        }
        contentItem: ToolFrame {
            id: temporaryFrame
            visible: rail.overlayReady
            current: temporary.tool
            tools: current ? [current] : []
            placement: WorkspaceTool.Temporary
            canPinRight: rail.rightDock.fits
            onDismissed: temporary.close()
            onMoveRequested: (destination, keyboard) => rail.move(current, destination, keyboard)
        }
    }
}
