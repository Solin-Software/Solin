pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts
import "../bible"
import "../design"

AppDialog {
    id: dialog
    required property var catalog
    property bool video: false
    signal chosen(string key)

    objectName: "biblePicker"
    title: video ? qsTr("Bible video") : qsTr("Bible audio")
    width: Math.min(960, parent.width - 2 * Theme.pageInset)
    height: Math.min(710, parent.height - 2 * Theme.pageInset)

    readonly property string coverage: catalog.coverage
    readonly property bool wholeOnly: !video && grid.verses && !grid.count
    readonly property bool noVideoChoices: video && grid.verses && !preview.busy && grid.firstEnabled < 0
    readonly property bool redirectFocus: wholeOnly || noVideoChoices
    readonly property string textRequired: qsTr("Bible text is required to create a video.")
    readonly property string warning: {
        if (video) {
            if (!grid.verses) return ""
            if (!catalog.videoReady) return preview.busy ? "" : textRequired
            if (grid.firstEnabled < 0) return qsTr("No verses in this chapter can be synced with the audio.")
            return grid.disabledVerses.size ? qsTr("Grayed-out verses can’t be synced with the audio.") : ""
        }
        switch (wholeOnly ? "chapter" : catalog.warning) {
        case "group":
        case "conflict": return qsTr("Some verses cannot be isolated. The audio will include %1. After adding it, adjust the trim manually.").arg(coverage)
        case "chapter": return qsTr("Only the whole chapter is available. After adding it, adjust the trim manually.")
        default: return ""
        }
    }

    onAboutToShow: catalog.open(video)
    onOpened: focusChoices()
    onRedirectFocusChanged: {
        // GridView finishes resetting focus when the chapter model changes.
        if (redirectFocus) Qt.callLater(() => {
            if (dialog.opened && dialog.redirectFocus && grid.activeFocus) dialog.focusChoices()
        })
    }
    onClosed: catalog.release()

    function focusChoices() {
        if (wholeOnly) selectAll.forceActiveFocus(Qt.TabFocusReason)
        else if (noVideoChoices && download.visible) download.forceActiveFocus(Qt.TabFocusReason)
        else if (noVideoChoices) navigation.focusChapter()
        else if (catalog.error) refresh.forceActiveFocus(Qt.TabFocusReason)
        else grid.forceActiveFocus(Qt.TabFocusReason)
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
            BibleNavigation {
                id: navigation
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                catalog: dialog.catalog
                prefix: "bible"
                onChosen: dialog.focusChoices()
            }
            Label {
                id: themeLabel
                visible: dialog.video
                text: qsTranslate("SettingsPage", "Theme")
            }
            ComboBox {
                objectName: "bibleVideoTheme"
                visible: dialog.video
                Layout.preferredWidth: Math.min(210, dialog.availableWidth * 0.28)
                Layout.minimumWidth: 0
                Accessible.name: themeLabel.text
                model: dialog.video ? dialog.catalog.themes : []
                textRole: "label"
                valueRole: "key"
                currentValue: dialog.video ? dialog.catalog.theme : ""
                onActivated: dialog.catalog.setTheme(currentValue)
                ToolTip.visible: hovered && currentText.length > 0
                ToolTip.delay: 600
                ToolTip.text: currentText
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
                    text: grid.books ? qsTr("Book") : grid.verses && !dialog.wholeOnly ? qsTr("Verses") : qsTr("Chapter")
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
                        extra: dialog.catalog.extra
                        disabledVerses: new Set(dialog.video && verses ? dialog.catalog.disabledVerses : [])
                        Accessible.name: heading.text
                        Accessible.description: dialog.video ? dialog.warning : ""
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
                            visible: !!text
                            text: {
                                if (preview.busy) return ""
                                if (preview.stateName === "error") return qsTranslate("TreeRow", "Download failed")
                                if (dialog.video) {
                                    if (preview.stateName === "unavailable") return qsTr("Bible text is unavailable.")
                                    if (preview.stateName === "available" && !grid.verses) return dialog.textRequired
                                    if (grid.verses && preview.stateName === "ready" && !dialog.catalog.videoReady)
                                        return qsTranslate("BibleProjection", "Could not load the chapter.")
                                    return ""
                                }
                                return preview.stateName === "unavailable" || (preview.stateName === "ready" && dialog.catalog.canAdd)
                                    ? qsTranslate("PlaybackPreview", "Preview unavailable") : ""
                            }
                        }
                        PickerButton {
                            id: download
                            objectName: "downloadBibleText"
                            Layout.alignment: Qt.AlignHCenter
                            Layout.maximumWidth: preview.width
                            visible: preview.stateName === "available" || preview.stateName === "error"
                            text: preview.stateName === "error" ? qsTranslate("LibraryTransfer", "Retry download")
                                                                : qsTr("Download Bible")
                            hint: dialog.video ? dialog.textRequired : qsTr("Download the Bible to read the selected verses.")
                            icon.source: Theme.icon("download")
                            icon.width: 16
                            icon.height: 16
                            onClicked: {
                                dialog.catalog.downloadText()
                                dialog.focusChoices()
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
            VerseSelectAll {
                id: selectAll
                objectName: "selectAllVerses"
                catalog: dialog.catalog
                enabled: !dialog.video || grid.firstEnabled >= 0
                text: dialog.wholeOnly ? qsTr("Whole chapter") : qsTranslate("PublicationDialog", "Select all")
            }
            Rectangle {
                visible: ranges.count > 0
                implicitWidth: 1
                implicitHeight: 20
                color: Theme.line
            }
            VerseRanges {
                id: ranges
                prefix: "bible"
                catalog: dialog.catalog
                onEmptied: dialog.focusChoices()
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
            visible: grid.verses && !dialog.wholeOnly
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
                text: dialog.warning || (dialog.catalog.whole || grid.firstEnabled < 0 ? "" : ranges.hint)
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
            objectName: dialog.video ? "addBibleVideo" : "addBibleAudio"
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
