import QtQuick
import QtQuick.Shapes

Shape {
    id: mark
    property color color: Theme.text
    implicitWidth: 18
    implicitHeight: 18
    Accessible.ignored: true

    ShapePath {
        strokeColor: mark.color
        fillColor: "transparent"
        strokeWidth: 1.8
        capStyle: ShapePath.RoundCap
        joinStyle: ShapePath.RoundJoin
        startX: 3
        startY: 9
        PathLine { x: 7; y: 13 }
        PathLine { x: 15; y: 5 }
    }
}
