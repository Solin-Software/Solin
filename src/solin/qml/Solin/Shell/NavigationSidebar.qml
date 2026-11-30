import QtQuick
import QtQuick.Controls
import Solin as App

Item {
    id: root

    required property int railWidth
    required property int maximumDrawerWidth
    required property int iconSize
    required property real scrimOpacity
    required property var mainPages
    required property var footerPages
    required property var labels
    required property string switchProfileText
    required property string profileName
    required property string profileInitials
    required property var avatarColors
    required property bool nativeWindow
    property int currentPage: -1
    property bool overlayActive: false
    property bool tooltipsEnabled: false
    property int drawerTop: 0
    property int animatedWidth: railWidth
    readonly property real drawerWidth: nativeWindow ? animatedWidth : width
    readonly property int inset: 8
    readonly property int rowHeight: 40
    readonly property int dividerWidth: 1
    property Item tooltipAnchor: null
    signal pageRequested(int page)
    signal profileRequested()
    signal dismissRequested()
    signal tooltipRequested(Item anchor, string text)
    signal tooltipDismissed()

    function updateTooltip(action: Item, text: string) {
        if (text.length === 0 && tooltipAnchor !== action)
            return
        tooltipDelay.stop()
        if (tooltipAnchor)
            tooltipDismissed()
        tooltipAnchor = text.length > 0 ? action : null
        if (tooltipAnchor) {
            tooltipDelay.text = text
            tooltipDelay.start()
        }
    }

    Timer {
        id: tooltipDelay
        property string text
        interval: 700
        onTriggered: root.tooltipRequested(root.tooltipAnchor, text)
    }

    function firstAction(): Item {
        return mainActions.itemAt(0) || footerActions.itemAt(0) || profile
    }

    function atFocusBoundary(forward: bool): bool {
        return (forward ? profile : firstAction()).activeFocus
    }

    function focusEdge(forward: bool, reason: int) {
        const action = forward ? firstAction() : profile
        action.forceActiveFocus(reason)
    }

    function focusCurrent(reason: int) {
        for (const group of [mainActions, footerActions]) {
            for (let i = 0; i < group.count; ++i) {
                const action = group.itemAt(i)
                if (action.selected) {
                    action.forceActiveFocus(reason)
                    return
                }
            }
        }
        focusEdge(true, reason)
    }

    component SidebarAction: AbstractButton {
        id: action
        property bool selected: false
        property string tooltipText: action.Accessible.name
        readonly property string hoveredTooltip: root.tooltipsEnabled && hovered && !pressed
            ? tooltipText : ""
        property int scrollbarGutter: 0
        required property Component graphic
        width: parent.width
        height: root.rowHeight
        padding: 0
        hoverEnabled: true
        focusPolicy: Qt.StrongFocus
        Accessible.name: text
        onHoveredTooltipChanged: root.updateTooltip(action, hoveredTooltip)
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        background: Rectangle {
            color: action.down ? appTheme.hoverStrong : action.hovered ? appTheme.hover : "transparent"
            border.width: action.visualFocus ? 2 : 0
            border.color: appTheme.accent
            Rectangle {
                visible: action.selected
                anchors.verticalCenter: parent.verticalCenter
                width: 3
                height: 20
                color: appTheme.accent
            }
        }
        contentItem: Item {
            clip: true
            Item {
                id: iconSlot
                width: root.railWidth
                height: parent.height
                Loader {
                    anchors.centerIn: parent
                    sourceComponent: action.graphic
                }
            }
            Text {
                visible: root.overlayActive
                anchors.left: iconSlot.right
                anchors.leftMargin: root.inset
                readonly property real actionWidth: root.maximumDrawerWidth
                    - root.dividerWidth - action.scrollbarGutter
                width: Math.max(0, actionWidth - x - root.inset)
                anchors.verticalCenter: parent.verticalCenter
                text: action.text
                textFormat: Text.PlainText
                elide: Text.ElideRight
                color: appTheme.textSecondary
                font.pixelSize: 14
                font.weight: Font.Medium
            }
        }
        App.AppPointerCursor {}
    }

    component Destination: SidebarAction {
        id: destination
        required property int modelData
        readonly property color iconColor: selected ? appTheme.accentText : appTheme.textSecondary
        text: root.labels[modelData]
        tooltipText: root.overlayActive ? "" : text
        selected: root.currentPage === modelData
        Accessible.role: Accessible.PageTab
        Accessible.selected: selected
        onClicked: root.pageRequested(modelData)
        graphic: Image {
            width: root.iconSize
            height: width
            readonly property int pixels: Math.ceil(width * Screen.devicePixelRatio)
            source: "image://nav/" + destination.modelData + "/" + pixels + "/"
                + destination.iconColor.toString().substring(1)
                + (destination.selected ? "/" + appTheme.accentMuted.substring(1) : "")
        }
    }

    Rectangle {
        x: root.railWidth
        width: Math.max(0, root.width - x)
        height: root.height
        visible: root.nativeWindow && root.overlayActive
        color: Qt.rgba(0, 0, 0, root.scrimOpacity)
        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.AllButtons
            function exposesScrim(x: real, y: real): bool {
                return contains(Qt.point(x, y)) && (y < drawer.y || x + parent.x >= drawer.width)
            }
            onPressed: mouse => {
                mouse.accepted = exposesScrim(mouse.x, mouse.y)
            }
            onClicked: mouse => {
                if (exposesScrim(mouse.x, mouse.y))
                    root.dismissRequested()
            }
            onWheel: wheel => { wheel.accepted = true }
        }
    }

    Rectangle {
        id: drawer
        y: root.drawerTop
        width: root.drawerWidth
        height: Math.max(0, root.height - y)
        color: appTheme.surfaceChrome
        clip: true

        Flickable {
            id: viewport
            readonly property bool overflows: height > 0 && contentHeight > height
            readonly property int scrollbarGutter: overflows ? root.inset : 0
            anchors {
                top: parent.top
                left: parent.left
                right: parent.right
                bottom: footer.top
                rightMargin: root.dividerWidth + viewport.scrollbarGutter
                bottomMargin: root.inset
            }
            clip: true
            contentHeight: destinations.implicitHeight
            contentWidth: width
            boundsBehavior: Flickable.StopAtBounds
            flickableDirection: Flickable.VerticalFlick
            HoverHandler { id: viewportHover }
            ScrollBar.vertical: App.AppScrollBar {
                parent: drawer
                anchors {
                    left: viewport.right
                    right: parent.right
                    rightMargin: root.dividerWidth
                    top: viewport.top
                    bottom: viewport.bottom
                }
                verticalPadding: 0
                horizontalPadding: 2
                hoverEnabled: true
                visible: viewport.overflows
                opacity: active || pressed || hovered || viewportHover.hovered || listFocus.activeFocus ? 1 : 0
            }
            FocusScope {
                id: listFocus
                width: viewport.width
                height: destinations.implicitHeight
                Column {
                    id: destinations
                    width: parent.width
                    Repeater {
                        id: mainActions
                        model: root.mainPages
                        Destination {
                            scrollbarGutter: viewport.scrollbarGutter
                            onActiveFocusChanged: {
                                if (!activeFocus)
                                    return
                                if (y < viewport.contentY)
                                    viewport.contentY = y
                                else if (y + height > viewport.contentY + viewport.height)
                                    viewport.contentY = Math.max(0, y + height - viewport.height)
                            }
                        }
                    }
                }
            }
        }
        Column {
            id: footer
            anchors {
                bottom: parent.bottom
                left: parent.left
                right: parent.right
                rightMargin: root.dividerWidth
                bottomMargin: root.inset
            }
            Rectangle {
                x: root.inset
                width: parent.width - 2 * x
                height: root.dividerWidth
                color: appTheme.borderChrome
            }
            Repeater {
                id: footerActions
                model: root.footerPages
                Destination {}
            }
            SidebarAction {
                id: profile
                text: root.profileName || root.switchProfileText
                Accessible.name: root.profileName
                    ? root.switchProfileText + " (" + root.profileName + ")" : root.switchProfileText
                onClicked: root.profileRequested()
                graphic: Rectangle {
                    width: 28
                    height: width
                    radius: width / 2
                    gradient: Gradient {
                        GradientStop { position: 0; color: root.avatarColors[0] || appTheme.borderChrome }
                        GradientStop { position: 1; color: root.avatarColors[1] || appTheme.textDim }
                    }
                    Text {
                        anchors.centerIn: parent
                        text: root.profileInitials
                        textFormat: Text.PlainText
                        color: appTheme.white
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                    }
                }
            }
        }
        Rectangle {
            anchors.right: parent.right
            width: root.dividerWidth
            height: parent.height
            color: appTheme.borderChrome
        }
    }
}
