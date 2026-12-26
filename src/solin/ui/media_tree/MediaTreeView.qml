pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/ContextKeys.js" as ContextKeys

Item {
    id: view
    required property var store
    property alias trimEditor: commands.trimEditor
    property alias office: commands.office
    property var titles: ({})
    required property bool playbackProtection
    signal playRequested(string key)
    property bool idleBusy: false
    signal idleRequested(string key)
    readonly property int indent: 16
    readonly property bool editable: store.ready && !drag.dragging

    function createSection() { commands.edit({ kind: "section" }) }
    function removeAdditionalMedia(label: string) { commands.confirmAdditional("", label) }
    function chooseFiles() { commands.choose("", "") }

    Component.onCompleted: store.load()
    onVisibleChanged: if (visible) store.checkFiles()
    Connections {
        target: view.store
        function onReveal(key: string) {
            list.forceLayout()
            list.currentIndex = view.store.rows.position(key)
            list.positionViewAtIndex(list.currentIndex, ListView.Contain)
            if (list.opening === key && list.currentRow)
                list.measureBranch(list.currentRow)
            list.opening = ""
        }
    }
    TreeCommands {
        id: commands
        currentRow: list.currentRow
        idleBusy: view.idleBusy
        onIdleRequested: key => view.idleRequested(key)
        store: view.store
        titles: view.titles
    }
    AppListView {
        id: list
        anchors.fill: parent
        topMargin: Theme.pageSpacing
        bottomMargin: Theme.pageSpacing
        model: view.store.rows
        // Qt 6.12 can reserve an extra row when inserting into the leading
        // cache. Recycle delegates at the viewport edge instead.
        cacheBuffer: 0
        reuseItems: true
        activeFocusOnTab: count > 0
        keyNavigationEnabled: view.editable
        Accessible.role: Accessible.Tree
        Accessible.name: qsTr("Media tree")
        readonly property TreeRow currentRow: currentItem as TreeRow
        // Qt supplies visualFocus on Tab entry. ListView moves focus between
        // delegates with a different reason, so keep the modality on the list.
        property bool keyboardNavigation: false
        onActiveFocusChanged: if (!activeFocus) keyboardNavigation = false
        onCurrentIndexChanged: {
            if (keyboardNavigation && activeFocus && currentIndex >= 0 && !drag.dragging)
                positionViewAtIndex(currentIndex, ListView.Contain)
        }
        // Bound the reveal to instantiated rows. The full subtree can be much
        // taller than the viewport and must never be realized just to animate.
        property string opening: ""
        property var fold: null
        function measureBranch(header: TreeRow) {
            const top = header.y + header.height
            let extent = 0
            for (let i = header.index + 1; i < count && extent < height; ++i) {
                const child = itemAtIndex(i) as TreeRow
                if (!child || child.level <= header.level)
                    break
                extent += child.height
            }
            fold = { key: header.entry.key, level: header.level, top, extent }
        }

        function toggle(header: TreeRow) {
            opening = ""
            fold = null
            if (animate && header.entry.count) {
                if (header.entry.collapsed)
                    opening = header.entry.key
                else
                    measureBranch(header)
            }
            view.store.toggle(header.entry.key)
        }

        Keys.onPressed: event => {
            if (drag.dragging && event.key === Qt.Key_Escape) {
                drag.finish(true)
                event.accepted = true
                return
            }
            if (!view.editable || !currentRow || currentRow.gap)
                return
            const item = currentRow.entry
            keyboardNavigation = true
            event.accepted = true
            switch (event.key) {
            case Qt.Key_Up:
            case Qt.Key_Down: {
                // Keep the action column only if the next row offers that action.
                const downloading = currentRow.downloadButton?.activeFocus
                if (!downloading && !currentRow.playButton?.activeFocus) {
                    event.accepted = false
                    break
                }
                if (event.key === Qt.Key_Down)
                    list.incrementCurrentIndex()
                else
                    list.decrementCurrentIndex()
                const action = downloading ? currentRow?.downloadButton : currentRow?.playButton
                action?.forceActiveFocus(Qt.TabFocusReason)
                break
            }
            case Qt.Key_PageUp:
            case Qt.Key_PageDown:
                event.accepted = false
                break
            case Qt.Key_Home: currentIndex = 0; break
            case Qt.Key_End: currentIndex = count - 1; break
            case Qt.Key_Left:
                if (currentRow.group && !item.collapsed)
                    list.toggle(currentRow)
                else if (item.parentKey)
                    currentIndex = view.store.rows.position(item.parentKey)
                break
            case Qt.Key_Right:
                if (currentRow.group && item.collapsed)
                    list.toggle(currentRow)
                else if (currentRow.group && item.count)
                    currentIndex++
                break
            case Qt.Key_Return:
            case Qt.Key_Enter:
            case Qt.Key_Space:
                if (currentRow.group)
                    list.toggle(currentRow)
                else if (currentRow.media && !view.playbackProtection) {
                    if (!event.isAutoRepeat)
                        currentRow.requestPlay()
                } else
                    commands.menu(item, currentRow, null)
                break
            case Qt.Key_Delete: commands.remove(item); break
            case Qt.Key_F2: commands.edit(item); break
            default:
                event.accepted = ContextKeys.matches(event)
                if (event.accepted)
                    commands.menu(item, currentRow, null)
            }
        }
        readonly property string focusedGroup: currentRow?.group && currentRow.focused ? currentRow.entry.key : ""
        readonly property bool animate: Theme.motion && list.Window.window?.visible === true
        readonly property int transitionDuration: fold || opening ? Theme.foldDuration : Theme.standard
        // Reordering owns its complete batch, including mixed insertions/removals.
        readonly property bool animateChanges: animate && !drag.dragging && !motion.capturing
        addDisplaced: Transition {
            enabled: list.animateChanges
            NumberAnimation { property: "y"; duration: list.transitionDuration; easing.type: Easing.OutCubic }
        }
        removeDisplaced: Transition {
            enabled: list.animateChanges
            NumberAnimation { property: "y"; duration: list.transitionDuration; easing.type: Easing.OutCubic }
        }
        add: Transition {
            enabled: list.animateChanges
            NumberAnimation { property: "reveal"; from: 0; to: 1; duration: list.transitionDuration; easing.type: Easing.OutCubic }
            NumberAnimation { property: "fade"; from: 0; to: 1; duration: Theme.fast; easing.type: Easing.OutCubic }
        }
        remove: Transition {
            enabled: list.animateChanges
            NumberAnimation { property: "reveal"; to: 0; duration: list.transitionDuration; easing.type: Easing.OutCubic }
            NumberAnimation { property: "fade"; to: 0; duration: Theme.fast; easing.type: Easing.OutCubic }
        }
        delegate: TreeRow {
            id: row
            width: list.availableWidth
            indent: view.indent
            titles: view.titles
            editable: view.editable
            canPresent: view.store.canPresent && !drag.dragging
            projectionAspect: view.store.projectionAspect
            onFramingReset: view.store.resetFraming(index, entry.key)
            onFramingAdjusted: (w, h, factor, dx, dy) => view.store.adjustFraming(index, entry.key, w, h, factor, dx, dy)
            playbackProtection: view.playbackProtection
            resolving: view.store.resolving
            onDownloadRequested: {
                list.currentIndex = index
                view.store.requestDownload(entry.key)
            }
            onPlayRequested: {
                list.currentIndex = index
                view.playRequested(entry.key)
            }
            onVisualFocusChanged: if (visualFocus) list.keyboardNavigation = true
            focused: current && list.activeFocus && list.keyboardNavigation && !dragging
            focusedGroup: list.focusedGroup
            indicator: drag.indicator
            movingGroups: motion.movingGroups
            rearranging: motion.capturing
            fold: list.fold
            onFoldFinished: if (list.fold?.key === entry.key) list.fold = null
            onFilesRequested: commands.choose(entry.key, "")
            dragging: drag.dragging
            onActivate: {
                list.currentIndex = index
                row.forceActiveFocus(Qt.MouseFocusReason)
                if (group)
                    list.toggle(row)
                else if (!playbackProtection)
                    requestPlay()
            }
            onMenuRequested: (anchor, position) => {
                list.currentIndex = index
                commands.menu(entry, anchor, position)
            }
            onAddRequested: commands.add(entry)
        }
    }

    ColumnLayout {
        anchors.centerIn: parent
        anchors.horizontalCenterOffset: -ScrollPolicy.gutter / 2
        width: Math.min(440, list.availableWidth)
        spacing: 10
        visible: list.count === 0 && !drag.dragging && !view.store.loading && !view.store.importing
        Rectangle {
            Layout.alignment: Qt.AlignHCenter
            Layout.bottomMargin: 8
            implicitWidth: 76
            implicitHeight: 76
            radius: 22
            color: Theme.tint
            IconButton {
                anchors.centerIn: parent
                enabled: false
                Accessible.ignored: true
                glyph: "media-tree"
                size: 38
                width: 60
                height: 60
                ink: Theme.accent
            }
        }
        Label {
            Layout.alignment: Qt.AlignHCenter
            font: Typography.panelTitle
            text: view.store.ready ? qsTr("Organize your media") : qsTr("Could not load the tree")
            color: Theme.text
        }
        Label {
            visible: view.store.ready
            Layout.fillWidth: true
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            text: qsTr("Drop audio, videos or images here, or start with a section.")
            color: Theme.muted
        }
        Button {
            Layout.alignment: Qt.AlignHCenter
            Layout.topMargin: 10
            highlighted: true
            text: view.store.ready ? qsTr("Add files") : qsTr("Try again")
            onClicked: view.store.ready ? view.chooseFiles() : view.store.load()
        }
    }
    BusyIndicator {
        anchors.centerIn: parent
        running: !list.count && (view.store.loading || view.store.importing)
    }
    TreeLayoutMotion {
        id: motion
        viewport: list
        indicator: drag.indicator
        animated: list.animate && list.visible
        dragging: drag.dragging
        focusedGroup: list.focusedGroup
    }
    TreeDragLayer {
        id: drag
        anchors.fill: parent
        anchors.rightMargin: ScrollPolicy.gutter
        store: view.store
        titles: view.titles
        viewport: list
        playbackProtection: view.playbackProtection
        indent: view.indent
    }
    // Observe the press before the grip or an action button takes the grab.
    Item {
        anchors.fill: parent
        PointHandler {
            acceptedButtons: Qt.AllButtons
            onActiveChanged: if (active) list.keyboardNavigation = false
        }
    }
}
