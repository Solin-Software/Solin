import QtQml

// Describes the preparation of one meeting for every view that lists it.
QtObject {
    required property var entry
    readonly property string phase: entry?.status ?? ""
    readonly property bool retry: phase === "error" || phase === "not_found"
    readonly property bool preparing: phase === "loading"
    readonly property bool actionable: phase === "ready" || phase === "idle" || retry
    readonly property int progress: entry?.progress ?? -1
    readonly property string summary: {
        switch (phase) {
        case "idle": return qsTranslate("MeetingCard", "Download meeting")
        case "loading": return progress < 0 ? qsTranslate("MeetingCard", "Preparing…")
                                            : qsTranslate("MeetingCard", "Preparing… %L1%").arg(progress)
        case "ready": return qsTranslate("MeetingCard", "%n items", "", entry.count)
        case "error": return qsTranslate("MeetingCard", "Download failed")
        case "not_found": return qsTranslate("MeetingCard", "Not available this week")
        case "empty": return entry.kind === "memorial" ? qsTranslate("MeetingCard", "No media found")
                                                        : qsTranslate("MeetingCard", "No meeting this week")
        case "deleted": return qsTranslate("MeetingCard", "Media removed by JW.ORG")
        default: return ""
        }
    }
}
