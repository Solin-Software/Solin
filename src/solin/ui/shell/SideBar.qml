pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import "../design"

Item {
    id: rail
    required property string footerDescription
    required property string footerText
    signal footerRequested(Item button)
    required property Component footerIcon
    required property list<Section> sections
    required property SidebarLayout layout
    required property int selected
    property bool expanded: false
    property bool overlayReady: true
    readonly property bool blocked: (Window.window as InteractionWindow)?.popupBlocking ?? false
    readonly property int openWidth: 264
    readonly property int labelInset: Theme.rail + 8
    readonly property real reveal: (panel.width - Theme.rail) / (openWidth - Theme.rail)
    signal navigate(int index, bool keyboard)

    readonly property list<QtObject> rows: layout.rows
    function groupButton(group: SectionGroup): Destination {
        return entries.itemAt(rows.indexOf(group)) as Destination
    }
    onExpandedChanged: Qt.callLater(view.revealSelection)

    ButtonNavigation {
        id: destinations
        preferredIndex: buttons.findIndex(button => button.visible && (button as Entry)?.current)
        // Asynchronous delegates can enter the child list out of visual order.
        buttons: [...column.children, ...footerArea.children].filter(item => item instanceof Entry)
                    .sort((a, b) => a.navigationIndex - b.navigationIndex)
    }

    width: Theme.rail

    SectionFlyout {
        id: flyout
        sections: rail.sections
        layout: rail.layout
        selected: rail.selected
        overlayReady: rail.overlayReady
        onNavigate: (index, keyboard) => rail.navigate(index, keyboard)
    }

    Shortcut {
        sequence: "Escape"
        enabled: rail.enabled && rail.expanded && !rail.blocked
        onActivated: {
            rail.expanded = false
            menuButton.forceActiveFocus(Qt.ShortcutFocusReason)
        }
    }

    component Entry: ItemDelegate {
        id: entry
        required property string glyph
        property string activeGlyph: glyph
        property bool current: false
        property int navigationIndex: rail.rows.length
        property bool nested: false
        readonly property int iconSize: nested ? 20 : 24
        property bool highlightedRow: false
        property bool arrow: false
        KeyNavigation.tab: !rail.expanded ? null : entry === menuButton ? destinations.tabStop : menuButton
        KeyNavigation.backtab: KeyNavigation.tab
        implicitHeight: nested ? 44 : 48
        width: parent.width
        focusPolicy: destinations.tabStop === entry ? Qt.TabFocus : Qt.NoFocus
        Keys.onPressed: event => destinations.handle(event)
        display: AbstractButton.IconOnly
        leftPadding: nested ? rail.labelInset : 0
        rightPadding: width - leftPadding - (nested ? iconSize : Theme.rail)
        leftInset: 0
        rightInset: 0
        topInset: 0
        bottomInset: 0
        icon.source: glyph ? Theme.icon(current ? activeGlyph : glyph) : ""
        icon.color: current ? Theme.accent : hovered || visualFocus ? Theme.text : Theme.muted
        icon.width: iconSize
        icon.height: iconSize
        font: Typography.body
        Accessible.name: text
        Accessible.selected: current

        ToolTip.visible: !rail.expanded && !rail.blocked && hovered && !view.moving
        ToolTip.delay: 450
        ToolTip.text: text

        // Reveal a fixed-width label without re-eliding it at every animation frame.
        Label {
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.leftMargin: rail.labelInset + (entry.nested ? entry.iconSize + 12 : 0)
            anchors.verticalCenter: parent.verticalCenter
            width: rail.openWidth - anchors.leftMargin - (entry.arrow ? 52 : entry.nested ? 40 : 20)
            text: entry.text
            color: Theme.text
            font: entry.nested && entry.current ? Typography.bodyStrong : entry.font
            elide: Text.ElideRight
            opacity: rail.reveal
            Accessible.ignored: true
        }

        background: HoverSurface {
            hovered: entry.hovered
            highlighted: entry.down || entry.highlightedRow
            highlightColor: entry.down ? Theme.tint : Theme.hover
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                x: entry.nested ? entry.leftPadding - 16 : 0
                width: entry.nested ? 3 : 4
                height: entry.nested ? 20 : 26
                radius: entry.nested ? 2 : 0
                color: Theme.accent
                visible: entry.current
            }
        }
    }

    component Destination: Entry {
        id: row
        required property QtObject modelData
        required property int index
        readonly property Section section: modelData as Section
        readonly property SectionGroup group: modelData as SectionGroup
        readonly property SectionGroup owner: rail.layout.groupOf(section)
        readonly property string attention: section ? section.attention : unfolded ? ""
            : rail.layout.members(group).filter(item => item.attention).map(item => item.attention).join(", ")
        readonly property bool unfolded: !!group && (rail.expanded ? group.expanded : flyout.visible && flyout.parent === row)
        navigationIndex: section?.bottom ? rail.rows.length + 1 + index : index
        text: section?.title ?? group.title
        glyph: section?.glyph ?? group.glyph
        activeGlyph: section?.activeGlyph ?? glyph
        nested: !!owner
        visible: !owner || (rail.expanded && owner.expanded)
        current: section ? rail.sections[rail.selected] === section
                         : !unfolded && rail.layout.groupOf(rail.sections[rail.selected]) === group
        highlightedRow: unfolded || (nested && current)
        arrow: !!group
        Accessible.description: attention
        Accessible.expandable: !!group
        Accessible.expanded: unfolded

        onActiveFocusChanged: if (activeFocus && !section?.bottom) view.reveal(row)
        function toggleGroup() {
            if (rail.expanded) {
                group.expanded = !group.expanded
                if (group.expanded) Qt.callLater(view.revealGroup, row)
            } else {
                flyout.showGroup(row, group, visualFocus)
            }
        }
        Keys.onRightPressed: event => {
            event.accepted = !!group && !event.modifiers
            if (!event.accepted || event.isAutoRepeat) return
            if (!unfolded) toggleGroup()
            if (rail.expanded)
                entries.itemAt(index + 1)?.forceActiveFocus(Qt.TabFocusReason)
        }
        Keys.onLeftPressed: event => {
            event.accepted = !event.modifiers && (nested || unfolded)
            if (!event.accepted || event.isAutoRepeat) return
            if (nested) rail.groupButton(owner)?.forceActiveFocus(Qt.BacktabFocusReason)
            else group.expanded = false
        }
        onClicked: {
            if (group) {
                toggleGroup()
                return
            }
            const keyboard = visualFocus
            rail.navigate(rail.sections.indexOf(section), keyboard)
            if (nested && keyboard)
                rail.groupButton(owner)?.forceActiveFocus(Qt.ShortcutFocusReason)
        }
        IconImage {
            visible: row.arrow
            x: rail.openWidth - 36
            anchors.verticalCenter: parent.verticalCenter
            source: row.arrow ? Theme.icon("chevron-down") : ""
            color: Theme.muted
            width: 16
            height: 16
            opacity: rail.reveal
            rotation: row.unfolded ? 180 : 0
            Behavior on rotation { NumberAnimation { duration: Theme.fast } }
        }
        Rectangle {
            visible: !!row.attention
            width: 10
            height: 10
            x: row.nested ? rail.openWidth - 33 : Theme.rail / 2 + 6
            y: row.nested ? (row.height - height) / 2 : 8
            radius: 5
            color: Theme.accent
            border.color: Theme.frame
        }
    }

    Pane {
        id: panel
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: rail.expanded && rail.overlayReady ? rail.openWidth : rail.width
        padding: 0
        clip: true
        wheelEnabled: true
        hoverEnabled: true
        background: Rectangle { color: Theme.frame }
        KeyNavigation.tab: rail.expanded ? menuButton : null
        KeyNavigation.backtab: rail.expanded ? destinations.tabStop : null
        Behavior on width {
            NumberAnimation { duration: Theme.motion ? 200 : 0; easing.type: Easing.OutCubic }
        }
        Entry {
            id: menuButton
            width: parent.width
            height: Theme.pageHeaderHeight
            focusPolicy: Qt.StrongFocus
            text: rail.expanded ? qsTr("Collapse menu") : qsTr("Expand menu")
            glyph: "menu"
            Accessible.role: Accessible.Button
            Accessible.expandable: true
            Accessible.expanded: rail.expanded
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onClicked: {
                rail.expanded = !rail.expanded
                if (!activeFocus)
                    forceActiveFocus(Qt.MouseFocusReason)
            }
        }
        Rectangle {
            anchors.bottom: menuButton.bottom
            width: parent.width
            height: 1
            color: Theme.line
        }

        ScrollPane {
            id: view
            anchors.top: menuButton.bottom
            anchors.bottom: footerArea.top
            width: parent.width
            contentWidth: width
            contentHeight: column.height
            function reveal(item: Item) {
                if (!item || !item.visible || item.parent !== column) return
                column.forceLayout()
                const top = item.y
                const end = top + item.height
                if (top < contentY) contentY = top
                else if (end > contentY + height) contentY = end - height
            }
            function revealSelection() {
                const item = destinations.tabStop as Destination
                if (!item) return
                if (item.nested)
                    revealGroup(rail.groupButton(item.owner))
                else
                    reveal(item)
            }
            function revealGroup(entry: Destination) {
                let last = entry.index
                while (rail.layout.groupOf(rail.rows[last + 1] as Section) === entry.group) ++last
                reveal(entries.itemAt(last))
                reveal(entry)
            }
            onHeightChanged: Qt.callLater(revealSelection)
            Column {
                id: column
                width: view.width
                Repeater {
                    id: entries
                    model: rail.rows
                    Destination {}
                }
            }
        }
        Column {
            id: footerArea
            anchors.bottom: parent.bottom
            width: parent.width
            Entry {
                id: footer
                arrow: true
                glyph: ""
                text: rail.footerText
                onClicked: rail.footerRequested(footer)
                Accessible.role: Accessible.Button
                Accessible.description: rail.footerDescription
                Label {
                    x: rail.openWidth - 28
                    anchors.verticalCenter: parent.verticalCenter
                    text: "›"
                    color: Theme.muted
                    font: Typography.leadStrong
                    opacity: rail.reveal
                    Accessible.ignored: true
                }
                Loader {
                    x: (Theme.rail - width) / 2
                    anchors.verticalCenter: parent.verticalCenter
                    sourceComponent: rail.footerIcon
                }
            }
            Repeater {
                model: rail.sections.filter(section => section.bottom)
                Destination {}
            }
        }
    }
}
