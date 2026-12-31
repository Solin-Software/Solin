pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"
import "../design/ContextKeys.js" as ContextKeys

// The native browser is a child window. Keep projection controls above it and outside page JS.
Item {
    id: actions
    required property var owner
    readonly property var view: owner.web
    readonly property var service: owner.browser.media
    readonly property bool available: owner.visible && !owner.cropping && !!view?.available && !view.loading && !view.pinned
    property var hoverTarget: null
    property var menuTarget: null
    readonly property bool menuRequested: !!menuTarget
    readonly property bool locked: service.projectionLocked
    onLockedChanged: if (locked) pending = null
    property var pending: null
    property int requestId: 0
    signal saveRequested(var item, bool add)

    function label(kind: string): string {
        return kind === "video" ? qsTr("Project video") : qsTr("Project image")
    }
    function reset() {
        service?.cancelDirect()
        dismiss.stop()
        pending = null
        hoverTarget = null
        menu.close()
        menuTarget = null
    }
    onViewChanged: reset()
    readonly property bool interactive: owner.interactive
    onInteractiveChanged: if (!interactive && !menuRequested) hoverTarget = null
    onAvailableChanged: if (!available) reset()

    function receive(message: string) {
        if (!available || menuRequested) return
        if (message === "solin.media.leave") {
            // Moving from the document into the native buttons also leaves the web view.
            dismiss.restart()
            return
        }
        const hit = owner.browser.mediaTargets(message)
        if (!hit.items) {
            hoverTarget = null
            return
        }
        dismiss.stop()
        if (hit.menu)
            showMenu(hit)
        else {
            // Resolve the hit once. A layout change must not scale an old document
            // position before the browser reports the new element bounds.
            hoverTarget = {items: hit.items, x: Math.round(hit.x * width), y: Math.round(hit.y * height)}
        }
    }
    function showMenu(hit: var) {
        if (!hit || service.busy) return
        hoverTarget = null
        menuTarget = hit
    }
    readonly property bool menuReady: menuRequested && owner.overlayReady && menu.count === menu.commands.length
    onMenuReadyChanged: {
        if (menuReady && !menu.visible)
            menu.popup(actions, menuTarget.x * width, menuTarget.y * height)
    }

    function project(item: var) {
        if (!available || locked || service.busy || pending) return
        // Recheck src after the click, especially for players that recycle video elements.
        pending = item
        requestId = view.runJavaScript("window[Symbol.for('solin.document')]?.check('" + item.kind + "')")
        if (!requestId) pending = null
    }
    Connections {
        target: actions.view
        function onNavigationStarted() { actions.reset() }
        function onJavaScriptFinished(id, result, error) {
            if (!actions.pending || id !== actions.requestId) return
            const item = actions.pending
            actions.pending = null
            if (actions.available && !error && result === item.url)
                actions.service.projectDirect(item.url, item.title, item.kind)
            else
                actions.hoverTarget = null
        }
    }
    Timer {
        id: dismiss
        interval: 120
        onTriggered: if (!inside.hovered && !picture.visualFocus && !movie.visualFocus) actions.hoverTarget = null
    }

    // Keep hover and the context menu available when only projection is blocked.
    component ProjectButton: Item {
        id: cell
        required property string kind
        readonly property var item: actions.hoverTarget?.items.find(entry => entry.kind === kind)
        readonly property bool visualFocus: button.visualFocus
        implicitWidth: button.implicitWidth
        implicitHeight: button.implicitHeight
        visible: !!item
        IconButton {
            id: button
            objectName: "project_" + cell.kind
            text: actions.label(cell.kind)
            glyph: cell.kind
            size: 20
            enabled: !actions.locked && !actions.service.busy && !actions.pending
            unavailableReason: actions.owner.projectionHint
            ToolTip.visible: false
            property var pressedItem
            onPressed: pressedItem = cell.item
            onClicked: if (!context.held && cell.item && pressedItem?.url === cell.item.url) actions.project(cell.item)
            Keys.onPressed: event => {
                if (ContextKeys.matches(event)) {
                    event.accepted = true
                    context.requested(Qt.point(width / 2, height))
                }
            }
        }
        HoverHandler { id: hover }
        // The overlay's native window is only as large as the buttons.
        ToolTip {
            popupType: Popup.Window
            visible: cell.visible && (hover.hovered || button.visualFocus)
            delay: actions.locked ? 0 : 600
            text: button.unavailableReason || button.text
        }
        ContextHandler {
            id: context
            onRequested: position => {
                if (!cell.item) return
                const p = cell.mapToItem(panel.contentItem, position)
                actions.showMenu({items: [cell.item],
                    x: (bar.x + p.x) / actions.width, y: (bar.y + p.y) / actions.height})
            }
        }
    }

    WindowContainer {
        id: bar
        z: 1
        visible: actions.interactive && actions.available && !!actions.hoverTarget && !!actions.view.nativeHostVisible
        activeFocusOnTab: visible
        x: Math.max(0, Math.min(actions.width - width, (actions.hoverTarget?.x ?? 0) - width - 8))
        y: Math.max(0, Math.min(actions.height - height, (actions.hoverTarget?.y ?? 0) + 8))
        // The native host needs its final bounds before its first frame can lay out children.
        width: (picture.item ? picture.implicitWidth : 0) + (movie.item ? movie.implicitWidth : 0)
        height: Math.max(picture.implicitHeight, movie.implicitHeight)
        window: Window {
            id: panel
            objectName: "browserMediaBar"
            onVisibleChanged: if (visible) raise()
            onActiveFocusItemChanged: if (!activeFocusItem) dismiss.restart()
            color: Theme.card
            flags: Qt.FramelessWindowHint
            HoverHandler {
                id: inside
                onHoveredChanged: if (!hovered) dismiss.restart()
            }
            ProjectButton { id: picture; kind: "image" }
            ProjectButton { id: movie; kind: "video"; x: picture.item ? picture.width : 0 }
        }
    }

    AppMenu {
        id: menu
        objectName: "browserMediaMenu"
        onClosed: actions.menuTarget = null
        readonly property var commands: {
            const rows = []
            for (const item of actions.menuTarget?.items ?? []) {
                if (rows.length) rows.push({command: "separator"})
                rows.push({command: "project", item, text: actions.label(item.kind)},
                          {command: "save", item, text: qsTranslate("BrowserMediaDialog", "Save as…")},
                          {command: "add", item, text: qsTranslate("BrowserMediaDialog", "Save and choose destination…")})
            }
            return rows
        }
        AppMenu.Items {
            target: menu
            model: menu.commands
            delegate: DelegateChooser {
                role: "command"
                DelegateChoice { roleValue: "separator"; MenuSeparator {} }
                DelegateChoice {
                    MenuItem {
                        required property var modelData
                        objectName: modelData.command + "_" + modelData.item.kind
                        text: modelData.text
                        enabled: modelData.command !== "project" || !actions.locked
                        Accessible.description: enabled ? "" : actions.owner.projectionHint
                        icon.source: modelData.command === "project" ? Theme.icon("cast") : ""
                        onTriggered: {
                            if (!actions.available) return
                            if (modelData.command === "project") actions.project(modelData.item)
                            else actions.saveRequested(modelData.item, modelData.command === "add")
                        }
                    }
                }
            }
        }
    }
}
