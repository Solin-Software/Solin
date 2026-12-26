pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Shapes

// Dial styles share a 1000-unit coordinate system. The sector stays under the
// markings and hands, so elapsed time never obscures the clock reading.
Item {
    id: dial
    required property var face
    required property color ink
    required property color minuteInk
    required property real markTop
    required property real labelRadius
    required property int labelSize
    required property real hourLength
    required property real quarterLength
    required property real hourWidth
    required property real minuteLength
    implicitWidth: 1000
    implicitHeight: 1000
    Accessible.role: Accessible.Graphic
    Accessible.name: face.dialTime ?? ""

    Shape {
        anchors.fill: parent
        z: -1
        visible: !!dial.face.sweep
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            fillColor: "transparent"
            strokeColor: dial.face.sweep < 0 ? "#59ff4848" : "#402dc069"
            strokeWidth: 272
            capStyle: ShapePath.FlatCap
            PathAngleArc {
                centerX: 500
                centerY: 500
                radiusX: 236
                radiusY: radiusX
                startAngle: (dial.face.minuteAngle ?? 0) - 90
                sweepAngle: dial.face.sweep ?? 0
            }
        }
    }
    Repeater {
        model: 60
        Rectangle {
            id: mark
            required property int index
            readonly property bool hour: index % 5 === 0
            readonly property bool quarter: index % 15 === 0
            x: 500 - width / 2
            y: dial.markTop
            width: hour ? dial.hourWidth * (quarter ? 1.2 : 1) : 4
            height: quarter ? dial.quarterLength : hour ? dial.hourLength : dial.minuteLength
            radius: width / 2
            color: hour ? dial.ink : dial.minuteInk
            antialiasing: true
            transform: Rotation {
                origin.x: mark.width / 2
                origin.y: 500 - mark.y
                angle: mark.index * 6
            }
        }
    }
    Repeater {
        model: 12
        Text {
            required property int index
            readonly property real angle: index * Math.PI / 6
            x: 500 + Math.sin(angle) * dial.labelRadius - width / 2
            y: 500 - Math.cos(angle) * dial.labelRadius - height / 2
            text: index === 0 ? "12" : String(index)
            color: dial.ink
            font.pixelSize: dial.labelSize
            font.weight: Font.DemiBold
            renderType: Text.CurveRendering
            Accessible.ignored: true
        }
    }
}
