pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

AppPage {
    id: page
    objectName: "receivePage"
    required property var receive
    readonly property bool receiving: receive.state === "receiving"
    readonly property bool introductory: !receiving && !receive.count && !receive.transferring
    readonly property bool wide: width >= 820
    readonly property bool docked: wide && !introductory
    readonly property bool compact: !wide && !introductory
    readonly property bool shown: visible && Window.visibility !== Window.Minimized
    maximumContentWidth: Theme.formMaxWidth
    trailingGutter: ScrollPolicy.gutter

    onShownChanged: receive.setVisible(shown)
    Component.onCompleted: receive.setVisible(shown)
    Component.onDestruction: receive?.setVisible(false)
    onVisibleChanged: {
        if (!visible) {
            itemMenu.close()
            receive.dismissRemoved()
        }
    }

    actions: [...(receive.count ? [addAll] : []), ...(receiving ? [stop] : [])]
    Action {
        id: addAll
        text: qsTr("Add all to…")
        icon.source: Theme.icon("add")
        enabled: page.receive.addable > 0
        onTriggered: page.receive.addAll()
    }
    Action {
        id: stop
        text: qsTr("Stop receiving")
        icon.source: Theme.icon("close")
        onTriggered: {
            // This button leaves with the session, so hand its focus to the one that starts another.
            const keyboard = (page.Window.activeFocusItem as AbstractButton)?.visualFocus
            page.receive.stop()
            connection.focusAction(keyboard ? Qt.TabFocusReason : Qt.MouseFocusReason)
        }
    }

    function remove(key: string) {
        receive.remove(key)
        // Keep a keyboard position after the last card leaves.
        if (!receive.count) connection.focusAction(Qt.OtherFocusReason)
    }
    function undo(reason: int) {
        grid.currentIndex = receive.rows.rowOf(receive.undo())
        grid.forceActiveFocus(reason)
        grid.keyboardNavigation = reason === Qt.TabFocusReason
    }

    ColumnLayout {
        id: notices
        anchors { left: parent.left; right: page.docked ? rail.left : parent.right; top: parent.top }
        anchors.leftMargin: page.viewportLeftInset
        anchors.rightMargin: page.viewportLeftInset
        anchors.topMargin: implicitHeight > 0 ? Theme.pageInset : 0
        spacing: 8
        InfoStrip {
            Layout.fillWidth: true
            objectName: "receiveNotice"
            visible: !!text
            text: {
                switch (page.receive.notice) {
                case "inactive": return qsTr("Receiving stopped after %n minutes without activity.", "", page.receive.inactivityMinutes)
                case "network": return qsTr("Receiving stopped because the network changed. Start again to show a new code.")
                case "offline": return qsTr("Connect this computer to a private network and try again.")
                case "failed": return qsTr("Could not receive files. Try again.")
                default: return ""
                }
            }
            onDismissed: page.receive.dismissNotice()
        }
        InfoStrip {
            Layout.fillWidth: true
            objectName: "rejectedFiles"
            readonly property var files: page.receive.rejected
            visible: files.length > 0
            text: files.length === 1 ? qsTr("Could not open “%1”.").arg(files[0])
                                     : qsTr("Could not open %n files.", "", files.length)
            onDismissed: page.receive.dismissRejected()
        }
        // The space is reserved while receiving, so arriving files do not move the list.
        ColumnLayout {
            Layout.fillWidth: true
            visible: page.receiving || page.receive.transferring
            spacing: 6
            Label {
                id: status
                objectName: "receiveStatus"
                Layout.fillWidth: true
                text: page.receive.uploading > 1 ? qsTr("Receiving %n files", "", page.receive.uploading)
                    : page.receive.uploading ? qsTr("Receiving %1").arg(page.receive.fileName)
                    : page.receive.transferring ? qsTr("Preparing %1").arg(page.receive.fileName)
                    : page.receive.count ? qsTr("Ready for more files") : qsTr("Waiting for files")
                textFormat: Text.PlainText
                elide: Text.ElideMiddle
                color: page.receive.transferring ? Theme.text : Theme.muted
                font: Typography.secondary
            }
            ProgressBar {
                Layout.fillWidth: true
                opacity: page.receive.transferring ? 1 : 0
                indeterminate: page.receive.transferring && !page.receive.uploading && page.visible
                value: page.receive.fraction
                Accessible.name: status.text
                Accessible.ignored: !page.receive.transferring
            }
        }
    }
    // One container for every layout, since moving the controls to another parent would drop their focus.
    // In a narrow page it covers the space reserved by the grid header and scrolls with it.
    ScrollPane {
        id: rail
        readonly property real scrolled: grid.contentY - grid.originY
        x: page.introductory ? 0 : page.docked ? page.width - page.viewportRightInset - width : page.viewportLeftInset
        y: page.docked ? Theme.pageInset : page.compact ? grid.y : notices.y + notices.height
        width: page.introductory ? page.width : page.docked ? 320 + ScrollPolicy.gutter : grid.width
        height: page.compact ? Math.max(0, Math.min(grid.height, contentHeight - scrolled)) : parent.height - y
        contentHeight: page.introductory ? Math.max(height, connection.height + 2 * Theme.pageInset)
                                         : connection.height + Theme.pageInset
        interactive: !page.compact
        ScrollBar.vertical.policy: page.compact ? ScrollBar.AlwaysOff : ScrollBar.AsNeeded
        ReceiveConnection {
            id: connection
            receive: page.receive
            introductory: page.introductory
            x: page.introductory ? (rail.width - width) / 2 : 0
            y: page.introductory ? (rail.contentHeight - height) / 2 : 0
            width: page.introductory ? Math.min(420, page.width - 2 * Theme.pageInset) : rail.availableWidth
            height: implicitHeight
        }
        Binding {
            target: rail
            property: "contentY"
            value: rail.scrolled
            when: page.compact
            restoreMode: Binding.RestoreNone
        }
        Connections {
            target: page
            function onCompactChanged() { if (!page.compact) rail.resetPosition() }
        }
        readonly property Item focused: visible ? Window.window?.activeFocusItem ?? null : null
        onFocusedChanged: {
            let ancestor = focused
            while (ancestor && ancestor !== connection) ancestor = ancestor.parent
            if (!ancestor) return
            const view = page.compact ? grid : rail
            const top = view.originY + focused.mapToItem(contentItem, 0, 0).y
            const bottom = top + focused.height + Theme.pageInset
            if (top < view.contentY) view.contentY = top
            else if (bottom > view.contentY + view.height) view.contentY = bottom - view.height
        }
    }
    MediaGrid {
        id: grid
        objectName: "receivedGrid"
        anchors { top: notices.bottom; bottom: parent.bottom; left: parent.left; right: page.docked ? rail.left : parent.right }
        anchors.leftMargin: page.viewportLeftInset
        anchors.rightMargin: page.docked ? Theme.pageInset : page.viewportRightInset
        anchors.topMargin: 8
        visible: !page.introductory
        bottomMargin: removed.visible ? removed.height + 2 * Theme.pageInset : Theme.pageInset
        model: page.receive.rows
        Accessible.name: qsTr("Received items")
        header: Item {
            width: grid.width - ScrollPolicy.gutter
            height: page.compact ? connection.implicitHeight + Theme.pageInset : 0
        }
        // For any card in the first row GridView returns to the top of the header, which here can fill the page.
        highlightFollowsCurrentItem: !page.compact
        onCurrentIndexChanged: if (page.compact && activeFocus) positionViewAtIndex(currentIndex, GridView.Contain)
        Keys.onDeletePressed: {
            const card = currentItem as ReceivedCard
            if (card) page.remove(card.itemKey)
        }
        delegate: ReceivedCard {
            id: card
            width: grid.cellWidth - grid.gap
            height: grid.cellHeight - grid.gap
            outlined: activeFocus && grid.keyboardNavigation
            menuOpen: itemMenu.visible && itemMenu.key === itemKey
            onVisualFocusChanged: if (visualFocus) grid.keyboardNavigation = true
            onOpened: {
                grid.currentIndex = index
                page.receive.open(itemKey)
            }
            onAddRequested: page.receive.add(itemKey)
            onOptions: position => {
                grid.currentIndex = index
                itemMenu.key = itemKey
                itemMenu.publication = publication
                itemMenu.popup(card, position.x, position.y)
            }
        }
    }
    // Fills the space where the first cards arrive, without moving anything when they do.
    Column {
        id: empty
        readonly property real start: grid.y + (page.compact ? rail.height : 0)
        readonly property real space: page.height - start
        x: grid.x + (grid.width - ScrollPolicy.gutter - width) / 2
        y: start + (space - height) / 2
        width: Math.min(280, grid.width)
        visible: page.receiving && !page.receive.count && space >= height + 2 * Theme.pageInset
        spacing: 12
        IconButton {
            anchors.horizontalCenter: parent.horizontalCenter
            enabled: false
            Accessible.ignored: true
            background: null
            glyph: "image"
            size: 40
            ink: Theme.muted
            implicitWidth: 48
            implicitHeight: 48
        }
        Label {
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            text: qsTr("Received files will appear here")
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: Theme.muted
            font: Typography.secondary
        }
    }
    AppMenu {
        id: itemMenu
        objectName: "receivedMenu"
        property string key
        property bool publication
        MenuItem {
            text: itemMenu.publication ? qsTranslate("ReceivedCard", "Choose media…") : qsTranslate("CompositionsPage", "Project")
            onTriggered: page.receive.open(itemMenu.key)
        }
        MenuItem {
            visible: !itemMenu.publication
            height: visible ? implicitHeight : 0
            text: qsTranslate("TreeCommands", "Add to…")
            onTriggered: page.receive.add(itemMenu.key)
        }
        MenuSeparator {}
        MenuItem {
            text: qsTr("Remove from list")
            onTriggered: page.remove(itemMenu.key)
        }
    }
    InfoStrip {
        id: removed
        objectName: "removedItem"
        anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: Theme.pageInset }
        width: Math.min(implicitWidth, page.width - 2 * Theme.pageInset)
        visible: !!page.receive.removedTitle
        text: visible ? qsTr("“%1” removed").arg(page.receive.removedTitle) : ""
        actionText: qsTranslate("ScenesPage", "Undo")
        onTriggered: reason => page.undo(reason)
        onDismissed: {
            page.receive.dismissRemoved()
            grid.forceActiveFocus(Qt.OtherFocusReason)
        }
    }
    Shortcut {
        sequences: [StandardKey.Undo]
        enabled: page.visible && removed.visible && !(page.Window.window as InteractionWindow)?.popupBlocking
        onActivated: page.undo(Qt.TabFocusReason)
    }
}
