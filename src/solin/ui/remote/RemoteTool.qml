pragma ComponentBehavior: Bound
import QtQuick
import "../shell"

WorkspaceTool {
    id: tool
    required property var remote
    readonly property var snapshot: remote.state
    readonly property int viewers: snapshot.timerViewers

    key: "remote"
    title: qsTr("Remote sessions")
    glyph: "devices"
    available: snapshot.enabled
    badge: snapshot.sessions.length
    attention: available && snapshot.statusKind !== "running" ? snapshot.statusMessage : ""
    activity: badge ? qsTr("Signed-in devices · %1").arg(badge)
                    : viewers ? qsTr("Fullscreen viewers · %1").arg(viewers) : ""
    RemoteSessionsPanel { remote: tool.remote }
}
