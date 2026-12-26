pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

Item {
    id: stage
    required property var editor
    required property bool ready
    readonly property bool compact: width < 440

    // The scene graph moves the prepared texture. Only Apply and Reset contact the projector.
    Item {
        id: frame
        anchors.centerIn: parent
        width: stage.editor.match ? Math.min(stage.width, stage.height * stage.editor.aspect) : stage.width
        height: stage.editor.match ? width / stage.editor.aspect : stage.height
        clip: true
        Rectangle {
            anchors.fill: parent
            visible: stage.editor.match
            color: "black"
        }
        Image {
            width: frame.width
            height: frame.height
            x: frame.width * stage.editor.offset.x
            y: frame.height * stage.editor.offset.y
            scale: stage.editor.zoom
            source: stage.editor.source
            fillMode: Image.PreserveAspectFit
            cache: false
            smooth: true
        }
        function move(dx: real, dy: real) {
            if (width > 0 && height > 0)
                stage.editor.pan(dx / width, dy / height)
        }
        PanArea {
            dragThreshold: 0
            onPanned: (dx, dy) => frame.move(dx, dy)
        }
        PinchHandler {
            target: null
            onScaleChanged: delta => stage.editor.magnify(delta)
            onTranslationChanged: delta => frame.move(delta.x, delta.y)
        }
        WheelHandler {
            target: null
            acceptedModifiers: Qt.ControlModifier
            onWheel: event => {
                if (event.angleDelta.y)
                    stage.editor.magnify(Math.pow(1.12, event.angleDelta.y / 120))
            }
        }
    }

    Rectangle {
        id: tools
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: Math.min(18, Math.max(0, stage.height - height))
        width: actions.implicitWidth + 12
        height: actions.implicitHeight + 12
        visible: stage.editor.source.toString().length > 0
        color: Theme.card
        border.color: Theme.line
        radius: Theme.radius
        RowLayout {
            id: actions
            anchors.centerIn: parent
            spacing: stage.compact ? 1 : 5
            IconButton {
                glyph: "viewport"
                text: qsTr("Match projection aspect ratio")
                checkable: true
                checked: stage.editor.match
                ink: checked ? Theme.accent : Theme.text
                onToggled: stage.editor.setMatch(checked)
            }
            IconButton {
                glyph: "bounds"
                text: qsTr("Keep image within frame")
                checkable: true
                enabled: stage.editor.match
                checked: stage.editor.constrained
                ink: !enabled ? Theme.muted : checked ? Theme.accent : Theme.text
                onToggled: stage.editor.setConstrained(checked)
            }
            Rectangle { implicitWidth: 1; implicitHeight: 20; color: Theme.line }
            IconButton {
                glyph: "minus"
                text: qsTr("Zoom out")
                enabled: stage.editor.zoom > 0.1
                onClicked: stage.editor.magnify(1 / 1.15)
            }
            Label {
                Layout.preferredWidth: 54
                text: qsTr("%1%").arg(Math.round(stage.editor.zoom * 100))
                font: Typography.secondaryStrong
                color: Theme.text
                horizontalAlignment: Text.AlignHCenter
            }
            IconButton {
                glyph: "add"
                text: qsTr("Zoom in")
                enabled: stage.editor.zoom < 10
                onClicked: stage.editor.magnify(1.15)
            }
            Rectangle { implicitWidth: 1; implicitHeight: 20; color: Theme.line }
            IconButton {
                glyph: "reset"
                text: qsTr("Reset framing")
                enabled: stage.ready && stage.editor.canReset
                onClicked: stage.editor.reset(Theme.motion)
            }
            Button {
                Layout.preferredWidth: stage.compact ? 40 : implicitWidth
                highlighted: enabled
                text: qsTr("Apply to projector")
                display: stage.compact ? AbstractButton.IconOnly : AbstractButton.TextOnly
                icon.source: Theme.icon("cast")
                Accessible.name: text
                ToolTip.visible: stage.compact && hovered
                ToolTip.text: text
                ToolTip.delay: 500
                enabled: stage.ready && stage.editor.dirty
                onClicked: stage.editor.apply(Theme.motion)
            }
        }
    }
}
