import QtQuick
import "ShellIcons.js" as Artwork

Image {
    id: image

    required property string glyph
    required property color ink
    property string fill: "none"

    // Keep rasterization independent of drawer width and request sharp icons at HiDPI.
    sourceSize.width: Math.ceil(width * Screen.devicePixelRatio)
    sourceSize.height: Math.ceil(height * Screen.devicePixelRatio)
    fillMode: Image.PreserveAspectFit
    source: Artwork.source(glyph, ink.toString(), fill)
}
