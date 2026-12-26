pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"
import "../media_tree"

MediaTreePage {
    id: page
    required property string kind
    required property string meetingDay

    title: MeetingDates.titleFor(kind)
    contextSubtitle: {
        const day = MeetingDates.civilDate(meetingDay)
        return kind === "memorial" ? MeetingDates.dayLabel(day) : MeetingDates.weekRange(day, false)
    }

    headerControls: MeetingFolderControl {
        folder: page.store.linkedFolder
        ready: page.store.ready
    }

    secondaryActions: [
        ...(page.store.canRestore ? [restoreAction] : []),
        ...(page.store.hasAdditionalMedia ? [cleanupAction] : [])
    ]

    Action {
        id: cleanupAction
        text: qsTranslate("TreeCommands", "Delete additional media…")
        enabled: page.store.ready && page.store.additionalRevision > 0
        onTriggered: page.removeAdditionalMedia(qsTr("Entire meeting"))
    }

    Action {
        id: restoreAction
        text: qsTr("Restore official meeting content…")
        enabled: page.store.ready && page.store.canRestore
        onTriggered: confirmation.open()
    }

    EditDialog {
        id: confirmation
        title: qsTr("Restore official meeting content?")
        acceptText: qsTr("Restore")
        canSave: restoreAction.enabled
        onAccepted: page.store.restore()
        contentItem: DialogMessage {
            text: qsTr("Manually added content, trims, framing and group expansion states will be kept.")
        }
    }

    titles: MeetingSections.titlesFor(store.titleKeys)
}
