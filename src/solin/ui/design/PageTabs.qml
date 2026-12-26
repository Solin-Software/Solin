pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Templates as T

T.TabBar {
    id: tabs
    required property list<string> titles
    property list<int> disabledIndices: []
    signal activated(int index)
    signal populated()
    Layout.fillWidth: true
    Layout.minimumWidth: 0
    implicitHeight: 46
    contentHeight: availableHeight

    ButtonNavigation {
        id: movement
        buttons: tabs.contentChildren
        columns: tabs.count
        preferredIndex: tabs.currentIndex
    }

    contentItem: ListView {
        id: strip
        model: tabs.contentModel
        currentIndex: tabs.currentIndex
        orientation: ListView.Horizontal
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.AutoFlickIfNeeded
        acceptedButtons: ScrollPolicy.dragButtons
        keyNavigationEnabled: false
        clip: true
        highlightMoveDuration: Theme.fast
        highlightResizeDuration: Theme.fast
        highlight: Item {
            z: 2 // Keep the indicator above the pressed tab's background.
            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 3
                radius: 1.5
                color: Theme.accent
            }
        }
    }

    Repeater {
        model: tabs.titles.length
        onItemAdded: if (tabs.count === tabs.titles.length) tabs.populated()
        TabButton {
            id: button
            required property int index
            // Incubation may create the last tab first. Start at the first model item.
            checked: index === 0
            enabled: !tabs.disabledIndices.includes(index)
            onClicked: tabs.activated(index)
            text: tabs.titles[index]
            width: implicitWidth
            horizontalPadding: 16
            padding: 0
            leftInset: 0
            rightInset: 0
            topInset: 0
            bottomInset: 0
            focusPolicy: movement.tabStop === button ? Qt.TabFocus : Qt.NoFocus
            Keys.onPressed: event => movement.handle(event)
            onActiveFocusChanged: if (activeFocus) strip.positionViewAtIndex(index, ListView.Contain)
            Accessible.selected: checked
            contentItem: Label {
                text: button.text
                font: Typography.bodyStrong
                color: !button.enabled ? palette.buttonText : button.checked ? Theme.accent : button.hovered ? Theme.text : Theme.muted
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                Accessible.ignored: true
            }
            background: HoverSurface {
                hovered: button.hovered
                highlighted: button.down
            }
        }
    }
}
