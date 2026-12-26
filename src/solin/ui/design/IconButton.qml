import QtQuick
import QtQuick.Controls

ToolButton {
    id: button
    required property string glyph
    property color ink: Theme.text
    property int size: 18
    // Disabled controls receive neither hover nor focus, so they cannot explain themselves.
    // A reason dims the button and keeps it reachable. The owner ignores activation.
    property string unavailableReason
    readonly property bool unavailable: unavailableReason.length > 0

    // The SVG size is independent of the hit target and the style's text padding.
    display: AbstractButton.IconOnly
    leftPadding: 0
    rightPadding: 0
    topPadding: 0
    bottomPadding: 0
    icon.source: Theme.icon(glyph)
    icon.width: size
    icon.height: size
    icon.color: unavailable ? palette.disabled.buttonText : ink
    implicitWidth: 36
    implicitHeight: 36
    background: HoverSurface {
        radius: 4
        hovered: button.enabled && button.hovered && !button.unavailable
        highlighted: (button.down && !button.unavailable) || button.checked
    }
    Accessible.name: text
    Accessible.description: unavailableReason
    ToolTip.visible: (hovered && text.length > 0) || (unavailable && activeFocus)
    ToolTip.delay: unavailable ? 0 : 600
    ToolTip.text: unavailableReason || text
}
