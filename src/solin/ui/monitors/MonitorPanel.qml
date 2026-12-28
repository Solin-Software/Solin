pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import "../design"

ScrollPane {
    id: panel
    required property var monitors
    required property var idle
    readonly property var screens: monitors.screens
    contentHeight: groups.implicitHeight + 32

    component Heading: Label {
        Layout.fillWidth: true
        wrapMode: Text.WordWrap
        font: Typography.bodyStrong
        Accessible.role: Accessible.Heading
        color: Theme.text
    }
    component OutputRow: Rectangle {
        id: row
        required property string handle
        required property string title
        required property string detail
        required property bool active
        property bool reserved: false
        readonly property bool failed: panel.monitors.failures.includes(handle)
        signal requested(bool enabled)
        Layout.fillWidth: true
        implicitHeight: Math.max(76, contents.implicitHeight + 24)
        color: Theme.card
        border.color: Theme.line
        radius: Theme.radius
        RowLayout {
            id: contents
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - 24
            x: 12
            spacing: 12
            ColumnLayout {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                spacing: 3
                Label {
                    Layout.fillWidth: true
                    textFormat: Text.PlainText
                    text: row.title
                    font: Typography.rowStrong
                    color: Theme.text
                    elide: Text.ElideMiddle
                }
                Label {
                    Layout.fillWidth: true
                    text: row.failed ? qsTr("Output unavailable. Turn it off and on to retry.") : row.detail
                    rightPadding: progress.width + 6
                    color: Theme.muted
                    font: Typography.secondary
                    wrapMode: Text.WordWrap
                    BusyIndicator {
                        id: progress
                        width: 14
                        height: 14
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        running: row.active && panel.monitors.waiting.includes(row.handle)
                        visible: running
                    }
                }
            }
            Switch {
                visible: !row.reserved
                checked: row.active
                Accessible.name: row.title
                Accessible.description: row.detail
                onToggled: row.requested(checked)
            }
            Button {
                visible: row.reserved
                text: qsTr("Use here")
                Accessible.name: text + " · " + row.title
                onClicked: row.requested(true)
            }
        }
    }

    ColumnLayout {
        id: groups
        x: 16
        y: 16
        width: panel.width - 32
        spacing: 8
        Heading { text: qsTr("Projection") }
        OutputRow {
            handle: "windowed"
            title: qsTr("Windowed preview")
            detail: qsTr("Shareable window")
            active: panel.monitors.windowed
            onRequested: enabled => panel.monitors.setWindowed(enabled)
        }
        Heading {
            Layout.topMargin: 14
            text: qsTr("Secondary displays")
        }
        Repeater {
            model: panel.screens.length
            OutputRow {
                required property int index
                readonly property var output: panel.screens[index]
                handle: output?.handle ?? ""
                title: qsTr("%1. %2").arg(index + 1).arg(output?.name || qsTr("Display"))
                active: output?.owner === "media"
                reserved: output?.owner === "timer"
                detail: (reserved ? qsTr("Reserved by the timer") + "\n" : "")
                        + (output ? output.width + " × " + output.height : "")
                onRequested: enabled => panel.monitors.setMedia(handle, enabled)
            }
        }
        RowLayout {
            visible: panel.screens.length > 1
            Layout.fillWidth: true
            Button {
                Layout.fillWidth: true
                text: qsTr("Show all")
                enabled: panel.screens.some(s => s.owner === "off")
                onClicked: panel.monitors.setAll(true)
            }
            Button {
                Layout.fillWidth: true
                text: qsTr("Hide all")
                enabled: panel.screens.some(s => s.owner === "media")
                onClicked: panel.monitors.setAll(false)
            }
        }
        ColumnLayout {
            visible: !panel.screens.length
            Layout.fillWidth: true
            Layout.topMargin: 22
            spacing: 8
            IconButton {
                Layout.alignment: Qt.AlignHCenter
                glyph: "monitors"
                ink: Theme.muted
                size: 32
                enabled: false
                background: null
                Accessible.ignored: true
            }
            Label {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: qsTr("No secondary displays detected")
                color: Theme.muted
                wrapMode: Text.WordWrap
            }
        }
        Heading {
            Layout.topMargin: 14
            text: qsTr("Idle screen")
        }
        Rectangle {
            id: idleCard
            Layout.fillWidth: true
            implicitHeight: idleContents.implicitHeight + 24
            color: Theme.card
            border.color: Theme.line
            radius: Theme.radius

            ColumnLayout {
                id: idleContents
                anchors.centerIn: parent
                width: parent.width - 24
                spacing: 10
                RowLayout {
                    spacing: 12
                    ProjectionPreview {
                        Layout.preferredWidth: 112
                        Layout.preferredHeight: 63
                        source: panel.idle.kind ? "" : panel.idle.preview
                        MediaThumbnail {
                            anchors.fill: parent
                            visible: !!panel.idle.kind
                            source: visible ? panel.idle.preview : ""
                            mediaType: panel.idle.kind
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        spacing: 3
                        Label {
                            Layout.fillWidth: true
                            text: panel.idle.path ? panel.idle.title : qsTranslate("SettingsPage", "Annual text")
                            textFormat: Text.PlainText
                            font: Typography.rowStrong
                            color: Theme.text
                            elide: Text.ElideMiddle
                            ToolTip.visible: hover.hovered && !!panel.idle.path
                            ToolTip.delay: 600
                            ToolTip.text: panel.idle.path
                            HoverHandler { id: hover }
                        }
                        Label {
                            id: detail
                            Layout.fillWidth: true
                            text: panel.idle.busy ? qsTr("Preparing media…")
                                : panel.idle.kind === "video" ? qsTr("Muted loop · This session only")
                                : panel.idle.kind === "image" ? qsTr("Image · This session only")
                                : qsTr("Choose an image or video for this session.")
                            font: Typography.secondary
                            color: Theme.muted
                            wrapMode: Text.WordWrap
                        }
                    }
                }
                Label {
                    Layout.fillWidth: true
                    visible: !!panel.idle.error && !panel.idle.busy
                    text: qsTr("Could not set the idle screen. Try another file.")
                    wrapMode: Text.WordWrap
                    color: Theme.text
                }
                RowLayout {
                    enabled: !panel.idle.busy
                    EditDialog.ActionButton {
                        Layout.fillWidth: true
                        id: chooseMedia
                        objectName: "chooseIdleMedia"
                        text: qsTr("Choose media…")
                        Accessible.description: detail.text
                        onVisualFocusChanged: if (visualFocus) panel.positionViewAtChild(idleCard, Flickable.Contain)
                        onClicked: picker.open()
                    }
                    IconButton {
                        visible: !!panel.idle.path
                        glyph: "reset"
                        text: qsTr("Restore annual text")
                        onVisualFocusChanged: if (visualFocus) panel.positionViewAtChild(idleCard, Flickable.Contain)
                        onClicked: {
                            if (visualFocus) chooseMedia.forceActiveFocus(Qt.TabFocusReason)
                            panel.idle.clear()
                        }
                        Keys.onReturnPressed: click()
                        Keys.onEnterPressed: click()
                    }
                }
            }
        }
    }

    Dialogs.FileDialog {
        id: picker
        objectName: "idleMediaPicker"
        title: qsTr("Choose idle screen media")
        fileMode: Dialogs.FileDialog.OpenFile
        readonly property string images: panel.idle.imagePatterns
        readonly property string videos: panel.idle.videoPatterns
        nameFilters: [qsTranslate("TreeCommands", "Media files") + " (" + images + " " + videos + ")",
                      qsTr("Images") + " (" + images + ")", qsTr("Videos") + " (" + videos + ")",
                      qsTranslate("TreeCommands", "All files") + " (*)"]
        onAccepted: if (!panel.idle.busy) panel.idle.choose(selectedFile)
    }

    Connections {
        target: panel.monitors
        function onTakeoverRequested(handle: string, name: string) {
            takeover.handle = handle
            takeover.name = name
            takeover.open()
        }
    }
    EditDialog {
        id: takeover
        property string handle
        property string name
        title: qsTr("Use display for media?")
        canSave: panel.screens.some(s => s.handle === handle && s.owner === "timer")
        acceptText: qsTr("Use for media")
        onAccepted: panel.monitors.confirmTakeover(handle)
        contentItem: DialogMessage {
            text: qsTr("This will release %1 from the timer.").arg(takeover.name || qsTr("Display"))
        }
    }
}
