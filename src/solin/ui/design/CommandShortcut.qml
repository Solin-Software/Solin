import QtQuick

Shortcut {
    required property Command command
    required property bool active
    context: Qt.WindowShortcut
    enabled: active && command.enabled && !!sequence
    autoRepeat: false
    onActivated: command.trigger()
}
