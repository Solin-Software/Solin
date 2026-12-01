pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Effects

Rectangle {
    id: canvas

    required property var backgroundSpec
    required property var layers
    property string movingLayer: ""
    property point offset: Qt.point(0, 0)
    property list<Item> textItems
    readonly property bool expectsImage: backgroundSpec.source !== ""
    readonly property bool imageFailed: expectsImage && (String(backgroundSpec.url) === ""
                                                         || artwork.status === Image.Error)
    readonly property bool renderReady: !expectsImage || artwork.status === Image.Ready
    readonly property bool supportsBlur: GraphicsInfo.api !== GraphicsInfo.Software
    readonly property var textWeights: ({
        normal: Font.Normal, medium: Font.Medium, semibold: Font.DemiBold, bold: Font.Bold
    })
    readonly property var textAlignment: ({
        left: Text.AlignLeft, center: Text.AlignHCenter, right: Text.AlignRight
    })

    function refreshLayers() {
        const items = []
        for (let index = 0; index < textLayers.count; ++index)
            items.push(textLayers.itemAt(index))
        textItems = items
    }

    color: backgroundSpec.base_color
    clip: true

    Image {
        id: artwork
        readonly property real sourceWidth: Math.max(1, implicitWidth)
        readonly property real sourceHeight: Math.max(1, implicitHeight)
        readonly property real fitX: canvas.width / sourceWidth
        readonly property real fitY: canvas.height / sourceHeight
        readonly property real fit: canvas.backgroundSpec.fill_mode === "contain"
            ? Math.min(fitX, fitY) : Math.max(fitX, fitY)
        source: canvas.backgroundSpec.url
        sourceSize: Qt.size(canvas.width, canvas.height)
        asynchronous: true
        fillMode: Image.Stretch
        width: sourceWidth * fit * canvas.backgroundSpec.zoom
        height: sourceHeight * fit * canvas.backgroundSpec.zoom
        x: (canvas.width - width) / 2 + canvas.backgroundSpec.norm_x * canvas.width
        y: (canvas.height - height) / 2 + canvas.backgroundSpec.norm_y * canvas.height
        layer.enabled: canvas.supportsBlur && canvas.backgroundSpec.blur > 0
        layer.effect: MultiEffect {
            autoPaddingEnabled: false
            blurEnabled: true
            blurMax: 32
            blur: canvas.backgroundSpec.blur
        }
    }

    Rectangle {
        anchors.fill: parent
        visible: artwork.status === Image.Ready
        color: canvas.backgroundSpec.overlay_color
        opacity: canvas.backgroundSpec.overlay_opacity
    }

    Repeater {
        id: textLayers
        model: canvas.layers
        onItemAdded: Qt.callLater(canvas.refreshLayers)
        onItemRemoved: Qt.callLater(canvas.refreshLayers)

        Text {
            required property var modelData
            required property int index
            readonly property bool moving: modelData.id === canvas.movingLayer
            x: (modelData.x + (moving ? canvas.offset.x : 0)) * canvas.width
            y: (modelData.y + (moving ? canvas.offset.y : 0)) * canvas.height
            width: modelData.width * canvas.width
            z: canvas.layers.length - index
            visible: modelData.visible && text !== ""
            text: modelData.text
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            horizontalAlignment: canvas.textAlignment[modelData.alignment]
            color: modelData.color
            font.family: modelData.font_family
            font.pixelSize: Math.max(1, Math.round(modelData.font_size * canvas.height))
            font.weight: canvas.textWeights[modelData.font_weight]
            font.letterSpacing: modelData.letter_spacing
            lineHeight: modelData.line_height
        }
    }
}
