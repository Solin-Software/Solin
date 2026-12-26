pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: pad
    required property var ptz
    required property bool interactive
    readonly property bool holding: direction !== null
    property Direction direction
    property bool compact: false
    property int heldKey: 0
    spacing: 8

    function focusControls() {
        stopButton.forceActiveFocus(Qt.TabFocusReason)
    }

    // The same physical zoom key can be released after Shift.
    function motionKey(key: int): int {
        return key === Qt.Key_Equal ? Qt.Key_Plus : key
    }

    function start(button: Direction, key: int) {
        if (!interactive || holding)
            return
        heldKey = key
        direction = button
        renew.start()
        send()
    }

    function send() {
        if (!interactive || !direction) {
            cancel()
            return
        }
        const scale = speed.value / 100
        ptz.move(direction.pan * scale, direction.tilt * scale, direction.zoom * scale)
        if (!ptz.moving)
            cancel()
    }

    function cancel(force = false) {
        const stop = force || (holding && ptz?.moving)
        renew.stop()
        direction = null
        heldKey = 0
        if (stop)
            ptz?.stop()
    }

    readonly property bool moving: ptz.moving
    onMovingChanged: if (!moving && holding) cancel()
    onInteractiveChanged: if (!interactive) cancel()
    readonly property string error: ptz.error
    onErrorChanged: if (error) cancel()
    Component.onDestruction: cancel()
    Timer {
        id: renew
        interval: 250
        repeat: true
        onTriggered: pad.send()
    }

    component Direction: Button {
        id: control
        property int pan: 0
        property int tilt: 0
        property int zoom: 0
        Layout.fillWidth: true
        Layout.preferredWidth: pad.compact ? 30 : 44
        Layout.preferredHeight: pad.compact ? 30 : 40
        display: AbstractButton.IconOnly
        icon.width: 18
        icon.height: 18
        focusPolicy: Qt.ClickFocus
        Accessible.name: text
        ToolTip.text: text
        ToolTip.delay: 600
        ToolTip.visible: hovered && !pad.holding
        highlighted: pad.direction === control
        onActiveFocusChanged: if (!activeFocus) pad.cancel()
        onPressed: pad.start(control, 0)
        onPressedChanged: if (!pressed && pad.direction === control && !pad.heldKey) pad.cancel()
        onCanceled: if (pad.direction === control) pad.cancel()
    }

    GridLayout {
        Layout.fillWidth: true
        columns: 5
        columnSpacing: pad.compact ? 3 : 5
        rowSpacing: columnSpacing
        Keys.onPressed: event => {
            if (event.modifiers & ~(Qt.ShiftModifier | Qt.KeypadModifier))
                return
            let button
            const key = pad.motionKey(event.key)
            switch (key) {
            case Qt.Key_Left: button = panLeft; break
            case Qt.Key_Right: button = panRight; break
            case Qt.Key_Up: button = up; break
            case Qt.Key_Down: button = down; break
            case Qt.Key_Plus: button = zoomIn; break
            case Qt.Key_Minus: button = zoomOut; break
            default: return
            }
            event.accepted = true
            if (!event.isAutoRepeat)
                pad.start(button, key)
        }
        Keys.onReleased: event => {
            if (pad.heldKey === pad.motionKey(event.key) && !event.isAutoRepeat) {
                pad.cancel()
                event.accepted = true
            }
        }

        Direction {
            id: up
            Layout.row: 0
            Layout.column: 1
            tilt: 1
            icon.source: Theme.icon("chevron-up")
            text: qsTr("Tilt up")
        }
        Direction {
            id: panLeft
            objectName: "ptzLeft"
            Layout.row: 1
            Layout.column: 0
            pan: -1
            icon.source: Theme.icon("chevron-left")
            text: qsTr("Pan left")
        }
        Button {
            id: stopButton
            objectName: "ptzStop"
            Layout.row: 1
            Layout.column: 1
            Layout.fillWidth: true
            Layout.preferredWidth: pad.compact ? 30 : 44
            Layout.preferredHeight: pad.compact ? 30 : 40
            display: AbstractButton.IconOnly
            icon.source: Theme.icon("ptz-stop")
            icon.width: 18
            icon.height: 18
            text: qsTr("Stop camera")
            Accessible.description: hint.text
            ToolTip.text: text
            ToolTip.visible: hovered && !pad.holding
            ToolTip.delay: 600
            onActiveFocusChanged: if (!activeFocus) pad.cancel()
            onPressed: pad.cancel(true)
            Keys.onReturnPressed: pad.cancel(true)
            Keys.onEnterPressed: pad.cancel(true)
        }
        Direction {
            id: panRight
            Layout.row: 1
            Layout.column: 2
            pan: 1
            icon.source: Theme.icon("chevron-right")
            text: qsTr("Pan right")
        }
        Direction {
            id: down
            Layout.row: 2
            Layout.column: 1
            tilt: -1
            icon.source: Theme.icon("chevron-down")
            text: qsTr("Tilt down")
        }
        Rectangle {
            Layout.row: 0
            Layout.column: 3
            Layout.rowSpan: 3
            Layout.fillHeight: true
            Layout.leftMargin: 6
            Layout.rightMargin: 6
            implicitWidth: 1
            color: Theme.line
        }
        Direction {
            id: zoomIn
            Layout.row: 0
            Layout.column: 4
            zoom: 1
            icon.source: Theme.icon("add")
            text: qsTr("Zoom in")
        }
        Label {
            Layout.row: 1
            Layout.column: 4
            Layout.alignment: Qt.AlignCenter
            text: qsTr("Zoom")
            font: Typography.secondaryStrong
            opacity: Theme.highContrast ? 1 : 0.8
        }
        Direction {
            id: zoomOut
            Layout.row: 2
            Layout.column: 4
            zoom: -1
            icon.source: Theme.icon("minus")
            text: qsTr("Zoom out")
        }
    }

    Label {
        id: hint
        visible: !pad.compact
        Layout.fillWidth: true
        text: qsTr("Hold an arrow key to move or + / − to zoom.")
        font: Typography.caption
        opacity: Theme.highContrast ? 1 : 0.8
        wrapMode: Text.Wrap
    }
    RowLayout {
        Layout.fillWidth: true
        spacing: 10
        Label {
            id: speedLabel
            text: qsTr("Speed")
            font: Typography.secondaryStrong
        }
        Slider {
            id: speed
            objectName: "ptzSpeed"
            Layout.fillWidth: true
            Layout.minimumWidth: 40
            Accessible.name: speedLabel.text
            from: 5
            to: 100
            stepSize: 5
            snapMode: Slider.SnapAlways
            value: pad.ptz.speed
            onMoved: pad.ptz.setSpeed(value)
        }
        Label {
            id: percent
            Layout.preferredWidth: metrics.advanceWidth
            horizontalAlignment: Text.AlignRight
            font: Typography.tabular
            text: qsTr("%1%").arg(Math.round(speed.value))
            TextMetrics { id: metrics; font: percent.font; text: qsTr("%1%").arg(100) }
        }
    }
}
