pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

SceneAction {
    id: route
    required property var editor
    required property var scene
    readonly property string sceneId: scene?.id ?? ""
    required property string bus
    property bool compact: false
    property bool editable: true
    readonly property string sceneName: scene?.name ?? ""
    readonly property string actionLabel: live ? qsTr("Live") : pending ? qsTr("Pending")
                                          : prepared ? qsTr("Prepared")
                                          : output.enabled ? qsTr("Send") : qsTr("Prepare")
    SceneDestination { id: output; editor: route.editor; bus: route.bus }
    live: !!sceneId && sceneId === output.liveId
    selected: !live && !!sceneId && sceneId === output.selectedId
    readonly property bool pending: selected && output.enabled && (!output.program || editor.programState !== "failed")
    readonly property bool prepared: selected && !pending
    readonly property string destination: output.name
    readonly property string label: live ? qsTr("%1 · Live").arg(destination)
                                        : pending ? qsTr("%1 · Pending").arg(destination)
                                        : prepared ? qsTr("%1 · Prepared").arg(destination) : destination

    enabled: editable && !editor.routesLocked && editor.ready && !!sceneId && !editor.busy && editor.error !== "conflict"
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
    Accessible.name: sceneName ? qsTr("%1 · %2").arg(sceneName).arg(label) : label
    Accessible.description: scene?.part ? qsTr("%1\nApplies to projection and virtual camera.").arg(status) : status
    canChooseReturn: output.program ? editor.canReturnProgram : editor.canReturnProjection
    returnTarget: output.running && sceneId === output.baseId && !live && canChooseReturn
    returnLabel: destination
    choiceLabel: label
    onReturnRequested: editor.setReturn(bus, sceneId)
    onClicked: editor.take(bus, sceneId)
}
