import QtQuick

// A target owns admission and execution. The view only supplies its input scope.
Command {
    required property var target
    enabled: target?.availableCommands.includes(key) ?? false
    onTriggered: target.execute(key)
}
