pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "ContextKeys.js" as ContextKeys

Button {
    id: route
    required property bool live
    required property bool canChooseReturn
    required property bool returnTarget
    property bool selected: false
    property bool thumbnail: false
    property string returnLabel: Accessible.name
    property string choiceLabel: Accessible.name
    readonly property string status: returnTarget
        ? qsTranslate("SceneRoute", "%1 · Return after media").arg(returnLabel)
        : canChooseReturn ? qsTranslate("SceneRoute", "%1\nRight-click to return here after media.").arg(choiceLabel)
                          : Accessible.name
    signal returnRequested()

    highlighted: live && !thumbnail
    background: HoverSurface {
        z: route.thumbnail ? 1 : -1
        implicitHeight: 34
        radius: route.thumbnail ? 0 : 5
        baseColor: route.thumbnail ? "transparent" : route.live ? Theme.accent
                   : route.flat ? "transparent" : route.selected ? Theme.tint : Theme.card
        hovered: route.enabled && route.hovered
        highlighted: route.down
        highlightColor: route.thumbnail ? Qt.alpha(Theme.accent, 0.18) : route.live ? Theme.accent : Theme.tint
        border.width: route.visualFocus || (route.thumbnail && route.live) ? 2 : 1
        border.color: route.thumbnail && route.visualFocus ? "white"
                      : route.thumbnail && route.live ? Theme.accent
                      : route.visualFocus && route.live ? Theme.accentText
                      : route.visualFocus || route.selected ? Theme.accent
                      : route.live || route.flat ? "transparent" : Theme.line
    }
    Accessible.checked: live
    Accessible.description: status
    ToolTip {
        visible: pointer.hovered || route.visualFocus
        delay: 500
        text: route.Accessible.description
    }
    HoverHandler { id: pointer }
    Rectangle {
        z: 2
        visible: route.returnTarget
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        width: 18
        height: 3
        radius: 1.5
        color: Theme.accent
    }
    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }

    TapHandler {
        acceptedButtons: Qt.RightButton
        onTapped: if (route.enabled && route.canChooseReturn) route.returnRequested()
    }
    Keys.onPressed: event => {
        if (ContextKeys.matches(event) && enabled && canChooseReturn) {
            event.accepted = true
            returnRequested()
        }
    }
}
