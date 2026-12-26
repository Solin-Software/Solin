import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Assign a parent, then call choose() with its color. Dismissing the flyout keeps that color.
AppFlyout {
    id: flyout
    property alias alphaEnabled: picker.alphaEnabled
    // Reports a confirmed color only when it differs from the initial one.
    signal chosen(color color)
    // Keys still arrive during the exit transition, after the choice has ended.
    property bool _choosing: false

    margins: 8
    padding: 12
    width: 312
    height: Math.min(implicitHeight, (Overlay.overlay?.height ?? implicitHeight) - 2 * margins)
    onAboutToShow: placeBesideParent()
    onAboutToHide: _choosing = false
    onOpened: picker.firstField.forceActiveFocus(Qt.PopupFocusReason)

    function choose(color: color) {
        picker.reset(color)
        _choosing = true
        open()
    }

    function confirm() {
        if (!_choosing)
            return
        const color = picker.color
        const changed = color.toString() !== picker.previous.toString()
        close()
        if (changed)
            chosen(color)
    }

    contentItem: ColumnLayout {
        spacing: 16
        ColorPicker {
            id: picker
            Layout.fillWidth: true
            Layout.fillHeight: true
            onAccepted: flyout.confirm()
        }
        FlyoutActions {
            Layout.fillWidth: true
            acceptable: picker.acceptable
            onAccepted: flyout.confirm()
            onRejected: flyout.close()
        }
    }
}
