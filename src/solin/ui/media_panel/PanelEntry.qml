import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl as ControlsImpl
import QtQuick.Layouts
import "../design"

// One meeting or playlist. The row keeps its height while a meeting is prepared.
AbstractButton {
    id: entry
    required property string title
    required property string detail
    property string hint
    property string glyph: "chevron-right"
    property bool preparing: false
    property int progress: -1
    property bool navigated: false
    default property alias artwork: art.data
    readonly property bool focused: visualFocus || (activeFocus && navigated)

    text: title
    implicitHeight: 56
    leftPadding: 8
    rightPadding: 8
    hoverEnabled: true
    Accessible.name: title
    Accessible.description: [detail, hint].filter(Boolean).join(" · ")
    ToolTip.visible: hovered && (name.truncated || summary.truncated)
    ToolTip.delay: 600
    ToolTip.text: title + "\n" + detail
    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }

    background: HoverSurface {
        radius: 6
        hovered: entry.enabled && entry.hovered
        highlighted: entry.down
        border.width: entry.focused ? 2 : 0
        border.color: Theme.accent
    }
    contentItem: RowLayout {
        spacing: 10
        Item {
            id: art
            Layout.preferredWidth: 64
            Layout.preferredHeight: 36
            clip: true
        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            spacing: 1
            Label {
                id: name
                Layout.fillWidth: true
                text: entry.title
                textFormat: Text.PlainText
                font: Typography.bodyStrong
                color: Theme.text
                elide: Text.ElideRight
                Accessible.ignored: true
            }
            Label {
                id: summary
                Layout.fillWidth: true
                text: entry.detail
                textFormat: Text.PlainText
                font: Typography.caption
                color: Theme.muted
                elide: Text.ElideRight
                Accessible.ignored: true
            }
        }
        ControlsImpl.IconImage {
            // Keep the slot, so the text never moves while a meeting is prepared.
            opacity: entry.glyph ? 1 : 0
            sourceSize: Qt.size(16, 16)
            source: entry.glyph ? Theme.icon(entry.glyph) : ""
            color: Theme.muted
            Accessible.ignored: true
        }
    }
    ProgressBar {
        visible: entry.preparing
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        anchors.leftMargin: 82
        anchors.rightMargin: 8
        anchors.bottomMargin: 2
        to: 100
        value: Math.max(0, entry.progress)
        indeterminate: entry.preparing && entry.progress < 0
        Accessible.name: entry.title + " · " + entry.detail
    }
}
