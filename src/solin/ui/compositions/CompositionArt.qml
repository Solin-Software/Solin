pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Effects

Rectangle {
    id: art
    required property var layers
    required property string baseColor
    property int designWidth: 1920
    property int designHeight: 1080
    // Small library previews share one decode size. The editor uses full managed images.
    property bool preview: false
    readonly property real ratio: height / designHeight
    // Repeater.count describes the model before asynchronous delegates exist.
    // Observe the actual children and index them by layer, independently of stacking order.
    readonly property var layerItems: {
        const byIndex = []
        for (const child of sheet.children) {
            if (child !== items)
                byIndex[child.index] = child
        }
        return byIndex
    }
    readonly property int status: {
        if (layerItems.length !== layers.length)
            return Image.Loading
        for (let i = 0; i < layerItems.length; ++i) {
            const state = layerAt(i)?.imageStatus
            if (state !== Image.Ready)
                return state === Image.Error ? Image.Error : Image.Loading
        }
        return Image.Ready
    }

    color: baseColor
    clip: true

    function layerAt(index: int): var {
        return layerItems[index] ?? null
    }

    // Lay out type at output resolution so resizing the viewport never reflows a line.
    Item {
        id: sheet
        width: art.designWidth
        height: art.designHeight
        scale: art.ratio
        transformOrigin: Item.TopLeft

        Repeater {
            id: items
            // Keep delegates and decoded images alive across immutable layer updates.
            model: art.layers.length
            delegate: Item {
                id: entry
                required property int index
                readonly property var dataLayer: art.layers[index]
                readonly property alias textItem: label
                readonly property int imageStatus: !picture.active ? Image.Ready
                    : ((picture.item as Picture)?.status ?? Image.Loading)
                readonly property rect bounds: Qt.rect(x * art.ratio, y * art.ratio,
                                                       width * art.ratio, height * art.ratio)
                x: (dataLayer?.x ?? 0) * sheet.width
                y: (dataLayer?.y ?? 0) * sheet.height
                width: (dataLayer?.width ?? 0) * sheet.width
                height: dataLayer?.kind === "text" ? label.implicitHeight : (dataLayer?.height ?? 0) * sheet.height
                z: -index
                visible: !!dataLayer?.visible
                opacity: dataLayer?.opacity ?? 1

                Text {
                    id: label
                    visible: entry.dataLayer?.kind === "text"
                    width: entry.width
                    text: entry.dataLayer?.text ?? ""
                    textFormat: Text.PlainText
                    renderType: Text.CurveRendering
                    wrapMode: Text.Wrap
                    color: entry.dataLayer?.color ?? "white"
                    font.family: entry.dataLayer?.font_family ?? ""
                    font.pixelSize: Math.max(1, (entry.dataLayer?.font_size ?? 0) * sheet.height)
                    font.weight: {
                        switch (entry.dataLayer?.font_weight) {
                        case "bold": return Font.Bold
                        case "semibold": return Font.DemiBold
                        case "medium": return Font.Medium
                        default: return Font.Normal
                        }
                    }
                    font.letterSpacing: entry.dataLayer?.letter_spacing ?? 0
                    lineHeight: entry.dataLayer?.line_height ?? 1
                    horizontalAlignment: entry.dataLayer?.alignment === "center" ? Text.AlignHCenter
                        : entry.dataLayer?.alignment === "right" ? Text.AlignRight : Text.AlignLeft
                }

                Loader {
                    id: picture
                    anchors.fill: parent
                    active: !!entry.dataLayer?.visible && entry.dataLayer.kind === "image"
                    sourceComponent: Component {
                        Picture {
                            spec: entry.dataLayer
                        }
                    }
                }
            }
        }
    }

    component Picture: Item {
        id: frame
        required property var spec
        readonly property int status: photo.status
        readonly property real sx: width / Math.max(1, photo.implicitWidth)
        readonly property real sy: height / Math.max(1, photo.implicitHeight)
        readonly property real factor: (spec.fit === "contain" ? Math.min(sx, sy) : Math.max(sx, sy))
                                       * spec.zoom
        // Group the tint with the photo before applying partial layer opacity.
        layer.enabled: spec.opacity < 1 && spec.overlay_opacity > 0
        Item {
            anchors.fill: parent
            clip: true
            // Bound the effect texture to the frame even at maximum zoom.
            readonly property bool software: GraphicsInfo.api === GraphicsInfo.Software
            // The software scene graph has no shaders. Smooth resampling softens its edges.
            readonly property real reduction: 1 + 32 * frame.spec.blur
            layer.enabled: frame.spec.blur > 0
            layer.smooth: true
            layer.textureSize: software ? Qt.size(Math.max(1, width / reduction), Math.max(1, height / reduction))
                                        : Qt.size(0, 0)
            layer.effect: software ? null : blurEffect
            Component {
                id: blurEffect
                MultiEffect {
                    autoPaddingEnabled: false
                    blurEnabled: true
                    blurMax: 32
                    blur: frame.spec.blur
                }
            }

            Image {
                id: photo
                source: frame.spec.source
                asynchronous: true
                autoTransform: true
                mipmap: true
                fillMode: Image.PreserveAspectFit
                readonly property int resolution: art.preview ? 512
                    : source.toString().endsWith(".svg") ? Math.max(art.designWidth, art.designHeight) : 0
                sourceSize: resolution ? Qt.size(resolution, resolution) : Qt.size(-1, -1)
                width: implicitWidth * frame.factor
                height: implicitHeight * frame.factor
                x: (frame.width - width) / 2 + frame.spec.offset_x * frame.width
                y: (frame.height - height) / 2 + frame.spec.offset_y * frame.height
            }
        }
        Rectangle {
            anchors.fill: parent
            color: frame.spec.overlay_color
            opacity: frame.spec.overlay_opacity
        }
    }
}
