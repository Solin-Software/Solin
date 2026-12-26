import QtQuick
import "../design"
import "../meetings"

PanelEntry {
    id: meeting
    required property string kind
    required property var card
    required property string day
    MeetingStatus { id: preparation; entry: meeting.card }

    title: MeetingDates.publicationFor(kind)
    detail: [preparation.preparing ? "" : day, preparation.summary].filter(Boolean).join(" · ")
    hint: preparation.retry ? qsTranslate("MeetingCard", "Retry") : ""
    glyph: preparation.phase === "ready" ? "chevron-right" : preparation.retry ? "reload"
         : preparation.phase === "idle" ? "cloud-download" : ""
    enabled: preparation.actionable
    preparing: preparation.preparing
    progress: preparation.progress

    MediaThumbnail {
        anchors.fill: parent
        source: ""
        mediaType: "meetings"
        visible: cover.status !== Image.Ready
    }
    Image {
        id: cover
        anchors.fill: parent
        source: preparation.phase === "ready" ? meeting.card.cover : ""
        sourceSize: Qt.size(256, 144)
        asynchronous: true
        fillMode: Image.PreserveAspectCrop
    }
}
