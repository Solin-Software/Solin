pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    id: picker
    objectName: "meetingWeekPicker"

    required property var weeks
    required property string selectedWeek
    required property string title
    required property real viewportHeight
    signal weekChosen(string key)

    property string focusedWeek: ""
    readonly property int columns: width >= 300 ? 2 : 1
    readonly property int optionHeight: 52
    readonly property int headerHeight: 36
    readonly property int headerGap: 6

    padding: 10
    implicitHeight: topPadding + headerHeight + headerGap + grid.height + bottomPadding
    height: Math.min(implicitHeight, viewportHeight)
    modal: true
    dim: false
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    enter: Transition {
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 110; easing.type: Easing.OutCubic }
    }
    exit: Transition {
        NumberAnimation { property: "opacity"; to: 0; duration: 85; easing.type: Easing.InQuad }
    }

    function focusOption(index: int): bool {
        const option = options.itemAt(index)
        if (!option)
            return false
        option.forceActiveFocus(Qt.TabFocusReason)
        return true
    }

    function focusWeek(key: string) {
        for (let index = 0; index < weeks.length; ++index) {
            if (weeks[index].key === key && focusOption(index))
                return
        }
        if (!focusOption(0))
            closeButton.forceActiveFocus(Qt.TabFocusReason)
    }

    function restoreOptionFocus() {
        if (opened && focusedWeek !== "")
            focusWeek(focusedWeek)
    }

    onOpened: focusWeek(selectedWeek)
    onWeeksChanged: if (opened) Qt.callLater(restoreOptionFocus)
    onClosed: focusedWeek = ""

    background: Rectangle {
        radius: 14
        color: appTheme.surface2
        border.width: 1
        border.color: appTheme.borderChrome
    }

    contentItem: Item {
        clip: true
        Accessible.role: Accessible.Dialog
        Accessible.name: picker.title

        RowLayout {
            id: header
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            height: picker.headerHeight
            spacing: 6

            Text {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                leftPadding: 8
                text: picker.title
                textFormat: Text.PlainText
                elide: Text.ElideRight
                color: appTheme.textPrimary
                font.pixelSize: 15
                font.weight: Font.DemiBold
                Accessible.role: Accessible.Heading
            }

            AppActionButton {
                id: closeButton
                Layout.preferredWidth: 36
                Layout.preferredHeight: picker.headerHeight
                padding: 0
                text: qsTranslate("MediaTrimDialog", "Close")
                onClicked: picker.close()
                Keys.onDownPressed: picker.focusOption(0)

                background: Rectangle {
                    radius: 8
                    color: closeButton.pressed ? appTheme.hoverStrong
                        : closeButton.hovered ? appTheme.hover : "transparent"
                    border.width: closeButton.visualFocus ? 2 : 0
                    border.color: appTheme.accent
                }

                contentItem: Item {
                    MeetingOverviewIcon {
                        name: "close"
                        tint: appTheme.textSecondary
                        anchors.centerIn: parent
                    }
                }
            }
        }

        Flickable {
            id: optionViewport
            anchors.top: header.bottom
            anchors.topMargin: picker.headerGap
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            contentHeight: grid.height
            contentWidth: width
            flickableDirection: Flickable.VerticalFlick
            boundsBehavior: Flickable.StopAtBounds
            clip: true
            ScrollBar.vertical: AppScrollBar {
                id: optionScroll
                visible: optionViewport.contentHeight > optionViewport.height
            }

            function reveal(option: Item) {
                contentY = Math.max(0, Math.min(option.y, Math.max(contentY,
                    option.y + option.height - height)))
            }

            Item {
                id: grid
                readonly property int rowsPerColumn: Math.max(1, Math.ceil(picker.weeks.length / picker.columns))
                readonly property int columnGap: 8
                readonly property int rowGap: 4
                readonly property real optionWidth: Math.max(0, Math.floor(
                    (width - (picker.columns - 1) * columnGap) / picker.columns))

                width: Math.max(0, optionViewport.width - (optionScroll.visible ? optionScroll.width : 0))
                height: picker.weeks.length > 0
                    ? rowsPerColumn * picker.optionHeight + (rowsPerColumn - 1) * rowGap : 0

                Rectangle {
                    x: grid.optionWidth + Math.floor(grid.columnGap / 2)
                    y: 4
                    width: 1
                    height: Math.max(0, grid.height - 8)
                    visible: picker.columns === 2 && options.count > 1
                    color: appTheme.border_
                }

                Repeater {
                    id: options
                    model: picker.weeks

                    delegate: AppActionButton {
                        id: option
                        required property int index
                        required property var modelData

                        readonly property int optionColumn: Math.floor(index / grid.rowsPerColumn)
                        readonly property int optionRow: index % grid.rowsPerColumn
                        readonly property string weekKey: modelData.key
                        readonly property bool isCurrent: modelData.current
                        readonly property bool hasMemorial: modelData.memorial === true
                        readonly property bool isSelected: weekKey === picker.selectedWeek
                        readonly property string currentLabel: isCurrent
                            ? qsTranslate("AdvancedTimerPage", "Current week") : ""
                        readonly property string memorialLabel: hasMemorial
                            ? qsTranslate("_RemoteControlWeb", "Memorial") : ""
                        readonly property string markersText: [currentLabel, memorialLabel].filter(Boolean).join(" · ")

                        objectName: "meetingWeekOption-" + weekKey
                        x: optionColumn * (grid.optionWidth + grid.columnGap)
                        y: optionRow * (height + grid.rowGap)
                        width: grid.optionWidth
                        height: picker.optionHeight
                        horizontalPadding: 8
                        verticalPadding: 3
                        text: modelData.label
                        Accessible.description: markersText
                        Accessible.checkable: true
                        Accessible.checked: isSelected

                        onClicked: {
                            picker.close()
                            picker.weekChosen(weekKey)
                        }
                        onActiveFocusChanged: {
                            if (activeFocus) {
                                picker.focusedWeek = weekKey
                                optionViewport.reveal(option)
                            }
                        }

                        Keys.onPressed: function(event) {
                            let target = index
                            switch (event.key) {
                            case Qt.Key_Up: if (optionRow > 0) --target; break
                            case Qt.Key_Down: if (optionRow + 1 < grid.rowsPerColumn) ++target; break
                            case Qt.Key_Left: if (optionColumn > 0) target -= grid.rowsPerColumn; break
                            case Qt.Key_Right: if (optionColumn + 1 < picker.columns) target += grid.rowsPerColumn; break
                            case Qt.Key_Home: target = 0; break
                            case Qt.Key_End: target = options.count - 1; break
                            default: return
                            }
                            event.accepted = true
                            if (target !== index)
                                picker.focusOption(target)
                        }

                        background: Rectangle {
                            radius: 8
                            color: option.isSelected
                                ? (option.hovered ? appTheme.accentMuted : appTheme.accentTint)
                                : option.pressed ? appTheme.hoverStrong
                                : option.hovered ? appTheme.hover : "transparent"
                            border.width: option.visualFocus ? 2 : 0
                            border.color: appTheme.accent
                        }

                        contentItem: RowLayout {
                            id: optionContents
                            spacing: 4

                            GridLayout {
                                id: copy
                                readonly property bool inlineMarkers: markers.visible
                                    && optionLabel.implicitWidth + markers.idealWidth + columnSpacing
                                        <= option.availableWidth - optionContents.spacing - checkIcon.size

                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                columns: 3
                                columnSpacing: 6
                                rowSpacing: 1

                                Text {
                                    id: optionLabel
                                    Layout.row: 0
                                    Layout.column: 0
                                    Layout.columnSpan: copy.inlineMarkers ? 1 : 3
                                    Layout.fillWidth: !copy.inlineMarkers
                                    Layout.minimumWidth: 0
                                    text: option.text
                                    textFormat: Text.PlainText
                                    wrapMode: Text.Wrap
                                    elide: Text.ElideRight
                                    maximumLineCount: 2
                                    color: option.isSelected ? appTheme.accentText : appTheme.textPrimary
                                    font.pixelSize: 13
                                    font.weight: Font.DemiBold
                                    Accessible.ignored: true
                                }

                                RowLayout {
                                    id: markers
                                    readonly property real idealWidth: currentMarker.implicitWidth
                                        + memorialMarker.implicitWidth
                                        + (option.isCurrent && option.hasMemorial ? spacing : 0)

                                    visible: option.isCurrent || option.hasMemorial
                                    Layout.row: copy.inlineMarkers ? 0 : 1
                                    Layout.column: copy.inlineMarkers ? 1 : 0
                                    Layout.columnSpan: copy.inlineMarkers ? 1 : 3
                                    Layout.fillWidth: !copy.inlineMarkers
                                    Layout.minimumWidth: 0
                                    spacing: 6

                                    WeekMarker {
                                        id: currentMarker
                                        visible: option.isCurrent
                                        text: option.currentLabel
                                        color: appTheme.accentText
                                    }

                                    WeekMarker {
                                        id: memorialMarker
                                        visible: option.hasMemorial
                                        text: option.memorialLabel
                                        color: appTheme.warning
                                    }
                                }

                                Item {
                                    visible: copy.inlineMarkers
                                    Layout.row: 0
                                    Layout.column: 2
                                    Layout.fillWidth: true
                                }
                            }

                            MeetingOverviewIcon {
                                id: checkIcon
                                name: option.isSelected ? "check" : ""
                                tint: appTheme.accentText
                                size: 14
                            }
                        }

                        AppToolTip {
                            visible: (optionLabel.truncated || currentMarker.truncated || memorialMarker.truncated)
                                && (option.hovered || option.visualFocus)
                            text: [option.text, option.markersText].filter(Boolean).join(" · ")
                        }
                    }
                }
            }
        }
    }

    component WeekMarker: Text {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        textFormat: Text.PlainText
        elide: Text.ElideRight
        font.pixelSize: 11
        font.weight: Font.DemiBold
        Accessible.ignored: true
    }
}
