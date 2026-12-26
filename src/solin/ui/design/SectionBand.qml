import QtQuick

// Adjacent rows paint consecutive slices of a group, including its color rail.
Rectangle {
    id: band
    required property bool first
    required property bool last
    required property int level
    required property color tone
    required property bool placeholder
    required property bool outlined
    readonly property int rounding: level ? Theme.radius : Theme.radius + 2
    topLeftRadius: first ? rounding : 0
    topRightRadius: topLeftRadius
    bottomLeftRadius: last ? rounding : 0
    bottomRightRadius: bottomLeftRadius
    color: placeholder ? Qt.alpha(Theme.accent, 0.11)
         : level === 0 ? Theme.card : Qt.tint(Theme.card, Qt.alpha(Theme.text, Theme.dark ? 0.052 : 0.045))

    // Clip the border to this slice. Only the first and last rows close the outline.
    Item {
        anchors.fill: parent
        visible: band.outlined
        clip: visible
        Rectangle {
            anchors.fill: parent
            anchors.topMargin: band.first ? 0 : -band.rounding
            anchors.bottomMargin: band.last ? 0 : -band.rounding
            color: "transparent"
            radius: band.rounding
            border.color: Theme.accent
            border.width: 2
        }
    }
    Rectangle {
        visible: band.level === 0 || band.placeholder
        anchors.left: parent.left
        anchors.leftMargin: band.placeholder ? 0 : 6
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.topMargin: band.first ? 8 : 0
        anchors.bottomMargin: band.last ? 8 : 0
        width: band.placeholder ? 2 : 4
        topLeftRadius: band.first ? 2 : 0
        topRightRadius: topLeftRadius
        bottomLeftRadius: band.last ? 2 : 0
        bottomRightRadius: bottomLeftRadius
        color: band.tone
    }
}
