import QtQml

QtObject {
    enum Placement { Temporary = 0, Right = 1, Bottom = 2 }

    // Identifies the tool in saved arrangements. Lowercase letters only. Never reuse or rename it.
    required property string key
    required property string title
    required property string glyph
    property bool bottom: false
    property bool available: true
    property bool embedded: false
    property bool embeddedVisible: embedded
    signal embeddedRequested(bool keyboard)
    property int badge: 0
    property string activity: ""
    property string attention: ""
    property int allowedDocks: WorkspaceTool.Temporary
    property int savedDock: WorkspaceTool.Temporary
    signal dockRequested(int destination)
    default required property Component panel
}
