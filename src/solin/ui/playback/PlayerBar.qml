pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../obs"

Rectangle {
    id: bar
    required property var player
    required property var obs
    required property var commands
    required property bool expanded
    required property string subtitle
    required property var preferences
    signal closeRequested(int reason)
    signal togglePreview()
    readonly property bool compact: width < 820
    readonly property bool timed: player.timed
    readonly property int gap: compact ? 6 : 12
    implicitHeight: timeline.anchors.topMargin + (timed ? timeline.implicitHeight : 0)
                    + controls.height + controls.anchors.bottomMargin
    color: Theme.card
    Rectangle { width: parent.width; height: 1; color: Theme.line }

    PlaybackTimeline {
        id: timeline
        visible: bar.timed
        anchors.top: parent.top
        anchors.topMargin: 3
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.leftMargin: Theme.pageInset
        anchors.rightMargin: Theme.pageInset
        player: bar.player
    }

    // The timeline grows upward so the pointer stays over the same command.
    Item {
        id: controls
        height: bar.compact ? 48 : 56
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 5
        width: parent.width
    }

    // Disabled commands must not pass clicks through to the preview.
    MouseArea {
        anchors.top: controls.top
        anchors.bottom: controls.bottom
        anchors.left: transport.right
        anchors.right: actions.left
        onClicked: preview.click()
    }

    ToolButton {
        id: preview
        anchors.left: parent.left
        anchors.leftMargin: Theme.pageInset - padding
        anchors.verticalCenter: controls.verticalCenter
        anchors.right: obsButton.visible ? obsButton.left : transport.left
        anchors.rightMargin: bar.gap
        padding: 4
        leftPadding: padding
        rightPadding: padding
        topPadding: padding
        bottomPadding: padding
        text: bar.expanded ? qsTr("Collapse preview") : qsTr("Expand preview")
        Accessible.name: text + " · " + bar.player.current.title
        Accessible.description: summary.subtitle
        Accessible.expandable: true
        Accessible.expanded: bar.expanded
        ToolTip.visible: hovered && !pressed
        ToolTip.delay: 500
        ToolTip.text: bar.player.failed ? qsTr("Playback failed") : Accessible.name
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        onClicked: bar.togglePreview()
        contentItem: RowLayout {
            spacing: bar.gap
            TrackSummary {
                id: summary
                Layout.fillWidth: true
                track: bar.player.current
                artworkSize: bar.compact ? 38 : 44
                prominent: true
                spacing: bar.gap
                subtitle: bar.player.failed ? qsTr("Playback failed") : bar.subtitle
            }
            Image {
                source: Theme.icon("chevron-up")
                sourceSize: Qt.size(16, 16)
                rotation: bar.expanded ? 180 : 0
                opacity: preview.hovered || preview.visualFocus ? 1 : 0.75
                Behavior on rotation { NumberAnimation { duration: Theme.fast } }
            }
        }
    }

    ObsSceneButton {
        id: obsButton
        obs: bar.obs
        anchors.verticalCenter: controls.verticalCenter
        anchors.right: transport.left
        anchors.rightMargin: bar.gap
    }

    RowLayout {
        id: transport
        anchors.centerIn: controls
        spacing: bar.compact ? 4 : 14
        Keys.onPressed: event => movement.handle(event)
        ButtonNavigation {
            id: movement
            buttons: [order, previous, play, next, loopButton]
            preferredIndex: 2
            columns: buttons.length
        }
        component SkipButton: IconButton {
            id: skip
            ink: enabled ? Theme.text : palette.disabled.buttonText
            focusPolicy: movement.tabStop === skip ? Qt.TabFocus : Qt.NoFocus
            size: 22
        }
        PlaybackChoice {
            id: order
            enabled: bar.timed
            focusPolicy: movement.tabStop === order ? Qt.TabFocus : Qt.NoFocus
            title: PlayerOptions.orderTitle
            options: PlayerOptions.orders
            currentValue: bar.player.order
            emphasized: currentValue === PlayerOptions.Random
            onChosen: value => bar.player.setOrder(value)
        }
        SkipButton {
            id: previous
            text: qsTr("Previous")
            glyph: "previous"
            action: PythonCommand { target: bar.commands; key: "previous" }
        }
        RoundButton {
            id: play
            action: PythonCommand { target: bar.commands; key: "toggle" }
            focusPolicy: movement.tabStop === play ? Qt.TabFocus : Qt.NoFocus
            implicitWidth: bar.compact ? 36 : 40
            implicitHeight: implicitWidth
            leftPadding: 0
            rightPadding: 0
            display: AbstractButton.IconOnly
            readonly property bool pausable: enabled && bar.player.playing
            text: pausable ? qsTr("Pause") : qsTr("Play")
            icon.source: Theme.icon(pausable ? "pause" : "play")
            icon.color: enabled ? Theme.accentText : Theme.muted
            icon.width: 22
            icon.height: 22
            background: HoverSurface {
                radius: width / 2
                hovered: play.enabled && play.hovered
                baseColor: play.enabled ? Theme.accent : Theme.line
                scale: play.down ? 0.92 : 1
                Behavior on scale { NumberAnimation { duration: Theme.faster } }
            }
            ToolTip.visible: hovered
            ToolTip.text: text
            ToolTip.delay: 600
        }
        SkipButton {
            id: next
            text: qsTr("Next")
            glyph: "next"
            action: PythonCommand { target: bar.commands; key: "next" }
        }
        IconButton {
            id: loopButton
            enabled: bar.timed
            focusPolicy: movement.tabStop === loopButton ? Qt.TabFocus : Qt.NoFocus
            text: PlayerOptions.loopTitle(bar.player.order)
            glyph: bar.player.order === PlayerOptions.Off ? "repeat-one" : "repeat"
            size: 20
            checkable: true
            checked: bar.preferences.loop
            ink: !enabled ? palette.disabled.buttonText : checked ? Theme.accent : Theme.muted
            onToggled: bar.preferences.setLoop(checked)
            background: HoverSurface {
                radius: 4
                hovered: loopButton.enabled && loopButton.hovered
                highlighted: loopButton.down
                Rectangle {
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: 2
                    width: 4
                    height: 4
                    radius: 2
                    visible: loopButton.checked
                    color: loopButton.ink
                }
            }
        }
    }

    RowLayout {
        id: actions
        anchors.right: parent.right
        anchors.rightMargin: Theme.pageInset
        anchors.verticalCenter: controls.verticalCenter
        spacing: bar.compact ? 4 : 10
        PlaybackChoice {
            enabled: bar.timed
            title: PlayerOptions.speedTitle
            options: PlayerOptions.speeds(bar.preferences.rates, locale)
            currentValue: bar.preferences.rate
            emphasized: currentValue !== 1
            onChosen: value => bar.preferences.setRate(value)
        }
        VolumeControl {
            Layout.preferredWidth: Math.min(160, Math.round(bar.width * 0.16))
            silent: bar.player.silent
            volume: bar.preferences.volume
            commands: bar.commands
        }
        Rectangle { visible: !bar.compact; implicitWidth: 1; implicitHeight: 22; color: Theme.line }
        IconButton {
            glyph: "close"
            text: qsTr("Stop and close player")
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onClicked: bar.closeRequested(visualFocus ? Qt.TabFocusReason : Qt.MouseFocusReason)
        }
    }
}
