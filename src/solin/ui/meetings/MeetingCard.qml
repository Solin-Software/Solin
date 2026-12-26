pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

AbstractButton {
    id: card
    required property var entry
    required property string title
    required property string category
    required property url artwork
    property string when
    property bool horizontal: false
    readonly property bool compact: width < (horizontal ? 780 : 390)
    readonly property int inset: compact ? 16 : 22
    MeetingStatus { id: preparation; entry: card.entry }
    readonly property alias phase: preparation.phase
    readonly property alias retry: preparation.retry
    readonly property alias preparing: preparation.preparing
    readonly property bool maintenanceAvailable: phase === "ready" && !entry.refreshing
    signal updateRequested()
    signal repairRequested()
    signal actionFocused(Item button)
    readonly property alias progress: preparation.progress
    readonly property alias summary: preparation.summary
    enabled: preparation.actionable
    hoverEnabled: true
    readonly property bool hoveringCard: hovered && !updateAction.hovered && !repairAction.hovered
    ToolTip.visible: hoveringCard && heading.truncated
    ToolTip.delay: 600
    ToolTip.text: title
    Accessible.name: [category, title].join(" · ")
    Accessible.description: [when, summary, retry ? retryLabel.text : ""].filter(Boolean).join(" · ")

    readonly property int textHeight: details.implicitHeight + 2 * inset
    implicitHeight: horizontal ? Math.max(textHeight, Math.round(width / 6)) : textHeight + art.height

    background: HoverSurface {
        radius: Theme.radius
        hovered: card.enabled && card.hoveringCard
        highlighted: card.down
        baseColor: Theme.card
        border.color: card.visualFocus ? Theme.accent : Theme.line
        border.width: card.visualFocus ? 2 : 1
    }

    Item {
        id: art
        x: 2
        y: 2
        width: card.horizontal ? Math.round(parent.width / 3) : parent.width - 4
        height: card.horizontal ? parent.height - 4 : Math.max(128, Math.round(width / 2))
        clip: true
        Accessible.ignored: true

        Image {
            anchors.fill: parent
            visible: cover.status !== Image.Ready
            source: card.phase === "ready" ? card.artwork : "artwork/download.svg"
            asynchronous: true
            sourceSize: card.phase === "ready" ? Qt.size(1280, 640) : Qt.size(320, 160)
            fillMode: Image.PreserveAspectCrop
        }
        Image {
            id: cover
            anchors.fill: parent
            visible: status === Image.Ready
            source: card.phase === "ready" ? card.entry.cover : ""
            asynchronous: true
            sourceSize: Qt.size(1280, 640)
            fillMode: Image.PreserveAspectCrop
        }
        Label {
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: 10
            visible: card.phase === "ready"
            text: card.summary
            font: Typography.secondaryStrong
            color: Theme.text
            padding: 4
            leftPadding: 9
            rightPadding: 9
            background: Rectangle { radius: 5; color: Theme.card }
        }
        Column {
            visible: card.phase !== "ready"
            anchors.centerIn: parent
            width: parent.width - 16
            spacing: card.compact ? 8 : 12
            Image {
                anchors.horizontalCenter: parent.horizontalCenter
                visible: card.phase === "idle"
                source: Theme.icon("cloud-download")
                sourceSize: card.compact ? Qt.size(40, 40) : Qt.size(56, 56)
            }
            Label {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                text: card.summary
                color: Theme.artworkDetail
                font: card.compact ? Typography.bodyStrong : Typography.leadStrong
                wrapMode: Text.WordWrap
            }
            ProgressBar {
                anchors.horizontalCenter: parent.horizontalCenter
                visible: card.preparing
                width: Math.max(0, Math.min(212, parent.width * 0.8))
                to: 100
                value: Math.max(0, card.progress)
                indeterminate: card.preparing && card.progress < 0
            }
            Label {
                id: retryLabel
                visible: card.retry
                anchors.horizontalCenter: parent.horizontalCenter
                text: qsTr("Retry")
                padding: 6
                leftPadding: 16
                rightPadding: 16
                font: Typography.bodyStrong
                color: Theme.artworkButtonText
                background: Rectangle { radius: 5; color: Theme.artworkButton }
            }
        }
    }

    component MaintenanceButton: AbstractButton {
        id: button
        focusPolicy: card.focusPolicy
        hoverEnabled: true
        Accessible.description: card.Accessible.name
        onVisualFocusChanged: if (visualFocus) card.actionFocused(button)
        onVisibleChanged: if (!visible && activeFocus && card.visible && card.enabled)
            card.forceActiveFocus(Qt.TabFocusReason)
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
        implicitWidth: implicitContentWidth + 20
        implicitHeight: Math.max(32, implicitContentHeight + 10)
        contentItem: Label {
            text: button.text
            font: Typography.secondaryStrong
            color: Theme.text
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        background: HoverSurface {
            radius: 5
            baseColor: Theme.card
            hovered: button.hovered
            highlighted: button.down
            border.width: button.visualFocus ? 2 : 1
            border.color: button.visualFocus ? Theme.accent : Theme.line
        }
    }

    Flow {
        anchors.left: art.left
        anchors.right: art.right
        anchors.top: art.top
        anchors.margins: 10
        spacing: 6
        MaintenanceButton {
            id: updateAction
            visible: card.maintenanceAvailable && !!card.entry.canUpdate
            text: qsTr("Update")
            onClicked: card.updateRequested()
        }
        MaintenanceButton {
            id: repairAction
            visible: card.maintenanceAvailable && !!card.entry.canRepair
            text: qsTr("Retry")
            onClicked: card.repairRequested()
        }
    }

    ColumnLayout {
        id: details
        anchors.left: card.horizontal ? art.right : parent.left
        anchors.right: parent.right
        y: card.horizontal ? Math.round((parent.height - implicitHeight) / 2) : art.y + art.height + card.inset
        anchors.margins: card.inset
        spacing: 5
        Label {
            Layout.fillWidth: true
            text: card.category
            color: Theme.accent
            font: Typography.secondaryStrong
            elide: Text.ElideRight
        }
        Label {
            id: heading
            // Reserve both lines before a publication title replaces the fallback.
            Layout.fillWidth: true
            Layout.preferredHeight: maximumLineCount * titleMetrics.height
            verticalAlignment: Text.AlignVCenter
            text: card.title
            textFormat: Text.PlainText
            color: Theme.text
            font: card.compact ? Typography.panelTitle : Typography.title
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
            FontMetrics { id: titleMetrics; font: heading.font }
        }
        Label {
            Layout.fillWidth: true
            Layout.topMargin: 5
            visible: !!card.when
            text: card.when
            color: Theme.muted
            font: Typography.body
            wrapMode: Text.WordWrap
        }
    }
}
