pragma ComponentBehavior: Bound
import QtQuick
import "../design"

Item {
    id: dock
    required property int placement
    property bool canPinRight: true
    property bool covered: false
    readonly property bool sideways: placement === WorkspaceTool.Right

    // The saved extent survives a lack of space. Zero follows the largest size.
    // Only a completed adjustment by the user replaces it.
    required property int minimumExtent
    required property int maximumExtent
    required property int availableExtent
    property int preferredExtent: 0
    readonly property bool fits: resizer.fits
    readonly property int extent: resizer.value
    readonly property int gap: 4
    readonly property int thickness: visible ? extent + gap : 0
    signal extentChosen(int extent)

    property list<WorkspaceTool> tools
    // The saved choice outlives a tool that is still loading or leaves for a while,
    // such as one hosted by the open page.
    property string chosen
    signal toolChosen(string key)
    readonly property WorkspaceTool current: tools.find(tool => tool.key === chosen) ?? tools[0] ?? null
    readonly property bool containsFocus: frame.activeFocus
    readonly property bool canGoBack: containsFocus && frame.canGoBack
    function back(reason: int) { frame.back(reason) }
    function focusPanel() { frame.focusPanel() }
    signal moveRequested(WorkspaceTool tool, int destination, bool keyboard)
    signal returnRequested(WorkspaceTool tool)

    Keys.onShortcutOverride: event => {
        if (event.key === Qt.Key_Escape && !event.modifiers)
            event.accepted = true
    }
    Keys.onEscapePressed: event => {
        if (!event.isAutoRepeat)
            returnRequested(current)
    }

    // Unpinning the current tab reveals its neighbor.
    function release(tool: WorkspaceTool) {
        if (current !== tool)
            return
        const index = tools.indexOf(tool)
        toolChosen((tools[index + 1] ?? tools[index - 1])?.key ?? "")
    }

    visible: current !== null && fits
    clip: true

    Rectangle {
        id: surface
        anchors.fill: parent
        anchors.leftMargin: dock.sideways ? dock.gap : 0
        // Clip the border on edges that meet the window frame.
        anchors.topMargin: dock.sideways ? -border.width : dock.gap
        anchors.bottomMargin: -border.width
        topLeftRadius: dock.sideways ? 0 : Theme.radius
        topRightRadius: topLeftRadius
        color: Theme.frame
        border.width: 1
        border.color: Theme.line
    }
    ToolFrame {
        id: frame
        visible: !dock.covered
        anchors.fill: surface
        anchors.margins: surface.border.width
        canPinRight: dock.canPinRight
        placement: dock.placement
        tools: dock.tools
        current: dock.visible ? dock.current : null
        onSelected: tool => dock.toolChosen(tool.key)
        onMoveRequested: (destination, keyboard) => dock.moveRequested(current, destination, keyboard)
        onDismissed: keyboard => dock.moveRequested(current, WorkspaceTool.Temporary, keyboard)
    }
    PanelResizer {
        id: resizer
        objectName: dock.sideways ? "resizeRightPanel" : "resizeBottomPanel"
        width: dock.sideways ? implicitWidth : dock.width
        height: dock.sideways ? dock.height : implicitHeight
        horizontal: !dock.sideways
        gap: dock.gap
        preferredValue: dock.preferredExtent
        minimumValue: dock.minimumExtent
        maximumExtent: dock.maximumExtent
        availableExtent: dock.availableExtent
        title: dock.current?.title ?? ""
        onChosen: size => dock.extentChosen(size)
    }
}
