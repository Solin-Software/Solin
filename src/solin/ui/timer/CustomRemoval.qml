pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

CustomDialog {
    id: confirmation
    property var target: ({})
    property var schedule: null
    local: !schedule
    canSave: !editor.running && !editor.needsReload && problem !== "schedule_stale"
    destructive: true
    title: !local || target.group ? qsTr("Delete section?") : qsTr("Delete part?")
    acceptText: qsTr("Delete")
    onSubmitted: {
        if (!local)
            editor.deleteSection(schedule.key, schedule.revision, target.key)
        else if (editor.rows.remove(target.key))
            close()
    }
    Label {
        anchors.fill: parent
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        text: targetText()
        function targetText(): string {
            const row = confirmation.target
            return row.locked ? qsTr("Saving will remove “%1” and its recorded result.").arg(row.title)
                              : qsTr("Remove “%1” from this schedule?").arg(row.title ?? "")
        }
    }
}
