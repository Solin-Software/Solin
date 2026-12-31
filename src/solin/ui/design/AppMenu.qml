import QtQuick
import QtQuick.Controls

Menu {
    id: menu

    component OptionalItem: MenuItem {
        property bool included: true
        visible: parent !== null
    }

    // A zero-height item still contributes ListView spacing and command width.
    // Keep the declaration order so adjacent options can return in any order.
    Component.onCompleted: {
        const entries = []
        for (let i = 0; i < count; ++i)
            entries.push(itemAt(i))

        for (let i = 0; i < entries.length; ++i) {
            const entry = entries[i]
            if (!(entry instanceof OptionalItem))
                continue
            const sync = () => {
                const current = menu.itemAt(menu.currentIndex)
                if (entry.included) {
                    // Finish pending removals before reusing a delegate. Otherwise
                    // ListView can cull the reinserted item on the next frame.
                    (menu.contentItem as ListView).forceLayout()
                    let next = i + 1
                    while (next < entries.length && !entries[next].parent)
                        ++next
                    menu.insertItem(next < entries.length ? entries[next].ObjectModel.index : menu.count, entry)
                } else {
                    if (current === entry)
                        menu.currentIndex = -1
                    menu.takeItem(entry.ObjectModel.index)
                }
                // Keep keyboard activation on the same command when its index shifts.
                if (current && current !== entry)
                    menu.currentIndex = current.ObjectModel.index
            }
            entry.includedChanged.connect(sync)
            if (!entry.included)
                sync()
        }
    }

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
