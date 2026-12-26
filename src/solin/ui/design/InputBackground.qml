import QtQuick

HoverSurface {
    id: surface
    required property bool editing
    property real focusProgress: enabled && editing ? 1 : 0

    radius: 4
    baseColor: Theme.inputFill
    hoverColor: Theme.inputHover
    highlighted: Theme.highContrast || !enabled
    highlightColor: Theme.highContrast ? palette.base : Theme.inputDisabled
    border.color: Theme.highContrast ? palette.text : Theme.inputBorder

    Behavior on focusProgress {
        enabled: surface.enabled && Theme.motion && !Theme.highContrast
        NumberAnimation {
            duration: surface.editing ? Theme.fast : Theme.faster
            easing.type: Easing.OutCubic
        }
    }

    // Fade a separate fill so interpolating translucent colors cannot flash white.
    Rectangle {
        anchors.fill: parent
        anchors.margins: surface.border.width
        radius: surface.radius - surface.border.width
        color: Theme.inputActive
        opacity: Theme.highContrast ? 0 : surface.focusProgress
    }

    Rectangle {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        height: 2
        radius: height / 2
        color: Theme.highContrast ? surface.palette.text : surface.palette.accent
        opacity: surface.focusProgress
        width: Math.max(0, surface.width - surface.radius) * surface.focusProgress
    }
}
