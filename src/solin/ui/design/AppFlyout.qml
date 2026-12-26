import QtQuick
import QtQuick.Controls

Popup {
    id: flyout
    popupType: Popup.Item
    modal: true
    focus: true
    // Keep Qt's modal overlay for hover interception, even without visual dimming.
    Overlay.modal: Rectangle { color: "transparent" }
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    InteractionWindow.PopupGuard { popup: flyout }

    // Open below the parent, or above it when only that side has more room.
    function placeBesideParent() {
        const gap = 4
        const above = parent.mapToItem(null, 0, 0).y
        const below = parent.Window.height - above - parent.height
        x = parent.width - width
        y = below < height + margins + gap && above > below ? -height - gap : parent.height + gap
    }
}
