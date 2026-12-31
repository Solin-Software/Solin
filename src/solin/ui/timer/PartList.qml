pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl as ControlsImpl
import QtQuick.Layouts
import "../design"
import "../design/ContextKeys.js" as ContextKeys
import "../design/Duration.js" as Duration

ColumnLayout {
    id: root
    required property var timer
    readonly property var summary: timer.summary
    readonly property bool narrow: width < 465
    readonly property int cell: narrow ? 60 : 84
    readonly property int sectionIndent: narrow ? 8 : 12
    readonly property int tail: 42
    readonly property bool slim: width < 358
    signal editPart(var row)
    signal confirm(string action, var row)
    signal configure()
    signal sectionAction(string action, var section)
    readonly property bool canEditSections: !!summary.custom && !summary.running
        && !timer.busy && timer.error !== "schedule_stale"
    spacing: 0

    function canStep(row: var, delta: int): bool {
        if (timer.busy || !row.count) return false
        return delta > 0 ? row.count < row.maximum : row.count > row.minimum && !summary.running
    }

    function step(row: var, delta: int) {
        if (!canStep(row, delta)) return
        if (delta < 0 && row.confirmRemoval) confirm("shrink", row)
        else timer.resizeSection(row.key, row.count + delta, summary.revision)
    }

    RowLayout {
        Layout.fillWidth: true
        Layout.rightMargin: ScrollPolicy.gutter
        Layout.preferredHeight: 36
        spacing: 0
        Label {
            Layout.leftMargin: 10
            Layout.fillWidth: true
            color: Theme.muted
            font: Typography.secondaryStrong
            text: qsTr("Part")
        }
        component Heading: Label {
            Layout.preferredWidth: root.cell
            horizontalAlignment: Text.AlignRight
            color: Theme.muted
            font: Typography.secondaryStrong
            elide: Text.ElideRight
        }
        Heading { visible: !root.slim; text: qsTr("Planned") }
        Heading { text: root.slim ? qsTr("Time") : qsTr("Result") }
        Item { Layout.preferredWidth: root.tail }
    }

    Rectangle { Layout.fillWidth: true; Layout.rightMargin: ScrollPolicy.gutter; implicitHeight: 1; color: Theme.line }

    AppListView {
        id: list
        objectName: "timerParts"
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumHeight: 0
        model: root.timer.rows
        reuseItems: true
        framedDelegates: true
        activeFocusOnTab: count > 0
        keyNavigationEnabled: true
        highlightMoveDuration: Theme.fast
        highlightRangeMode: ListView.NoHighlightRange
        Keys.onReturnPressed: (currentItem as PartRow)?.choose()
        Keys.onEnterPressed: (currentItem as PartRow)?.choose()
        Keys.onSpacePressed: (currentItem as PartRow)?.choose()
        Keys.onPressed: event => {
            const row = (currentItem as PartRow)?.entry
            const arrow = event.key === Qt.Key_Left || event.key === Qt.Key_Right
            const sign = event.key === Qt.Key_Minus || event.key === Qt.Key_Plus
            const modifiers = event.modifiers & ~Qt.KeypadModifier
            if (row?.count && ((arrow && !modifiers) || (sign && !(modifiers & ~Qt.ShiftModifier)))) {
                event.accepted = true
                if (!event.isAutoRepeat)
                    root.step(row, event.key === Qt.Key_Left || event.key === Qt.Key_Minus ? -1 : 1)
            } else if ((event.key === Qt.Key_Right && !modifiers)
                       || ContextKeys.matches(event)) {
                (currentItem as PartRow)?.menu()
                event.accepted = true
            }
        }
        transform: IndexSlide {
            currentIndex: root.summary.weekIndex ?? -1
            viewVisible: list.visible
        }
        Connections {
            target: root.timer
            property string previousKey: ""
            function onPlanChanged() {
                if (actions.visible) actions.close()
                if (sectionActions.visible) sectionActions.close()
                if (stepActions.visible) stepActions.close()
            }
            function onSelectionChanged() {
                const key = root.timer.selected.key ?? ""
                if (key === previousKey) return
                previousKey = key
                const i = root.timer.selectedIndex
                if (i < 0 || i === list.currentIndex) return
                list.currentIndex = i
                if (root.summary.running) list.positionViewAtIndex(i, ListView.Contain)
            }
        }
        delegate: PartRow {}
        component PartRow: Item {
            id: delegate
            required property var entry
            required property int index
            readonly property bool selected: !entry.heading && entry.key === root.timer.selected.key
            readonly property bool running: entry.state === "running"
            readonly property bool stopped: entry.state === "stopped"
            readonly property bool overtime: running ? !!root.timer.live.overrun : stopped && entry.result > entry.target
            readonly property color accent: entry.hue >= 0
                ? Qt.hsla(entry.hue / 360, 0.64, Theme.dark ? 0.69 : 0.34, 1)
                : entry.color || Theme.accent
            width: list.availableWidth
            height: entry.heading ? 44 : 46
            function choose() {
                list.currentIndex = index
                if (!entry.heading && !root.summary.running) root.timer.select(entry.key)
                else menu()
            }
            readonly property bool hasMenu: !entry.heading || (root.summary.custom ? root.canEditSections : !!entry.count)
            function menu(point) {
                if (!hasMenu) return
                list.currentIndex = index
                const popup = !entry.heading ? actions : root.summary.custom ? sectionActions : stepActions
                popup.row = entry
                popup.popup(delegate, point?.x ?? Math.max(0, width - popup.width), point?.y ?? height)
            }
            Loader {
                anchors.fill: parent
                sourceComponent: delegate.entry.heading ? section : part
            }
            Component {
                id: section
                RowLayout {
                    spacing: 8
                    ContextHandler {
                        parent: delegate
                        enabled: delegate.hasMenu
                        excluded: [sectionMore, stepper]
                        onRequested: position => delegate.menu(position)
                    }
                    Item { Layout.preferredWidth: 2 }
                    SectionIcon {
                        name: delegate.entry.icon
                        visible: name !== "none"
                        color: delegate.accent
                    }
                    Label {
                        text: delegate.entry.title
                        Layout.fillWidth: true
                        color: delegate.accent
                        font: Typography.bodyStrong
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        Accessible.role: Accessible.Heading
                    }
                    Loader {
                        id: sectionMore
                        active: !!root.summary.custom
                        visible: active
                        sourceComponent: IconButton {
                            glyph: "more"
                            ink: Theme.muted
                            text: qsTr("Actions for %1").arg(delegate.entry.title)
                            focusPolicy: Qt.NoFocus
                            enabled: root.canEditSections
                            onClicked: delegate.menu()
                        }
                    }
                    Loader {
                        id: stepper
                        active: !!delegate.entry.count
                        visible: active
                        sourceComponent: RowLayout {
                            spacing: 2
                            IconButton {
                                objectName: "removePart_" + delegate.entry.key
                                glyph: "minus"
                                text: qsTr("Remove last part")
                                focusPolicy: Qt.NoFocus
                                enabled: root.canStep(delegate.entry, -1)
                                onClicked: root.step(delegate.entry, -1)
                            }
                            Label {
                                Layout.preferredWidth: 24
                                horizontalAlignment: Text.AlignHCenter
                                font: Typography.bodyStrong
                                color: delegate.accent
                                text: delegate.entry.count ?? ""
                                Accessible.name: qsTr("Number of parts") + " · " + text
                            }
                            IconButton {
                                objectName: "addPart_" + delegate.entry.key
                                glyph: "add"
                                text: qsTr("Add one part")
                                focusPolicy: Qt.NoFocus
                                enabled: root.canStep(delegate.entry, 1)
                                onClicked: root.step(delegate.entry, 1)
                            }
                        }
                    }
                }
            }
            Component {
                id: part
                Item {
                    HoverSurface {
                        anchors.fill: parent
                        anchors.margins: 1
                        radius: 5
                        hovered: hit.hovered
                        highlighted: delegate.selected
                        Rectangle {
                            visible: delegate.selected
                            anchors.verticalCenter: parent.verticalCenter
                            width: 3
                            height: 24
                            radius: 1.5
                            color: Theme.accent
                        }
                    }
                    AbstractButton {
                        id: hit
                        objectName: "timerRow_" + delegate.entry.key
                        anchors.fill: parent
                        anchors.rightMargin: root.tail
                        hoverEnabled: true
                        focusPolicy: Qt.NoFocus
                        Accessible.name: delegate.entry.title + " · " + Duration.format(delegate.entry.planned)
                        Accessible.description: delegate.running ? qsTr("In progress") : delegate.stopped ? qsTr("Completed") : ""
                        Accessible.selected: delegate.selected
                        onClicked: if (!gestures.held) delegate.choose()
                        ContextHandler {
                            id: gestures
                            onRequested: position => delegate.menu(position)
                        }
                        contentItem: RowLayout {
                            spacing: 0
                            Item {
                                Layout.leftMargin: delegate.entry.inSection ? root.sectionIndent : 0
                                Layout.preferredWidth: delegate.entry.number ? 28 : 36
                                Layout.preferredHeight: 18
                                Loader {
                                    anchors.centerIn: parent
                                    active: delegate.running || delegate.stopped
                                    width: delegate.running ? 14 : 18
                                    height: width
                                    sourceComponent: ControlsImpl.IconImage {
                                        sourceSize: Qt.size(width, height)
                                        source: Theme.icon(delegate.running ? "play" : "check")
                                        color: delegate.overtime ? Theme.recording : delegate.running ? Theme.accent : Theme.muted
                                        Accessible.ignored: true
                                    }
                                }
                            }
                            Label {
                                visible: !!delegate.entry.number
                                Layout.preferredWidth: Math.max(20, implicitWidth)
                                Layout.rightMargin: 6
                                horizontalAlignment: Text.AlignRight
                                text: delegate.entry.number ? delegate.entry.number + "." : ""
                                font: Typography.secondaryStrong
                                color: delegate.selected ? Theme.accent : Theme.muted
                            }
                            Label {
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                text: delegate.entry.title
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                                font: delegate.selected ? Typography.bodyStrong : Typography.body
                                color: Theme.text
                                ToolTip.visible: truncated && hit.hovered
                                ToolTip.delay: 500
                                ToolTip.text: text
                            }
                            Column {
                                visible: !root.slim
                                Layout.preferredWidth: root.cell
                                Label {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignRight
                                    text: Duration.format(delegate.entry.planned)
                                    font: Typography.tabular
                                    color: Theme.muted
                                }
                                Label {
                                    width: parent.width
                                    visible: delegate.entry.target !== delegate.entry.planned
                                    horizontalAlignment: Text.AlignRight
                                    text: qsTr("Target %1").arg(Duration.format(delegate.entry.target))
                                    font: Typography.timestamp
                                    color: Theme.accent
                                }
                            }
                            Label {
                                Layout.preferredWidth: root.cell
                                horizontalAlignment: Text.AlignRight
                                font: Typography.tabular
                                text: delegate.running ? Duration.format(root.timer.live.elapsed ?? 0)
                                    : delegate.stopped ? Duration.format(delegate.entry.result)
                                    : root.slim ? Duration.format(delegate.entry.planned) : "—"
                                color: delegate.overtime ? Theme.recording : delegate.running ? Theme.accent
                                      : delegate.stopped ? Theme.text : Theme.muted
                            }
                        }
                    }
                    IconButton {
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        glyph: "more"
                        ink: Theme.muted
                        focusPolicy: Qt.NoFocus
                        text: qsTr("Actions for %1").arg(delegate.entry.title)
                        onClicked: delegate.menu()
                    }
                }
            }
            Rectangle {
                visible: list.activeFocus && delegate.ListView.isCurrentItem
                anchors.fill: parent
                radius: 6
                color: "transparent"
                border.width: 2
                border.color: Theme.accent
            }
        }

        Button {
            anchors.centerIn: parent
            visible: !!root.summary.custom && list.count === 0
            text: qsTr("Add parts")
            onClicked: root.configure()
        }
    }

    component RowMenu: AppMenu {
        property var row: ({})
    }

    RowMenu {
        id: sectionActions
        MenuItem {
            objectName: "editCustomSection"
            text: qsTranslate("CustomStructure", "Edit section")
            enabled: root.canEditSections
            onTriggered: root.sectionAction("edit", sectionActions.row)
        }
        MenuItem {
            objectName: "addCustomSectionPart"
            text: qsTranslate("CustomStructure", "Add part to section")
            enabled: root.canEditSections
            onTriggered: root.sectionAction("addPart", sectionActions.row)
        }
        MenuSeparator {}
        MenuItem {
            objectName: "deleteCustomSection"
            text: sectionActions.row.childCount ? qsTranslate("CustomStructure", "Empty the section before deleting it")
                                                : qsTranslate("CustomStructure", "Delete")
            enabled: root.canEditSections && sectionActions.row.childCount === 0
            onTriggered: root.sectionAction("delete", sectionActions.row)
        }
    }

    RowMenu {
        id: actions
        MenuItem {
            text: actions.row.state === "running" ? qsTr("Stop") : actions.row.state === "stopped" ? qsTr("Restart") : qsTr("Start")
            onTriggered: {
                if (actions.row.state === "running") root.timer.stop()
                else if (actions.row.state === "stopped") root.confirm("restart", actions.row)
                else root.timer.start(actions.row.key)
            }
        }
        MenuItem {
            text: qsTr("Edit part…")
            onTriggered: root.editPart(actions.row)
        }
        MenuSeparator {}
        MenuItem {
            text: qsTr("Reset this part")
            enabled: actions.row.state === "stopped"
            onTriggered: root.confirm("reset", actions.row)
        }
    }

    RowMenu {
        id: stepActions
        MenuItem {
            text: qsTr("Add one part")
            enabled: root.canStep(stepActions.row, 1)
            onTriggered: root.step(stepActions.row, 1)
        }
        MenuItem {
            text: qsTr("Remove last part")
            enabled: root.canStep(stepActions.row, -1)
            onTriggered: root.step(stepActions.row, -1)
        }
    }
}
