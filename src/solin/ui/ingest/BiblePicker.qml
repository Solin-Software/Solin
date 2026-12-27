pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts
import "../design"

AppDialog {
    id: dialog
    required property var catalog
    signal chosen(string key)

    objectName: "biblePicker"
    title: qsTr("Bible audio")
    width: Math.min(960, parent.width - 2 * Theme.pageInset)
    height: Math.min(710, parent.height - 2 * Theme.pageInset)

    readonly property string coverage: catalog.coverage
    readonly property bool wholeOnly: grid.verses && !grid.count
    readonly property string warning: {
        switch (wholeOnly ? "chapter" : catalog.warning) {
        case "group":
        case "conflict": return qsTr("Some verses cannot be isolated. The audio will include %1. After adding it, adjust the trim manually.").arg(coverage)
        case "chapter": return qsTr("Only the whole chapter is available. After adding it, adjust the trim manually.")
        default: return ""
        }
    }

    onAboutToShow: catalog.open()
    onOpened: focusChoices()
    onWholeOnlyChanged: {
        // GridView finishes resetting focus when the chapter model changes.
        if (wholeOnly) Qt.callLater(() => {
            if (dialog.opened && dialog.wholeOnly && grid.activeFocus) dialog.focusChoices()
        })
    }
    onClosed: catalog.release()

    function focusChoices() {
        if (wholeOnly) selectAll.forceActiveFocus(Qt.TabFocusReason)
        else if (catalog.error) refresh.forceActiveFocus(Qt.TabFocusReason)
        else grid.forceActiveFocus(Qt.TabFocusReason)
    }

    component Choice: SearchableComboBox {
        required property string label
        Layout.minimumWidth: 0
        enabled: count > 0
        Accessible.name: label
        displayText: currentText || label
        searchPlaceholder: label
        searchCodes: false
        ToolTip.visible: hovered && currentText.length > 0
        ToolTip.delay: 600
        ToolTip.text: currentText
    }

    component ReadingPane: ScrollPane {
        id: pane
        activeFocusOnTab: contentHeight > height
        ColorFocusRing {
            parent: pane
            visible: pane.activeFocus
            anchors.margins: 0
            radius: 4
        }
    }

    component PickerButton: EditDialog.ActionButton {
        property string hint: ""
        Accessible.description: hint
        ToolTip.visible: visible && (hovered || visualFocus) && (hint.length > 0 || implicitWidth > width)
        ToolTip.delay: hint.length ? 600 : 0
        ToolTip.text: hint || text
    }

    contentItem: ColumnLayout {
        spacing: 8
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            IconButton {
                objectName: "bibleBack"
                text: qsTranslate("WindowHeader", "Back")
                glyph: "back"
                enabled: !grid.books
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
                onClicked: {
                    if (grid.verses) dialog.catalog.selectChapter(0)
                    else dialog.catalog.selectBook(0)
                    dialog.focusChoices()
                }
            }
            Choice {
                id: book
                objectName: "bibleBook"
                Layout.fillWidth: true
                label: qsTr("Book")
                model: dialog.catalog.books.map(item => ({label: item.title, code: String(item.number)}))
                currentValue: String(dialog.catalog.book)
                onChosen: code => {
                    dialog.catalog.selectBook(Number(code))
                    dialog.focusChoices()
                }
            }
            Choice {
                id: chapter
                objectName: "bibleChapter"
                Layout.preferredWidth: dialog.availableWidth * 0.29
                label: qsTr("Chapter")
                model: dialog.catalog.chapters.map(n => ({label: n.toLocaleString(Qt.locale(), "f", 0), code: String(n)}))
                currentValue: String(dialog.catalog.chapter)
                onChosen: code => {
                    dialog.catalog.selectChapter(Number(code))
                    dialog.focusChoices()
                }
            }
            IconButton {
                id: refresh
                objectName: "refreshBible"
                text: qsTranslate("LibraryPage", "Refresh catalog")
                glyph: "reload"
                enabled: !dialog.catalog.loading
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
                onClicked: {
                    dialog.catalog.refresh()
                    dialog.focusChoices()
                }
            }
        }
        Item {
            Layout.fillWidth: true
            implicitHeight: 4
            ProgressBar {
                anchors.fill: parent
                visible: dialog.catalog.loading
                indeterminate: visible
                Accessible.name: qsTranslate("CatalogPanel", "Updating catalog…")
            }
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            spacing: Theme.pageInset
            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumWidth: 0
                spacing: 8
                Label {
                    id: heading
                    Layout.fillWidth: true
                    text: grid.books ? book.label : grid.verses && !dialog.wholeOnly ? qsTr("Verses") : chapter.label
                    font: Typography.groupTitle
                    Accessible.role: Accessible.Heading
                }
                Item {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    BibleGrid {
                        id: grid
                        objectName: "bibleGrid"
                        anchors.fill: parent
                        catalog: dialog.catalog
                        Accessible.name: heading.text
                    }
                    Label {
                        width: parent.width - ScrollPolicy.gutter
                        visible: dialog.wholeOnly
                        text: dialog.warning
                        wrapMode: Text.Wrap
                        color: Theme.muted
                    }
                    ColumnLayout {
                        anchors.centerIn: parent
                        width: parent.width - Theme.pageInset
                        visible: !grid.count && !dialog.catalog.loading && !!dialog.catalog.error
                        spacing: 12
                        Label {
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap
                            horizontalAlignment: Text.AlignHCenter
                            text: dialog.catalog.error === "network" ? qsTranslate("CatalogPanel", "Could not connect to jw.org.")
                                : qsTr("Bible audio is unavailable in the selected language.")
                            onVisibleChanged: if (visible) Accessible.announce(text)
                        }
                        EditDialog.ActionButton {
                            objectName: "retryBible"
                            Layout.alignment: Qt.AlignHCenter
                            text: qsTranslate("LibraryList", "Retry")
                            onClicked: refresh.click()
                        }
                    }
                }
            }
            Rectangle {
                Layout.fillHeight: true
                implicitWidth: 1
                color: Theme.line
            }
            ColumnLayout {
                Layout.preferredWidth: dialog.availableWidth * 0.37
                Layout.fillWidth: false
                Layout.minimumWidth: 0
                Layout.fillHeight: true
                spacing: 8
                Label {
                    id: previewTitle
                    Layout.fillWidth: true
                    text: qsTranslate("PlaybackPreview", "Preview")
                    font: Typography.groupTitle
                    Accessible.role: Accessible.Heading
                }
                Item {
                    id: preview
                    readonly property string stateName: dialog.catalog.epubState
                    readonly property bool busy: stateName === "checking" || stateName === "downloading"
                                                 || dialog.catalog.previewPending
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    ReadingPane {
                        id: scroll
                        anchors.fill: parent
                        visible: !!passage.text
                        contentHeight: passage.height
                        Accessible.name: previewTitle.text
                        Label {
                            id: passage
                            objectName: "biblePreview"
                            width: scroll.availableWidth
                            text: preview.stateName === "ready" ? dialog.catalog.preview : ""
                            textFormat: Text.PlainText
                            font: Typography.lead
                            lineHeight: 1.25
                            wrapMode: Text.Wrap
                            onTextChanged: scroll.resetPosition()
                        }
                    }
                    ColumnLayout {
                        anchors.centerIn: parent
                        width: parent.width
                        spacing: 10
                        visible: !scroll.visible
                        IconImage {
                            Layout.alignment: Qt.AlignHCenter
                            source: Theme.icon("book")
                            sourceSize: Qt.size(36, 36)
                            color: Theme.muted
                            Accessible.ignored: true
                        }
                        BusyIndicator {
                            Layout.alignment: Qt.AlignHCenter
                            Layout.preferredWidth: 28
                            Layout.preferredHeight: 28
                            visible: preview.busy
                            running: visible
                            Accessible.name: previewTitle.text
                        }
                        Label {
                            Layout.fillWidth: true
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.Wrap
                            color: Theme.muted
                            visible: preview.stateName === "unavailable" || preview.stateName === "error"
                                     || (preview.stateName === "ready" && !preview.busy && dialog.catalog.canAdd)
                            text: preview.stateName === "error" ? qsTranslate("TreeRow", "Download failed")
                                                               : qsTranslate("PlaybackPreview", "Preview unavailable")
                        }
                        PickerButton {
                            objectName: "downloadBibleText"
                            Layout.alignment: Qt.AlignHCenter
                            Layout.maximumWidth: preview.width
                            visible: preview.stateName === "available" || preview.stateName === "error"
                            text: preview.stateName === "error" ? qsTranslate("LibraryTransfer", "Retry download")
                                                                : qsTr("Download Bible")
                            hint: qsTr("Download the Bible to read the selected verses.")
                            icon.source: Theme.icon("download")
                            icon.width: 16
                            icon.height: 16
                            onClicked: {
                                dialog.focusChoices()
                                dialog.catalog.downloadText()
                            }
                        }
                    }
                }
            }
        }
        RowLayout {
            visible: grid.verses
            Layout.fillWidth: true
            spacing: 12
            CheckBox {
                id: selectAll
                objectName: "selectAllVerses"
                text: dialog.wholeOnly ? qsTr("Whole chapter") : qsTranslate("PublicationDialog", "Select all")
                checkState: dialog.catalog.whole ? Qt.Checked
                    : grid.selected.length ? Qt.PartiallyChecked : Qt.Unchecked
                nextCheckState: () => checkState
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
                onClicked: {
                    if (dialog.catalog.whole) dialog.catalog.clearSelection()
                    else dialog.catalog.selectAll()
                }
            }
            Rectangle {
                visible: ranges.count > 0
                implicitWidth: 1
                implicitHeight: 20
                color: Theme.line
            }
            ListView {
                id: ranges
                objectName: "bibleRanges"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredHeight: 44
                orientation: ListView.Horizontal
                model: dialog.catalog.intervals
                clip: true
                leftMargin: 4
                rightMargin: 4
                spacing: 6
                boundsBehavior: Flickable.StopAtBounds
                acceptedButtons: ScrollPolicy.dragButtons
                activeFocusOnTab: count > 0
                highlightMoveDuration: Theme.fast
                ScrollBar.horizontal: ScrollBar { policy: ScrollBar.AsNeeded }
                delegate: FocusScope {
                    id: entry
                    required property int index
                    required property string modelData
                    width: tag.implicitWidth
                    height: ranges.height
                    EditDialog.ActionButton {
                        id: tag
                        objectName: "bibleRange"
                        anchors.verticalCenter: parent.verticalCenter
                        focus: true
                        focusPolicy: Qt.NoFocus
                        text: entry.modelData
                        leftPadding: 12
                        rightPadding: 10
                        implicitWidth: contentItem.implicitWidth + leftPadding + rightPadding
                        contentItem: RowLayout {
                            spacing: 8
                            Label {
                                text: tag.text
                                color: tag.palette.buttonText
                                font.features: Typography.tabular.features
                                Accessible.ignored: true
                            }
                            IconImage {
                                source: Theme.icon("close")
                                sourceSize: Qt.size(14, 14)
                                color: tag.palette.buttonText
                                Accessible.ignored: true
                            }
                        }
                        Accessible.name: qsTr("Remove %1").arg(tag.text)
                        onClicked: {
                            const previous = entry.index
                            dialog.catalog.removeInterval(previous)
                            if (ranges.count) ranges.currentIndex = Math.min(previous, ranges.count - 1)
                            else dialog.focusChoices()
                        }
                    }
                }
            }
            PickerButton {
                objectName: "clearBibleSelection"
                visible: ranges.count > 1
                flat: true
                text: qsTranslate("PublicationDialog", "Clear selection")
                Layout.maximumWidth: dialog.availableWidth * 0.3
                onClicked: {
                    dialog.catalog.clearSelection()
                    dialog.focusChoices()
                }
            }
        }
        ReadingPane {
            id: notice
            visible: grid.verses && grid.count > 0
            Layout.fillWidth: true
            Layout.preferredHeight: Math.ceil(metrics.lineSpacing * 2)
            contentHeight: message.height
            FontMetrics { id: metrics; font: message.font }
            Label {
                id: message
                objectName: "bibleNotice"
                width: notice.availableWidth
                font: dialog.warning ? Typography.bodyStrong : Typography.body
                color: dialog.warning ? Theme.text : Theme.muted
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: dialog.catalog.whole ? "" : dialog.warning || (grid.anchor
                    ? qsTr("Select the last verse or select %1 again to keep it separate.").arg(grid.anchor)
                    : qsTr("Select a verse, then select another to mark a range."))
                onTextChanged: {
                    notice.resetPosition()
                    if (visible && dialog.warning) Accessible.announce(text)
                }
            }
        }
    }
    footer: DialogButtonBox {
        id: buttons
        defaultButton: confirm
        EditDialog.ActionButton {
            id: confirm
            objectName: "addBibleAudio"
            implicitWidth: Math.floor((buttons.availableWidth - buttons.spacing) / 2)
            enabled: dialog.catalog.canAdd
            text: dialog.coverage ? qsTr("Add %1").arg(dialog.coverage) : qsTranslate("IngestDialogs", "Add")
            Accessible.name: text
            Accessible.description: dialog.warning
            ToolTip {
                id: referenceTip
                visible: (confirm.hovered || confirm.visualFocus) && confirm.contentItem.implicitWidth > confirm.availableWidth
                width: Math.min(implicitWidth, dialog.availableWidth * 0.8)
                margins: Theme.pageInset
                x: (confirm.width - width) / 2
                delay: 400
                text: confirm.text
                closePolicy: Popup.NoAutoClose
                leftInset: 0
                rightInset: 0
                topInset: 0
                bottomInset: 0
                background: Rectangle {
                    radius: Theme.radius
                    color: referenceTip.palette.toolTipBase
                    border.color: Theme.line
                }
            }
            palette.disabled.accent: Theme.dark ? Theme.line : Theme.muted
            DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
            onClicked: {
                if (!dialog.opened) return
                // Resolve the key synchronously, before closing releases its catalog revision.
                dialog.chosen(dialog.catalog.selectionKey)
                dialog.accept()
            }
        }
        EditDialog.ActionButton {
            text: qsTranslate("EditDialog", "Cancel")
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
        }
    }
}
