import QtQml

QtObject {
    // Identifies the section in saved arrangements, unique among sections and groups.
    // Lowercase letters only. Never reuse or rename it.
    required property string key
    required property string title
    required property string glyph
    property string activeGlyph: glyph
    // Applies until the user moves the section.
    property SectionGroup defaultGroup
    // Describes a pending change. Shown as a dot, also on the group that hides this section.
    property string attention
    property bool bottom: false
    default required property Component page
}
