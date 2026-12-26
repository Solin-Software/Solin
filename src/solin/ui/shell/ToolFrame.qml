pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Templates as T
import QtQuick.Layouts
import "../design"

FocusScope {
    id: frame
    required property list<WorkspaceTool> tools
    required property WorkspaceTool current
    required property int placement
    property bool canPinRight: true
    signal selected(WorkspaceTool tool)
    signal moveRequested(int destination, bool keyboard)
    signal dismissed(bool keyboard)
    readonly property ToolPanel panel: loader.item as ToolPanel
    readonly property bool canGoBack: panel?.canGoBack ?? false

    // A pending command can disable its button or rebuild its delegate. Qt restores
    // focus with OtherFocusReason. Preserve keyboard cues only while inside this panel.
    property bool keyboardFocus: false
    readonly property T.AbstractButton focusedButton: activeFocus
        ? Window.window?.activeFocusItem as T.AbstractButton : null
    onActiveFocusChanged: if (!activeFocus) keyboardFocus = false
    onFocusedButtonChanged: {
        if (keyboardFocus && focusedButton?.focusReason === Qt.OtherFocusReason)
            focusedButton.focusReason = Qt.TabFocusReason
        if (focusedButton)
            keyboardFocus = focusedButton.visualFocus
    }
    Connections {
        target: frame.focusedButton
        function onVisualFocusChanged() {
            if (frame.focusedButton?.activeFocus)
                frame.keyboardFocus = frame.focusedButton.visualFocus
        }
    }

    Binding {
        target: frame.panel
        property: "placement"
        value: frame.placement
        when: !!frame.panel
    }

    function focusPanel() {
        const target = canGoBack ? backButton : panel?.entryFocus
        if (target?.visible && target.enabled)
            target.forceActiveFocus(Qt.TabFocusReason)
        else
            closeButton.forceActiveFocus(Qt.TabFocusReason)
    }

    function back(reason: int) {
        if (!canGoBack)
            return
        panel.backRequested()
        const target = panel?.returnFocus
        if (target?.visible && target.enabled)
            target.forceActiveFocus(reason)
    }

    onCanGoBackChanged: if (canGoBack) backButton.forceActiveFocus(Qt.TabFocusReason)
    Keys.onPressed: event => {
        if (canGoBack && (event.key === Qt.Key_Escape || event.matches(StandardKey.Back))) {
            event.accepted = true
            if (!event.isAutoRepeat)
                back(Qt.ShortcutFocusReason)
        }
    }

    component HeaderButton: IconButton {
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: frame.canGoBack || frame.tools.length > 1 ? 4 : 16
            Layout.rightMargin: 8
            Layout.preferredHeight: frame.placement === WorkspaceTool.Bottom
                                    ? 52 : Theme.pageHeaderHeight - divider.implicitHeight
            spacing: 2
            HeaderButton {
                id: backButton
                objectName: "toolBack"
                visible: frame.canGoBack
                glyph: "chevron-left"
                text: qsTranslate("WindowHeader", "Back")
                onClicked: frame.back(visualFocus ? Qt.TabFocusReason : Qt.MouseFocusReason)
            }
            Label {
                visible: frame.canGoBack || frame.tools.length < 2
                text: frame.canGoBack ? frame.panel.detailTitle : frame.current?.title ?? ""
                textFormat: Text.PlainText
                font: Typography.groupTitle
                color: Theme.text
                Layout.fillWidth: true
                elide: Text.ElideRight
            }
            PageTabs {
                objectName: "toolTabs"
                visible: !frame.canGoBack && frame.tools.length > 1
                titles: frame.tools.map(tool => tool.title)
                currentIndex: frame.tools.indexOf(frame.current)
                onActivated: index => frame.selected(frame.tools[index])
            }
            Loader {
                sourceComponent: frame.panel?.headerActions ?? null
                visible: active && !!sourceComponent
                Layout.alignment: Qt.AlignVCenter
            }
            HeaderButton {
                visible: !!((frame.current?.allowedDocks ?? 0) & WorkspaceTool.Right)
                         && frame.placement !== WorkspaceTool.Right
                glyph: "dock-right"
                text: qsTr("Pin to the right")
                unavailableReason: frame.canPinRight ? "" : qsTr("Not enough space to pin to the right. Widen the window.")
                onClicked: if (!unavailable) frame.moveRequested(WorkspaceTool.Right, visualFocus)
            }
            HeaderButton {
                visible: !!((frame.current?.allowedDocks ?? 0) & WorkspaceTool.Bottom)
                         && frame.placement !== WorkspaceTool.Bottom
                glyph: "dock-bottom"
                text: qsTr("Pin to the bottom")
                onClicked: frame.moveRequested(WorkspaceTool.Bottom, visualFocus)
            }
            HeaderButton {
                id: closeButton
                readonly property bool temporary: frame.placement === WorkspaceTool.Temporary
                objectName: temporary ? "closeTool" : "unpinTool"
                glyph: temporary ? "close" : "pin-off"
                text: temporary ? qsTr("Close panel") : qsTr("Unpin panel")
                onClicked: frame.dismissed(visualFocus)
            }
        }
        Rectangle { id: divider; Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
        Loader {
            id: loader
            Layout.fillHeight: true
            Layout.fillWidth: true
            Layout.minimumHeight: 0
            Layout.minimumWidth: 0
            clip: true
            sourceComponent: frame.current?.panel ?? null
        }
    }
}
