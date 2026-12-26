import QtQuick
import QtQuick.Templates as T

// Observe presses without taking the gesture from the receiving control.
Item {
    id: policy
    required property Window host
    required property Item overlay

    // Observe inside the focused popup. Presses outside it belong to Qt's overlay.
    parent: focusSurface(host.activeFocusItem)
    anchors.fill: parent
    z: 1

    function focusSurface(item: Item): Item {
        for (let node = item; node; node = node.parent) {
            if (node.parent === overlay)
                return node
        }
        return host.contentItem
    }

    Connections {
        target: policy.host
        // SearchField forwards keyboard focus to the editor, but not clicks on its padding.
        function onActiveFocusItemChanged() {
            const field = policy.host.activeFocusItem as T.SearchField
            if (field && field.focusReason === Qt.MouseFocusReason && field.contentItem)
                field.contentItem.forceActiveFocus(Qt.MouseFocusReason)
        }
    }

    function focusTarget(item: Item): Item {
        if (item instanceof TextInput || item instanceof TextEdit) {
            const owner = item.parent as T.Control
            return owner && owner.contentItem === item ? owner : item
        }
        // ListView gives focus to its current delegate, even when it is a plain Item.
        const list = focusOwner(item) as ListView
        if (list && list.currentItem === item)
            return item
        const control = item as T.Control
        if (item && (item.activeFocusOnTab || control?.visualFocus || item instanceof T.AbstractButton))
            return item
        return null
    }

    function insideControl(target: Item, position: point): bool {
        if (target.contains(target.mapFromItem(policy, position)))
            return true

        // Blurring before the popup receives the release cancels option selection.
        const popup = (target as T.SearchField)?.popup ?? (target as T.ComboBox)?.popup
        const results = popup?.visible ? popup.contentItem : null
        return !!results && results.contains(results.mapFromItem(policy, position))
    }

    // A delegate may contain focusable children outside its own tab order.
    function focusOwner(target: Item): Item {
        for (let item = target; item; item = item.parent) {
            if ((item instanceof ListView || item instanceof GridView) && item.activeFocusOnTab)
                return item
        }
        return target
    }

    PointHandler {
        acceptedButtons: Qt.LeftButton
        onActiveChanged: {
            if (!active)
                return
            const target = policy.focusTarget(policy.host.activeFocusItem)
            if (!target || policy.insideControl(target, point.position))
                return

            policy.focusOwner(target).focus = false
        }
    }
}
