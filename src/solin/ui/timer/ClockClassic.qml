pragma ComponentBehavior: Bound
import QtQuick

ClockDial {
    id: dial
    ink: "white"
    minuteInk: "#9aa8bc"
    markTop: 50
    labelRadius: 350
    labelSize: 100
    hourLength: 30
    quarterLength: 30
    hourWidth: 14
    minuteLength: 20

    Rectangle {
        anchors.fill: parent
        z: -2
        radius: width / 2
        color: "#111215"
        border.width: 4
        border.color: "#888d95"
    }

    component Hand: Rectangle {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 500 - height
        radius: width / 2
        transformOrigin: Item.Bottom
        antialiasing: true
    }
    Hand { height: 230; width: 36; rotation: dial.face.hourAngle ?? 0; color: "white" }
    Hand { height: 360; width: 20; rotation: dial.face.minuteAngle ?? 0; color: "white" }
    Hand { height: 420; width: 7.4; rotation: dial.face.secondAngle ?? 0; color: "#ff8278" }
    Rectangle {
        anchors.centerIn: parent
        width: 40
        height: width
        radius: width / 2
        color: "#ff8278"
    }
}
