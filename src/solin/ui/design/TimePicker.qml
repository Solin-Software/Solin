pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "TimeOfDay.js" as Time

Control {
    id: picker
    required property string value
    property bool twelveHour: Time.usesPeriod(locale)
    property int minuteStep: 1
    signal timeEdited(string time)

    readonly property int hour: Number(value.slice(0, 2))
    readonly property int minute: Number(value.slice(3))
    readonly property int step: minuteStep > 0 && 60 % minuteStep === 0 ? minuteStep : 1
    readonly property string displayText: Time.display(value, locale, twelveHour)
    property int segment: 0
    property int firstDigit: -1
    property string beforePair

    implicitWidth: contentItem.implicitWidth + leftPadding + rightPadding
    implicitHeight: Math.max(34, contentItem.implicitHeight + 4)
    leftPadding: 6
    rightPadding: 3
    focusPolicy: Qt.StrongFocus
    hoverEnabled: true
    Accessible.role: Accessible.SpinBox
    Accessible.description: displayText + " · " + [qsTr("Hours"), qsTr("Minutes"), qsTr("AM or PM")][segment]
    Accessible.onIncreaseAction: adjust(1)
    Accessible.onDecreaseAction: adjust(-1)
    Accessible.onPressAction: popup.open()
    onActiveFocusChanged: if (!activeFocus) {
        selectSegment(0)
        ToolTip.hide()
    }
    onTwelveHourChanged: selectSegment(0)

    function selectSegment(index: int) {
        firstDigit = -1
        segment = Math.max(0, Math.min(twelveHour ? 2 : 1, index))
    }

    function updateTime(h: int, m: int) {
        const next = Time.encode(h, m)
        if (value !== next)
            timeEdited(next)
    }

    function adjust(delta: int) {
        firstDigit = -1
        if (segment === 0)
            updateTime((hour + delta + 24) % 24, minute)
        else if (segment === 1)
            updateTime(hour, (minute + delta * step + 60) % 60)
        else
            updateTime((hour + 12) % 24, minute)
    }

    function typeDigit(digit: int) {
        if (segment === 2)
            selectSegment(0)
        const first = firstDigit < 0
        const number = first ? digit : firstDigit * 10 + digit
        if (first)
            beforePair = value
        if (number > (segment === 0 ? 23 : 59)) {
            // Reject the pair as a unit, without saving its first digit as the time.
            firstDigit = -1
            if (value !== beforePair)
                timeEdited(beforePair)
            ToolTip.show(segment === 0 ? qsTr("Enter an hour from 00 to 23.")
                                       : qsTr("Enter minutes from 00 to 59."), 1800)
            return
        }
        ToolTip.hide()
        if (segment === 0) {
            // Accept 24-hour input even while displaying AM/PM.
            const h = twelveHour && number >= 1 && number <= 12
                    ? Time.withPeriod(number, hour >= 12) : number
            updateTime(h, minute)
            if (first && digit <= 2)
                firstDigit = digit
            else
                selectSegment(1)
        } else {
            updateTime(hour, number)
            firstDigit = first ? digit : -1
        }
    }

    Keys.onPressed: event => {
        if (event.modifiers & (Qt.ControlModifier | Qt.MetaModifier)) {
            event.accepted = false
            return
        }
        event.accepted = true
        if (event.key === Qt.Key_F4 || event.key === Qt.Key_Space
                || (event.key === Qt.Key_Down && event.modifiers & Qt.AltModifier))
            popup.open()
        else if (event.key === Qt.Key_Left || event.key === Qt.Key_Right)
            selectSegment(segment + (event.key === Qt.Key_Left ? -1 : 1))
        else if (event.key === Qt.Key_Up || event.key === Qt.Key_Down)
            adjust(event.key === Qt.Key_Up ? 1 : -1)
        else if (event.key >= Qt.Key_0 && event.key <= Qt.Key_9)
            typeDigit(event.key - Qt.Key_0)
        else if (event.text === ":")
            selectSegment(1)
        else if (twelveHour && (event.key === Qt.Key_A || event.key === Qt.Key_P)) {
            selectSegment(2)
            updateTime(Time.withPeriod(hour, event.key === Qt.Key_P), minute)
        } else if (event.key === Qt.Key_Backspace || event.key === Qt.Key_Delete) {
            firstDigit = -1
            if (segment === 0)
                updateTime(0, minute)
            else if (segment === 1)
                updateTime(hour, 0)
        } else
            event.accepted = false
    }

    component Segment: Label {
        id: part
        required property int index
        readonly property bool selected: picker.activeFocus && picker.segment === index
        width: Math.max(26, implicitWidth + 6)
        height: picker.availableHeight - 10
        anchors.verticalCenter: parent.verticalCenter
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        font: Typography.tabular
        color: selected ? Theme.accentText : Theme.text
        Accessible.ignored: true
        background: HoverSurface {
            radius: 4
            hovered: hover.hovered
            highlighted: part.selected
            highlightColor: Theme.accent
        }
        HoverHandler { id: hover }
        TapHandler {
            onTapped: {
                picker.forceActiveFocus(Qt.MouseFocusReason)
                picker.selectSegment(part.index)
            }
        }
    }

    contentItem: Row {
        Segment { index: 0; text: Time.digits(Time.hourNumber(picker.hour, picker.twelveHour)) }
        Label { text: ":"; anchors.verticalCenter: parent.verticalCenter; color: Theme.text; Accessible.ignored: true }
        Segment { index: 1; text: Time.digits(picker.minute) }
        Segment {
            visible: picker.twelveHour
            index: 2
            text: picker.hour < 12 ? picker.locale.amText : picker.locale.pmText
        }
        IconButton {
            glyph: "clock"
            text: qsTr("Choose time")
            ToolTip.visible: hovered && !popup.visible
            size: 17
            width: 32
            height: 28
            anchors.verticalCenter: parent.verticalCenter
            ink: popup.visible ? Theme.accent : Theme.text
            focusPolicy: Qt.NoFocus
            onClicked: popup.open()
        }
    }

    background: InputBackground {
        editing: picker.activeFocus || popup.visible
        hovered: picker.hovered
    }

    TimePickerPopup {
        id: popup
        twelveHour: picker.twelveHour
        minuteStep: picker.step
        onAboutToShow: setTime(picker.hour, picker.minute)
        onChosen: (hour, minute) => picker.updateTime(hour, minute)
    }
}
