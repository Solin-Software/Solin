import QtQuick

// Keep keyboard edits visible when the dialog is shorter than its form.
ScrollPane {
    id: pane
    required property Item form
    implicitHeight: contentHeight
    contentHeight: form.implicitHeight + 8
    Binding { target: pane.form; property: "x"; value: 4 }
    Binding { target: pane.form; property: "y"; value: 4 }
    Binding { target: pane.form; property: "width"; value: pane.availableWidth - 8 }

    readonly property Item focused: visible ? Window.window?.activeFocusItem ?? null : null
    onFocusedChanged: reveal(focused)
    onHeightChanged: reveal(focused)

    function reveal(item: Item) {
        if (!item || !height)
            return
        let ancestor = item
        while (ancestor && ancestor !== form)
            ancestor = ancestor.parent
        if (!ancestor)
            return
        const top = item.mapToItem(contentItem, 0, 0).y
        const bottom = top + item.height + 4
        if (top - 4 < contentY)
            contentY = Math.max(0, top - 4)
        else if (bottom > contentY + height)
            contentY = Math.min(contentHeight, bottom) - height
    }
}
