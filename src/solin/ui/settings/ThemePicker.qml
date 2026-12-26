pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

RowLayout {
    id: picker
    required property int selectedScheme
    signal chosen(int scheme)

    uniformCellSizes: true
    spacing: 12
    readonly property ThemeColors lightColors: ThemeColors { dark: false }
    readonly property ThemeColors darkColors: ThemeColors { dark: true }

    ButtonNavigation {
        id: movement
        buttons: [systemChoice, lightChoice, darkChoice]
        columns: buttons.length
        preferredIndex: buttons.findIndex(item => (item as Preview).selected)
    }

    component Preview: AbstractButton {
        id: choice
        required property int scheme
        readonly property bool selected: picker.selectedScheme === scheme
        readonly property ThemeColors leftColors: scheme === Qt.Dark ? picker.darkColors : picker.lightColors
        readonly property ThemeColors rightColors: scheme === Qt.Light ? picker.lightColors : picker.darkColors
        readonly property color detailColor: Qt.alpha(rightColors.muted, 0.45)
        Layout.fillWidth: true
        Layout.preferredHeight: 136
        focusPolicy: movement.tabStop === choice ? Qt.TabFocus : Qt.NoFocus
        Keys.onPressed: event => movement.handle(event)
        Accessible.checkable: true
        Accessible.checked: selected
        onClicked: picker.chosen(scheme)

        background: HoverSurface {
            hovered: choice.hovered
            baseColor: Theme.card
            hoverColor: Theme.tint
            border.color: choice.visualFocus ? Theme.text : choice.selected ? Theme.accent : Theme.line
            border.width: choice.selected || choice.visualFocus ? 2 : 1
            radius: Theme.radius
        }
        contentItem: ColumnLayout {
            spacing: 8
            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.margins: 12
                Layout.bottomMargin: 0
                radius: 5
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.499; color: choice.leftColors.frame }
                    GradientStop { position: 0.5; color: choice.rightColors.frame }
                }
                Rectangle {
                    width: parent.width * 0.74
                    height: parent.height * 0.70
                    anchors.centerIn: parent
                    radius: 5
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.499; color: choice.leftColors.card }
                        GradientStop { position: 0.5; color: choice.rightColors.card }
                    }
                    Column {
                        x: 10
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 6
                        width: parent.width - x * 2
                        Rectangle { width: parent.width * 0.38; height: 6; radius: 3; color: choice.leftColors.accent }
                        Rectangle { width: parent.width; height: 4; radius: 2; color: choice.detailColor }
                        Rectangle { width: parent.width * 0.70; height: 4; radius: 2; color: choice.detailColor }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.leftMargin: 14
                Layout.rightMargin: 12
                Layout.bottomMargin: 12
                Label {
                    Layout.fillWidth: true
                    text: choice.text
                    color: Theme.text
                    font: Typography.strong
                }
                Rectangle {
                    visible: choice.selected
                    implicitWidth: 16
                    implicitHeight: 16
                    radius: 8
                    color: Theme.card
                    border.width: 5
                    border.color: Theme.accent
                }
            }
        }
    }

    Preview { id: systemChoice; scheme: Qt.Unknown; text: qsTr("System") }
    Preview { id: lightChoice; scheme: Qt.Light; text: qsTr("Light") }
    Preview { id: darkChoice; scheme: Qt.Dark; text: qsTr("Dark") }
}
