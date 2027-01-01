pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts

Rectangle {
    id: group
    required property string title
    required property string glyph
    required property string summary
    required property bool expanded
    property color swatch: "transparent"
    property alias headerName: header.objectName
    default property alias settings: body.data
    signal toggleRequested()

    readonly property int collapsedHeight: header.implicitHeight + 2 * border.width
    readonly property int bodyHeight: body.implicitHeight + 2 * body.y
    property real progress: expanded ? 1 : 0
    implicitHeight: collapsedHeight + reveal.height
    radius: Theme.radius
    border.color: Theme.highContrast ? palette.text : Theme.line
    color: Theme.highContrast ? palette.window : Theme.surface

    Behavior on progress {
        enabled: Theme.motion && group.visible
        NumberAnimation { duration: Theme.foldDuration; easing.type: Easing.OutCubic }
    }

    AbstractButton {
        id: header
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.margins: group.border.width
        y: group.border.width
        padding: 12
        hoverEnabled: true
        text: group.title
        Accessible.name: text
        Accessible.description: group.summary
        Accessible.expandable: true
        Accessible.expanded: group.expanded
        ToolTip.visible: (hovered || visualFocus) && (titleLabel.truncated || details.truncated)
        ToolTip.text: text + "\n" + group.summary
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        Keys.onLeftPressed: if (group.expanded) click()
        Keys.onRightPressed: if (!group.expanded) click()
        onClicked: {
            if (!activeFocus)
                forceActiveFocus(Qt.MouseFocusReason)
            group.toggleRequested()
        }

        background: HoverSurface {
            hovered: header.hovered
            highlighted: group.expanded || header.down
            baseColor: Theme.highContrast ? palette.window : Theme.inputFill
            highlightColor: Theme.highContrast ? palette.highlight : Theme.tint
            radius: group.radius - group.border.width
            bottomLeftRadius: Math.max(0, radius - reveal.height)
            bottomRightRadius: bottomLeftRadius
            border.width: header.visualFocus ? 2 : 0
            border.color: Theme.highContrast ? (group.expanded ? palette.highlightedText : palette.text) : Theme.accent
        }
        contentItem: RowLayout {
            spacing: 10
            IconImage {
                source: Theme.icon(group.glyph)
                sourceSize: Qt.size(20, 20)
                color: group.expanded && !Theme.highContrast ? Theme.accent : titleLabel.color
                Accessible.ignored: true
            }
            ColumnLayout {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                spacing: 2
                Label {
                    id: titleLabel
                    Layout.fillWidth: true
                    text: header.text
                    font: Typography.bodyStrong
                    color: Theme.highContrast ? (group.expanded ? palette.highlightedText : palette.text) : Theme.text
                    elide: Text.ElideRight
                }
                Label {
                    id: details
                    Layout.fillWidth: true
                    text: group.summary
                    textFormat: Text.PlainText
                    font: Typography.caption
                    color: Theme.highContrast ? titleLabel.color : Theme.muted
                    elide: Text.ElideRight
                }
            }
            Rectangle {
                visible: group.swatch.a > 0
                implicitWidth: 16
                implicitHeight: 16
                color: group.swatch
                border.color: Theme.highContrast ? palette.text : Theme.muted
                radius: 4
            }
            IconImage {
                source: Theme.icon("chevron-down")
                rotation: 180 * group.progress
                sourceSize: Qt.size(14, 14)
                color: titleLabel.color
                Accessible.ignored: true
            }
        }
    }

    // Reveal the form at its natural size so text and controls never stretch.
    Item {
        id: reveal
        anchors.top: header.bottom
        anchors.left: header.left
        anchors.right: header.right
        height: Math.round(group.bodyHeight * group.progress)
        clip: true
        visible: group.expanded || height > 0
        enabled: group.expanded
        Rectangle {
            width: parent.width
            height: 1
            color: group.border.color
        }
        ColumnLayout {
            id: body
            x: header.padding
            y: header.padding
            width: parent.width - 2 * x
            spacing: 12
        }
    }
}
