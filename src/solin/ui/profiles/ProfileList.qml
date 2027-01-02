pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/ContextKeys.js" as ContextKeys

AppListView {
    id: list
    required property string activeId
    property bool managing: false
    signal chosen(var profile)
    signal options(var profile, Item anchor, point position)
    property bool spacious: false
    readonly property int rowHeight: spacious ? 64 : 52
    readonly property real rowsHeight: rowHeight * count + topMargin + bottomMargin
    implicitHeight: rowsHeight
    Layout.rightMargin: -focusOutset
    snapMode: ListView.SnapToItem
    // Size the viewport in whole rows. Keep the focused item in view when the
    // popup is constrained after opening or the window shrinks.
    function heightFor(limit: real): real {
        const margins = topMargin + bottomMargin
        const rows = Math.max(1, Math.floor((limit - margins) / rowHeight))
        return Math.min(count, rows) * rowHeight + margins
    }

    function revealCurrent() {
        if (currentIndex < 0) return
        if (currentIndex === 0) positionViewAtBeginning()
        else if (currentIndex === count - 1) positionViewAtEnd()
        else positionViewAtIndex(currentIndex, ListView.Contain)
    }

    onHeightChanged: if (activeFocus) revealCurrent()
    focus: true
    activeFocusOnTab: true
    keyNavigationEnabled: true
    highlightMoveDuration: Theme.faster
    highlightMoveVelocity: -1
    framedDelegates: true
    Accessible.name: qsTr("Profiles")
    Keys.onReturnPressed: event => activate(event)
    Keys.onEnterPressed: event => activate(event)
    Keys.onSpacePressed: event => activate(event)
    Keys.onPressed: event => {
        if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
            currentIndex = event.key === Qt.Key_Home ? 0 : count - 1
            revealCurrent()
            event.accepted = true
        }
    }

    function activate(event: KeyEvent) {
        if (!event.isAutoRepeat && currentIndex >= 0) chosen(model[currentIndex])
    }

    Rectangle {
        id: surface
        visible: !list.managing
        parent: list
        z: -1
        x: list.focusOutset
        y: list.topMargin
        width: list.width - 2 * list.focusOutset - (list.rowsHeight > list.height ? ScrollPolicy.gutter : 0)
        height: list.height - list.topMargin - list.bottomMargin
        color: Theme.card
        radius: Theme.radius
        border.color: Theme.line
    }

    delegate: ItemDelegate {
        id: row
        required property var modelData
        required property int index
        readonly property bool active: list.activeId === modelData.key
        width: surface.width
        leftPadding: list.spacious ? 16 : 12
        rightPadding: list.managing ? 6 : leftPadding
        height: list.rowHeight
        focusPolicy: Qt.NoFocus
        highlighted: ListView.isCurrentItem && list.activeFocus
        Accessible.name: modelData.name
        Accessible.selected: active
        Accessible.description: active ? qsTr("Current profile") : ""
        Keys.onPressed: event => {
            if (list.managing && ContextKeys.matches(event)) {
                more.click()
                event.accepted = true
            }
        }
        function showOptions(position: point) {
            list.currentIndex = index
            list.options(modelData, row, position)
        }
        ContextHandler {
            id: gestures
            enabled: list.managing
            excluded: [more]
            onRequested: position => row.showOptions(position)
        }
        onClicked: {
            if (gestures.held) return
            list.currentIndex = index
            list.chosen(modelData)
        }

        background: HoverSurface {
            radius: Theme.radius
            hovered: row.hovered
            highlighted: row.down
            border.color: row.highlighted && !row.visualFocus ? Theme.accent : "transparent"
            border.width: 2
            Rectangle {
                visible: row.y - list.contentY > list.topMargin && !row.highlighted
                anchors.left: parent.left
                anchors.leftMargin: name.x + row.leftPadding
                anchors.right: parent.right
                anchors.rightMargin: row.rightPadding
                height: 1
                color: Theme.line
            }
        }
        contentItem: RowLayout {
            spacing: 12
            Monogram {
                initials: row.modelData.initials
                implicitWidth: list.spacious ? 40 : 32
            }
            Label {
                id: name
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: row.modelData.name
                textFormat: Text.PlainText
                font: list.spacious ? Typography.rowStrong : Typography.bodyStrong
                color: Theme.text
                elide: Text.ElideMiddle
                Accessible.ignored: true
                ToolTip.visible: truncated && row.hovered && !more.hovered
                ToolTip.text: text
            }
            CheckMark {
                visible: row.active
                color: Theme.accent
            }
            IconButton {
                id: more
                visible: list.managing
                glyph: "more"
                focusPolicy: Qt.NoFocus
                text: qsTranslate("HeaderActions", "More actions")
                Accessible.name: text + " " + row.modelData.name
                onClicked: row.showOptions(mapToItem(row, 0, height))
            }
            Label {
                visible: !list.managing && !row.active
                text: "›"
                color: Theme.muted
                font: Typography.disclosureGlyph
                Accessible.ignored: true
            }
        }
    }
}
