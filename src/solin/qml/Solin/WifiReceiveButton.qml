pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

AbstractButton {
    id: control

    property string iconName: ""
    property string description: ""
    property bool primary: false
    property bool accent: false
    property bool wrapLabel: false

    readonly property bool iconOnly: text === ""
    readonly property color foreground: primary ? appTheme.textOnAccent
        : accent || visualFocus ? appTheme.accentText
        : hovered ? appTheme.textPrimary : appTheme.textSecondary

    implicitWidth: iconOnly ? 36 : implicitContentWidth + leftPadding + rightPadding
    implicitHeight: wrapLabel ? Math.max(36, implicitContentHeight + topPadding + bottomPadding) : 36
    leftPadding: iconOnly ? 0 : 12
    rightPadding: leftPadding
    topPadding: wrapLabel ? 6 : padding
    bottomPadding: wrapLabel ? 6 : padding
    focusPolicy: Qt.StrongFocus
    hoverEnabled: true
    opacity: enabled ? 1 : 0.55
    Accessible.name: description || text
    AppPointerCursor {}

    Keys.onReturnPressed: function(event) { if (!event.isAutoRepeat) control.clicked() }
    Keys.onEnterPressed: function(event) { if (!event.isAutoRepeat) control.clicked() }

    contentItem: Item {
        implicitWidth: control.iconOnly ? 18 : label.implicitWidth
        implicitHeight: control.iconOnly ? 18 : label.implicitHeight

        Image {
            anchors.centerIn: parent
            visible: control.iconName !== ""
            width: 17
            height: 17
            source: !visible ? "" : "image://wifiicons/" + control.iconName
                + "/32/" + String(control.foreground).substring(1)
        }

        Text {
            id: label
            anchors.fill: parent
            visible: !control.iconOnly
            text: control.text
            textFormat: Text.PlainText
            color: control.foreground
            font.pixelSize: 14
            font.weight: Font.Medium
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            wrapMode: control.wrapLabel ? Text.Wrap : Text.NoWrap
            elide: control.wrapLabel ? Text.ElideNone : Text.ElideRight
        }
    }

    background: Rectangle {
        radius: 6
        color: control.primary
            ? (control.down ? appTheme.accentPressed : appTheme.accentSelection)
            : control.down ? appTheme.hoverStrong
            : control.hovered ? appTheme.hover : "transparent"
        border.width: control.visualFocus ? 2 : 0
        border.color: control.primary ? appTheme.textOnAccent : appTheme.accent
    }

    AppToolTip {
        visible: control.enabled && control.hovered
            && (control.iconOnly ? control.description !== "" : label.truncated)
        text: control.iconOnly ? control.description : control.text
    }
}
