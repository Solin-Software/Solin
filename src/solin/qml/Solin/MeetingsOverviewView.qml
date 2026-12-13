pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: root
    objectName: "meetingsOverview"
    color: appTheme.bg

    property bool active: true
    readonly property var overview: typeof meetingOverview === "undefined" ? null : meetingOverview
    readonly property var weeks: overview ? overview.weeks : []
    readonly property string selectedWeek: overview ? overview.selectedWeek : ""
    readonly property bool isCurrentWeek: !overview || overview.isCurrentWeek
    readonly property int pageGutter: Math.max(12, Math.min(34, Math.round(width * 0.045)))
    readonly property int contentLeftInset: 16
    readonly property int contentRightInset: 20
    readonly property int topInset: width < 430 ? 17 : 23
    readonly property string chooseWeekText: qsTranslate("WeekPicker", "Jump to week")

    enabled: active
    onEnabledChanged: if (!enabled) picker.close()
    onVisibleChanged: if (!visible) picker.close()
    onSelectedWeekChanged: cardsViewport.contentY = 0
    onWeeksChanged: if (!weeks.length) picker.close()

    Connections {
        target: root.overview
        function onHidden() { picker.close() }
    }

    component WeekStep: AppActionButton {
        id: step

        required property string iconName
        property bool emphasized: false

        Layout.preferredWidth: navigation.stepWidth
        Layout.preferredHeight: 40
        padding: 0
        opacity: enabled ? 1 : 0.4
        onEnabledChanged: {
            if (!enabled && activeFocus && root.enabled && root.visible)
                dateButton.forceActiveFocus(Qt.OtherFocusReason)
        }

        background: Rectangle {
            readonly property color accent: appTheme.accent
            radius: 8
            color: step.pressed ? appTheme.hoverStrong
                : step.emphasized ? Qt.rgba(accent.r, accent.g, accent.b, step.hovered ? 0.22 : 0.14)
                : step.hovered ? appTheme.hover : "transparent"
            border.width: step.visualFocus ? 2 : 1
            border.color: step.visualFocus ? accent
                : step.emphasized ? Qt.rgba(accent.r, accent.g, accent.b, step.hovered ? 0.55 : 0.30)
                : step.hovered ? appTheme.borderStrong : appTheme.border_
            Behavior on color { ColorAnimation { duration: 130 } }
            Behavior on border.color { ColorAnimation { duration: 130 } }
        }

        contentItem: Item {
            MeetingOverviewIcon {
                name: step.iconName
                tint: step.emphasized ? appTheme.accentText : appTheme.textSecondary
                size: 14
                anchors.centerIn: parent
            }
        }

        AppToolTip {
            visible: step.enabled && (step.hovered || step.visualFocus)
            text: step.text
        }
    }

    RowLayout {
        id: navigation
        readonly property int stepWidth: root.width < 430 ? 34 : 40
        readonly property bool compactDate: width - 4 * (stepWidth + spacing) < 164
        anchors.top: parent.top
        anchors.topMargin: root.topInset
        anchors.horizontalCenter: parent.horizontalCenter
        width: Math.max(0, Math.min(400, root.width - 2 * root.pageGutter))
        spacing: root.width < 430 ? 3 : 6

        // Balance the return button on the far side so the date stays centered.
        Item { Layout.preferredWidth: navigation.stepWidth }

        WeekStep {
            objectName: "meetingWeekPreviousButton"
            iconName: "previous"
            text: qsTranslate("WeekNavBar", "Previous week")
            enabled: !!root.overview && root.overview.canGoPrevious
            onClicked: root.overview.previousWeek()
        }

        AppActionButton {
            id: dateButton
            objectName: "meetingWeekDateButton"

            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredHeight: summary.implicitHeight
            padding: 0
            text: root.overview ? root.overview.weekLabel : ""
            enabled: root.weeks.length > 0
            Accessible.name: text === "" ? root.chooseWeekText : root.chooseWeekText + " · " + text
            Accessible.description: summary.noticeText
            onClicked: picker.open()
            Keys.onDownPressed: if (enabled) picker.open()

            background: WeekNavigationSummary {
                id: summary
                currentWeek: root.isCurrentWeek
                weekLabel: {
                    if (navigation.compactDate) {
                        const week = root.weeks.find(entry => entry.key === root.selectedWeek)
                        if (week)
                            return week.label
                    }
                    return dateButton.text
                }
                labelPadding: navigation.compactDate ? 17 : 22
                highlighted: dateButton.hovered || dateButton.down || picker.visible
                focusRing: dateButton.visualFocus
            }

            contentItem: Item {
                MeetingOverviewIcon {
                    anchors.right: parent.right
                    anchors.rightMargin: navigation.compactDate ? 5 : 8
                    anchors.verticalCenter: parent.verticalCenter
                    name: "chevron-down"
                    tint: appTheme.textSecondary
                    size: 14
                    rotation: picker.visible ? 180 : 0
                }
            }

            AppToolTip {
                visible: !picker.visible && (summary.truncated || navigation.compactDate)
                    && (dateButton.hovered || dateButton.visualFocus)
                text: summary.noticeText ? dateButton.text + " · " + summary.noticeText : dateButton.text
            }
        }

        WeekStep {
            objectName: "meetingWeekNextButton"
            iconName: "next"
            text: qsTranslate("WeekNavBar", "Next week")
            enabled: !!root.overview && root.overview.canGoNext
            onClicked: root.overview.nextWeek()
        }

        WeekStep {
            objectName: "meetingWeekHomeButton"
            iconName: "home"
            emphasized: enabled
            text: root.isCurrentWeek ? qsTranslate("AdvancedTimerPage", "Current week")
                : qsTranslate("AdvancedTimerPage", "Back to current week")
            enabled: !!root.overview && root.weeks.length > 0 && !root.isCurrentWeek
            onClicked: root.overview.currentWeek()
        }
    }

    Flickable {
        id: cardsViewport
        anchors.top: navigation.bottom
        anchors.topMargin: 15
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        contentWidth: width
        contentHeight: cardsColumn.height + root.topInset
        flickableDirection: Flickable.VerticalFlick
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        ScrollBar.vertical: AppScrollBar {
            visible: cardsViewport.contentHeight > cardsViewport.height
        }

        function reveal(item: Item) {
            const top = item.mapToItem(cardsColumn, 0, 0).y
            contentY = Math.max(0, Math.min(top, Math.max(contentY, top + item.height - height)))
        }

        Column {
            id: cardsColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: root.contentLeftInset
            anchors.rightMargin: root.contentRightInset
            spacing: 12

            Repeater {
                id: cards
                model: root.overview ? root.overview.cards : null

                delegate: MeetingOverviewCard {
                    required property int index

                    width: cardsColumn.width
                    showDivider: kind === "memorial" && index > 0
                    onActivated: root.overview.activate(kind)
                    onUpdateRequested: root.overview.updateMeeting(kind)
                    onRepairRequested: root.overview.repairMeeting(kind)
                    onKeyboardFocused: function(item) { cardsViewport.reveal(item) }
                }
            }

            Text {
                visible: cards.count === 0
                width: cardsColumn.width
                topPadding: 24
                horizontalAlignment: Text.AlignHCenter
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                text: qsTranslate("_PubCard", "No meeting this week")
                color: appTheme.textSecondary
                font.pixelSize: 14
            }
        }
    }

    MeetingWeekPicker {
        id: picker
        parent: root
        x: Math.round((root.width - width) / 2)
        y: navigation.y + navigation.height + 9
        width: Math.max(0, Math.min(474, root.width - 2 * root.pageGutter))
        viewportHeight: Math.max(0, root.height - y - root.pageGutter)
        title: root.chooseWeekText
        weeks: root.weeks
        selectedWeek: root.selectedWeek
        onWeekChosen: function(key) { root.overview.selectWeek(key) }
        onClosed: if (root.enabled && root.visible && dateButton.enabled)
            dateButton.forceActiveFocus(Qt.PopupFocusReason)
    }
}
