pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// Keep a single panel and its scroll position across docking changes.
Item {
    id: side
    required property bool trailing
    required property RowLayout row
    required property int reservedWidth
    required property Item panel
    required property string popupName
    required property string title
    required property int preferredWidth
    signal widthChosen(int size)
    signal focusRequested(int reason)
    property bool collapsed: false
    readonly property bool expanded: compact ? flyout.visible : !collapsed

    property int minimumWidth: trailing ? 216 : 188
    readonly property bool compact: !resizer.fits
    // The next panel gets what remains after this one. Keep the minimum reserved
    // in compact mode so a lower-priority panel cannot reappear as the row shrinks.
    readonly property int occupiedWidth: reservedWidth + (collapsed ? 0 : resizer.value + row.spacing)
    visible: !compact && !collapsed

    Layout.fillHeight: true
    Layout.minimumWidth: resizer.value
    Layout.maximumWidth: resizer.value

    // The handle occupies the gap between siblings, leaving scroll bars unobstructed.
    PanelResizer {
        id: resizer
        objectName: side.objectName + "Resizer"
        title: side.title
        horizontal: false
        leading: !side.trailing
        gap: side.row.spacing
        width: gap
        height: side.height
        x: side.trailing ? -width : side.width
        preferredValue: side.preferredWidth
        availableExtent: Math.floor(side.row.width - side.reservedWidth - gap)
        minimumValue: side.minimumWidth
        maximumExtent: Theme.panelMaxWidth
        onChosen: size => side.widthChosen(size)
    }

    function toggle(keyboard: bool) {
        if (compact) {
            flyout.keyboard = keyboard
            flyout.open()
        } else
            collapsed = !collapsed
    }

    function dismiss() {
        if (flyout.visible)
            flyout.close()
    }

    onCompactChanged: dismiss()
    Binding {
        target: side.panel
        property: "parent"
        value: side.compact ? floatingHost : side
    }
    PanelFlyout {
        id: flyout
        objectName: side.popupName
        parent: side.row
        property bool keyboard
        x: side.trailing ? parent.width - width : 0
        width: Math.min(parent?.width ?? 0, side.trailing ? 320 : 280)
        height: parent?.height ?? 0
        contentItem: Item { id: floatingHost }
        onOpened: side.focusRequested(keyboard ? Qt.TabFocusReason : Qt.MouseFocusReason)
    }
}
