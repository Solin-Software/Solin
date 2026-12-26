import QtQuick.Controls

// The pointer alternative to dragging uses the same visual indices as Alt+Up/Down.
Menu {
    id: order
    required property ReorderListView view
    title: qsTr("Reorder")
    enabled: view.enabled && view.count > 1 && view.currentIndex >= 0

    MenuItem {
        objectName: "moveUp"
        text: qsTr("Move up")
        enabled: order.view.currentIndex > 0
        onTriggered: order.view.requestMove(order.view.currentIndex, order.view.currentIndex - 1)
    }
    MenuItem {
        objectName: "moveDown"
        text: qsTr("Move down")
        enabled: order.view.currentIndex >= 0 && order.view.currentIndex < order.view.count - 1
        onTriggered: order.view.requestMove(order.view.currentIndex, order.view.currentIndex + 1)
    }
}
