pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Templates as T
import "../design"

FocusScope {
    id: card
    required property var editor
    required property var scene
    required property string mode
    required property int footerHeight
    required property bool inView
    required property bool admitted
    readonly property string key: scene?.id ?? ""
    readonly property string name: scene?.name ?? ""
    readonly property bool direct: mode === "direct"
    readonly property bool both: mode === "both"
    readonly property bool room: editor.isRoomEditor
    readonly property Item opener: open
    // The grid owns the tab stop. Keep a stable action order across delegates,
    // including slots that may be unavailable on the destination card.
    readonly property list<T.AbstractButton> actions: [
        direct ? program : open, projection.item as T.AbstractButton, direct ? open : program,
        separate, recovery.item as T.AbstractButton
    ]
    readonly property int focusedAction: actions.findIndex(item => item?.activeFocus)
    readonly property T.AbstractButton primary: actions.find(item => item?.enabled && item.visible) ?? null

    function focusAction(index: int, reason: int) {
        const action = actions[index]
        const target = action?.enabled && action.visible ? action : primary
        if (!target)
            return
        // GridView may have already focused this child with OtherFocusReason.
        if (target.activeFocus)
            target.focusReason = reason
        else
            target.forceActiveFocus(reason)
    }

    function stepAction(step: int): bool {
        for (let i = focusedAction + step; i >= 0 && i < actions.length; i += step) {
            const target = actions[i]
            if (target?.enabled && target.visible) {
                target.forceActiveFocus(step > 0 ? Qt.TabFocusReason : Qt.BacktabFocusReason)
                return true
            }
        }
        return false
    }
    readonly property bool reveal: pointer.hovered || open.visualFocus || separate.visualFocus
                                   || program.visualFocus || !Application.styleHints.useHoverEffects
    readonly property int inset: 4
    readonly property int buttonSize: 32
    readonly property real routeWidth: {
        const available = width - buttonSize - 3 * inset
        return Math.max(0, both ? (available - inset) / 2 : available)
    }
    signal operate()
    signal detach()

    HoverHandler { id: pointer }

    Rectangle {
        anchors.fill: parent
        bottomLeftRadius: card.direct ? 0 : Theme.radius
        bottomRightRadius: bottomLeftRadius
        color: Theme.card
        border.color: Theme.line
    }

    Rectangle {
        id: picture
        x: 1
        y: 1
        width: Math.max(0, parent.width - 2)
        height: Math.max(0, parent.height - card.footerHeight - 2)
        color: "black"
        SceneFeed {
            objectName: "preview_" + card.key
            editor: card.editor
            sceneId: card.key
            thumbnail: true
            admitted: card.admitted
            anchors.centerIn: parent
            width: Math.min(parent.width, parent.height * 16 / 9)
            height: width * 9 / 16
            visible: card.inView && !!card.key
        }
        Rectangle {
            anchors.top: parent.top
            width: parent.width
            height: Math.min(52, parent.height)
            visible: card.direct && !card.room
            opacity: card.reveal ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: Theme.hoverDuration } }
            gradient: Gradient {
                GradientStop { position: 0; color: "#df000000" }
                GradientStop { position: 1; color: "transparent" }
            }
        }
        SceneCaption {
            id: caption
            anchors.fill: parent
            name: card.name
            live: program.live
            selected: program.selected
            direct: card.direct
            reveal: open.hovered || open.visualFocus
            glyph: card.room ? "people" : "camera"
        }
    }

    // Each command owns a separate hit target. The feed stays mounted across mode changes.
    Loader {
        id: projection
        active: card.both
        x: card.inset
        y: card.height - height - card.inset
        width: card.routeWidth
        height: card.buttonSize
        sourceComponent: SceneRoute {
            objectName: "projection_" + card.key
            editor: card.editor
            scene: card.scene
            bus: "projection"
            compact: true
            flat: true
            focusPolicy: Qt.ClickFocus
        }
    }

    SceneRoute {
        id: program
        objectName: "program_" + card.key
        editor: card.editor
        scene: card.scene
        bus: "program"
        flat: true
        thumbnail: card.direct
        compact: card.mode !== "controls" || width < 96
        text: card.direct ? "" : actionLabel
        font: Typography.captionStrong
        focus: card.direct
        focusPolicy: Qt.ClickFocus
        x: card.direct ? 0 : separate.x - card.inset - width
        y: card.direct ? 0 : separate.y
        width: card.direct ? card.width : card.routeWidth
        height: card.direct ? card.height : card.buttonSize
    }

    component CardAction: IconButton {
        id: command
        width: card.buttonSize
        height: card.buttonSize
        size: 17
        focusPolicy: Qt.ClickFocus
        ink: card.direct ? "white" : Theme.text
        opacity: !card.direct || card.reveal ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.hoverDuration } }
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
        background: HoverSurface {
            radius: card.direct || command === separate ? 5 : 0
            hovered: command.hovered
            hoverColor: card.direct ? "#40ffffff" : Theme.hover
            highlighted: command.down
            highlightColor: Qt.alpha(Theme.accent, 0.24)
            border.width: command.visualFocus ? 2 : 0
            border.color: card.direct ? "white" : Theme.accent
        }
    }

    CardAction {
        id: open
        visible: !card.room
        objectName: "operate_" + card.key
        focus: !card.direct
        x: card.direct ? 5 : picture.x
        y: card.direct ? 5 : picture.y
        width: card.direct ? card.buttonSize : picture.width
        height: card.direct ? card.buttonSize : picture.height
        glyph: "adjustments"
        icon.source: card.direct ? Theme.icon(glyph) : ""
        text: qsTr("Controls for %1").arg(card.name)
        ToolTip.visible: (card.direct || caption.truncated) && (hovered || visualFocus)
        onClicked: card.operate()
    }

    CardAction {
        id: separate
        visible: !card.room
        objectName: "window_" + card.key
        x: card.width - width - (card.direct ? 5 : card.inset)
        y: card.direct ? 5 : card.height - height - card.inset
        glyph: "open"
        enabled: visible && card.editor.operator.ready
        text: qsTranslate("SceneDetail", "Open in a new window")
        onClicked: card.detach()
    }

    Loader {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 6
        id: recovery
        active: card.editor.error === "camera" && card.editor.failedSceneIds.includes(card.key)
        sourceComponent: Button {
            id: retry
            objectName: "retrySource_" + card.key
            text: qsTr("No signal")
            display: card.direct ? AbstractButton.IconOnly : AbstractButton.TextBesideIcon
            icon.source: Theme.icon("reload")
            icon.width: 14
            icon.height: 14
            icon.color: Theme.text
            horizontalPadding: 6
            font: Typography.captionStrong
            enabled: !card.editor.busy
            focusPolicy: Qt.ClickFocus
            Accessible.name: qsTr("Retry camera source for %1").arg(card.name)
            ToolTip.visible: hovered || visualFocus
            ToolTip.text: Accessible.name
            background: HoverSurface {
                baseColor: Theme.card
                hovered: retry.hovered
                highlighted: retry.down
                border.color: retry.visualFocus ? Theme.accent : Theme.line
                radius: 5
            }
            onClicked: card.editor.retry()
        }
    }
}
