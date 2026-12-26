pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: appearance
    required property var editor
    property string icon: "default"
    property alias hue: hex.text
    readonly property bool valid: !hue || /^#[0-9a-fA-F]{6}$/.test(hue)
    readonly property color paint: valid && hue ? hue : Theme.accent
    readonly property var labels: ({
        "default": qsTr("Default"), "none": qsTr("No icon"),
        "treasures": qsTr("Diamond"), "ministry": qsTr("Wheat"),
        "living": qsTr("Sheep"), "public_talk": qsTr("Speaker"),
        "watchtower": qsTr("Tower"), "book": qsTr("Book"),
        "people": qsTr("People"), "microphone": qsTr("Microphone"),
        "music": qsTr("Music"), "video": qsTr("Video"), "calendar": qsTr("Calendar"),
        "clock": qsTr("Clock"), "marker": qsTr("Location"), "check": qsTr("Check mark")
    })
    spacing: 8

    component Choice: ToolButton {
        id: choice
        required property string caption
        width: 40
        height: 40
        Accessible.name: caption
        Accessible.role: Accessible.RadioButton
        Accessible.checked: checked
        ToolTip.visible: hovered
        ToolTip.text: caption
        background: HoverSurface {
            radius: Theme.radius
            hovered: choice.hovered
            highlighted: choice.checked
            highlightColor: Theme.tint
            border.width: choice.checked ? 2 : 1
            border.color: choice.checked ? Theme.accent : Theme.line
        }
    }

    Label { text: qsTr("Section icon"); font: Typography.bodyStrong }
    Flow {
        Layout.fillWidth: true
        spacing: 4
        Repeater {
            model: appearance.editor.icons
            Choice {
                id: symbol
                required property string modelData
                caption: appearance.labels[modelData]
                checked: appearance.icon === modelData
                onClicked: appearance.icon = modelData
                SectionIcon {
                    anchors.centerIn: parent
                    name: symbol.modelData
                    showNone: true
                    color: symbol.checked ? Theme.accent : Theme.text
                }
            }
        }
    }

    Label { Layout.topMargin: 6; text: qsTr("Section color"); font: Typography.bodyStrong }
    Flow {
        Layout.fillWidth: true
        spacing: 4
        Repeater {
            model: appearance.editor.colors
            Choice {
                id: swatch
                required property string modelData
                width: 36
                height: 36
                caption: modelData || qsTr("Default color")
                checked: appearance.hue.toLowerCase() === modelData
                onClicked: appearance.hue = modelData
                Rectangle {
                    anchors.centerIn: parent
                    width: 22
                    height: width
                    radius: width / 2
                    color: swatch.modelData || Theme.accent
                    border.color: Qt.alpha(Theme.text, 0.35)
                }
            }
        }
    }
    RowLayout {
        Label { text: qsTr("Custom color") }
        AppTextField {
            id: hex
            Layout.fillWidth: true
            placeholderText: "#41b6c4"
            Accessible.name: qsTr("Custom color")
        }
        Rectangle {
            implicitWidth: 42
            implicitHeight: 34
            radius: Theme.radius
            color: appearance.paint
            border.color: Theme.line
            SectionIcon {
                anchors.centerIn: parent
                name: appearance.icon
                color: appearance.paint.hslLightness > 0.55 ? "black" : "white"
            }
        }
    }
    Label {
        visible: !appearance.valid
        color: Theme.recording
        text: qsTr("Use six hex digits, for example #41b6c4.")
    }
}
