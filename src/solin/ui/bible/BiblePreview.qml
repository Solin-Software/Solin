pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts
import "../design"

Item {
    id: panel
    required property var catalog
    readonly property bool failed: catalog.error === "render"
    readonly property bool hasPages: catalog.pageCount > 0
    readonly property bool compact: height < 160

    ColumnLayout {
        id: column
        anchors.centerIn: parent
        width: panel.width
        spacing: panel.compact ? 2 : 8

        Label {
            id: heading
            visible: !panel.compact
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: panel.catalog.coverage || qsTranslate("PlaybackPreview", "Preview")
            textFormat: Text.PlainText
            font: Typography.bodyStrong
            horizontalAlignment: Text.AlignHCenter
            elide: Text.ElideRight
            Accessible.role: Accessible.Heading
            ToolTip.visible: truncated && hover.hovered
            ToolTip.text: text
            HoverHandler { id: hover }
        }

        Rectangle {
            readonly property real room: panel.height - (controls.visible ? controls.implicitHeight + column.spacing : 0)
                - (panel.compact ? 0 : heading.implicitHeight + column.spacing)
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: panel.compact && !panel.hasPages ? panel.width
                : Math.min(panel.width, Math.max(0, room) * panel.catalog.aspectRatio)
            Layout.preferredHeight: Math.min(panel.width / panel.catalog.aspectRatio, Math.max(0, room))
            color: Theme.highContrast ? palette.window : Theme.card
            border.color: Theme.highContrast ? palette.text : Theme.line
            radius: Theme.radius
            Image {
                id: preview
                objectName: "biblePagePreview"
                anchors.fill: parent
                source: panel.catalog.preview
                cache: false
                mipmap: true
                fillMode: Image.PreserveAspectFit
                visible: !panel.failed
                Accessible.role: Accessible.Graphic
                Accessible.name: heading.text
                Accessible.description: counter.text
            }
            ColumnLayout {
                anchors.centerIn: parent
                width: Math.max(0, parent.width - Theme.pageInset)
                visible: !panel.catalog.busy && (panel.failed || preview.status === Image.Null)
                spacing: 8
                IconImage {
                    Layout.alignment: Qt.AlignHCenter
                    visible: !panel.failed && !panel.compact
                    source: Theme.icon("book")
                    sourceSize: Qt.size(32, 32)
                    color: Theme.highContrast ? palette.text : Theme.muted
                    Accessible.ignored: true
                }
                Label {
                    Layout.fillWidth: true
                    text: panel.failed ? qsTr("Could not render the preview.")
                        : panel.catalog.textState !== "ready" || panel.hasPages
                            ? qsTranslate("PlaybackPreview", "Preview unavailable") : qsTr("Select verses to preview.")
                    color: Theme.highContrast ? palette.text : Theme.muted
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    onTextChanged: if (panel.failed) Accessible.announce(text)
                }
                EditDialog.ActionButton {
                    objectName: "bibleRenderRetry"
                    Layout.alignment: Qt.AlignHCenter
                    visible: panel.failed
                    text: qsTranslate("LibraryList", "Retry")
                    onClicked: panel.catalog.refresh()
                }
            }
            ProgressBar {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                visible: panel.catalog.busy
                indeterminate: visible
                Accessible.name: qsTranslate("PlaybackPreview", "Preview")
            }
        }

        RowLayout {
            id: controls
            visible: !panel.compact || panel.hasPages
            Layout.alignment: Qt.AlignHCenter
            spacing: 8
            ButtonNavigation {
                id: movement
                buttons: [previous, next]
                columns: buttons.length
            }
            component PageButton: IconButton {
                required property int direction
                ink: enabled ? Theme.text : palette.buttonText
                focusPolicy: movement.tabStop === this ? Qt.TabFocus : Qt.NoFocus
                Keys.onPressed: event => movement.handle(event)
                onClicked: {
                    // Both arrows are disabled while the next frame is rendered.
                    if (activeFocus) counter.forceActiveFocus(Qt.TabFocusReason)
                    panel.catalog.setPage(panel.catalog.page + direction)
                }
            }
            PageButton {
                id: previous
                objectName: "biblePrevious"
                direction: -1
                text: qsTranslate("PlayerBar", "Previous")
                glyph: "chevron-left"
                enabled: !panel.catalog.busy && panel.catalog.page > 1
            }
            Label {
                id: counter
                readonly property bool turning: panel.catalog.busy
                onTurningChanged: {
                    if (!turning && activeFocus)
                        Qt.callLater(() => {
                            if (counter.activeFocus) movement.tabStop?.forceActiveFocus(Qt.TabFocusReason)
                        })
                }
                objectName: "biblePageCount"
                Layout.minimumWidth: 100
                font.features: Typography.tabular.features
                horizontalAlignment: Text.AlignHCenter
                text: panel.hasPages ? qsTr("Page %1 of %2").arg(panel.catalog.page).arg(panel.catalog.pageCount) : "—"
            }
            PageButton {
                id: next
                objectName: "bibleNext"
                direction: 1
                text: qsTranslate("PlayerBar", "Next")
                glyph: "chevron-right"
                enabled: !panel.catalog.busy && panel.catalog.page < panel.catalog.pageCount
            }
        }
    }
}
