import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

RowLayout {
    id: header
    objectName: "desktopLibraryHeader"

    required property var library
    required property var theme

    spacing: 6

    TextField {
        id: search
        objectName: "desktopLibrarySearch"
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.preferredHeight: 32
        Layout.leftMargin: 8
        leftPadding: 10
        rightPadding: 10
        text: header.library.query
        enabled: header.library.section !== "downloads" || !header.library.deleting
        placeholderText: {
            switch (header.library.section) {
            case "downloads": return qsTranslate("LibraryWidget", "Search downloaded media…")
            case "clips": return qsTranslate("LibraryWidget", "Search music videos…")
            default: return qsTranslate("LibraryWidget", "Search songs…")
            }
        }
        Accessible.name: placeholderText
        color: header.theme.textPrimary
        placeholderTextColor: header.theme.textSecondary
        selectionColor: header.theme.accentMuted
        selectedTextColor: header.theme.textPrimary
        selectByMouse: true

        background: Rectangle {
            color: header.theme.bg
            radius: 5
            border.color: search.activeFocus ? header.theme.accent : header.theme.borderChrome
        }

        onTextEdited: header.library.setQuery(text)
    }

    LibraryButton {
        objectName: "desktopLibraryRefresh"
        Layout.preferredWidth: 36
        Layout.rightMargin: 6
        theme: header.theme
        glyph: "↻"
        text: qsTranslate("LibraryWidget", "Refresh")
        enabled: header.library.status !== "loading"
            && (header.library.section !== "downloads" || !header.library.deleting)
        onClicked: header.library.refresh()
    }
}
