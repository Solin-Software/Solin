import QtQuick
import QtQuick.Controls

Menu {
    id: menu

    component Items: Instantiator {
        required property Menu target
        property int offset: 0

        // An asynchronous Loader can complete delegates out of order. Only
        // preceding items already in the menu contribute to the insertion index.
        onObjectAdded: (index, item) => {
            let position = offset
            for (let i = 0; i < index; ++i) {
                if (objectAt(i))
                    ++position
            }
            target.insertItem(position, item)
        }
        onObjectRemoved: (index, item) => target.removeItem(item)
    }

    // Fluent's default menu width can elide translated commands.
    readonly property real commandWidth: {
        let widest = 0
        for (let i = 0; i < count; ++i)
            widest = Math.max(widest, itemAt(i)?.implicitWidth ?? 0)
        return widest
    }
    width: Math.min(Math.max(0, (parent?.Window.width ?? 0) - 2 * Theme.gutter),
                    Math.max(implicitWidth, commandWidth + leftPadding + rightPadding))
    popupType: Popup.Item
    // FluentWinUI3's modal overlay is transparent and shields the controls underneath.
    modal: true
    closePolicy: Popup.CloseOnPressOutside | Popup.CloseOnEscape
    // A cascading submenu takes keyboard focus while its parent stays open.
    onActiveFocusChanged: {
        if (!visible || activeFocus)
            return
        for (let i = 0; i < count; ++i) {
            if (menuAt(i)?.visible)
                return
        }
        close()
    }
    InteractionWindow.PopupGuard { popup: menu }
}
