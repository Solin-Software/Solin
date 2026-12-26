pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Shapes
import "../design"
import "../design/TimeOfDay.js" as Time
import "../meetings"

FormScrollPane {
    id: panel
    required property var countdown
    signal configureMeetingsRequested()
    readonly property var dataModel: countdown.model
    readonly property var calendar: Qt.locale(Qt.uiLanguage)
    readonly property bool wide: availableWidth >= 720
    readonly property bool compact: availableWidth < 370
    readonly property bool shortView: height < 310
    readonly property int inset: compact ? 12 : 20
    readonly property bool byTime: mode.currentIndex === 0
    readonly property bool active: dataModel.active
    readonly property bool annual: active ? dataModel.activeAnnual : dataModel.annual
    readonly property bool withText: annual && !!dataModel.preview.toString()
    property date now: new Date()
    property string pickedTime: ""
    property string suggested: countdown.suggestion()
    readonly property double meetingTime: dataModel.meeting?.getTime() ?? 0
    onMeetingTimeChanged: suggested = countdown.suggestion()
    onNowChanged: suggested = countdown.suggestion()
    readonly property bool tomorrow: picker.value <= Time.encode(now.getHours(), now.getMinutes())
    readonly property string readout: active ? dataModel.readout
        : byTime ? picker.displayText : length.valid ? countdown.previewDuration(length.seconds) : "--:--"
    form: content
    onContentHeightChanged: if (focused) Qt.callLater(revealFocus)
    function revealFocus() {
        reveal(focused)
    }
    onVisibleChanged: if (visible) now = new Date()
    onActiveChanged: if (!active) now = new Date()
    onByTimeChanged: if (byTime) now = new Date()
    Timer {
        running: panel.visible && panel.byTime && !panel.active
        interval: 60000 - panel.now.getSeconds() * 1000 - panel.now.getMilliseconds()
        repeat: true
        onTriggered: panel.now = new Date()
    }

    function start() {
        if (byTime)
            countdown.startToTime(picker.hour, picker.minute)
        else if (length.valid)
            countdown.startDuration(length.seconds)
    }

    function status(): string {
        switch (dataModel.status) {
        case "schedule_required": return qsTr("Set meeting days and times to start automatically.")
        case "waiting_for_projection":
            if (dataModel.reason === "no_window")
                return qsTr("Waiting for a media display until the meeting starts.")
            if (dataModel.reason === "in_use")
                return qsTr("Waiting for playback to end. The countdown can start until the meeting begins.")
            return qsTr("Projection is unavailable. Solin will retry until the meeting starts.")
        case "active": return qsTr("Counting down to the next meeting.")
        case "suppressed": return qsTr("Automatic start skipped for this meeting.")
        case "missed": return qsTr("The meeting started before the countdown could run.")
        case "ready": return qsTr("Starts automatically when a media display is available and playback is idle.")
        default: return qsTr("Show a countdown before scheduled meetings.")
        }
    }

    component Card: Rectangle {
        id: card
        default property alias controls: body.data
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        implicitHeight: body.implicitHeight + panel.inset * 2
        radius: Theme.radius
        color: Theme.card
        border.color: Theme.line
        ColumnLayout {
            id: body
            anchors.fill: parent
            anchors.margins: panel.inset
            spacing: 12
        }
    }
    component Detail: Label {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        wrapMode: Text.Wrap
        color: Theme.muted
        font: Typography.secondary
    }
    component Heading: Detail {
        color: Theme.text
        font: Typography.groupTitle
        Accessible.role: Accessible.Heading
    }
    component FieldLabel: Detail {
        color: Theme.text
        font: Typography.bodyStrong
    }
    component Rule: Rectangle {
        Layout.fillWidth: true
        implicitHeight: 1
        color: Theme.line
    }
    component Moment: GridLayout {
        id: moment
        required property string label
        required property date value
        property bool seconds: false
        Layout.fillWidth: true
        columns: width < 320 ? 1 : 2
        rowSpacing: 3
        Detail { text: moment.label }
        Label {
            font: Typography.tabular
            color: Theme.text
            text: MeetingDates.shortDayLabel(moment.value) + "  " +
                  moment.value.toLocaleTimeString(panel.calendar, moment.seconds ? "HH:mm:ss" : "HH:mm")
        }
    }

    ColumnLayout {
        id: content
        spacing: 14
        RowLayout {
            visible: !!panel.dataModel.error
            Layout.fillWidth: true
            Detail {
                color: Theme.recording
                text: panel.dataModel.error === "load" ? qsTr("Could not load countdown settings.")
                    : panel.dataModel.error === "save" ? qsTr("Could not save countdown settings.")
                    : qsTr("Could not show the countdown. Try again.")
            }
            Button {
                visible: panel.dataModel.error !== "projection"
                text: qsTr("Reload")
                onClicked: panel.countdown.reload()
            }
        }

        GridLayout {
            Layout.fillWidth: true
            Layout.topMargin: panel.shortView ? 0 : 10
            columns: panel.wide ? 2 : 1
            columnSpacing: 18
            rowSpacing: 16
            Card {
                Layout.preferredWidth: 500
                Layout.alignment: Qt.AlignTop
                Heading {
                    visible: !panel.shortView
                    text: !panel.active ? qsTr("Start manually")
                        : panel.dataModel.automatic ? qsTr("Automatic countdown") : qsTr("Countdown in progress")
                }
                Rectangle {
                    id: stage
                    Layout.fillWidth: true
                    Layout.preferredHeight: panel.shortView ? 52 : Math.min(288, Math.max(126, width * 9 / 16))
                    radius: Theme.radius
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0; color: panel.withText ? "black" : "#080e1c" }
                        GradientStop { position: 0.5; color: panel.withText ? "black" : "#182941" }
                        GradientStop { position: 1; color: panel.withText ? "black" : "#080e1c" }
                    }
                    Accessible.role: Accessible.Graphic
                    Accessible.name: panel.readout
                    Item {
                        id: annualPreview
                        visible: panel.withText && !panel.shortView
                        anchors.centerIn: parent
                        width: Math.max(0, Math.min(stage.width - 12, (stage.height - 12) * 16 / 9))
                        height: width * 9 / 16
                        // Reserve the footer even for long quotes while the artwork loads.
                        Image {
                            anchors.horizontalCenter: parent.horizontalCenter
                            width: parent.width
                            height: parent.height * panel.dataModel.artworkScale
                            source: annualPreview.visible ? panel.dataModel.preview : ""
                            fillMode: Image.PreserveAspectFit
                            asynchronous: true
                            sourceSize: Qt.size(960, 540)
                        }
                    }
                    Repeater {
                        model: dial.visible ? 12 : 0
                        Item {
                            required property int index
                            anchors.centerIn: parent
                            height: dial.height * 1.12
                            rotation: index * 30
                            Rectangle {
                                anchors.horizontalCenter: parent.horizontalCenter
                                width: 1.5
                                height: dial.width * 0.025
                                radius: 1
                                color: "#94abc6"
                            }
                        }
                    }
                    Shape {
                        id: dial
                        visible: !panel.withText && !panel.shortView
                        anchors.centerIn: parent
                        width: Math.min(stage.width, stage.height) * 0.81
                        height: width
                        preferredRendererType: Shape.CurveRenderer
                        ShapePath {
                            fillColor: "transparent"
                            strokeColor: "#354a68"
                            strokeWidth: dial.width * 0.032
                            PathAngleArc {
                                centerX: dial.width / 2
                                centerY: centerX
                                radiusX: dial.width * 0.48
                                radiusY: radiusX
                                sweepAngle: 360
                            }
                        }
                        ShapePath {
                            fillColor: "transparent"
                            strokeColor: panel.active && panel.dataModel.remaining <= 30 ? "#ffb875" : "#80dded"
                            strokeWidth: dial.width * 0.032
                            capStyle: ShapePath.RoundCap
                            PathAngleArc {
                                centerX: dial.width / 2
                                centerY: centerX
                                radiusX: dial.width * 0.48
                                radiusY: radiusX
                                startAngle: -90
                                sweepAngle: 360 * panel.dataModel.fraction
                            }
                        }
                    }
                    Label {
                        id: digits
                        anchors.centerIn: parent
                        anchors.verticalCenterOffset: annualPreview.visible ? annualPreview.height * (panel.dataModel.footerCenter - 0.5) : 0
                        width: panel.shortView ? stage.width * 0.9 : panel.withText ? annualPreview.width * 0.52 : dial.width * 0.79
                        readonly property int digitSize: panel.shortView ? Typography.title.pixelSize
                            : Math.max(minimumPixelSize, Math.round(panel.withText
                                ? annualPreview.height * 0.1 : stage.height * 0.22))
                        font: Typography.timerDigits(panel.countdown.digitFamily, digitSize)
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: 12
                        horizontalAlignment: Text.AlignHCenter
                        color: panel.dataModel.blink ? "#ff867e" : "#f6fbff"
                        text: panel.readout
                        Accessible.ignored: true
                    }
                    Rectangle {
                        visible: panel.withText
                        anchors.horizontalCenter: parent.horizontalCenter
                        y: panel.shortView ? stage.height - height - 4 : annualPreview.y + annualPreview.height * (panel.dataModel.footerCenter + 0.08) - height
                        width: digits.contentWidth
                        height: Math.max(2, digits.font.pixelSize * 0.06)
                        color: "#3f3f46"
                        Rectangle {
                            width: parent.width * panel.dataModel.fraction
                            height: parent.height
                            color: digits.color
                        }
                    }
                }
                Detail {
                    horizontalAlignment: Text.AlignHCenter
                    text: panel.active ? qsTr("Ends at %1").arg(Qt.formatTime(panel.dataModel.target, "HH:mm:ss"))
                        : !panel.byTime ? qsTr("Duration")
                        : panel.tomorrow ? qsTr("Ends tomorrow") : qsTr("Ends today")
                }
                GridLayout {
                    Layout.fillWidth: true
                    columns: width < 337 || !panel.byTime ? 1 : 2
                    columnSpacing: 12
                    rowSpacing: 8
                    ComboBox {
                        id: mode
                        objectName: "countdownMode"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        model: [qsTr("Until a time"), qsTr("For a duration")]
                        Accessible.name: qsTr("Countdown mode")
                    }
                    TimePicker {
                        id: picker
                        objectName: "countdownTime"
                        visible: panel.byTime
                        value: panel.pickedTime || panel.suggested
                        Accessible.name: qsTr("End time")
                        onTimeEdited: time => panel.pickedTime = time
                    }
                    CountdownInterval {
                        id: length
                        Layout.fillWidth: true
                        visible: !panel.byTime
                        countdown: panel.countdown
                        label: qsTr("Duration")
                        value: 600
                    }
                }
                Detail {
                    visible: panel.dataModel.busy || !panel.dataModel.hasTarget
                    text: panel.dataModel.busy ? qsTr("Starting a countdown will replace the current media.")
                        : qsTr("Player preview only. Choose a media display in Monitors to project.")
                }
                GridLayout {
                    columns: panel.active ? 2 : 1
                    Layout.fillWidth: true
                    columnSpacing: 8
                    rowSpacing: 6
                    Button {
                        id: startButton
                        objectName: "countdownStart"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        highlighted: !panel.active
                        icon.source: panel.compact ? "" : Theme.icon("play")
                        text: panel.active ? qsTr("Restart") : qsTr("Start countdown")
                        enabled: panel.dataModel.canStart && (panel.byTime || length.valid)
                        onClicked: panel.start()
                    }
                    Button {
                        objectName: "countdownStop"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        visible: panel.active
                        highlighted: true
                        text: qsTr("Stop")
                        onClicked: {
                            if (activeFocus)
                                startButton.forceActiveFocus(Qt.TabFocusReason)
                            panel.countdown.stop()
                        }
                    }
                }
            }

            ColumnLayout {
                Layout.preferredWidth: 460
                Layout.minimumWidth: 0
                Layout.fillWidth: true
                Layout.alignment: Qt.AlignTop
                spacing: 16
                Card {
                    Heading { text: qsTr("Projection appearance") }
                    CommitComboBox {
                        objectName: "countdownAppearance"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Accessible.name: qsTr("Projection appearance")
                        model: [qsTr("Circular"), qsTr("Annual text")]
                        enabled: panel.dataModel.editable
                        currentIndex: panel.dataModel.annual ? 1 : 0
                        onCommitted: index => panel.countdown.configure(index === 1, panel.dataModel.enabled,
                                                                        panel.dataModel.leadSeconds)
                    }
                    Detail {
                        text: panel.dataModel.annual && !panel.dataModel.preview.toString()
                            ? qsTr("The circular countdown appears until the annual text is available.")
                            : qsTr("Applies to future manual and automatic countdowns.")
                    }
                }
                Card {
                    RowLayout {
                        Layout.fillWidth: true
                        Heading { id: autoTitle; text: qsTr("Before meetings") }
                        Switch {
                            objectName: "countdownAuto"
                            Accessible.name: autoTitle.text
                            Accessible.description: explanation.text
                            enabled: panel.dataModel.editable
                            checked: panel.dataModel.enabled
                            onToggled: panel.countdown.configure(panel.dataModel.annual, checked,
                                                                  panel.dataModel.leadSeconds)
                        }
                    }
                    Detail { id: explanation; text: panel.status() }
                    Rule {}
                    FieldLabel { id: leadTitle; text: qsTr("Start before the meeting") }
                    CountdownInterval {
                        Layout.fillWidth: true
                        enabled: panel.dataModel.editable
                        countdown: panel.countdown
                        label: leadTitle.text
                        lead: true
                        value: panel.dataModel.leadSeconds
                        onApply: seconds => panel.countdown.configure(panel.dataModel.annual,
                                                                      panel.dataModel.enabled, seconds)
                    }
                    Rule {}
                    Moment {
                        visible: !!panel.dataModel.meeting
                        label: qsTr("Next meeting")
                        value: panel.dataModel.meeting || panel.now
                    }
                    Moment {
                        visible: !!panel.dataModel.trigger && panel.dataModel.enabled
                        label: qsTr("Countdown starts")
                        value: panel.dataModel.trigger || panel.now
                        seconds: true
                    }
                    Button {
                        objectName: "countdownSchedule"
                        Layout.fillWidth: panel.compact
                        Layout.minimumWidth: 0
                        icon.source: panel.compact ? "" : Theme.icon("edit")
                        text: panel.dataModel.meeting ? qsTr("Edit meeting times") : qsTr("Set meeting times")
                        onClicked: panel.configureMeetingsRequested()
                    }
                }
            }
        }
    }
}
