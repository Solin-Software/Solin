pragma ComponentBehavior: Bound
import QtQuick
import "../design"
import "../design/Duration.js" as Duration

// Use a common baseline and tabular glyphs. Only the enclosing transform fits the cell.
Item {
    id: readout
    required property string digitFamily
    required property var face
    property bool timer: face.duration !== undefined
    readonly property int duration: face.duration ?? 0
    readonly property bool hours: Math.abs(duration) >= 3600
    readonly property string formatted: timer ? Duration.format(Math.abs(duration)).padStart(5, "0") : ""
    readonly property string primary: timer
        ? (duration < 0 ? "−" : "") + (hours ? formatted.slice(0, -3) : formatted)
        : face.time ?? ""
    readonly property string seconds: timer ? (hours ? formatted.slice(-2) : "") : face.seconds ?? ""
    readonly property string period: timer ? "" : face.period ?? ""
    readonly property color ink: timer && face.overrun ? "#ff8078" : "white"
    Accessible.role: Accessible.StaticText
    Accessible.name: primary + (seconds ? ":" + seconds : "") + (period ? " " + period : "")

    component Digits: Text {
        textFormat: Text.PlainText
        required property int digitSize
        font: Typography.timerDigits(readout.digitFamily, digitSize)
        renderType: Text.CurveRendering
        color: readout.ink
        Accessible.ignored: true
    }

    Item {
        anchors.centerIn: parent
        readonly property real tail: Math.max(secondsText.implicitWidth, periodText.implicitWidth)
        width: main.implicitWidth + (tail ? 5 + tail : 0)
        height: main.implicitHeight
        scale: Math.min(readout.width / Math.max(1, width), readout.height / Math.max(1, height))
        Digits {
            id: main
            text: readout.primary
            digitSize: 100
        }
        Digits {
            id: secondsText
            anchors.right: parent.right
            anchors.baseline: main.baseline
            text: readout.seconds
            digitSize: 58
            opacity: 0.62
        }
        Digits {
            id: periodText
            anchors.right: parent.right
            y: readout.seconds ? secondsText.y - height : main.baselineOffset - baselineOffset
            text: readout.period
            digitSize: 21
            color: "#b9c4ce"
        }
    }
}
