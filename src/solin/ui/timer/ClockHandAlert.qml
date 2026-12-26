pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Shapes
import "../design"

Item {
    id: root
    required property var alert
    required property var face
    required property string digitFamily
    readonly property string title: qsTr("Raised hands")

    component Layer: Loader {
        required property bool shown
        anchors.fill: parent
        active: shown || opacity > 0
        opacity: shown ? 1 : 0
        z: shown ? 1 : 0
        Behavior on opacity {
            NumberAnimation { duration: Theme.fast; easing.type: Easing.OutCubic }
        }
    }

    component Hand: Item {
        id: icon
        required property color tint
        height: width
        Shape {
            width: 64
            height: 64
            scale: icon.width / 64
            transformOrigin: Item.TopLeft
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeWidth: -1
                fillColor: icon.tint
                PathSvg {
                    path: "M22 35V15a4 4 0 0 1 8 0v15h1V8a4 4 0 0 1 8 0v22h1V12a4 4 0 0 1 8 0v19h1V20"
                        + "a4 4 0 0 1 8 0v17c0 14-8.4 23-21 23h-1c-7 0-12.4-3.5-16.6-9L8.5 38.5"
                        + "a5 5 0 0 1 7.4-6.7l6.1 5.3Z"
                }
            }
        }
    }

    Layer {
        shown: !!root.alert.manual
        sourceComponent: Item {
            Hand {
                id: hand
                objectName: "clockHandAlertManual"
                anchors.centerIn: parent
                width: Math.min(parent.width, parent.height) * 0.6
                tint: "#ffd75e"
                opacity: 0.81
                Accessible.role: Accessible.Graphic
                Accessible.name: root.title

                SequentialAnimation on scale {
                    running: hand.visible && Theme.motion
                    loops: Animation.Infinite
                    onStopped: hand.scale = 1
                    NumberAnimation { from: 1; to: 1.05; duration: 1600; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 1.05; to: 1; duration: 1600; easing.type: Easing.InOutSine }
                }
            }
        }
    }

    Layer {
        shown: !!root.alert.count
        sourceComponent: Rectangle {
            id: overlay
            color: "#52000000"
            // Retain the last queue only while fading out.
            property var queue: ({ names: [], count: 0 })
            Binding on queue {
                when: !!root.alert.count
                value: root.alert
                restoreMode: Binding.RestoreNone
            }
            readonly property real unit: Math.max(0.55, Math.min(width / 450, height / 540))
            readonly property int inset: Math.round(20 * unit)
            readonly property int header: Math.round(57 * unit)
            readonly property int row: Math.round(50 * unit)
            readonly property int footer: Math.round(35 * unit)
            readonly property int shownRows: {
                const room = height * 0.92 - header
                if (queue.names.length === queue.count && queue.count * row <= room)
                    return queue.count
                return Math.max(0, Math.min(queue.names.length, Math.floor((room - footer) / row)))
            }
            readonly property int remaining: queue.count - shownRows

            Rectangle {
                objectName: "clockHandAlertCard"
                anchors.centerIn: parent
                width: Math.min(parent.width * 0.92, 520 * overlay.unit)
                height: overlay.header + overlay.shownRows * overlay.row
                        + (overlay.remaining ? overlay.footer : 0)
                radius: 16 * overlay.unit
                border.color: "#526782"
                gradient: Gradient {
                    GradientStop { position: 0; color: "#1b2839" }
                    GradientStop { position: 1; color: "#0e1623" }
                }

                Column {
                    id: content
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: parent.width - 2 * overlay.inset
                    Item {
                        width: content.width
                        height: overlay.header
                        Row {
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 10 * overlay.unit
                            Hand {
                                anchors.verticalCenter: parent.verticalCenter
                                width: 26 * overlay.unit
                                tint: "#a9d3ff"
                            }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                text: root.title
                                visible: implicitWidth + badge.width + 56 * overlay.unit <= readout.x
                                color: "#f6f8fc"
                                font.pixelSize: Math.round(22 * overlay.unit)
                                font.weight: Font.DemiBold
                            }
                            Rectangle {
                                id: badge
                                width: Math.max(height, count.implicitWidth + 14 * overlay.unit)
                                height: 30 * overlay.unit
                                radius: height / 2
                                color: "#253c55"
                                Text {
                                    id: count
                                    anchors.centerIn: parent
                                    text: overlay.queue.count.toLocaleString(Qt.locale(), "f", 0)
                                    color: "#a9d3ff"
                                    font.family: root.digitFamily
                                    font.pixelSize: Math.round(19 * overlay.unit)
                                    font.weight: Font.DemiBold
                                }
                            }
                        }
                        ClockReadout {
                            id: readout
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(parent.width / 2, 150 * overlay.unit)
                            height: 42 * overlay.unit
                            face: root.face
                            digitFamily: root.digitFamily
                        }
                    }
                    Repeater {
                        model: overlay.shownRows
                        delegate: Text {
                            required property int index
                            width: content.width
                            height: overlay.row
                            verticalAlignment: Text.AlignVCenter
                            text: overlay.queue.names[index] ?? ""
                            textFormat: Text.PlainText
                            maximumLineCount: 1
                            elide: Text.ElideRight
                            color: "#f6f8fc"
                            font.pixelSize: Math.round(30 * overlay.unit)
                            font.weight: Font.DemiBold
                            Rectangle { width: parent.width; height: 1; color: "#2f4055" }
                        }
                    }
                    Text {
                        visible: overlay.remaining > 0
                        width: content.width
                        height: overlay.footer
                        horizontalAlignment: Text.AlignHCenter
                        verticalAlignment: Text.AlignVCenter
                        text: "+" + overlay.remaining.toLocaleString(Qt.locale(), "f", 0)
                        color: "#b3c4db"
                        font.family: root.digitFamily
                        font.pixelSize: Math.round(19 * overlay.unit)
                        font.weight: Font.DemiBold
                        Rectangle { width: parent.width; height: 1; color: "#2f4055" }
                    }
                }
            }
        }
    }
}
