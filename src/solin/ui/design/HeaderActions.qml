pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

FocusScope {
    id: bar
    required property real availableSpace
    property list<Action> actions
    property list<Action> secondaryActions
    readonly property real expandedWidth: row.implicitWidth + (secondaryActions.length
        ? more.implicitWidth + (actions.length ? row.spacing : 0) : 0)
    readonly property bool collapsed: actions.length > 0 && expandedWidth > availableSpace
    readonly property list<Action> overflow: collapsed ? [...actions, ...secondaryActions] : secondaryActions
    implicitWidth: collapsed ? more.implicitWidth : expandedWidth
    implicitHeight: Math.max(collapsed ? 0 : row.implicitHeight, more.visible ? more.implicitHeight : 0)

    ButtonNavigation {
        id: movement
        buttons: row.children.filter(item => item instanceof Button).sort((a, b) => a.index - b.index)
        columns: buttons.length
    }

    RowLayout {
        id: row
        anchors.verticalCenter: parent.verticalCenter
        visible: !bar.collapsed
        onVisibleChanged: {
            if (!visible && bar.collapsed && bar.activeFocus)
                more.forceActiveFocus(Qt.TabFocusReason)
            else if (visible && (more.activeFocus || menu.visible)) {
                menu.close()
                movement.tabStop?.forceActiveFocus(Qt.TabFocusReason)
            }
        }
        spacing: 8
        Repeater {
            model: bar.actions
            Button {
                id: button
                required property int index
                required property Action modelData
                action: modelData
                focusPolicy: movement.tabStop === button ? Qt.TabFocus : Qt.NoFocus
                Keys.onPressed: event => movement.handle(event)
            }
        }
    }

    IconButton {
        id: more
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        visible: bar.overflow.length > 0
        onVisibleChanged: {
            if (visible && bar.collapsed && bar.activeFocus)
                forceActiveFocus(Qt.TabFocusReason)
            else if (!visible && (activeFocus || menu.visible)) {
                menu.close()
                movement.tabStop?.forceActiveFocus(Qt.TabFocusReason)
            }
        }
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        glyph: "more"
        text: qsTr("More actions")
        ToolTip.visible: visible && hovered && !menu.visible
        ToolTip.delay: 450
        onClicked: menu.popup(width - menu.width, height)
        AppMenu {
            id: menu
            Instantiator {
                model: bar.overflow
                delegate: MenuItem {
                    required property Action modelData
                    action: modelData
                }
                onObjectAdded: (index, item) => menu.insertItem(index, item)
                onObjectRemoved: (index, item) => menu.removeItem(item)
            }
        }
    }
}
