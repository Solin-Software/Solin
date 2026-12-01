pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

Rectangle {
    id: sidebar

    required property var theme
    required property int railWidth
    required property int rowHeight
    required property int iconSize
    required property var destinations
    required property string selectedDestination
    required property list<string> enabledDestinations
    required property bool profileEnabled
    required property string profileName
    required property bool expanded
    required property bool trapFocus
    required property Item menuButton
    readonly property int actionCount: mainActions.count + footerActions.count + 1

    signal destinationRequested(string destination)
    signal profileRequested()

    color: theme.surfaceChrome
    clip: true

    function actionAt(index: int): ChromeButton {
        if (index < mainActions.count)
            return mainActions.itemAt(index) as ChromeButton
        index -= mainActions.count
        return index < footerActions.count ? footerActions.itemAt(index) as ChromeButton : profile
    }

    function nextAction(start: int, step: int): Item {
        for (let index = start + step; index >= 0 && index < actionCount; index += step) {
            const action = actionAt(index)
            if (action && action.enabled)
                return action
        }
        return menuButton
    }

    function focusCurrent() {
        for (let index = 0; index < actionCount - 1; ++index) {
            const action = actionAt(index)
            if (action && action.selected && action.enabled) {
                action.forceActiveFocus(Qt.OtherFocusReason)
                return
            }
        }
        nextAction(-1, 1).forceActiveFocus(Qt.OtherFocusReason)
    }

    component Destination: ChromeButton {
        id: destination

        required property string route
        required property int actionIndex

        width: parent.width
        height: sidebar.rowHeight
        theme: sidebar.theme
        iconSize: sidebar.iconSize
        iconColumnWidth: sidebar.railWidth
        showLabel: sidebar.expanded
        selected: sidebar.selectedDestination === route
        enabled: sidebar.enabledDestinations.includes(route)
        Accessible.role: Accessible.PageTab
        Accessible.selected: selected
        KeyNavigation.priority: KeyNavigation.BeforeItem
        KeyNavigation.tab: sidebar.trapFocus ? sidebar.nextAction(actionIndex, 1) : null
        KeyNavigation.backtab: sidebar.trapFocus ? sidebar.nextAction(actionIndex, -1) : null
        onClicked: sidebar.destinationRequested(route)
    }

    // Blank drawer space belongs to the drawer, including wheel and secondary clicks.
    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.AllButtons
        onWheel: wheel => { wheel.accepted = true }
    }

    Flickable {
        id: viewport

        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: footer.top
        clip: true
        contentWidth: width
        contentHeight: items.height
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
            id: items
            width: viewport.width

            Repeater {
                id: mainActions
                model: sidebar.destinations.filter(destination => !destination.footer)
                delegate: Destination {
                    required property int index
                    required property var modelData
                    objectName: "desktopDestination_" + route
                    route: modelData.route
                    text: modelData.label
                    glyph: route
                    actionIndex: index
                    onActiveFocusChanged: {
                        if (!activeFocus)
                            return
                        if (y < viewport.contentY)
                            viewport.contentY = y
                        else if (y + height > viewport.contentY + viewport.height)
                            viewport.contentY = y + height - viewport.height
                    }
                }
            }
        }
    }

    Column {
        id: footer
        anchors.bottom: parent.bottom
        width: parent.width

        Rectangle {
            width: parent.width
            height: 1
            color: sidebar.theme.borderChrome
        }

        Repeater {
            id: footerActions
            model: sidebar.destinations.filter(destination => destination.footer)
            delegate: Destination {
                required property int index
                required property var modelData
                objectName: "desktopDestination_" + route
                route: modelData.route
                text: modelData.label
                glyph: route
                actionIndex: mainActions.count + index
            }
        }

        ChromeButton {
            id: profile
            objectName: "desktopProfile"
            width: parent.width
            height: sidebar.rowHeight
            text: sidebar.profileName || qsTranslate("MainWindow", "Switch profile")
            Accessible.name: sidebar.profileName
                ? qsTranslate("MainWindow", "Switch profile") + " (" + sidebar.profileName + ")"
                : text
            glyph: "profile"
            enabled: sidebar.profileEnabled
            theme: sidebar.theme
            iconSize: sidebar.iconSize
            iconColumnWidth: sidebar.railWidth
            showLabel: sidebar.expanded
            KeyNavigation.priority: KeyNavigation.BeforeItem
            KeyNavigation.tab: sidebar.trapFocus ? sidebar.menuButton : null
            KeyNavigation.backtab: sidebar.trapFocus ? sidebar.nextAction(sidebar.actionCount - 1, -1) : null
            onClicked: sidebar.profileRequested()
        }
    }

    Rectangle {
        anchors.right: parent.right
        width: 1
        height: parent.height
        color: sidebar.theme.borderChrome
    }
}
