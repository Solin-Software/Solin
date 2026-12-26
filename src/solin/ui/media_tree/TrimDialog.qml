pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

EditDialog {
    id: dialog
    objectName: "trimDialog"
    required property var editor
    readonly property bool editing: !!editor?.active
    readonly property bool valid: start.valid && end.valid
    readonly property bool ready: editing && editor.ready
    readonly property bool hasVideo: ready && editor.videoSize.width > 0
    title: qsTr("Start and end times")
    preferredWidth: 800
    height: Math.min(680, parent.height - 2 * Theme.pageInset)
    canSave: ready && valid && (editor.canSave || start.pending || end.pending)
    onEditingChanged: {
        if (editing)
            open()
        else
            close()
    }
    Component.onCompleted: if (editing && !visible) open()
    Component.onDestruction: if (editing) editor.close()
    onRejected: editor.close()
    onAccepted: {
        start.commit()
        end.commit()
        if (editor.canSave)
            editor.save()
        else
            editor.close()
    }

    component TimeField: AppTextField {
        id: field
        required property bool startEdge
        property bool pending: false
        readonly property string formatted: dialog.editor.formatTime(startEdge ? timeline.start : timeline.end)
        readonly property bool valid: !pending || dialog.editor.validTime(startEdge, text)
        Layout.preferredWidth: 126
        enabled: dialog.ready
        font.features: Typography.tabular.features
        color: valid ? Theme.text : Theme.recording
        horizontalAlignment: TextInput.AlignHCenter
        Accessible.name: startEdge ? timeline.startLabel : timeline.endLabel
        maximumLength: 19
        selectByMouse: true
        function commit() {
            if (pending && dialog.editor.setTime(startEdge, text))
                restore()
        }
        function restore() {
            pending = false
            text = formatted
        }
        Component.onCompleted: restore()
        onFormattedChanged: restore()
        onTextEdited: pending = text !== formatted
        onEditingFinished: commit()
        onActiveFocusChanged: if (activeFocus) selectAll()
        Connections {
            target: dialog
            function onEditingChanged() { field.restore() }
        }
    }

    contentItem: ColumnLayout {
        spacing: 8
        Label {
            Layout.fillWidth: true
            text: dialog.editor.title
            font: Typography.bodyStrong
            color: Theme.text
            textFormat: Text.PlainText
            elide: Text.ElideMiddle
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 48
            color: Theme.canvas
            radius: Theme.radius
            clip: true
            Loader {
                id: video
                objectName: "trimVideo"
                anchors.fill: parent
                active: dialog.hasVideo
                source: "../playback/VideoSurface.qml"
                readonly property var surface: item
                Binding {
                    target: video.item
                    property: "epoch"
                    value: dialog.editor.epoch
                    when: !!video.item
                    restoreMode: Binding.RestoreNone
                }
                Binding {
                    target: video.item
                    property: "sourceSize"
                    value: dialog.editor.videoSize
                    when: !!video.item
                    restoreMode: Binding.RestoreNone
                }
                Connections {
                    target: video.item
                    function onTargetChanged(endpoint: string, pixelWidth: int, pixelHeight: int) {
                        dialog.editor.preview(endpoint, pixelWidth, pixelHeight)
                    }
                }
            }
            BusyIndicator {
                anchors.centerIn: parent
                running: dialog.editing && !dialog.ready && !dialog.editor.failed
                visible: running
            }
            Label {
                anchors.centerIn: parent
                visible: dialog.editor.failed || dialog.editor.previewFailed
                    || video.status === Loader.Error || !!video.surface?.error
                text: qsTranslate("PlaybackPreview", "Preview unavailable")
                color: Theme.text
            }
            Label {
                anchors.centerIn: parent
                visible: dialog.ready && !dialog.hasVideo
                text: dialog.editor.formatTime(dialog.editor.positionMs)
                font: Typography.title
                color: Theme.text
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 6
            IconButton {
                objectName: "trimPlay"
                enabled: dialog.ready
                glyph: dialog.editor.playing ? "pause" : "play"
                text: dialog.editor.playing ? qsTranslate("PlayerBar", "Pause") : qsTranslate("PlayerBar", "Play")
                onClicked: dialog.editor.togglePlay()
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
            }
            IconButton {
                objectName: "trimMute"
                enabled: dialog.ready
                glyph: dialog.editor.muted ? "mute" : "volume"
                text: dialog.editor.muted ? qsTranslate("VolumeControl", "Unmute") : qsTranslate("VolumeControl", "Mute")
                onClicked: dialog.editor.toggleMute()
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
            }
            Label {
                Layout.fillWidth: true
                text: dialog.editor.formatTime(dialog.editor.positionMs) + " / "
                    + dialog.editor.formatTime(dialog.editor.durationMs)
                font: Typography.timestamp
                color: Theme.muted
            }
            Button {
                enabled: dialog.ready
                text: qsTranslate("PartPanel", "Reset")
                onClicked: {
                    dialog.editor.reset()
                    start.restore()
                    end.restore()
                }
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
            }
        }

        TrimTimeline {
            id: timeline
            Layout.fillWidth: true
            editor: dialog.editor
            startLabel: qsTranslate("CustomTiming", "Start")
            endLabel: qsTranslate("CustomTiming", "End")
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            ColumnLayout {
                Label { text: timeline.startLabel; color: Theme.text; font: Typography.captionStrong }
                TimeField { id: start; objectName: "trimStart"; startEdge: true }
            }
            Label {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: dialog.valid
                    ? qsTranslate("CountdownPanel", "Duration") + "  " + dialog.editor.formatTime(timeline.end - timeline.start)
                    : qsTr("Enter valid times at least 100 ms apart.")
                wrapMode: Text.WordWrap
                color: dialog.valid ? Theme.muted : Theme.recording
                font: Typography.secondary
            }
            ColumnLayout {
                Label { text: timeline.endLabel; color: Theme.text; font: Typography.captionStrong }
                TimeField { id: end; objectName: "trimEnd"; startEdge: false }
            }
        }
    }
}
