import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ToolButton {
    required property bool horizontal
    required property real panelWidth
    required property string glyph
    required property string destination
    required property bool live
    readonly property bool compact: horizontal && panelWidth < 840

    Layout.preferredWidth: compact ? 34 : horizontal ? 118 : 160
    Layout.preferredHeight: 34
    Layout.fillWidth: !horizontal
    Layout.minimumWidth: 0
    icon.source: Theme.icon(glyph)
    icon.color: live ? Theme.accent : Theme.muted
    icon.width: 16
    icon.height: 16
    horizontalPadding: 5
    display: compact ? AbstractButton.IconOnly : AbstractButton.TextBesideIcon
    font: Typography.secondary
    Accessible.name: qsTranslate("ScenePanel", "Locate %1 · %2").arg(destination).arg(text)
    ToolTip.visible: hovered || visualFocus
    ToolTip.delay: 500
    ToolTip.text: Accessible.name
}
