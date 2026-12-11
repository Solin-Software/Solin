pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Item {
    id: card

    required property string kind
    required property string category
    required property string title
    required property string subtitle
    required property string cardState
    required property int progress
    required property string coverSource
    required property bool canUpdate
    required property bool canRepair
    required property string actionText
    property bool showDivider: false
    signal activated()
    signal updateRequested()
    signal repairRequested()
    signal keyboardFocused(Item item)

    readonly property bool hasAction: actionText !== ""
    readonly property bool loading: cardState === "loading"
    readonly property bool compact: width < 430
    readonly property int inset: compact ? 10 : 12
    readonly property int coverWidth: compact ? 51 : 67
    readonly property int coverHeight: Math.round(coverWidth * 27 / 20)
    readonly property color categoryColor: kind === "memorial" ? appTheme.warning
        : kind === "wt" ? appTheme.meetingWeekend : appTheme.accentText
    readonly property color categoryWash: Qt.rgba(categoryColor.r, categoryColor.g, categoryColor.b, 0.11)
    readonly property color cardFill: Qt.tint(appTheme.surface, Qt.rgba(categoryColor.r,
        categoryColor.g, categoryColor.b, 0.035))
    readonly property string actionIcon: {
        switch (cardState) {
        case "ready": return "next"
        case "download": return "download"
        case "error":
        case "unavailable": return "retry"
        default: return ""
        }
    }
    readonly property string displaySubtitle: {
        if (subtitle)
            return subtitle
        switch (cardState) {
        case "loading": return qsTranslate("UpdateDialog", "Downloading…")
        case "empty": return qsTranslate("_MemorialCard", "No media found")
        case "unavailable": return qsTranslate("_PubCard", "Not available this week")
        case "error": return qsTranslate("MediaDownloadNotifications", "Download failed")
        case "deleted": return qsTranslate("_MemorialCard", "Media removed by JW.ORG")
        default: return ""
        }
    }

    implicitHeight: surface.y + Math.max(card.compact ? 122 : 119,
        Math.max(card.coverHeight, body.implicitHeight) + 2 * card.inset + 4)
    height: implicitHeight

    Rectangle {
        visible: card.showDivider
        x: 10
        width: Math.max(0, card.width - 20)
        height: 1
        color: appTheme.border
        opacity: 0.64
    }

    Rectangle {
        id: surface
        y: card.showDivider ? 12 : 0
        width: card.width
        height: card.height - y
        radius: 14
        color: mainAction.down || (mainAction.hovered && !updateButton.hovered && !repairButton.hovered)
            ? Qt.tint(card.cardFill, card.categoryWash) : card.cardFill
        border.width: mainAction.visualFocus ? 2 : 1
        border.color: mainAction.visualFocus ? appTheme.accent : Qt.tint(appTheme.border_, card.categoryWash)

        AppActionButton {
            id: mainAction
            objectName: "meetingCard-" + card.kind
            anchors.fill: parent
            padding: 0
            enabled: card.hasAction
            text: card.actionText
            Accessible.name: [text, card.category, card.title].filter(Boolean).join(" · ")
            Accessible.description: card.displaySubtitle
            Accessible.ignored: !card.hasAction
            onClicked: card.activated()
            onVisualFocusChanged: if (visualFocus) card.keyboardFocused(mainAction)
        }

        GridLayout {
            id: body
            anchors.fill: parent
            anchors.margins: card.inset
            columnSpacing: card.compact ? 10 : 16
            rowSpacing: 6
            columns: card.compact ? 2 : 3

            Item {
                id: cover
                Layout.row: 0
                Layout.column: 0
                Layout.rowSpan: card.compact && actions.visible ? 2 : 1
                Layout.alignment: card.compact ? Qt.AlignTop : Qt.AlignVCenter
                Layout.preferredWidth: card.coverWidth
                Layout.preferredHeight: card.coverHeight
                Image {
                    id: coverImage
                    anchors.fill: parent
                    anchors.margins: 1
                    visible: status === Image.Ready
                    source: card.coverSource
                    sourceSize: Qt.size(160, 216)
                    asynchronous: true
                    cache: false
                    fillMode: Image.PreserveAspectCrop
                    clip: true
                    Accessible.ignored: true
                }

                MeetingOverviewIcon {
                    anchors.centerIn: parent
                    visible: coverImage.status !== Image.Ready
                    name: "cloud"
                    tint: appTheme.textMuted
                    size: card.compact ? 24 : 29
                }
            }

            ColumnLayout {
                Layout.row: 0
                Layout.column: 1
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.alignment: Qt.AlignVCenter
                spacing: 4

                Text {
                    visible: text !== ""
                    Layout.fillWidth: true
                    text: card.category
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    color: card.categoryColor
                    font.pixelSize: 12
                    font.weight: Font.DemiBold
                    Accessible.ignored: card.hasAction
                }

                Text {
                    visible: text !== ""
                    Layout.fillWidth: true
                    text: card.title
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    color: appTheme.textPrimary
                    font.pixelSize: card.compact ? 16 : 18
                    font.weight: Font.DemiBold
                    Accessible.ignored: card.hasAction
                }

                Text {
                    visible: text !== ""
                    Layout.fillWidth: true
                    text: card.displaySubtitle
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    color: card.cardState === "error" ? appTheme.dangerText : appTheme.textSecondary
                    font.pixelSize: 12
                    Accessible.ignored: card.hasAction
                }

                RowLayout {
                    visible: card.loading
                    Layout.fillWidth: true
                    spacing: 7

                    ProgressBar {
                        Layout.fillWidth: true
                        Layout.maximumWidth: 132
                        from: 0
                        to: 100
                        value: Math.max(0, Math.min(100, card.progress))
                        indeterminate: card.progress < 0
                        palette.dark: appTheme.accent
                        palette.midlight: appTheme.border
                        Accessible.name: card.displaySubtitle
                    }

                    Text {
                        visible: card.progress >= 0
                        text: qsTr("%L1%").arg(card.progress)
                        color: appTheme.textSecondary
                        font.pixelSize: 12
                        Accessible.ignored: true
                    }
                }
            }

            ColumnLayout {
                id: actions
                visible: card.hasAction || card.canUpdate || card.canRepair
                Layout.row: card.compact ? 1 : 0
                Layout.column: card.compact ? 1 : 2
                Layout.fillWidth: card.compact
                Layout.preferredWidth: card.compact ? -1 : Math.min(190, Math.max(
                    actionCaption.implicitWidth, maintenance.idealWidth))
                Layout.minimumWidth: 0
                Layout.alignment: Qt.AlignVCenter
                spacing: 5

                RowLayout {
                    id: actionCaption
                    visible: card.hasAction
                    Layout.alignment: card.compact ? Qt.AlignLeft : Qt.AlignRight
                    Layout.maximumWidth: Math.min(actions.width, implicitWidth)
                    spacing: 6

                    Text {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        horizontalAlignment: card.compact ? Text.AlignLeft : Text.AlignRight
                        text: card.actionText
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        color: appTheme.accentText
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                        Accessible.ignored: true
                    }

                    MeetingOverviewIcon {
                        visible: name !== ""
                        name: card.actionIcon
                        tint: appTheme.accentText
                    }
                }

                Flow {
                    id: maintenance
                    readonly property int idealWidth: (card.canUpdate ? updateButton.implicitWidth : 0)
                        + (card.canRepair ? repairButton.implicitWidth : 0)
                        + (card.canUpdate && card.canRepair ? spacing : 0)

                    visible: card.canUpdate || card.canRepair
                    Layout.preferredWidth: idealWidth
                    Layout.maximumWidth: actions.width
                    Layout.minimumWidth: 0
                    Layout.alignment: card.compact ? Qt.AlignLeft : Qt.AlignRight
                    layoutDirection: !card.compact && width < idealWidth ? Qt.RightToLeft : Qt.LeftToRight
                    spacing: 5

                    MaintenanceButton {
                        id: updateButton
                        objectName: "meetingUpdate-" + card.kind
                        visible: card.canUpdate
                        iconName: "update"
                        text: qsTranslate("_PubCard", "Update")
                        onClicked: card.updateRequested()
                    }

                    MaintenanceButton {
                        id: repairButton
                        objectName: "meetingRepair-" + card.kind
                        visible: card.canRepair
                        iconName: "repair"
                        text: qsTranslate("_PubCard", "Retry")
                        onClicked: card.repairRequested()
                    }
                }
            }
        }
    }

    component MaintenanceButton: AppActionButton {
        id: button
        required property string iconName

        width: Math.min(implicitWidth, maintenance.width)
        implicitWidth: implicitContentWidth + leftPadding + rightPadding
        implicitHeight: 32
        horizontalPadding: 8
        verticalPadding: 4
        Accessible.description: [card.category, card.title].filter(Boolean).join(" · ")
        onVisualFocusChanged: if (visualFocus) card.keyboardFocused(button)

        background: Rectangle {
            radius: 8
            color: button.pressed ? appTheme.hoverStrong
                : button.hovered ? appTheme.hover : appTheme.surface2
            border.width: button.visualFocus ? 2 : 1
            border.color: button.visualFocus ? appTheme.accent : appTheme.border
        }

        contentItem: RowLayout {
            spacing: 5

            MeetingOverviewIcon {
                name: button.iconName
                tint: appTheme.textSecondary
                size: 14
            }

            Text {
                id: maintenanceLabel
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                elide: Text.ElideRight
                text: button.text
                textFormat: Text.PlainText
                color: appTheme.textPrimary
                font.pixelSize: 12
                font.weight: Font.Medium
                Accessible.ignored: true
            }
        }

        AppToolTip {
            visible: maintenanceLabel.truncated && (button.hovered || button.visualFocus)
            text: button.text
        }
    }
}
