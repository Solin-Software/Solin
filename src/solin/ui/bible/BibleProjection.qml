pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

FocusScope {
    id: panel
    required property var catalog
    readonly property string textState: catalog.textState
    readonly property bool available: textState === "ready"
    implicitHeight: available ? selection.implicitHeight : status.implicitHeight

    function back() {
        navigation.back()
    }

    ColumnLayout {
        id: selection
        anchors.fill: parent
        visible: panel.available
        enabled: panel.available
        spacing: 4

        BibleNavigation {
            id: navigation
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            prefix: "bibleText"
            catalog: panel.catalog
            onChosen: grid.forceActiveFocus(Qt.TabFocusReason)
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: 36
            spacing: 4
            Label {
                Layout.fillWidth: true
                visible: !grid.verses
                text: grid.books ? qsTranslate("BiblePicker", "Book") : qsTranslate("BiblePicker", "Chapter")
                font: Typography.bodyStrong
                Accessible.role: Accessible.Heading
            }
            VerseSelectAll {
                id: allVerses
                objectName: "bibleTextSelectAll"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                visible: grid.verses
                enabled: grid.count > 0
                catalog: panel.catalog
            }
            EditDialog.ActionButton {
                id: clear
                objectName: "bibleTextClear"
                readonly property bool compact: allVerses.implicitWidth + clearLabel.advanceWidth + 28 > panel.width
                Layout.preferredWidth: compact ? 36 : implicitWidth
                visible: grid.verses
                enabled: grid.selected.length > 0
                flat: true
                text: qsTranslate("PublicationDialog", "Clear selection")
                display: compact ? AbstractButton.IconOnly : AbstractButton.TextOnly
                icon.source: Theme.icon("close")
                icon.width: 16
                icon.height: 16
                horizontalPadding: compact ? 0 : 8
                Accessible.name: text
                TextMetrics { id: clearLabel; font: clear.font; text: clear.text }
                ToolTip.visible: (hovered || visualFocus) && compact
                ToolTip.text: text
                onClicked: {
                    panel.catalog.clearSelection()
                    grid.forceActiveFocus(Qt.TabFocusReason)
                }
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.preferredHeight: 92
            BibleGrid {
                id: grid
                objectName: "bibleTextGrid"
                anchors.fill: parent
                catalog: panel.catalog
                Accessible.name: books ? qsTranslate("BiblePicker", "Book")
                    : verses ? qsTranslate("BiblePicker", "Verses") : qsTranslate("BiblePicker", "Chapter")
                Accessible.description: verses ? ranges.hint : ""
            }
            BusyIndicator {
                anchors.centerIn: parent
                visible: panel.catalog.loading
                running: visible
                Accessible.name: qsTranslate("BiblePicker", "Chapter")
            }
            ColumnLayout {
                anchors.centerIn: parent
                width: parent.width - ScrollPolicy.gutter
                visible: panel.catalog.error === "chapter" && !panel.catalog.loading
                Label {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    horizontalAlignment: Text.AlignHCenter
                    text: qsTr("Could not load the chapter.")
                    onVisibleChanged: if (visible) Accessible.announce(text)
                }
                EditDialog.ActionButton {
                    objectName: "bibleChapterRetry"
                    Layout.alignment: Qt.AlignHCenter
                    text: qsTranslate("LibraryList", "Retry")
                    onClicked: {
                        grid.forceActiveFocus(Qt.TabFocusReason)
                        panel.catalog.refresh()
                    }
                }
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: 44
            visible: grid.verses && grid.count > 0
            VerseRanges {
                id: ranges
                anchors.fill: parent
                catalog: panel.catalog
                prefix: "bibleText"
                onEmptied: grid.forceActiveFocus(Qt.TabFocusReason)
            }
            Label {
                anchors.fill: parent
                visible: !ranges.count && !panel.catalog.whole
                text: ranges.hint
                color: Theme.highContrast ? palette.text : Theme.muted
                font: Typography.secondary
                wrapMode: Text.Wrap
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideRight
                ToolTip.visible: truncated && hintHover.hovered
                ToolTip.text: text
                HoverHandler { id: hintHover }
            }
        }

        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
        CheckBox {
            objectName: "bibleTextSeparate"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: qsTr("One verse per page")
            checked: panel.catalog.separate
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onToggled: panel.catalog.setSeparate(checked)
        }
    }

    ColumnLayout {
        id: status
        anchors.centerIn: parent
        width: parent.width
        visible: !panel.available
        spacing: 12
        readonly property bool pending: panel.textState === "checking" || panel.textState === "downloading"
        readonly property bool download: panel.textState === "available" || panel.textState === "error"
        BusyIndicator {
            Layout.alignment: Qt.AlignHCenter
            visible: status.pending
            running: visible
            Accessible.name: qsTranslate("BiblePicker", "Download Bible")
        }
        Label {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            horizontalAlignment: Text.AlignHCenter
            visible: !status.pending
            text: {
                switch (panel.textState) {
                case "available": return qsTr("Download the Bible to project verses.")
                case "network": return qsTranslate("CatalogPanel", "Could not connect to jw.org.")
                case "error": return qsTranslate("TreeRow", "Download failed")
                case "unavailable": return qsTr("The Bible is unavailable in the selected language.")
                default: return ""
                }
            }
            onTextChanged: if (visible && text) Accessible.announce(text)
        }
        EditDialog.ActionButton {
            objectName: status.download ? "bibleTextDownload" : "bibleTextRetry"
            Layout.alignment: Qt.AlignHCenter
            Layout.maximumWidth: parent.width
            visible: !status.pending
            text: panel.textState === "available" ? qsTranslate("BiblePicker", "Download Bible")
                : panel.textState === "error" ? qsTranslate("LibraryTransfer", "Retry download")
                : qsTranslate("LibraryList", "Retry")
            icon.source: Theme.icon(status.download ? "download" : "reload")
            icon.width: 16
            icon.height: 16
            onClicked: {
                if (status.download) panel.catalog.downloadText()
                else panel.catalog.refresh()
            }
        }
    }
}
