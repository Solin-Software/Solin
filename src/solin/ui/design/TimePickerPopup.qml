pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "TimeOfDay.js" as Time

AppFlyout {
    id: panel
    required property bool twelveHour
    required property int minuteStep
    signal chosen(int hour, int minute)

    onAboutToShow: placeBesideParent()
    width: twelveHour ? 246 : 210
    padding: 10
    margins: 8
    enter: null
    exit: null

    function setTime(hour: int, minute: int) {
        hours.resetTo(twelveHour ? hour % 12 : hour)
        minutes.resetTo(minute)
        if (twelveHour)
            period.resetTo(hour >= 12 ? 1 : 0)
    }

    function confirm() {
        const hour = twelveHour ? Time.withPeriod(hours.currentIndex, period.currentIndex === 1)
                                : hours.currentIndex
        chosen(hour, minutes.currentIndex)
        close()
    }

    onOpened: hours.forceActiveFocus(Qt.PopupFocusReason)

    component Wheel: Tumbler {
        id: column
        required property var labelFor
        property int step: 1
        Layout.fillWidth: true
        Layout.preferredHeight: 160
        visibleItemCount: 5
        clip: true
        Accessible.role: Accessible.SpinBox
        Accessible.description: labelFor(currentIndex)
        Accessible.onIncreaseAction: moveBy(1)
        Accessible.onDecreaseAction: moveBy(-1)

        function resetTo(index: int) {
            positionViewAtIndex(index, Tumbler.Center)
        }

        function moveBy(delta: int) {
            currentIndex = (currentIndex + delta * step + count) % count
        }

        Keys.onUpPressed: moveBy(-1)
        Keys.onDownPressed: moveBy(1)
        Keys.onReturnPressed: panel.confirm()
        Keys.onEnterPressed: panel.confirm()
        delegate: Label {
            id: row
            required property int index
            readonly property bool selected: index === column.currentIndex
            text: column.labelFor(index)
            font.pixelSize: Typography.row.pixelSize
            font.weight: selected ? Typography.strong.weight : Typography.regular.weight
            color: selected ? Theme.accent : Theme.text
            opacity: Math.abs(Tumbler.displacement) > 1.5 ? 0.65 : 1
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            Accessible.ignored: true
            background: HoverSurface {
                radius: 5
                hovered: pointer.containsMouse
                highlighted: row.selected
                border.color: row.selected && column.activeFocus ? Theme.accent : "transparent"
            }
            MouseArea {
                id: pointer
                anchors.fill: parent
                hoverEnabled: true
                onClicked: {
                    column.forceActiveFocus(Qt.MouseFocusReason)
                    column.currentIndex = row.index
                }
                onWheel: event => {
                    if (event.angleDelta.y)
                        column.moveBy(event.angleDelta.y > 0 ? -1 : 1)
                    event.accepted = true
                }
            }
        }
    }

    contentItem: ColumnLayout {
        spacing: 10
        RowLayout {
            Layout.fillWidth: true
            spacing: 5
            Wheel {
                id: hours
                Accessible.name: qsTr("Hours")
                model: panel.twelveHour ? 12 : 24
                labelFor: index => Time.digits(Time.hourNumber(index, panel.twelveHour))
                KeyNavigation.right: minutes
            }
            Label {
                text: ":"
                color: Theme.muted
                Accessible.ignored: true
            }
            Wheel {
                id: minutes
                Accessible.name: qsTr("Minutes")
                model: 60
                step: panel.minuteStep
                labelFor: index => Time.digits(index)
                KeyNavigation.right: panel.twelveHour ? period : null
            }
            Wheel {
                id: period
                visible: panel.twelveHour
                Accessible.name: qsTr("AM or PM")
                model: 2
                labelFor: index => index === 0 ? panel.locale.amText : panel.locale.pmText
            }
        }
        FlyoutActions {
            Layout.fillWidth: true
            onAccepted: panel.confirm()
            onRejected: panel.close()
        }
    }
}
