import QtQuick

QtObject {
    required property bool dark

    readonly property color frame: dark ? "#0d1117" : "#efeff6"
    readonly property color surface: dark ? "#13171d" : "#fafafd"
    readonly property color canvas: dark ? surface : "#e8e9ef"
    readonly property color card: dark ? "#1c2128" : "#ffffff"
    readonly property color line: dark ? "#343b44" : "#dedee8"
    readonly property color text: dark ? "#e6e9ed" : "#1c1a27"
    readonly property color muted: dark ? "#adb6c2" : "#5c596c"

    readonly property color accent: dark ? "#96bfee" : "#6341ca"
    readonly property color accentText: dark ? "#101d2c" : "#ffffff"
    readonly property color recording: dark ? "#ff8585" : "#bf2432"
    readonly property color tint: dark ? "#25303e" : "#ede8ff"
    readonly property color hover: dark ? "#12ffffff" : "#0d151123"
    readonly property color overlayScrim: dark ? "#b3000000" : "#44000000"

    readonly property color inputFill: dark ? "#10ffffff" : "#b3ffffff"
    readonly property color inputHover: dark ? "#18ffffff" : "#80f9f9f9"
    readonly property color inputActive: dark ? frame : "#ffffff"
    readonly property color inputDisabled: dark ? "#0bffffff" : "#4df9f9f9"
    readonly property color inputBorder: dark ? "#1cffffff" : "#24000000"

    // The timeline must remain visible against the player and the played portion.
    readonly property color seekTrack: dark ? "#656f7c" : Qt.tint(line, hover)
    readonly property color seekProgress: dark ? "#b1d3f8" : accent

    // Artwork behind these controls is dark in both schemes.
    readonly property color artworkDetail: dark ? text : tint
    readonly property color artworkButtonText: dark ? accentText : "#302351"
    readonly property color artworkButton: dark ? accent : "white"
    readonly property color artworkButtonHover: dark ? text : "#ede5ff"
    readonly property color artworkButtonPressed: dark ? muted : "#cfbefd"
}
