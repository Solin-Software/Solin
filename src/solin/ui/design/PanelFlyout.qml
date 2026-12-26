pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

// The hosted panel owns its surface and insets, both docked and floating.
AppFlyout {
    id: flyout
    readonly property color scrimColor: Qt.alpha(Theme.overlayScrim, 0.25)
    background: null
    leftPadding: 0
    rightPadding: 0
    topPadding: 0
    bottomPadding: 0
    leftInset: 0
    rightInset: 0
    topInset: 0
    bottomInset: 0
    margins: 0
    enter: Transition {
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Theme.fast }
    }
    exit: Transition {
        NumberAnimation { property: "opacity"; to: 0; duration: Theme.faster }
    }
    Overlay.modal: Rectangle { color: flyout.scrimColor }
}
