pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

Rectangle {
    id: panel
    required property var timer
    required property bool compact
    required property string digitFamily
    // A docked host draws its own surface. Without a list beside it, the panel also selects the part.
    property bool framed: true
    property bool navigable: false
    readonly property var part: timer.selected
    readonly property var next: timer.upcoming
    readonly property var live: timer.live
    readonly property var overview: timer.summary
    readonly property bool running: part.state === "running"
    readonly property bool stopped: part.state === "stopped"
    readonly property int elapsed: running ? live.elapsed ?? 0 : part.result ?? 0
    readonly property int seconds: running ? live.display ?? 0 : stopped ? elapsed
                                         : overview.countdown ? part.target ?? 0 : 0
    readonly property bool overrun: running ? !!live.overrun : stopped && elapsed > part.target
    // A framed bar sizes itself, so only a docked one can grow with the space it receives.
    readonly property bool tall: compact && !framed && height >= 144
    readonly property int digits: !compact ? 72 : tall ? 48 : 34
    readonly property bool paced: overview.pacing === "monitor" || overview.pacing === "automatic"
    readonly property string statusText: overrun ? qsTr("Over time") : stopped ? qsTr("Completed")
                                          : running ? qsTr("In progress") : qsTr("Ready")
    signal editPart(var row)
    signal confirm(string action, var row)
    signal configureTime()

    readonly property Item entry: compact ? compactPrimary : widePrimary
    function focusEntry() {
        if (entry.enabled)
            entry.forceActiveFocus(Qt.TabFocusReason)
    }

    // Updates every second stay silent. Announce only the moment the part runs over.
    onOverrunChanged: if (visible && running && overrun) Accessible.announce(part.title + " · " + statusText)

    color: framed ? Theme.card : "transparent"
    border.color: Theme.line
    border.width: framed ? 1 : 0
    radius: framed ? Theme.radius : 0
    implicitHeight: compact ? bar.implicitHeight + 16 : details.implicitHeight + 32

    // Preserve keyboard intent when changing layouts, including the specific correction.
    onCompactChanged: {
        const focused = find(compact ? details : bar, item => item.activeFocus && item.objectName)
        if (!focused) return
        const twin = find(compact ? bar : details, item => item.objectName === focused.objectName)
        Qt.callLater(transferFocus, twin ?? entry)
    }

    function find(root: Item, matches: var): Item {
        if (matches(root)) return root
        for (const child of root.children) {
            const found = find(child, matches)
            if (found) return found
        }
        return null
    }

    function transferFocus(target: Item) {
        if (target.visible && target.enabled && !Window.window?.activeFocusItem?.visible)
            target.forceActiveFocus(Qt.TabFocusReason)
    }

    Connections {
        target: panel.Window.window
        function onActiveFocusItemChanged() {
            const item = panel.Window.window?.activeFocusItem
            if (!panel.compact && item?.activeFocus && scroll.visible) {
                let ancestor = item
                while (ancestor && ancestor !== details) ancestor = ancestor.parent
                if (ancestor) scroll.positionViewAtChild(item, Flickable.Contain)
            }
        }
    }

    component Readout: Label {
        objectName: "partReadout"
        text: (panel.seconds < 0 ? "−" : "") + Duration.format(Math.abs(panel.seconds))
        horizontalAlignment: Text.AlignHCenter
        // Reserve the sign and two minute digits so the size never changes while counting past zero.
        font: Typography.timerDigits(panel.digitFamily, Math.max(Typography.minimumResultSize,
            Math.min(panel.digits, Math.floor(panel.digits * width / Math.max(1, widest.advanceWidth)))))
        TextMetrics {
            id: widest
            font: Typography.timerDigits(panel.digitFamily, panel.digits)
            text: "−" + Duration.format(Math.max(600, Math.abs(panel.seconds))).replace(/\d/g, "0")
        }
        color: panel.overrun ? Theme.recording : Theme.text
        Accessible.name: panel.statusText + " · " + text
    }
    component CommandButton: Button {
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    }
    component CommandIcon: IconButton {
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    }
    component Primary: CommandButton {
        objectName: "partPrimary"
        enabled: !!panel.part.key && !panel.timer.busy
        highlighted: true
        icon.source: Theme.icon(panel.running ? "ptz-stop" : panel.stopped ? "reset" : "play")
        text: panel.running ? qsTr("Stop") : panel.stopped ? qsTr("Restart") : qsTr("Start")
        onClicked: {
            if (panel.running) panel.timer.stop()
            else if (panel.stopped) panel.confirm("restart", panel.part)
            else panel.timer.start(panel.part.key)
        }
    }
    component ResetPart: CommandButton {
        objectName: "partReset"
        enabled: panel.stopped && !panel.timer.busy
        text: qsTr("Reset")
        onClicked: panel.confirm("reset", panel.part)
    }
    component Next: CommandIcon {
        objectName: "partNext"
        glyph: "next"
        ink: panel.next.key ? Theme.text : palette.disabled.buttonText
        enabled: !!panel.next.key && !panel.timer.busy
        text: qsTr("Start next part") + (panel.next.title ? " · " + panel.next.title : "")
        onClicked: panel.timer.start(panel.next.key)
    }
    component Selection: Row {
        visible: panel.navigable
        SelectButton {
            objectName: "partPrevious"
            glyph: "chevron-left"
            text: qsTr("Previous part")
            target: panel.timer.previous
            limitReason: qsTr("This is the first part.")
        }
        SelectButton {
            objectName: "partFollowing"
            glyph: "chevron-right"
            text: qsTr("Next part")
            target: panel.timer.following
            limitReason: qsTr("This is the last part.")
        }
    }
    component SelectButton: CommandIcon {
        required property var target
        required property string limitReason
        unavailableReason: panel.running ? qsTr("Stop the current part to choose another one.")
                                         : target.key ? "" : limitReason
        onClicked: {
            if (unavailable) return
            panel.timer.select(target.key)
            Accessible.announce(panel.part.title + " · " + panel.statusText)
        }
    }
    component EditPart: CommandIcon {
        objectName: "partEdit"
        glyph: "edit"
        text: qsTr("Edit part")
        enabled: !!panel.part.key && !panel.timer.busy
        onClicked: panel.editPart(panel.part)
    }
    component Status: Label {
        elide: Text.ElideRight
        font: Typography.secondaryStrong
        text: panel.statusText
        color: panel.overrun ? Theme.recording : panel.running ? Theme.accent : Theme.muted
    }
    component Correction: CommandButton {
        required property int modelData
        objectName: "partAdjust" + modelData
        Layout.fillWidth: true
        Layout.minimumWidth: 46
        leftPadding: 4
        rightPadding: 4
        text: (modelData < 0 ? "−" : "+") + Duration.format(Math.abs(modelData))
        enabled: panel.running && !panel.timer.busy && (modelData < 0
                 ? panel.elapsed > 0 : panel.live.limit == null || modelData <= panel.live.limit)
        Accessible.name: qsTr("Adjust elapsed time by %1").arg(text)
        onClicked: panel.timer.adjust(modelData)
    }
    component Progress: Rectangle {
        implicitHeight: 4
        radius: 2
        color: Theme.line
        Rectangle {
            width: parent.width * Math.min(1, panel.elapsed / Math.max(1, panel.part.target ?? 1))
            height: parent.height
            radius: parent.radius
            color: panel.overrun ? Theme.recording : Theme.accent
        }
    }
    component Overview: Label {
        text: qsTr("%1 of %2 completed").arg(panel.overview.completed || 0).arg(panel.overview.count || 0)
            + "  ·  " + qsTr("Planned %1").arg(Duration.format(panel.overview.total || 0))
        color: Theme.muted
        font: Typography.secondary
    }
    function formatTime(epoch: double): string {
        return new Date(epoch).toLocaleTimeString(Qt.locale(Qt.uiLanguage), Locale.ShortFormat)
    }
    component Pace: RowLayout {
        id: pace
        // Keeps the values together at the start of a wide row instead of spreading them.
        property bool joined: false
        // Without room for both values, the deviation matters most.
        property bool brief: false
        visible: panel.paced
        Label {
            visible: !(pace.joined && setup.visible) && !(pace.brief && deviation.visible)
            Layout.fillWidth: true
            Layout.maximumWidth: pace.joined ? implicitWidth : Infinity
            elide: Text.ElideRight
            font: Typography.secondary
            color: Theme.muted
            id: forecast
            text: panel.live.end ? qsTr("Estimated end %1").arg(panel.formatTime(panel.live.end))
                : panel.overview.availability === "awaiting_reset" ? qsTr("Reset to apply the new times")
                : panel.overview.pacing === "automatic" ? qsTr("Automatic timing") : qsTr("Timing monitor")
        }
        ToolButton {
            id: setup
            objectName: "partSetTimes"
            Layout.preferredHeight: 24
            Layout.leftMargin: pace.joined ? -4 : 0
            Layout.rightMargin: pace.joined ? 0 : -4
            topPadding: 0
            bottomPadding: 0
            leftPadding: 4
            rightPadding: 4
            visible: panel.overview.availability === "missing_window"
            text: qsTr("Set times")
            onClicked: panel.configureTime()
        }
        Label {
            id: deviation
            visible: !!panel.live.end
            readonly property string amount: Duration.format(Math.abs(panel.live.deviation || 0))
            font: Typography.secondaryStrong
            text: panel.live.status === "ahead" ? qsTr("%1 ahead").arg(amount)
                : panel.live.status === "behind" ? qsTr("%1 behind").arg(amount) : qsTr("On time")
            color: panel.live.status === "behind" ? Theme.recording : Theme.accent
            Accessible.name: forecast.visible ? text : forecast.text + " · " + text
        }
        Item { visible: pace.joined; Layout.fillWidth: true }
    }

    component ZoneDivider: Rectangle {
        visible: bar.visible && bar.wide
        anchors.verticalCenter: bar.verticalCenter
        width: 1
        height: clockZone.height
        color: Theme.line
    }
    ZoneDivider { x: bar.x + clockZone.x - bar.columnSpacing / 2 }
    ZoneDivider { x: bar.x + clockZone.x + clockZone.width + bar.columnSpacing / 2 }

    // Reads like the tall layout from left to right: the part, its clock and what comes next.
    GridLayout {
        id: bar
        readonly property bool wide: width >= 860
        readonly property int clockWidth: Math.max(336, Math.min(420, Math.round(width * (wide ? 0.4 : 0.5))))
        visible: panel.compact
        anchors { left: parent.left; right: parent.right; leftMargin: 16; rightMargin: 16 }
        y: Math.max(8, Math.round((panel.height - implicitHeight) / 2))
        columns: wide ? 3 : 2
        columnSpacing: wide ? 32 : 16
        rowSpacing: 2

        ColumnLayout {
            Layout.row: 0
            Layout.column: 0
            Layout.fillWidth: true
            Layout.preferredWidth: 1
            Layout.alignment: bar.wide ? Qt.AlignVCenter : Qt.AlignTop
            spacing: 2
            RowLayout {
                spacing: 0
                Status { Layout.fillWidth: true }
                Selection {}
                EditPart { visible: bar.wide }
            }
            Label {
                Layout.fillWidth: true
                text: panel.part.title || ""
                textFormat: Text.PlainText
                elide: Text.ElideRight
                font: bar.wide ? Typography.groupTitle : Typography.bodyStrong
                color: Theme.text
            }
            Overview {
                visible: bar.wide
                Layout.fillWidth: true
                elide: Text.ElideRight
            }
        }
        ColumnLayout {
            id: clockZone
            Layout.row: 0
            Layout.column: 1
            Layout.rowSpan: bar.wide ? 1 : 2
            Layout.preferredWidth: bar.clockWidth
            Layout.maximumWidth: bar.clockWidth
            Layout.alignment: Qt.AlignVCenter
            spacing: panel.tall ? 8 : 4
            RowLayout {
                spacing: 4
                Repeater { model: [-60, -1]; delegate: Correction {} }
                Readout {
                    Layout.preferredWidth: Math.max(112, Math.round(bar.clockWidth * 0.4))
                    Layout.preferredHeight: panel.digits + 6
                    verticalAlignment: Text.AlignVCenter
                }
                Repeater { model: [1, 60]; delegate: Correction {} }
            }
            RowLayout {
                spacing: 8
                Label {
                    text: Duration.format(panel.elapsed)
                    font: Typography.timestamp
                    color: Theme.muted
                    Accessible.name: qsTr("Elapsed %1").arg(text)
                }
                Progress { Layout.fillWidth: true }
                Label {
                    text: Duration.format(panel.part.target ?? 0)
                    font: Typography.timestamp
                    color: Theme.muted
                    Accessible.name: qsTr("Target %1").arg(text)
                }
            }
            RowLayout {
                spacing: 8
                uniformCellSizes: true
                Primary { id: compactPrimary; Layout.fillWidth: true }
                ResetPart { Layout.fillWidth: true }
            }
        }
        ColumnLayout {
            Layout.row: bar.wide ? 0 : 1
            Layout.column: bar.wide ? 2 : 0
            Layout.fillWidth: true
            Layout.preferredWidth: 1
            Layout.alignment: bar.wide ? Qt.AlignVCenter : Qt.AlignBottom
            spacing: 2
            RowLayout {
                spacing: 4
                Next { Layout.leftMargin: -8 }
                ColumnLayout {
                    spacing: 0
                    Label {
                        text: qsTr("Up next")
                        font: Typography.captionStrong
                        color: Theme.muted
                    }
                    Label {
                        Layout.fillWidth: true
                        text: panel.next.title || "—"
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        font: bar.wide ? Typography.bodyStrong : Typography.secondary
                        color: Theme.text
                    }
                }
            }
            Pace {
                joined: true
                brief: !bar.wide
                Layout.fillWidth: true
                // The smallest dock keeps the commands and drops the forecast.
                visible: panel.paced && (bar.wide || panel.framed || panel.height >= 128)
            }
        }
    }

    Flickable {
        id: scroll
        visible: !panel.compact
        anchors.fill: parent
        anchors.margins: 2
        contentWidth: width
        contentHeight: details.implicitHeight + 32
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        acceptedButtons: ScrollPolicy.dragButtons
        ScrollBar.vertical: VerticalScrollBar {}
        ColumnLayout {
            id: details
            x: 16
            y: 16
            width: parent.width - 32
            spacing: 12
            RowLayout {
                Layout.fillWidth: true
                Status { Layout.fillWidth: true }
                Selection {}
                EditPart {}
            }
            Label {
                Layout.fillWidth: true
                Layout.preferredHeight: 48
                text: panel.part.title || ""
                textFormat: Text.PlainText
                color: Theme.text
                font: Typography.groupTitle
                maximumLineCount: 2
                wrapMode: Text.Wrap
                elide: Text.ElideRight
            }
            Readout { Layout.fillWidth: true }
            Progress { Layout.fillWidth: true }
            RowLayout {
                Layout.fillWidth: true
                Label {
                    Layout.fillWidth: true
                    color: Theme.muted
                    font: Typography.secondary
                    text: qsTr("Elapsed %1").arg(Duration.format(panel.elapsed))
                }
                Label {
                    color: Theme.muted
                    font: Typography.secondary
                    text: qsTr("Target %1").arg(Duration.format(panel.part.target ?? 0))
                }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                uniformCellSizes: true
                Primary { id: widePrimary; Layout.fillWidth: true; Layout.preferredHeight: 40 }
                ResetPart { Layout.fillWidth: true; Layout.preferredHeight: 40 }
            }
            RowLayout {
                spacing: 4
                Repeater { model: [-60, -1, 1, 60]; delegate: Correction {} }
            }
            ColumnLayout {
                Layout.fillWidth: true
                visible: panel.paced
                spacing: 4
                Label {
                    visible: panel.overview.availability !== "missing_window"
                    font: Typography.captionStrong
                    color: Theme.muted
                    text: panel.live.end ? panel.formatTime(panel.live.opening) + " – " + panel.formatTime(panel.live.closing) : ""
                }
                Pace { Layout.fillWidth: true }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
            RowLayout {
                Layout.fillWidth: true
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 4
                    Label {
                        font: Typography.captionStrong
                        color: Theme.muted
                        text: qsTr("Up next")
                    }
                    Label {
                        Layout.fillWidth: true
                        font: Typography.bodyStrong
                        text: panel.next.title || "—"
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                    }
                }
                Next {}
            }
            Overview {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
            }
        }
    }
}
