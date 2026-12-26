import QtQuick
import "../design"

MediaCard {
    required property string videoKey
    required property string videoTitle
    required property real publishedMs

    subtle: true
    mediaType: "video"
    text: videoTitle
    caption: publishedMs > 0
        ? new Date(publishedMs).toLocaleDateString(Qt.locale(Qt.uiLanguage), Locale.ShortFormat) : ""
}
