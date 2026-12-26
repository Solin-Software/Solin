pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Templates as T
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

T.Control {
    id: row
    focusPolicy: Qt.NoFocus
    required property var entry
    required property var titles
    readonly property string displayTitle: titles[entry.key] ?? entry.title ?? ""
    required property var transferInfo
    required property var framing
    required property real projectionAspect
    property bool canPresent: editable
    signal framingReset()
    signal framingAdjusted(int imageWidth, int imageHeight, real factor, real dx, real dy)
    required property int index
    required property int indent
    required property bool dragging
    required property bool editable
    required property bool playbackProtection
    readonly property bool group: entry.kind === "section" || entry.kind === "subsection"
    property bool preview: false
    property bool rearranging: false
    required property bool resolving
    property TreeDropIndicator indicator
    property var movingGroups: null
    property int baseDepth: 0
    readonly property bool gap: entry.gap
    readonly property bool media: entry.kind === "media"
    readonly property bool marker: entry.kind === "marker"
    readonly property int level: entry.depth + baseDepth
    readonly property int inset: level * indent
    readonly property int trailingIndent: 10
    readonly property int closingLevels: Math.max(0, entry.depth - entry.nextDepth)
    readonly property int closingInset: 4 + closingLevels * 5
    // Subsections always reserve one level, including inside a dragged branch.
    // A height change here would recycle the exiting rows before their fade.
    readonly property int bottomSpacing: 5 * (entry.kind === "subsection" ? 1 : closingLevels + (entry.nestedEnds ?? 0))
    property string focusedGroup: ""
    readonly property color tone: Theme.highContrast || !entry.tone ? Theme.accent : entry.tone
    readonly property color titleInk: Theme.highContrast ? Theme.text
            : !entry.tone ? Theme.accent : Qt.tint(tone, Theme.dark ? "#26ffffff" : "#78000000")
    property var fold: null
    property real reveal: 1
    property real fade: 1
    readonly property bool closing: group && !gap && entry.collapsed && openness > 0 && fold?.key === entry.key
    readonly property bool folding: reveal < 1 && !!fold && entry.bands.some(band => band.key === fold.key)
    readonly property real contentOpacity: folding ? fade : 1
    opacity: (folding ? 1 : reveal) * arrival
    property real arrival: 1
    // The painted foreground follows the same easing as TreeGroupMotion.
    // Keep the coordinates used by ListView.itemAt() at the destination.
    property real offsetY: 0
    property real levelOffset: 0
    readonly property real paintedLevel: level + levelOffset
    readonly property real paintedInset: paintedLevel * indent
    readonly property real paintedTrailing: paintedLevel * trailingIndent
    z: offsetY > 0 ? ListView.view.count - index : offsetY < 0 ? index + 1 : 0
    function slideFrom(previous: point) {
        slide.stop()
        const distance = previous.y - y
        const nearby = Math.abs(distance) < ListView.view.height
        offsetY = nearby ? distance : 0
        levelOffset = nearby ? previous.x - level : 0
        if (offsetY || levelOffset)
            slide.start()
    }

    function resetMotion() {
        enter.stop()
        arrival = 1
        slide.stop()
        offsetY = 0
        levelOffset = 0
    }

    function gripContains(origin: Item, x: real, y: real): bool {
        return visible && !gap && index >= 0 && handle.contains(handle.mapFromItem(origin, x, y))
    }

    function collectBands(bounds: var) {
        for (let i = 0; i < ancestors.count; ++i) {
            const band = ancestors.itemAt(i) as TreeBand
            if (band)
                band.collect(bounds, entry.bands[i].key, y)
        }
        if (group && !gap)
            groupBand.collect(bounds, entry.key, y)
    }
    NumberAnimation {
        id: slide
        target: row
        properties: "offsetY,levelOffset"
        to: 0
        duration: Theme.standard
        easing.type: Easing.OutCubic
    }
    function arrive() {
        resetMotion()
        enter.start()
    }
    NumberAnimation {
        id: enter
        target: row
        property: "arrival"
        from: 0
        to: 1
        duration: Theme.fast
        easing.type: Easing.OutCubic
    }
    readonly property string occurrence: entry.key ?? ""
    onOccurrenceChanged: resetMotion()

    // Interrupted exits can leave a pooled delegate at partial opacity.
    ListView.onPooled: {
        resetMotion()
        visible = false
    }
    ListView.onReused: {
        reveal = 1
        fade = 1
        visible = true
    }
    // ListView can keep cached delegates visible outside the clipped viewport.
    readonly property bool thumbnailInView: {
        const list = ListView.view
        if (!list || !visible || index < 0 || !media || gap)
            return false
        const top = y + offsetY - list.contentY
        return top < list.height && top + boxHeight > 0
    }
    readonly property bool current: ListView.isCurrentItem
    property bool focused: false
    readonly property bool timedMedia: media && !gap && (entry.mediaType === "audio" || entry.mediaType === "video")
    readonly property string durationText: timedMedia ? Duration.mediaTime(entry.duration) : ""
    readonly property string formatLabel: entry.unsupported ? qsTr("Unsupported item") : (entry.format ?? "")
    readonly property string mediaDetails: [formatLabel, durationText].filter(Boolean).join(" · ")
    readonly property bool missing: media && !gap && !!entry.missing
    readonly property bool playable: media && !gap && canPresent && !entry.unsupported && !missing && !entry.pending
    // Only the current row participates in the action tab sequence.
    readonly property IconButton playButton: media ? primary.button : null
    readonly property IconButton downloadButton: transfer.button
    Keys.onPressed: event => {
        const image = artwork.item as ImageThumbnail
        if (row.activeFocus && image?.handleKey(event))
            event.accepted = true
    }
    KeyNavigation.right: downloadButton ?? playButton
    KeyNavigation.tab: activeFocus ? downloadButton ?? playButton : null

    component ActionSlot: Loader {
        readonly property IconButton button: (item as IconButton)?.enabled ? item as IconButton : null
        visible: item !== null
        // A Loader is a focus scope. Return focus only when its own action leaves.
        onItemChanged: if (activeFocus && row.current) row.forceActiveFocus(Qt.TabFocusReason)
    }

    component RowAction: IconButton {
        focusPolicy: Qt.NoFocus
        Keys.onPressed: event => {
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                event.accepted = true
                if (!event.isAutoRepeat)
                    click()
            }
        }
    }

    signal downloadRequested()
    signal playRequested()
    function requestPlay() {
        if (playable)
            playRequested()
    }
    signal activate()
    signal menuRequested(Item anchor, point position)
    signal addRequested()
    signal filesRequested()
    signal foldFinished()

    Component {
        id: addAction
        IconButton {
            glyph: "add"
            focusPolicy: Qt.NoFocus
            text: row.entry.kind === "section" ? qsTr("New subsection") : qsTr("New marker")
            enabled: row.editable || row.preview
            ink: Theme.muted
            onClicked: row.addRequested()
        }
    }

    Component {
        id: downloadAction
        RowAction {
            enabled: row.editable
            glyph: "cloud-download"
            ink: row.transferInfo.state === "error" ? Theme.accent : Theme.muted
            text: row.transferInfo.state === "error" ? qsTr("Retry download of %1").arg(row.entry.title)
                                                    : qsTr("Download %1").arg(row.entry.title)
            KeyNavigation.left: enabled ? row : null
            KeyNavigation.backtab: enabled ? row : null
            KeyNavigation.right: enabled ? row.playButton : null
            KeyNavigation.tab: activeFocus ? row.playButton : null
            onClicked: row.downloadRequested()
        }
    }

    Component {
        id: transferProgress
        TransferProgress {
            queued: row.transferInfo.state === "queued"
            progress: row.transferInfo.progress ?? 0
            title: row.entry.title
        }
    }

    Component {
        id: playAction
        RowAction {
            id: play
            enabled: row.playable
            KeyNavigation.left: enabled ? row.downloadButton ?? row : null
            KeyNavigation.backtab: enabled ? row.downloadButton ?? row : null
            glyph: "play"
            text: qsTr("Play %1").arg(row.entry.title)
            ink: enabled ? Theme.accent : Theme.muted
            background: HoverSurface {
                radius: width / 2
                baseColor: play.enabled ? Theme.tint : Theme.inputDisabled
                hovered: play.enabled && play.hovered
                highlighted: play.down
                highlightColor: Qt.tint(Theme.tint, Qt.alpha(Theme.accent, 0.22))
            }
            onClicked: row.requestPlay()
        }
    }

    // Closing space belongs to the enclosing surfaces, never to the media tile.
    readonly property int mediaCardHeight: 72
    readonly property int mediaSpacing: 8
    readonly property int mediaHeight: mediaCardHeight + mediaSpacing
    readonly property int boxHeight: marker ? 42 : media ? mediaHeight : entry.kind === "section" ? 58 : 52
    // Animate only explicit toggles. Insertion replaces an empty slot atomically
    // so ListView can measure the new row at its final position.
    property real openness: entry.collapsed ? 0 : 1
    readonly property real slotHeight: entry.empty || (group && entry.collapsed && !entry.count)
                                      ? mediaHeight * openness : 0
    Behavior on openness {
        enabled: row.group && !row.preview && !row.dragging && !row.rearranging && !row.gap && row.current
                 && row.Window.window?.visible === true && Theme.motion
        NumberAnimation {
            duration: Theme.foldDuration
            easing.type: Easing.OutCubic
            onRunningChanged: if (!running) row.foldFinished()
        }
    }
    height: boxHeight + slotHeight + bottomSpacing
    Accessible.role: Accessible.TreeItem
    Accessible.name: displayTitle
    Accessible.description: media && !gap ? [mediaDetails, status.text].filter(Boolean).join(", ") : ""
    enabled: index >= 0
    Accessible.ignored: gap || preview || index < 0
    Accessible.focusable: !gap && !preview
    Accessible.expandable: group
    Accessible.expanded: group && !entry.collapsed
    Accessible.focused: activeFocus && !gap && !preview
    Accessible.onPressAction: activate()

    // Keep layout and hit testing at the final size. Reveal only the part of
    // each slice above the moving boundary, without scaling text or images.
    Item {
        id: body
        width: row.width
        height: row.folding ? Math.max(0, Math.min(row.height, row.fold.top + row.fold.extent * row.reveal - row.y))
                            : row.height
        clip: row.folding && height < row.height
        visible: height > 0

        // Keep the backdrop below every action even when an indicator slice
        // returns from the viewport overlay at the end of a grab.
        Item {
            id: backdrop
            anchors.fill: parent
            Repeater {
                id: ancestors
                model: row.entry.bands
                TreeBand {
                    required property int index
                    required property var modelData
                    level: index + row.baseDepth
                    visible: !row.movingGroups?.has(modelData.key)
                    opacity: row.folding && index > row.fold.level ? row.contentOpacity : 1
                    x: level * row.indent
                    width: row.width - x - level * row.trailingIndent
                    height: row.height - (last ? 4 + (index - row.entry.nextDepth) * 5 : 0)
                    first: false
                    last: !row.closing && (!row.gap || row.entry.last) && row.entry.nextDepth <= index
                    placeholder: false
                    outlined: row.focusedGroup === modelData.key
                    tone: Theme.highContrast ? Theme.accent : modelData.tone || Theme.accent
                }
            }
            TreeBand {
                id: groupBand
                parent: row.gap ? row.indicator : backdrop
                visible: row.gap ? row.visible && row.index >= 0 : row.group && !row.movingGroups?.has(row.entry.key)
                level: row.level
                opacity: row.contentOpacity
                readonly property real paintedLevel: level + (row.gap ? row.indicator.levelOffset : 0)
                readonly property real topInset: first ? 4 - Math.min(1, paintedLevel) : 0
                x: paintedLevel * row.indent
                width: row.width - x - paintedLevel * row.trailingIndent
                y: topInset + (row.gap ? row.y : 0)
                height: row.height - topInset - (last ? (row.gap ? row.closingInset : 4 + row.bottomSpacing) : 0)
                first: !row.gap || row.entry.first
                last: row.gap ? row.entry.last : !row.closing && row.entry.nextDepth <= row.entry.depth
                tone: row.gap ? Theme.accent : row.tone
                outlined: row.focused && row.group
                placeholder: row.gap
            }
        }
        Loader {
            active: row.group && !row.gap && row.slotHeight > 0
            x: row.paintedInset + row.indent
            y: row.boxHeight + row.offsetY
            width: row.width - x - row.paintedTrailing - row.trailingIndent
            height: Math.max(0, row.slotHeight - row.mediaSpacing)
            opacity: row.contentOpacity * row.slotHeight / row.mediaHeight
            sourceComponent: ToolButton {
                id: slot
                enabled: row.editable
                focusPolicy: Qt.NoFocus
                text: qsTr("Add files")
                Accessible.name: text
                onClicked: row.filesRequested()
                contentItem: Label {
                    text: "+  " + slot.text
                    font: Typography.secondary
                    color: slot.hovered ? Theme.accent : Theme.muted
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
                background: HoverSurface {
                    baseColor: Qt.tint(Theme.card, Qt.alpha(Theme.text, 0.025))
                    hovered: slot.hovered && !row.dragging
                    border.color: Theme.inputBorder
                    radius: Theme.radius
                }
            }
        }
        HoverSurface {
            id: surface
            opacity: row.contentOpacity
            visible: !row.gap
            x: row.paintedInset
            y: topInset + row.offsetY
            width: row.width - x - row.paintedTrailing
            readonly property int topInset: row.group ? groupBand.topInset : row.media ? row.mediaSpacing / 2 : 3
            height: row.media ? row.mediaCardHeight : row.boxHeight - topInset - 4
            radius: row.group ? groupBand.rounding : Theme.radius
            bottomLeftRadius: row.group && !groupBand.last ? 0 : radius
            bottomRightRadius: bottomLeftRadius
            baseColor: row.media ? Theme.card : "transparent"
            hovered: pointer.hovered && !row.dragging
            highlighted: row.focused && !row.group && !primary.activeFocus && !transfer.activeFocus
            border.color: highlighted ? Theme.accent : row.media ? Theme.inputBorder : "transparent"
            border.width: highlighted ? 2 : 1
            // The actions sit above the card hit area and own their hover and clicks.
            Item {
                anchors.fill: parent
                HoverHandler { id: pointer }
                TapHandler {
                    id: activateTap
                    enabled: row.media ? row.canPresent : row.editable
                    onTapped: if (!gestures.held) row.activate()
                }
            }
            ContextHandler {
                id: gestures
                primaryPressed: activateTap.pressed
                enabled: row.editable && !row.preview
                excluded: [handle, transfer, primary, more, (artwork.item as ImageThumbnail)?.canPan ? artwork : null]
                onRequested: position => row.menuRequested(surface, position)
            }
            RowLayout {
                anchors.fill: parent
                anchors.rightMargin: 8
                spacing: 8
                IconButton {
                    id: handle
                    Layout.leftMargin: row.entry.kind === "section" ? 16 : 0
                    Layout.preferredWidth: row.entry.kind === "section" ? 26 : 32
                    Layout.fillHeight: true
                    glyph: "grip"
                    ink: hovered ? Theme.accent : Theme.muted
                    background: null
                    text: qsTr("Drag to move")
                    focusPolicy: Qt.NoFocus
                    Accessible.ignored: true
                    HoverHandler { cursorShape: Qt.OpenHandCursor }
                }

                Rectangle {
                    visible: row.marker
                    Layout.preferredWidth: 28
                    Layout.preferredHeight: 1
                    Layout.alignment: Qt.AlignVCenter
                    color: Theme.highContrast ? Theme.text : Qt.alpha(Theme.muted, 0.65)
                }
                Loader {
                    id: artwork
                    // Keep the media delegate stable during a drag. thumbnailInView releases its source.
                    active: row.media && !row.entry.unsupported
                    visible: active
                    Layout.preferredWidth: 96
                    Layout.preferredHeight: 54
                    sourceComponent: row.entry.mediaType === "image" ? still : timed
                    Component {
                        id: still
                        ImageThumbnail {
                            source: visible && row.thumbnailInView ? row.entry.thumbnail : ""
                            missing: row.missing
                            editable: row.playable
                            framing: row.framing
                            aspect: row.projectionAspect
                            onResetRequested: row.framingReset()
                            onAdjusted: (w, h, factor, dx, dy) => row.framingAdjusted(w, h, factor, dx, dy)
                        }
                    }
                    Component {
                        id: timed
                        Item {
                            MediaThumbnail {
                                anchors.fill: parent
                                source: visible && row.thumbnailInView ? row.entry.thumbnail : ""
                                mediaType: row.entry.mediaType ?? ""
                                missing: row.missing
                            }
                            Label {
                                anchors.right: parent.right
                                anchors.bottom: parent.bottom
                                anchors.margins: 3
                                visible: text.length > 0
                                text: row.durationText
                                font: Typography.timestamp
                                color: "white"
                                padding: 0
                                leftPadding: 3
                                rightPadding: 3
                                Accessible.ignored: true
                                background: Rectangle {
                                    radius: 3
                                    color: Theme.highContrast ? "black" : "#cc000000"
                                    border.width: Theme.highContrast ? 1 : 0
                                    border.color: "white"
                                }
                            }
                        }
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.leftMargin: row.media ? 4 : 0
                    spacing: 1
                    Label {
                        Layout.fillWidth: true
                        text: row.displayTitle
                        textFormat: Text.PlainText
                        font: row.entry.kind === "section" ? Typography.leadStrong : row.group ? Typography.rowStrong
                              : row.marker ? Typography.secondaryStrong : Typography.bodyStrong
                        color: row.entry.kind === "section" ? row.titleInk
                              : row.marker || (row.missing && !Theme.highContrast) ? Theme.muted : Theme.text
                        elide: Text.ElideRight
                        ToolTip.visible: truncated && surface.hovered
                        ToolTip.delay: 700
                        ToolTip.text: text
                    }
                    Label {
                        Layout.fillWidth: true
                        visible: text.length > 0
                        text: row.formatLabel
                        textFormat: Text.PlainText
                        font: Typography.timestamp
                        color: Theme.highContrast ? Theme.text : Theme.muted
                        Accessible.ignored: true
                        elide: Text.ElideRight
                    }
                }
                Label {
                    id: status
                    color: Theme.highContrast || row.missing ? Theme.text : Theme.muted
                    visible: text.length > 0
                    Accessible.ignored: row.media
                    font: row.missing ? Typography.captionStrong : row.media ? Typography.timestamp : Typography.secondary
                    text: row.gap ? "" : row.group ? (row.entry.count ? qsTr("%n items", "", row.entry.count) : qsTr("No items"))
                          : row.missing ? qsTr("File missing")
                          : row.entry.pending ? (row.resolving ? qsTr("Resolving media…") : qsTr("Media unavailable"))
                          : row.transferInfo.state === "error" ? qsTr("Download failed") : ""
                    Layout.maximumWidth: Math.max(0, surface.width * 0.25)
                    elide: Text.ElideRight
                }
                ActionSlot {
                    id: transfer
                    sourceComponent: {
                        if (!row.media || row.gap)
                            return null
                        switch (row.transferInfo.state) {
                        case "remote":
                        case "error": return downloadAction
                        case "queued":
                        case "downloading": return transferProgress
                        default: return null
                        }
                    }
                }
                ActionSlot {
                    id: primary
                    sourceComponent: row.gap ? null : row.group ? addAction
                                     : row.media && !row.entry.unsupported && row.playbackProtection ? playAction : null
                }
                IconButton {
                    id: more
                    glyph: "more"
                    text: qsTr("More actions")
                    ink: Theme.muted
                    focusPolicy: Qt.NoFocus
                    enabled: row.editable || row.preview
                    onClicked: row.menuRequested(more, Qt.point(0, height))
                }
            }
        }
    }
}
