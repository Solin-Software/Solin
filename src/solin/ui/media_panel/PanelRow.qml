pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl as ControlsImpl
import QtQuick.Layouts
import QtQuick.Templates as T
import "../design"
import "../design/Duration.js" as Duration

// Only the button plays. Pressing the rest of a media row does nothing, so a stray click never projects.
T.Control {
    id: row
    required property var entry
    required property int index
    required property string title
    required property bool navigated
    required property bool canPresent
    required property bool resolving
    signal toggled()
    signal playRequested()
    readonly property bool media: entry.kind === "media"
    readonly property bool marker: entry.kind === "marker"
    readonly property bool group: !media && !marker
    readonly property bool missing: media && entry.missing
    readonly property bool playable: media && canPresent && !entry.unsupported && !missing && !entry.pending
    readonly property bool focused: activeFocus && (visualFocus || navigated)
    readonly property int indent: 10
    readonly property int step: 4
    readonly property int closing: Math.max(0, entry.depth + (group ? 1 : 0) - entry.nextDepth)
    readonly property int gap: entry.nextDepth ? 0 : 8
    readonly property int boxHeight: marker ? 32 : media ? 60 : entry.kind === "section" ? 44 : 40
    readonly property color tone: Theme.highContrast || !entry.tone ? Theme.accent : entry.tone
    readonly property string length: entry.mediaType === "audio" || entry.mediaType === "video"
        ? Duration.mediaTime(entry.duration) : ""
    readonly property string status: missing ? qsTranslate("TreeRow", "File missing")
        : entry.unsupported ? qsTranslate("TreeRow", "Unsupported item")
        : entry.pending ? (resolving ? qsTranslate("TreeRow", "Resolving media…") : qsTranslate("TreeRow", "Media unavailable"))
        : ""

    function activate() {
        if (group) toggled()
        else if (playable) playRequested()
    }

    focusPolicy: Qt.NoFocus
    height: boxHeight + closing * step + gap
    ListView.onPooled: visible = false
    ListView.onReused: visible = true
    Accessible.role: Accessible.TreeItem
    Accessible.name: title
    Accessible.description: media ? [length, status].filter(Boolean).join(", ")
                                  : group ? qsTranslate("TreeRow", "%n items", "", entry.count) : ""
    Accessible.focusable: true
    Accessible.focused: activeFocus
    Accessible.expandable: group
    Accessible.expanded: group && !entry.collapsed
    Accessible.onPressAction: activate()

    component Band: SectionBand {
        readonly property int closes: level - row.entry.nextDepth
        x: level * row.indent
        width: row.width - 2 * x
        height: row.height - (last ? row.gap + closes * row.step : 0)
        last: closes >= 0
        placeholder: false
        outlined: false
    }
    Repeater {
        model: row.entry.bands
        Band {
            required property int index
            required property var modelData
            level: index
            first: false
            tone: Theme.highContrast || !modelData.tone ? Theme.accent : modelData.tone
        }
    }
    Loader {
        active: row.group
        anchors.fill: parent
        sourceComponent: Item {
            Band {
                level: row.entry.depth
                first: true
                tone: row.tone
            }
        }
    }

    HoverSurface {
        id: surface
        x: row.entry.depth * row.indent + (row.group && !row.entry.depth ? 10 : row.entry.depth ? 6 : 0)
        width: row.width - x - row.entry.depth * row.indent + (row.entry.depth ? 6 : 0)
        height: row.boxHeight
        radius: 6
        hovered: row.group && pointer.hovered
        border.width: row.focused && !play.activeFocus ? 2 : 0
        border.color: Theme.accent

        HoverHandler { id: pointer }
        TapHandler {
            enabled: row.group
            onTapped: row.toggled()
        }
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 8
            anchors.rightMargin: 8
            spacing: 10

            Rectangle {
                visible: row.marker
                Layout.preferredWidth: 16
                Layout.preferredHeight: 1
                color: Theme.highContrast ? Theme.text : Qt.alpha(Theme.muted, 0.65)
            }
            Loader {
                active: row.media
                visible: active
                Layout.preferredWidth: 72
                Layout.preferredHeight: 40
                sourceComponent: MediaThumbnail {
                    source: row.visible && !row.entry.unsupported ? row.entry.thumbnail : ""
                    mediaType: row.entry.mediaType
                    missing: row.missing
                    Label {
                        anchors { right: parent.right; bottom: parent.bottom; margins: 2 }
                        visible: text.length > 0
                        text: row.length
                        font: Typography.timestamp
                        color: "white"
                        leftPadding: 3
                        rightPadding: 3
                        Accessible.ignored: true
                        background: Rectangle {
                            radius: 3
                            color: Theme.highContrast ? "black" : "#cc000000"
                        }
                    }
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                spacing: 1
                Label {
                    id: name
                    Layout.fillWidth: true
                    text: row.title
                    textFormat: Text.PlainText
                    font: row.marker ? Typography.captionStrong : Typography.secondaryStrong
                    color: row.entry.kind === "section" && !Theme.highContrast
                           ? Qt.tint(row.tone, Theme.dark ? "#26ffffff" : "#78000000")
                         : row.marker || (row.status && !Theme.highContrast) ? Theme.muted : Theme.text
                    wrapMode: Text.Wrap
                    maximumLineCount: row.marker || row.status ? 1 : 2
                    elide: Text.ElideRight
                    Accessible.ignored: true
                }
                Label {
                    Layout.fillWidth: true
                    visible: text.length > 0
                    text: row.status
                    font: Typography.caption
                    color: Theme.muted
                    elide: Text.ElideRight
                    Accessible.ignored: true
                }
            }
            Label {
                visible: row.group
                text: row.entry.count
                font: Typography.caption
                color: Theme.muted
                Accessible.ignored: true
            }
            ControlsImpl.IconImage {
                visible: row.group
                sourceSize: Qt.size(14, 14)
                source: Theme.icon("chevron-down")
                color: Theme.muted
                rotation: row.entry.collapsed ? -90 : 0
                Accessible.ignored: true
            }
            IconButton {
                id: play
                objectName: "mediaPlay"
                visible: row.media
                enabled: row.playable
                focusPolicy: Qt.NoFocus
                glyph: "play"
                size: 16
                text: qsTranslate("TreeRow", "Play %1").arg(row.title)
                ink: enabled ? Theme.accent : Theme.muted
                background: HoverSurface {
                    radius: width / 2
                    baseColor: play.enabled ? Theme.tint : Theme.inputDisabled
                    hovered: play.enabled && play.hovered
                    highlighted: play.down
                    highlightColor: Qt.tint(Theme.tint, Qt.alpha(Theme.accent, 0.22))
                }
                onClicked: row.playRequested()
            }
        }
    }
    ToolTip.visible: name.truncated && pointer.hovered && !play.hovered
    ToolTip.delay: 700
    ToolTip.text: title
}
