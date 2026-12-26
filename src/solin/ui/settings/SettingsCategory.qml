import QtQml

QtObject {
    required property string title
    required property string glyph
    default property list<Group> groups

    component Group: QtObject {
        required property string title
        property bool available: true
        property bool standalone: false
        default property list<Setting> entries
    }
}
