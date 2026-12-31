pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

AppPage {
    id: page
    required property var browser
    required property var preferences
    required property string language
    required property bool occluded
    readonly property alias mediaActions: actions
    readonly property string projectionHint: browser.media.projectionLocked
        ? qsTr("Pause playback to change media.") : ""
    property real ratio: 0
    property bool cropping: false
    property int serial: 0
    property int selected: -1
    readonly property int tabCount: tabModel.count
    property Loader host
    readonly property var web: host?.item ?? null
    readonly property bool available: !!web?.available
    readonly property bool interactive: visible && !occluded && !cropping && !browser.media.active
    readonly property bool capturing: !!web?.pinned
    readonly property bool frozen: cropping && web?.overlayState === "snapshot"
    overlayReady: !web?.nativeHostVisible
    pageShortcuts: [...navigation.sequences, newTabKey.sequence, closeTabKey.sequence,
                    nextTabKey.sequence, previousTabKey.sequence]
    canGoBack: cropping
    onBackRequested: cancelCrop(false)
    onVisibleChanged: if (!visible && cropping) cancelCrop(false)

    ListModel { id: tabModel }
    Component.onCompleted: {
        openTab(browser.wol(language))
        append(browser.jw(language), "JW.ORG", false)
    }
    function append(address: string, name: string, opened: bool) {
        tabModel.append({tabKey: String(++serial), initialUrl: address, caption: name, opened})
    }
    function newTab() {
        openTab("https://www.google.com/")
    }
    function openTab(address: string) {
        if (address && !cropping) {
            append(address, qsTr("New tab"), true)
            selectTab(tabModel.count - 1)
        }
    }
    function selectTab(index: int) {
        if (cropping || index < 0 || index >= tabModel.count)
            return
        tabModel.setProperty(index, "opened", true)
        selected = index
    }
    function renameTab(key: string, caption: string) {
        for (let i = 0; i < tabModel.count; ++i) {
            if (tabModel.get(i).tabKey === key) {
                tabModel.setProperty(i, "caption", caption)
                return
            }
        }
    }
    function closeTab(index: int) {
        if (cropping || index < 0 || index >= tabModel.count)
            return
        if (tabModel.get(index).tabKey === browser.pinned)
            browser.stop()
        const next = index < selected ? selected - 1 : Math.min(selected, tabModel.count - 2)
        tabModel.remove(index)
        if (!tabModel.count)
            openTab(browser.wol(language))
        else
            selectTab(next)
    }
    function moveTab(from: int, to: int) {
        tabModel.move(from, to, 1)
        selected = to
    }
    function navigate(address: string) {
        const target = browser.resolve(address)
        if (target && web) {
            web.url = target
            web.forceActiveFocus(Qt.OtherFocusReason)
        } else if (web) {
            web.warning = qsTr("Enter a valid address.")
        }
    }
    function cancelCrop(failed: bool) {
        cropping = false
        browser.pauseForCrop(false)
        if (failed && web)
            web.warning = qsTr("Could not capture this page.")
    }
    function startCrop() {
        browser.pauseForCrop(true)
        cropping = true
    }
    function cast() {
        if (available && interactive)
            browser.cast(web.tabKey, web, web.caption || title)
    }

    Command {
        id: spotlight
        key: "browser.spotlight"
        enabled: page.interactive && page.available && !page.web.loading
            && !(page.Window.window as InteractionWindow)?.popupBlocking
        onEnabledChanged: if (!spotlight.enabled) controlInterval.stop()
        onTriggered: {
            controlInterval.stop()
            page.web.spotlight = !page.web.spotlight
        }
    }
    Timer {
        id: controlInterval
        interval: Application.styleHints.mouseDoubleClickInterval
    }
    Binding {
        target: page.browser.controlTap
        property: "window"
        value: page.Window.window
        when: spotlight.enabled
    }
    Connections {
        target: page.browser.controlTap
        function onTapped() { page.controlTapped() }
        function onCancelled() { page.cancelControlTap() }
    }
    onWebChanged: cancelControlTap()
    function cancelControlTap() {
        controlInterval.stop()
    }
    function controlTapped() {
        if (!spotlight.enabled)
            return
        if (web.spotlight || controlInterval.running)
            spotlight.trigger()
        else
            controlInterval.start()
    }

    Connections {
        target: page.browser
        function onCaptureFailed() {
            if (page.web)
                page.web.warning = qsTr("Could not capture this page.")
        }
    }
    titleContent: BrowserTabs {
        enabled: !page.cropping
        tabs: tabModel
        selected: page.selected
        pinned: page.browser.pinned
        onSelect: index => page.selectTab(index)
        onMove: (from, to) => page.moveTab(from, to)
        onClose: index => page.closeTab(index)
        onCreate: page.newTab()
    }
    headerControls: [
        IconButton {
            text: qsTr("Lock aspect ratio")
            glyph: "viewport"
            checkable: true
            enabled: !page.cropping
            onToggled: page.ratio = checked ? page.browser.aspectRatio() : 0
        },
        IconButton {
            text: page.web?.spotlight ? qsTr("Exit spotlight (Ctrl)") : qsTr("Highlight pointer")
            ToolTip.text: page.web?.spotlight ? text : qsTr("Highlight pointer. Press Ctrl twice for the spotlight.")
            Accessible.description: ToolTip.text
            glyph: "spotlight"
            checked: !!page.web?.highlight || !!page.web?.spotlight
            enabled: page.available && !page.cropping
            onClicked: {
                if (page.web.spotlight)
                    spotlight.trigger()
                else
                    page.web.highlight = !page.web.highlight
            }
        },
        IconButton {
            text: qsTr("Crop page")
            glyph: "crop"
            unavailableReason: page.projectionHint
            enabled: page.available && !!page.web?.capabilities.capture && !page.cropping
            onClicked: if (!unavailable) page.startCrop()
        },
        Button {
            text: page.capturing ? qsTr("Stop casting") : qsTr("Cast")
            icon.source: Theme.icon("cast")
            highlighted: true
            enabled: page.available && !!page.web?.capabilities.capture && !page.cropping
                     && (page.capturing || !page.browser.media.projectionLocked)
            Accessible.description: page.capturing ? "" : page.projectionHint
            onClicked: page.cast()
        }
    ]
    subheader: BrowserNavigation {
        id: navigation
        Layout.fillWidth: true
        Layout.topMargin: 6
        Layout.bottomMargin: 6
        owner: page
        enabled: !page.cropping
    }
    Item {
        id: viewport
        anchors.centerIn: parent
        width: page.ratio ? Math.min(parent.width, Math.floor(parent.height * page.ratio)) : parent.width
        height: page.ratio ? Math.min(parent.height, Math.floor(parent.width / page.ratio)) : parent.height

        Repeater {
            model: tabModel
            Loader {
                id: slot
                required property int index
                required property string tabKey
                required property string initialUrl
                required property bool opened
                active: opened
                anchors.fill: parent
                visible: page.selected === index
                Binding {
                    target: page
                    property: "host"
                    value: slot
                    when: page.selected === slot.index
                    restoreMode: Binding.RestoreNone
                }
                Component.onCompleted: setSource("BrowserSurface.qml", {
                    owner: page, tabKey, initialUrl
                })
            }
        }
        BrowserMediaActions {
            id: actions
            anchors.fill: parent
            owner: page
            onSaveRequested: (item, add) => downloads.saveFromMenu(item, add)
        }
        Rectangle {
            anchors.fill: parent
            visible: !page.available || page.web?.overlayState === "placeholder"
            color: Theme.canvas
            ColumnLayout {
                anchors.centerIn: parent
                spacing: 12
                Image {
                    Layout.alignment: Qt.AlignHCenter
                    source: "waiting.svg"
                    sourceSize: Qt.size(144, 100)
                }
                Label {
                    Layout.alignment: Qt.AlignHCenter
                    color: Theme.muted
                    text: page.web?.initializationState === "error" || page.host?.status === Loader.Error
                          ? qsTr("Browser unavailable") : qsTr("Opening page…")
                }
            }
        }
        Loader {
            active: page.frozen
            anchors.fill: parent
            sourceComponent: PageCrop {
                readonly property var snapshot: page.web.snapshotImage()
                sourceSize: page.browser.imageSize(snapshot)
                onCancelled: page.cancelCrop(false)
                onChosen: selection => {
                    page.browser.crop(snapshot, selection, page.web.caption || page.title)
                    page.cropping = false
                }
            }
        }
    }

    BrowserMediaDialog {
        id: downloads
        service: page.browser.media
        projectionHint: page.projectionHint
        overlayReady: page.overlayReady
    }
    Shortcut { sequence: "Escape"; enabled: page.visible && page.cropping && !page.occluded; onActivated: page.cancelCrop(false) }
    Shortcut { id: newTabKey; sequence: "Ctrl+T"; enabled: page.interactive; onActivated: page.newTab() }
    Shortcut { id: closeTabKey; sequence: "Ctrl+W"; enabled: page.interactive; onActivated: page.closeTab(page.selected) }
    Shortcut { id: nextTabKey; sequence: "Ctrl+Tab"; enabled: page.interactive; onActivated: page.selectTab((page.selected + 1) % page.tabCount) }
    Shortcut { id: previousTabKey; sequence: "Ctrl+Shift+Tab"; enabled: page.interactive; onActivated: page.selectTab((page.selected + page.tabCount - 1) % page.tabCount) }
}
