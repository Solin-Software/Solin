import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ListView {
    // The Fluent focus frame extends outside the delegate. Keep its left edge
    // in the page margin. The scrollbar gutter already protects the right edge.
    property bool framedDelegates: false
    readonly property int focusOutset: framedDelegates ? 3 : 0
    Layout.leftMargin: -focusOutset
    leftMargin: focusOutset
    topMargin: focusOutset
    bottomMargin: focusOutset
    readonly property real availableWidth: Math.max(0, width - leftMargin - rightMargin - ScrollPolicy.gutter)
    clip: true
    flickableDirection: Flickable.VerticalFlick
    boundsBehavior: Flickable.StopAtBounds
    acceptedButtons: ScrollPolicy.dragButtons
    ScrollBar.vertical: VerticalScrollBar {}
}
