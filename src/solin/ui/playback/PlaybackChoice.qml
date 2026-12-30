pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

ToolButton {
    id: choice
    required property string title
    required property var options
    required property real currentValue
    required property bool emphasized
    signal chosen(real value)

    readonly property int selectedIndex: options.findIndex(option => option.value === currentValue)
    readonly property var selected: options[selectedIndex]
    readonly property string glyph: selected?.glyph ?? ""
    text: selected?.label ?? ""
    display: glyph ? AbstractButton.IconOnly : AbstractButton.TextOnly
    icon.source: glyph ? Theme.icon(glyph) : ""
    icon.width: 20
    icon.height: 20
    icon.color: !enabled ? palette.disabled.buttonText : emphasized ? Theme.accent : Theme.muted
    readonly property color labelColor: emphasized ? Theme.accent : Theme.text
    palette.active.buttonText: labelColor
    palette.inactive.buttonText: labelColor
    font: Typography.secondaryStrong
    leftPadding: 0
    rightPadding: 0
    implicitWidth: glyph ? 36 : 50
    implicitHeight: 36
    down: pressed || menu.visible
    Accessible.name: title + " · " + text
    ToolTip.text: Accessible.name
    ToolTip.visible: hovered && !menu.visible
    ToolTip.delay: 500
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()
    onEnabledChanged: if (!enabled && menu.visible) menu.close()
    onClicked: {
        const keyboard = visualFocus
        // The style animates height and can leave it mid-transition after Escape.
        menu.popup((width - menu.width) / 2, -menu.implicitHeight - 6)
        if (keyboard)
            (choices.objectAt(selectedIndex) as MenuItem)?.forceActiveFocus(Qt.TabFocusReason)
    }

    AppMenu {
        id: menu
        margins: 8
        width: Math.max(168, heading.implicitWidth + leftPadding + rightPadding)
        title: choice.title
        Label {
            id: heading
            text: choice.title
            font: Typography.secondaryStrong
            color: Theme.muted
            padding: 8
            leftPadding: 14
            rightPadding: 14
            enabled: false
            Accessible.role: Accessible.Heading
        }
        AppMenu.Items {
            id: choices
            target: menu
            offset: 1
            model: choice.options
            delegate: MenuItem {
                required property var modelData
                text: modelData.label
                icon.source: modelData.glyph ? Theme.icon(modelData.glyph) : ""
                checkable: true
                autoExclusive: true
                checked: modelData.value === choice.currentValue
                onTriggered: choice.chosen(modelData.value)
            }
        }
    }
}
