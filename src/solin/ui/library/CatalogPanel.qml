pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

ColumnLayout {
    id: panel
    required property var catalog
    required property string playingKey
    required property bool canSend
    property bool picking
    signal chosen(string key)

    function focusTracks() {
        if (tracks.count) tracks.forceActiveFocus(Qt.TabFocusReason)
    }

    onVisibleChanged: if (!visible) context.close()
    readonly property bool available: catalog.totalCount > 0
    readonly property bool busy: catalog.loading || catalog.refreshing
    readonly property bool compact: width < 670
    readonly property string error: catalog.error === "storage" ? qsTr("Could not save the catalog.")
        : catalog.error === "network" ? qsTr("Could not connect to jw.org.")
        : qsTr("This collection is unavailable in the selected language.")
    property string message
    spacing: 0

    Connections {
        target: panel.catalog
        function onSectionChanged() {
            context.close()
            panel.message = ""
            tracks.resetPosition()
        }
        function onQueryChanged() {
            context.close()
            tracks.resetPosition()
        }
        function onBatchConfirmation(token: string, section: string, language: string, count: int) {
            confirm.token = token
            confirm.count = count
            confirm.open()
        }
        function onDownloadFailed(key: string) {
            panel.message = qsTr("Could not download %n file(s).", "", 1)
            notice.restart()
        }
        function onBatchFinished(section: string, failed: int, cancelled: bool) {
            if (section === panel.catalog.section && !cancelled) {
                panel.message = failed ? qsTr("Could not download %n file(s).", "", failed) : qsTr("Downloads complete.")
                notice.restart()
            }
        }
    }
    Timer { id: notice; interval: 4500; onTriggered: panel.message = "" }

    RowLayout {
        visible: !panel.picking
        Layout.fillWidth: true
        Layout.rightMargin: ScrollPolicy.gutter
        Layout.topMargin: 12
        Layout.bottomMargin: 8
        spacing: 8
        ButtonNavigation {
            id: movement
            buttons: [playAll, shuffle, download]
            columns: buttons.length
        }
        Button {
            id: playAll
            objectName: "playAll"
            text: qsTr("Play all")
            icon.source: Theme.icon("play")
            icon.width: 16
            icon.height: 16
            highlighted: true
            enabled: panel.available
            focusPolicy: movement.tabStop === this ? Qt.TabFocus : Qt.NoFocus
            Keys.onPressed: event => movement.handle(event)
            onClicked: panel.catalog.playAll()
        }
        Button {
            id: shuffle
            objectName: "shuffleAll"
            text: qsTr("Shuffle")
            icon.source: Theme.icon("shuffle")
            icon.width: 16
            icon.height: 16
            enabled: panel.available
            focusPolicy: movement.tabStop === this ? Qt.TabFocus : Qt.NoFocus
            Keys.onPressed: event => movement.handle(event)
            onClicked: panel.catalog.shuffle()
        }
        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.leftMargin: panel.compact ? 0 : 6
            font: Typography.secondary
            color: Theme.muted
            elide: Text.ElideRight
            text: panel.catalog.batchActive ? Math.round(panel.catalog.batchProgress * 100) + "%"
                : panel.compact || !panel.available ? ""
                : panel.catalog.section === "clips" ? qsTr("%n original song(s)", "", panel.catalog.count)
                : qsTr("%n song(s)", "", panel.catalog.count)
        }
        Button {
            id: download
            objectName: "downloadAll"
            text: panel.catalog.batchActive ? qsTr("Cancel downloads") : qsTr("Download all")
            icon.source: Theme.icon(panel.catalog.batchActive ? "close" : "cloud-download")
            icon.width: 18
            icon.height: 18
            enabled: panel.catalog.batchActive || (!panel.catalog.checking && panel.catalog.hasPending)
            focusPolicy: movement.tabStop === this ? Qt.TabFocus : Qt.NoFocus
            Keys.onPressed: event => movement.handle(event)
            onClicked: {
                panel.message = ""
                if (panel.catalog.batchActive) panel.catalog.cancelBatch()
                else panel.catalog.requestBatch()
            }
        }
    }

    Label {
        Layout.fillWidth: true
        Layout.rightMargin: ScrollPolicy.gutter
        Layout.bottomMargin: 6
        color: Theme.muted
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        visible: !!text
        text: panel.message || (!panel.available ? "" : panel.catalog.fallback
            ? qsTr("Showing the catalog in %1.").arg(panel.catalog.fallbackLabel)
            : panel.catalog.error ? panel.error + " " + qsTr("Showing the last saved catalog.") : "")
        Accessible.role: Accessible.StaticText
    }

    Item {
        Layout.fillWidth: true
        Layout.rightMargin: ScrollPolicy.gutter
        implicitHeight: 4
        ProgressBar {
            anchors.fill: parent
            visible: panel.catalog.batchActive || panel.catalog.refreshing && panel.available
            indeterminate: !panel.catalog.batchActive
            value: panel.catalog.batchProgress
            Accessible.name: panel.catalog.batchActive ? download.text : qsTr("Updating catalog…")
        }
    }

    LibraryList {
        id: tracks
        objectName: "catalogList"
        model: panel.catalog.rows
        loading: !panel.available && panel.busy
        emptyMessage: loading ? qsTr("Updating catalog…") : panel.available ? qsTr("No matching tracks.") : panel.error
        retryAvailable: !panel.available
        onRetry: panel.catalog.refresh()
        Accessible.name: panel.catalog.section === "clips" ? qsTranslate("LibraryPage", "Original Songs")
                                                         : qsTranslate("LibraryPage", "Songs")
        delegate: LibraryRow {
            id: row
            required property string trackKey
            required property string trackTitle
            required property int durationMs
            required property string downloadState
            required property real downloadProgress
            required property bool cancellable
            itemKey: trackKey
            flat: panel.picking
            menu: panel.picking ? null : context
            label: trackTitle
            detail: Duration.mediaTime(durationMs)
            current: panel.playingKey === trackKey
            action.Accessible.name: panel.picking ? label : qsTranslate("LibraryRow", "Play %1").arg(label)
            onPlayRequested: {
                if (panel.picking) panel.chosen(trackKey)
                else panel.catalog.play(trackKey)
            }
            transfer: panel.picking || downloadState === "ready" || downloadState === "checking"
                ? null : downloadControl
            Component {
                id: downloadControl
                LibraryTransfer {
                    title: row.trackTitle
                    status: row.downloadState
                    progress: row.downloadProgress
                    cancellable: row.cancellable
                    onRequested: {
                        row.selectRow()
                        if (row.cancellable) panel.catalog.cancelDownload(row.trackKey)
                        else panel.catalog.download(row.trackKey)
                    }
                }
            }
        }
    }

    LibraryMenu {
        id: context
        objectName: "trackMenu"
        presenter: panel.catalog
        canSend: panel.canSend
    }

    EditDialog {
        id: confirm
        objectName: "confirmBatch"
        property string token
        property int count
        title: qsTr("Download all")
        acceptText: qsTr("Download")
        canSave: count > 0 && !panel.catalog.batchActive
        onAccepted: panel.catalog.confirmBatch(token)
        contentItem: DialogMessage {
            text: qsTr("Download %n file(s) from the entire collection for offline playback?", "", confirm.count)
        }
    }
}
