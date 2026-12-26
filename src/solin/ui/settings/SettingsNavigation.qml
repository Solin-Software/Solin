pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

AppListView {
    id: navigation
    required property bool compact
    required property bool searching
    required property int selectedIndex
    signal chosen(int index, bool keyboard)

    framedDelegates: true
    topMargin: Theme.pageSpacing + focusOutset
    spacing: compact ? 10 : 4
    enabled: visible
    activeFocusOnTab: !searching
    keyNavigationEnabled: true
    onActiveFocusChanged: if (!activeFocus && !compact) currentIndex = selectedIndex

    Keys.onReturnPressed: if (currentIndex >= 0) chosen(currentIndex, true)
    Keys.onEnterPressed: if (currentIndex >= 0) chosen(currentIndex, true)

    delegate: ItemDelegate {
        id: link
        required property SettingsCategory modelData
        required property int index
        readonly property bool selected: !navigation.compact && index === navigation.selectedIndex && !navigation.searching
        readonly property string summary: modelData.groups.filter(group => group.available).map(group => group.title).join(" · ")

        width: navigation.availableWidth
        height: navigation.compact ? 76 : 44
        focusPolicy: Qt.NoFocus
        text: modelData.title
        Accessible.description: navigation.compact ? summary : ""
        Accessible.selected: selected
        display: AbstractButton.IconOnly
        icon.source: Theme.icon(modelData.glyph)
        readonly property int glyphSize: navigation.compact ? 20 : 18
        icon.width: glyphSize
        icon.height: glyphSize
        icon.color: navigation.compact || selected ? Theme.accent : Theme.text
        leftPadding: navigation.compact ? 25 : 16
        rightPadding: width - leftPadding - icon.width
        Keys.onSpacePressed: navigation.chosen(index, true)
        onClicked: navigation.chosen(index, false)

        ColumnLayout {
            anchors.left: parent.left
            anchors.leftMargin: navigation.compact ? 68 : 46
            anchors.right: parent.right
            anchors.rightMargin: navigation.compact ? 48 : 12
            anchors.verticalCenter: parent.verticalCenter
            spacing: 3
            Label {
                Layout.fillWidth: true
                text: link.text
                font.pixelSize: navigation.compact ? Typography.row.pixelSize : Typography.body.pixelSize
                font.weight: navigation.compact || link.selected ? Typography.strong.weight : Typography.regular.weight
                color: Theme.text
                elide: Text.ElideRight
                Accessible.ignored: true
            }
            Label {
                Layout.fillWidth: true
                visible: navigation.compact
                text: link.summary
                color: Theme.muted
                font: Typography.secondary
                elide: Text.ElideRight
                Accessible.ignored: true
            }
        }
        Label {
            visible: navigation.compact
            anchors.right: parent.right
            anchors.rightMargin: 20
            anchors.verticalCenter: parent.verticalCenter
            text: "›"
            font: Typography.disclosureGlyph
            color: Theme.muted
            Accessible.ignored: true
        }
        background: HoverSurface {
            radius: navigation.compact ? Theme.radius : 6
            hovered: link.hovered
            highlighted: link.selected || link.down
            baseColor: navigation.compact ? Theme.card : "transparent"
            hoverColor: Theme.hover
            border.color: link.ListView.isCurrentItem && navigation.activeFocus && !link.visualFocus ? Theme.accent
                          : navigation.compact ? Theme.line : "transparent"
            Rectangle {
                visible: navigation.compact
                x: 16
                anchors.verticalCenter: parent.verticalCenter
                width: 38
                height: width
                radius: 8
                color: Theme.tint
            }
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                height: 20
                width: 3
                radius: 2
                color: Theme.accent
                visible: link.selected
            }
        }
    }
}
