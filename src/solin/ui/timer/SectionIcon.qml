import QtQuick
import QtQuick.Controls.impl
import "../design"

Item {
    id: mark
    property string name: "default"
    property bool showNone: false
    implicitWidth: 20
    implicitHeight: 20
    property color color: Theme.text
    Accessible.ignored: true
    IconImage {
        anchors.fill: parent
        sourceSize: Qt.size(width, height)
        color: mark.color
        source: mark.glyph()
    }
    function glyph(): url {
        switch (name) {
        case "none": return showNone ? Theme.icon("circle-slash") : ""
        case "treasures": return Theme.icon("diamond")
        case "ministry": return Theme.icon("wheat")
        case "living": return Theme.icon("sheep")
        case "public_talk": return Theme.icon("speaker")
        case "watchtower": return Theme.icon("tower")
        case "music": return Theme.icon("audio")
        case "calendar": return Theme.icon("meetings")
        case "book": case "people": case "microphone": case "video":
        case "clock": case "marker": case "check":
            return Theme.icon(name)
        default: return Theme.icon("section")
        }
    }
}
