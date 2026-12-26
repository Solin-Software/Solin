pragma Singleton
import QtQml

QtObject {
    // Only official, unrenamed sections have a title key.
    readonly property var labels: ({
        tgw: qsTranslate("MeetingTreePage", "TREASURES FROM GOD'S WORD"),
        ayfm: qsTranslate("MeetingTreePage", "APPLY YOURSELF TO THE FIELD MINISTRY"),
        lac: qsTranslate("MeetingTreePage", "LIVING AS CHRISTIANS"),
        wt: qsTranslate("MeetingsPage", "Watchtower Study"),
        public_talk: qsTranslate("MeetingTreePage", "PUBLIC TALK"),
        memorial: qsTranslate("MeetingTreePage", "Memorial media")
    })

    function titlesFor(keys: var): var {
        const result = {}
        for (const id of Object.keys(keys)) {
            const label = labels[keys[id]]
            if (label) result[id] = label
        }
        return result
    }
}
