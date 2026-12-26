import QtQuick

Rectangle {
    id: surface
    required property bool hovered
    property bool highlighted: false
    property color baseColor: "transparent"
    property color hoverColor: baseColor.a === 0 ? Theme.hover : Qt.tint(baseColor, Theme.hover)
    property color highlightColor: Theme.tint

    // Fade a transparent surface without interpolating its RGB channels through black.
    color: baseColor.a === 0 ? Qt.alpha(hoverColor, 0) : baseColor
    state: highlighted ? "highlighted" : hovered ? "hovered" : "idle"
    states: [
        State { name: "idle" },
        State {
            name: "hovered"
            PropertyChanges { target: surface; color: surface.hoverColor }
        },
        State {
            name: "highlighted"
            PropertyChanges { target: surface; color: surface.highlightColor }
        }
    ]

    // Selection, presses and changes to the palette take effect immediately.
    transitions: Transition {
        from: "idle"
        to: "hovered"
        reversible: true
        enabled: Theme.hoverDuration > 0
        ColorAnimation { property: "color"; duration: Theme.hoverDuration }
    }
}
