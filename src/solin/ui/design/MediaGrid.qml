import QtQuick
import QtQuick.Controls

// Geometry and keyboard behavior shared by grids of MediaCard.
GridView {
    id: grid
    readonly property int gap: 8
    readonly property real usable: Math.max(1, width - ScrollPolicy.gutter + gap)
    readonly property int columns: Math.max(1, Math.floor(usable / 224))
    // Every card reserves two title lines, so rows stay even.
    readonly property int textHeight: Math.ceil(2 * titleMetrics.lineSpacing) + Math.ceil(captionMetrics.lineSpacing)
    // GridView moves focus between cards without a keyboard reason, so keep the modality here.
    property bool keyboardNavigation: false

    function focusFirst() {
        if (!count) return
        forceActiveFocus(Qt.TabFocusReason)
        keyboardNavigation = true
    }

    clip: true
    currentIndex: -1
    cellWidth: Math.floor(usable / columns)
    cellHeight: Math.round((cellWidth - gap - 16) * 9 / 16) + textHeight + 26 + gap
    cacheBuffer: cellHeight
    boundsBehavior: Flickable.StopAtBounds
    acceptedButtons: ScrollPolicy.dragButtons
    reuseItems: true
    activeFocusOnTab: count > 0 || activeFocus
    keyNavigationEnabled: true
    highlightMoveDuration: Theme.fast
    ScrollBar.vertical: VerticalScrollBar {}

    onActiveFocusChanged: {
        if (!activeFocus) keyboardNavigation = false
        if (!activeFocus || !count) return
        if (currentIndex < 0) currentIndex = Math.max(0, indexAt(contentX + 1, contentY + 1))
        positionViewAtIndex(currentIndex, GridView.Contain)
    }
    Keys.onPressed: event => {
        keyboardNavigation = true
        if (event.key === Qt.Key_Home) currentIndex = 0
        else if (event.key === Qt.Key_End) currentIndex = count - 1
        else return
        event.accepted = true
    }

    FontMetrics { id: titleMetrics; font: titleProbe.font }
    FontMetrics { id: captionMetrics; font: captionProbe.font }
    Label { id: titleProbe; visible: false; font: Typography.bodyStrong }
    Label { id: captionProbe; visible: false; font: Typography.caption }
}
