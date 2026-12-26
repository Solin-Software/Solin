pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Shapes

ClockDial {
    id: dial
    ink: "#172331"
    minuteInk: "#718090"
    markTop: 87
    labelRadius: 308
    labelSize: 60
    hourLength: 34
    quarterLength: 48
    hourWidth: 7
    minuteLength: 16

    component Ring: Rectangle {
        anchors.centerIn: parent
        height: width
        radius: width / 2
        color: "transparent"
        antialiasing: true
    }

    Item {
        anchors.fill: parent
        z: -2
        Ring {
            width: 988
            border.width: 3
            border.color: "#677583"
            gradient: Gradient {
                GradientStop { position: 0; color: "#f5f8fb" }
                GradientStop { position: 0.23; color: "#ffffff" }
                GradientStop { position: 0.54; color: "#b5c2ce" }
                GradientStop { position: 0.78; color: "#f9fbff" }
                GradientStop { position: 1; color: "#8897a5" }
            }
        }
        Ring { width: 948; color: "#d4dee7"; border.width: 5; border.color: "#f9fbfd" }
        Ring { width: 916; color: "#fbfdff"; border.width: 3; border.color: "#9faebb" }
        Shape {
            anchors.fill: parent
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeWidth: 2
                strokeColor: "#d6dfe7"
                fillGradient: RadialGradient {
                    centerX: 500; centerY: 500
                    focalX: 403; focalY: 386
                    centerRadius: 446
                    GradientStop { position: 0; color: "#ffffff" }
                    GradientStop { position: 0.67; color: "#fbfcfe" }
                    GradientStop { position: 1; color: "#e3eaf0" }
                }
                PathAngleArc { centerX: 500; centerY: 500; radiusX: 446; radiusY: 446; sweepAngle: 360 }
            }
        }
        Ring { width: 490; border.width: 2; border.color: "#192a3746" }
        Ring { width: 156; border.width: 2; border.color: "#202a3746" }
    }

    component Hand: Shape {
        id: hand
        required property string path
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeWidth: 2
            strokeColor: "#101924"
            fillColor: "#202d3b"
            PathSvg { path: hand.path }
        }
    }
    Hand {
        rotation: dial.face.hourAngle ?? 0
        path: "M500 279 L510 317 L514 500 L510 539 L490 539 L486 500 L490 317 Z"
    }
    Hand {
        rotation: dial.face.minuteAngle ?? 0
        path: "M500 173 L506 209 L509 500 L506 546 L494 546 L491 500 L494 209 Z"
    }
    Item {
        anchors.fill: parent
        rotation: dial.face.secondAngle ?? 0
        Rectangle { x: 497.5; y: 137; width: 5; height: 462; radius: 2.5; color: "#d42435"; antialiasing: true }
        Rectangle { x: 490; y: 590; width: 20; height: 20; radius: 10; color: "#d42435"; antialiasing: true }
    }
    Ring {
        width: 58
        border.width: 3
        border.color: dial.ink
        gradient: Gradient {
            GradientStop { position: 0; color: "#ffffff" }
            GradientStop { position: 1; color: "#667883" }
        }
    }
    Ring { width: 24; color: "#d42435"; border.width: 2; border.color: "white" }
}
