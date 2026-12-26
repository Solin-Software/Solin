import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

RowLayout {
    id: summary
    required property var track
    property int artworkSize: 38
    property string subtitle: track.format
    property color titleColor: Theme.text
    property bool prominent: false
    spacing: 10

    MediaThumbnail {
        source: summary.track.thumbnail
        mediaType: summary.track.mediaType
        resolution: 96
        Layout.preferredWidth: summary.artworkSize
        Layout.preferredHeight: summary.artworkSize
    }
    ColumnLayout {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        spacing: 1
        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: summary.track.title
            color: summary.titleColor
            font: summary.prominent ? Typography.rowStrong : Typography.bodyStrong
        }
        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            elide: Text.ElideRight
            textFormat: Text.PlainText
            visible: !!text
            text: summary.subtitle
            color: Theme.muted
            font: summary.prominent ? Typography.secondary : Typography.caption
        }
    }
}
