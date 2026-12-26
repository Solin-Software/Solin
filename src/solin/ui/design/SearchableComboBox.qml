pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ComboBox {
    id: combo
    required model
    property real minimumPopupWidth: 224
    property bool grouped: false
    property bool searchCodes: true
    property string searchPlaceholder: qsTr("Search")
    signal chosen(string code)

    textRole: "label"
    valueRole: "code"
    wheelEnabled: false

    // Keep the committed value under the caller's control, including for type-ahead.
    Keys.onUpPressed: popup.open()
    Keys.onDownPressed: popup.open()
    Keys.onReturnPressed: popup.open()
    Keys.onEnterPressed: popup.open()
    Keys.onPressed: event => {
        if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
            popup.open()
            results.currentIndex = event.key === Qt.Key_End ? results.count - 1 : 0
            event.accepted = true
        } else if (event.text.charCodeAt(0) > Qt.Key_Space) {
            event.accepted = true
            if (!(event.modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))) {
                popup.open()
                field.text = event.text
            }
        }
    }

    popup: AppFlyout {
        id: panel
        readonly property real gap: 4
        // Leave enough space for Qt to flip the popup above the control.
        readonly property real room: ((Overlay.overlay?.height ?? 0) - combo.height) / 2 - margins - gap
        x: combo.width - width
        y: combo.height + gap
        width: Math.min(Math.max(combo.width, combo.minimumPopupWidth),
                        Math.max(0, (Overlay.overlay?.width ?? 0) - 2 * margins))
        margins: 8
        leftPadding: margins
        rightPadding: margins
        topPadding: margins
        bottomPadding: margins
        enter: null
        exit: null
        onOpened: {
            results.resetHighlight()
            field.contentItem.forceActiveFocus(Qt.PopupFocusReason)
        }
        onClosed: field.text = ""

        SearchQuery {
            id: search
            query: field.text
        }

        contentItem: ColumnLayout {
            id: column
            spacing: 6

            AppSearchField {
                id: field
                Layout.fillWidth: true
                placeholderText: combo.searchPlaceholder
                Accessible.name: placeholderText
                Accessible.description: results.currentItem?.Accessible.name ?? empty.text
                live: true
                Keys.onEscapePressed: panel.close()
                Keys.onUpPressed: results.decrementCurrentIndex()
                Keys.onDownPressed: results.incrementCurrentIndex()
                Keys.onReturnPressed: results.choose(results.currentIndex)
                Keys.onEnterPressed: results.choose(results.currentIndex)
            }

            AppListView {
                id: results
                readonly property real rowHeight: Math.max(36, metrics.height + 12)
                readonly property real room: panel.room - panel.topPadding - panel.bottomPadding
                                             - field.implicitHeight - column.spacing
                Layout.fillWidth: true
                Layout.preferredHeight: combo.grouped
                    ? Math.min(9, combo.count + new Set(combo.model.map(option => option.group)).size) * rowHeight
                    : Math.min(6, Math.max(1, combo.count)) * rowHeight
                Layout.maximumHeight: combo.grouped ? Math.max(2, Math.floor(room / rowHeight)) * rowHeight
                                                    : Math.max(rowHeight, room)
                keyNavigationEnabled: false
                highlightFollowsCurrentItem: false
                model: search.active ? combo.model.filter(option =>
                    search.matches([option.label, option.group, option.aliases,
                                    combo.searchCodes ? option.code : ""].join(" "))) : combo.model
                section.property: combo.grouped ? "group" : ""
                // Qt pins an empty heading when the list has no sections.
                section.labelPositioning: combo.grouped
                    ? ViewSection.InlineLabels | ViewSection.CurrentLabelAtStart : ViewSection.InlineLabels
                // A pinned heading must also intercept clicks on the rows scrolling beneath it.
                section.delegate: Pane {
                    id: heading
                    required property string section
                    width: results.availableWidth
                    height: results.rowHeight
                    padding: 0
                    leftPadding: 12
                    Accessible.role: Accessible.Heading
                    Accessible.name: section
                    contentItem: Label {
                        font: Typography.secondaryStrong
                        color: Theme.highContrast ? palette.text : Theme.muted
                        text: heading.section
                        textFormat: Text.PlainText
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                        Accessible.ignored: true
                    }
                    background: Rectangle {
                        visible: !results.atYBeginning && heading.y <= results.contentY
                        color: Theme.highContrast ? panel.palette.window : panel.palette.toolTipBase
                    }
                }
                onModelChanged: resetHighlight()
                onCurrentIndexChanged: positionViewAtIndex(currentIndex, ListView.Contain)

                function resetHighlight() {
                    currentIndex = count ? Math.max(0, model.findIndex(option => option.code === combo.currentValue)) : -1
                }

                function choose(index: int) {
                    if (index < 0 || index >= count)
                        return
                    const code = model[index].code
                    panel.close()
                    combo.chosen(code)
                }

                FontMetrics { id: metrics; font: combo.font }

                delegate: ItemDelegate {
                    id: row
                    required property var modelData
                    required property int index
                    readonly property bool selected: modelData.code === combo.currentValue
                    width: combo.grouped || combo.count * height > results.height
                           ? results.availableWidth : results.width
                    height: results.rowHeight
                    text: modelData.shortLabel ?? modelData.label
                    Accessible.name: modelData.label
                    rightPadding: 32
                    ToolTip.visible: hovered && metrics.advanceWidth(text) > availableWidth
                    ToolTip.delay: 600
                    ToolTip.text: text
                    focusPolicy: Qt.NoFocus
                    highlighted: ListView.isCurrentItem
                    Accessible.selected: selected
                    onClicked: results.choose(index)

                    CheckMark {
                        anchors.right: parent.right
                        anchors.rightMargin: 12
                        anchors.verticalCenter: parent.verticalCenter
                        visible: row.selected
                    }
                }

                Label {
                    id: empty
                    anchors.centerIn: parent
                    visible: results.count === 0
                    text: qsTr("No results")
                }
            }
        }
    }
}
