import QtQml

// The selected composition can differ from the one confirmed by the output.
QtObject {
    required property var editor
    required property string bus
    readonly property bool program: bus === "program"
    readonly property bool room: editor.isRoomEditor
    readonly property string glyph: room ? "people" : program ? "camera" : "monitors"
    readonly property string name: room ? qsTranslate("RoomPanel", "Online room")
                                       : program ? qsTranslate("SceneRoute", "Virtual camera")
                                                 : qsTranslate("SceneRoute", "Projection")
    // The room publishes Program even when the virtual camera is off.
    readonly property bool enabled: room ? !editor.routesLocked : program ? editor.programEnabled : editor.projecting
    readonly property bool running: room ? !!editor.programId
                                         : program ? editor.programState === "ready" : enabled && editor.online
    readonly property string liveId: running ? (program ? editor.programId : editor.liveId) : ""
    readonly property string selectedId: program ? editor.desiredProgram : editor.desiredProjection
    readonly property string baseId: program ? editor.document.programId ?? "" : editor.document.baseId ?? ""
}
