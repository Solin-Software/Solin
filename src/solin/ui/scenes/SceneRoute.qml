pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Button {
    id: route
    required property var editor
    required property var scene
    readonly property string sceneId: scene?.id ?? ""
    required property string bus
    property bool compact: false
    property bool editable: true
    property bool thumbnail: false
    readonly property string sceneName: scene?.name ?? ""
    readonly property string actionLabel: live ? qsTr("Live") : pending ? qsTr("Pending")
                                          : prepared ? qsTr("Prepared")
                                          : output.enabled ? qsTr("Send") : qsTr("Prepare")
    SceneDestination { id: output; editor: route.editor; bus: route.bus }
    readonly property bool live: !!sceneId && sceneId === output.liveId
    readonly property bool selected: !live && !!sceneId && sceneId === output.selectedId
    readonly property bool pending: selected && output.enabled && (!output.program || editor.programState !== "failed")
    readonly property bool prepared: selected && !pending
    readonly property string destination: output.name
    readonly property string label: live ? qsTr("%1 · Live").arg(destination)
                                        : pending ? qsTr("%1 · Pending").arg(destination)
                                        : prepared ? qsTr("%1 · Prepared").arg(destination) : destination

    enabled: editable && !editor.routesLocked && editor.ready && !!sceneId && !editor.busy && editor.error !== "conflict"
    highlighted: live && !thumbnail
    display: compact ? AbstractButton.IconOnly : AbstractButton.TextBesideIcon
    text: thumbnail ? "" : destination
    icon.source: thumbnail ? "" : Theme.icon(output.glyph)
    icon.width: 16
    icon.height: 16
    leftPadding: compact ? 0 : 8
    rightPadding: leftPadding
    implicitWidth: compact ? 36 : Math.max(implicitBackgroundWidth, implicitContentWidth + leftPadding + rightPadding)
    icon.color: live ? Theme.accentText : selected ? Theme.accent : enabled ? Theme.text : Theme.muted
    palette.buttonText: icon.color
    palette.highlightedText: Theme.accentText
    background: HoverSurface {
        implicitHeight: 34
        radius: route.thumbnail ? 0 : 5
        baseColor: route.thumbnail ? "transparent" : route.live ? Theme.accent
                   : route.flat ? "transparent" : route.selected ? Theme.tint : Theme.card
        hovered: route.enabled && route.hovered
        highlighted: route.down
        highlightColor: route.thumbnail ? Qt.alpha(Theme.accent, 0.18) : route.live ? Theme.accent : Theme.tint
        border.width: route.visualFocus || (route.thumbnail && route.live) ? 2 : 1
        border.color: route.thumbnail && route.visualFocus ? "white"
                      : route.thumbnail && route.live ? Theme.accent
                      : route.visualFocus && route.live ? Theme.accentText
                      : route.visualFocus || route.selected ? Theme.accent
                      : route.live || route.flat ? "transparent" : Theme.line
    }
    Accessible.name: sceneName ? qsTr("%1 · %2").arg(sceneName).arg(label) : label
    Accessible.description: hint.text
    Accessible.checked: live
    readonly property bool returnTarget: output.running && sceneId === output.baseId
                                         && !live && editor.canReturn(bus)
    ToolTip {
        id: hint
        visible: pointer.hovered || route.visualFocus
        delay: 500
        readonly property string status: route.returnTarget ? qsTr("%1 · Return after media").arg(route.destination)
              : route.editor.canReturn(route.bus) ? qsTr("%1\nRight-click to return here after media.").arg(route.label)
                                                  : route.Accessible.name
        text: route.scene?.part ? qsTr("%1\nApplies to projection and virtual camera.").arg(status)
                                : status
    }
    HoverHandler { id: pointer }
    Rectangle {
        visible: route.returnTarget
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        width: 18
        height: 3
        radius: 1.5
        color: Theme.accent
    }
    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    onClicked: editor.take(bus, sceneId)

    function chooseReturn() {
        if (enabled && editor.canReturn(bus))
            editor.setReturn(bus, sceneId)
    }
    TapHandler {
        acceptedButtons: Qt.RightButton
        onTapped: route.chooseReturn()
    }
    Keys.onPressed: event => {
        if (event.key === Qt.Key_Menu || (event.key === Qt.Key_F10 && event.modifiers === Qt.ShiftModifier)) {
            event.accepted = true
            chooseReturn()
        }
    }
}
