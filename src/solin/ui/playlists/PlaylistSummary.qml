import QtQml

QtObject {
    required property var entry
    readonly property string items: entry.count ? qsTranslate("TreeRow", "%n items", "", entry.count)
                                                : qsTranslate("TreeRow", "No items")
    readonly property string text: entry.temporary
        ? qsTranslate("PlaylistCard", "Temporary") + "  \u00b7  " + items : items
}
