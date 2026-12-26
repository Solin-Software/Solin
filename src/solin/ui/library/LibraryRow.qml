pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/ContextKeys.js" as ContextKeys

FocusScope {
    id: row
    required property int index
    required property string itemKey
    required property LibraryMenu menu
    required property url artwork
    required property string mediaKind
    required property string label
    required property string detail
    required property bool current
    property alias action: play
    property bool flat
    property bool marked
    property alias leading: before.data
    property Component transfer
    property bool selecting
    readonly property Item downloadButton: transferSlot.control?.button ?? null
    property bool pooled
    readonly property ListView list: ListView.view
    signal playRequested()

    onDownloadButtonChanged: {
        if (!downloadButton && transferSlot.focus) play.focus = true
    }

    width: list ? list.width - list.leftMargin - list.rightMargin - ScrollPolicy.gutter : 0
    height: 60
    ListView.onPooled: pooled = true
    ListView.onReused: {
        pooled = false
        play.focus = true
    }
    function selectRow() {
        list.currentIndex = index
    }

    function showMenu(point: point) {
        if (!menu || selecting) return
        selectRow()
        menu.mediaKey = itemKey
        menu.popup(row, point.x, point.y)
    }

    ContextHandler {
        id: gestures
        parent: play
        enabled: !!row.menu && !row.selecting && !row.pooled
        onRequested: position => row.showMenu(play.mapToItem(row, position))
    }
    Keys.onPressed: event => {
        if (menu && !selecting && ContextKeys.matches(event)) {
            showMenu(Qt.point(width - menu.width, height))
            event.accepted = true
        }
    }

    HoverSurface {
        anchors.fill: parent
        baseColor: row.flat ? "transparent" : Theme.card
        radius: Theme.radius
        hovered: play.hovered
        highlighted: row.current || row.marked || play.down
        border.color: play.visualFocus ? Theme.accent : Theme.line
        border.width: play.visualFocus ? 2 : row.flat ? 0 : 1
        Rectangle {
            visible: row.current
            width: 3
            height: 28
            radius: 1.5
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.accent
        }
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 8
        anchors.rightMargin: 8
        spacing: 4
        RowLayout {
            id: before
            visible: row.selecting
        }
        AbstractButton {
            id: play
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            padding: 0
            horizontalPadding: 6
            focus: true
            focusPolicy: Qt.NoFocus
            hoverEnabled: true
            Accessible.name: qsTr("Play %1").arg(row.label)
            Accessible.description: row.detail
            Accessible.selected: row.current
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            KeyNavigation.right: row.downloadButton ?? (more.visible ? more : null)
            onClicked: {
                if (gestures.held) return
                row.selectRow()
                row.playRequested()
            }
            contentItem: RowLayout {
                spacing: 12
                MediaThumbnail {
                    Layout.preferredWidth: 80
                    Layout.preferredHeight: 45
                    source: !row.pooled && row.visible ? row.artwork : ""
                    mediaType: row.mediaKind
                }
                Label {
                    id: name
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: row.label
                    textFormat: Text.PlainText
                    font: Typography.rowStrong
                    elide: Text.ElideRight
                    color: row.current ? Theme.accent : Theme.text
                    Accessible.ignored: true
                }
            }
            ToolTip.visible: hovered && name.truncated
            ToolTip.delay: 550
            ToolTip.text: row.label
        }
        Loader {
            id: transferSlot
            readonly property LibraryTransfer control: item as LibraryTransfer
            sourceComponent: row.transfer
            visible: !!control
            KeyNavigation.left: play
            KeyNavigation.right: more
        }
        Label {
            text: row.detail
            font.pixelSize: Typography.secondary.pixelSize
            font.features: Typography.tabular.features
            color: Theme.muted
            Accessible.ignored: true
        }
        IconButton {
            id: more
            objectName: "fileActions"
            visible: !!row.menu && !row.selecting
            focusPolicy: Qt.NoFocus
            glyph: "more"
            text: qsTranslate("DownloadsPanel", "More options")
            Accessible.name: text + " " + row.label
            onClicked: row.showMenu(mapToItem(row, 0, height))
            KeyNavigation.left: row.downloadButton ?? play
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
        }
    }
}
