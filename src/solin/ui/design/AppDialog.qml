import QtQuick
import QtQuick.Controls

Dialog {
    id: dialog
    property real preferredWidth: 440

    parent: Overlay.overlay
    // A closed popup can retain its creation palette while the footer follows the window.
    palette.window: dialog.parent?.Window.window?.palette.window ?? Theme.surface
    width: Math.min(preferredWidth, Math.max(0, parent.width - 2 * Theme.gutter))
    anchors.centerIn: parent
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape
    Overlay.modal: Rectangle { color: Theme.overlayScrim }
    InteractionWindow.PopupGuard { popup: dialog }

    // FluentWinUI3 paints the opaque body and shadow together with MultiEffect.
    // Software rendering skips that effect. Fill only the body inside the shadow insets.
    Rectangle {
        parent: dialog.background
        visible: GraphicsInfo.api === GraphicsInfo.Software && !Theme.highContrast
        x: -dialog.leftInset
        y: -dialog.topInset
        width: dialog.width
        height: dialog.height
        radius: Theme.radius
        color: Application.styleHints.colorScheme === Qt.Light
            ? "white" : Qt.tint(dialog.palette.window, Qt.rgba(1, 1, 1, 0.05))
        border.color: "#66757575"
    }
}
