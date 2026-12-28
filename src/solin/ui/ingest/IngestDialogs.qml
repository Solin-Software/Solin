pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs as Dialogs
import "../design"
import "../meetings"

Item {
    id: host
    required property var session
    readonly property var service: session.ingest

    Connections {
        target: host.service
        function onChooseDestination() { send.begin() }
        function onChoosePosition() {
            place.sections = host.service.sections()
            place.choice = 0
            place.open()
        }
        function onBrowse() { file.open() }
        function onMusicRequested() {
            music.active = true
            const picker = music.item as MusicPicker
            picker.open()
        }
        function onVideosRequested() {
            videos.active = true
            const picker = videos.item as VideoPicker
            picker.open()
        }
        function onBibleRequested(video: bool) {
            bible.active = true
            const picker = bible.item as BiblePicker
            picker.video = video
            picker.open()
        }
        function onFailed(reason: string) {
            error.reason = reason
            error.open()
        }
        function onChanged() {
            if (!host.service.working)
                progress.close()
        }
    }
    Timer {
        interval: 350
        running: host.service.working
        onTriggered: if (host.service.working) progress.open()
    }
    AppDialog {
        id: progress
        objectName: "ingestProgress"
        // Completion can navigate immediately. Release this modal guard in the same event.
        exit: null
        title: qsTr("Preparing media…")
        contentItem: BusyIndicator { running: progress.visible }
        footer: DialogFooter { text: qsTranslate("EditDialog", "Cancel") }
        onRejected: host.service.cancel()
    }
    AppDialog {
        id: error
        property string reason
        title: reason === "export" ? qsTr("Could not export playlist") : qsTr("Could not add media")
        footer: DialogFooter { text: qsTranslate("FlyoutActions", "OK"); role: DialogButtonBox.AcceptRole }
        contentItem: DialogMessage {
            text: error.reason === "busy" ? qsTr("Wait for the current operation to finish.")
                : error.reason === "unavailable" ? qsTr("Check your connection and try again.")
                : error.reason === "video" ? qsTr("Could not create the Bible video. Try again.")
                : qsTr("Check the files and try again.")
        }
    }
    PublicationDialog { controller: host.service.publication }
    Dialogs.FileDialog {
        id: file
        nameFilters: ["JW Library (*.jwpub)"]
        onAccepted: host.service.selectPublication(selectedFile)
        onRejected: if (!host.service.publication.active) host.service.cancel()
    }
    Loader {
        id: music
        active: false
        sourceComponent: MusicPicker {
            catalog: host.session.musicPicker
            onRejected: host.service.cancel()
            onChosen: key => host.service.chooseMedia(key)
        }
    }
    Loader {
        id: videos
        active: false
        sourceComponent: VideoPicker {
            catalog: host.session.videoPicker
            onRejected: host.service.cancel()
            onChosen: key => host.service.chooseMedia(key)
        }
    }
    Loader {
        id: bible
        active: false
        sourceComponent: BiblePicker {
            catalog: host.session.biblePicker
            onRejected: host.service.cancel()
            onChosen: key => host.service.chooseMedia(key)
        }
    }
    DestinationDialog {
        id: send
        // A fast save can open the playlist before an exit transition finishes.
        exit: null
        service: host.service
        currentWeek: host.session.meetingWeeks.currentIndex
    }
    EditDialog {
        id: place
        objectName: "destinationPosition"
        property var sections: []
        property var choice: 0
        title: qsTr("Where do you want to add the media?")
        acceptText: qsTr("Add")
        canSave: position.currentIndex >= 0
        onAccepted: host.service.insert(position.currentIndex < 2 ? "" : position.currentValue, position.currentIndex === 0)
        onRejected: host.service.cancel()
        contentItem: ComboBox {
            id: position
            model: [
                {key: 0, text: qsTr("At the end")},
                {key: 1, text: qsTr("At the beginning")},
                ...place.sections.map(item => ({
                    key: item.key,
                    text: qsTr("Start of %1").arg(MeetingSections.labels[item.titleKey] ?? item.name)
                }))
            ]
            currentValue: place.choice
            onActivated: place.choice = currentValue
            textRole: "text"
            valueRole: "key"
            Accessible.name: place.title
        }
    }
}
