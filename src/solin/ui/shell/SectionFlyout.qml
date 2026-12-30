pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

AppFlyout {
    id: flyout
    required property list<Section> sections
    required property SidebarLayout layout
    required property int selected
    required property bool overlayReady
    signal navigate(int index, bool keyboard)
    property SectionGroup group
    property Section pending
    property bool keyboard: false
    readonly property int iconSize: 20

    function showGroup(button: Item, target: SectionGroup, fromKeyboard: bool) {
        parent = button
        group = target
        keyboard = fromKeyboard
        choices.forceLayout()
        open()
    }

    width: 240
    leftPadding: 4
    rightPadding: 4
    topPadding: 4
    bottomPadding: 4
    margins: 8
    x: (parent?.width ?? 0) + 4
    y: 0
    background: Rectangle {
        visible: flyout.overlayReady
        color: Theme.card
        radius: Theme.radius
        border.color: Theme.line
    }
    function focusChoice() {
        movement.tabStop?.forceActiveFocus(keyboard ? Qt.TabFocusReason : Qt.PopupFocusReason)
    }
    onAboutToShow: focusChoice()
    onOverlayReadyChanged: if (visible && overlayReady) Qt.callLater(focusChoice)
    onActiveFocusChanged: if (opened && !activeFocus) close()
    onClosed: {
        // The modal guard must be released before the host can change sections.
        const target = pending
        pending = null
        group = null
        if (target) navigate(sections.indexOf(target), keyboard)
        if (!target || keyboard)
            parent?.forceActiveFocus(keyboard ? Qt.ShortcutFocusReason : Qt.MouseFocusReason)
    }

    contentItem: Column {
        id: choices
        visible: flyout.overlayReady
        ButtonNavigation {
            id: movement
            buttons: choices.children.filter(item => item instanceof ItemDelegate)
            preferredIndex: buttons.findIndex(button => button.highlighted)
        }
        Repeater {
            model: flyout.group ? flyout.layout.members(flyout.group) : []
            ItemDelegate {
                id: choice
                required property Section modelData
                width: choices.width
                height: 44
                focusPolicy: Qt.TabFocus
                text: modelData.title
                icon.source: Theme.icon(highlighted ? modelData.activeGlyph : modelData.glyph)
                icon.color: highlighted ? Theme.accent : hovered || visualFocus ? Theme.text : Theme.muted
                icon.width: flyout.iconSize
                icon.height: flyout.iconSize
                spacing: 12
                leftPadding: 16
                rightPadding: 32
                highlighted: flyout.sections[flyout.selected] === modelData
                Accessible.selected: highlighted
                Accessible.description: modelData.attention
                font: highlighted ? Typography.bodyStrong : Typography.body
                background: HoverSurface {
                    radius: 5
                    hovered: choice.hovered || choice.highlighted
                    highlighted: choice.down
                    Rectangle {
                        visible: choice.highlighted
                        anchors.verticalCenter: parent.verticalCenter
                        width: 3
                        height: 20
                        radius: 2
                        color: Theme.accent
                    }
                }
                Rectangle {
                    visible: !!choice.modelData.attention
                    anchors { right: parent.right; rightMargin: 12; verticalCenter: parent.verticalCenter }
                    width: 10
                    height: 10
                    radius: 5
                    color: Theme.accent
                }
                Keys.onLeftPressed: flyout.close()
                Keys.onPressed: event => movement.handle(event)
                onClicked: {
                    flyout.keyboard = visualFocus
                    flyout.pending = modelData
                    flyout.close()
                }
            }
        }
    }
}
