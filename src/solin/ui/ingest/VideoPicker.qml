pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

AppDialog {
    id: dialog
    required property var catalog
    signal chosen(string key)

    readonly property bool refreshing: catalog.refreshing
    readonly property bool available: catalog.totalCount > 0
    readonly property string error: catalog.error === "storage" ? qsTranslate("CatalogPanel", "Could not save the catalog.")
        : catalog.error === "network" ? qsTranslate("CatalogPanel", "Could not connect to jw.org.")
        : catalog.error ? qsTr("Some videos could not be loaded.") : ""

    title: qsTr("Choose a video")
    width: Math.min(1040, parent.width - 2 * Theme.pageInset)
    height: Math.min(780, parent.height - 2 * Theme.pageInset)

    onAboutToShow: {
        search.text = ""
        catalog.open()
        videos.reset()
    }
    onOpened: search.forceActiveFocus(Qt.TabFocusReason)
    onClosed: catalog.release()
    onRefreshingChanged: if (!refreshing && opened) status.Accessible.announce(status.text)

    Connections {
        target: dialog.catalog
        function onQueryChanged() { videos.reset() }
        function onSectionChanged() { videos.reset() }
    }

    contentItem: ColumnLayout {
        spacing: 8
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            AppSearchField {
                id: search
                objectName: "videoSearch"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                placeholderText: qsTr("Search videos")
                Accessible.name: placeholderText
                live: true
                onTextChanged: dialog.catalog.setQuery(text)
                Keys.onDownPressed: videos.focusFirst()
                // SearchField consumes Esc even when empty, so the dialog never receives it.
                Keys.onEscapePressed: {
                    if (text) text = ""
                    else dialog.reject()
                }
            }
            ComboBox {
                id: category
                objectName: "videoCategory"
                Layout.preferredWidth: Math.min(260, dialog.availableWidth * 0.36)
                enabled: count > 1
                model: [{key: "", title: qsTr("All categories")}, ...dialog.catalog.sections]
                textRole: "title"
                valueRole: "key"
                currentValue: dialog.catalog.section
                onActivated: dialog.catalog.setSection(currentValue)
                Accessible.name: qsTr("Category")
            }
            IconButton {
                objectName: "refreshVideos"
                glyph: "reload"
                text: qsTranslate("LibraryPage", "Refresh catalog")
                enabled: !dialog.refreshing
                onClicked: dialog.catalog.refresh()
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
            }
        }
        Item {
            Layout.fillWidth: true
            implicitHeight: 4
            ProgressBar {
                objectName: "videoProgress"
                anchors.fill: parent
                visible: dialog.refreshing
                indeterminate: dialog.catalog.progress < 0
                value: Math.max(0, dialog.catalog.progress)
                Accessible.name: qsTranslate("CatalogPanel", "Updating catalog…")
            }
        }
        Label {
            id: status
            objectName: "videoStatus"
            Layout.fillWidth: true
            Layout.leftMargin: 8
            color: Theme.muted
            font: Typography.secondary
            textFormat: Text.PlainText
            elide: Text.ElideRight
            text: !dialog.available ? " "
                : dialog.error ? dialog.error + " " + qsTranslate("CatalogPanel", "Showing the last saved catalog.")
                : qsTr("%Ln videos", "", dialog.catalog.count)
        }
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            VideoGrid {
                id: videos
                objectName: "videoGrid"
                anchors.fill: parent
                model: dialog.catalog.rows
                loading: dialog.catalog.loading
                Accessible.name: dialog.title
                onChosen: key => {
                    dialog.accept()
                    dialog.chosen(key)
                }
            }
            ColumnLayout {
                anchors.centerIn: parent
                width: Math.min(380, parent.width - 2 * Theme.pageInset)
                visible: !videos.count && !dialog.catalog.loading
                spacing: 12
                Label {
                    objectName: "videoMessage"
                    Layout.fillWidth: true
                    font: Typography.groupTitle
                    color: Theme.text
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    text: dialog.refreshing ? qsTr("Matching videos will appear here as the catalog loads.")
                        : dialog.available ? qsTr("No matching videos.")
                        : dialog.catalog.error === "network" ? dialog.error
                        : qsTr("No videos are available in the selected language.")
                }
                Button {
                    objectName: "retryVideos"
                    Layout.alignment: Qt.AlignHCenter
                    visible: !dialog.available && !dialog.refreshing
                    text: qsTranslate("LibraryList", "Retry")
                    highlighted: true
                    onClicked: dialog.catalog.refresh()
                    Keys.onReturnPressed: click()
                    Keys.onEnterPressed: click()
                }
            }
        }
    }
    footer: DialogFooter { text: qsTranslate("EditDialog", "Cancel") }
}
