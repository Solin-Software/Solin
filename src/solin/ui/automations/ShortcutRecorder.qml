pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

AbstractButton {
    id: recorder
    required property var keys
    required property string sequence
    // Key names come from Qt, so the binding follows the language explicitly.
    property string valueLabel: Qt.uiLanguage && keys.display(sequence)
    property string hint: qsTr("Press a key combination")
    required property bool acceptable
    signal captured(string chord)
    signal confirmed()

    property bool listening: false
    property int modifiers: Qt.NoModifier
    property bool incomplete: false
    readonly property string captureHelp: incomplete
        ? qsTr("If another app uses this shortcut, close it and try again.") : ""
    readonly property string status: listening ? qsTr("Listening…")
                                              : sequence ? qsTr("Record again") : qsTr("Record shortcut")
    implicitHeight: 82
    hoverEnabled: true
    Accessible.name: status
    Accessible.description: captureHelp || chord.text

    function begin() {
        forceActiveFocus(Qt.OtherFocusReason)
        listening = activeFocus
    }

    function modifier(key: int): int {
        switch (key) {
        case Qt.Key_Control: return Qt.ControlModifier
        case Qt.Key_Alt: return Qt.AltModifier
        case Qt.Key_Shift: return Qt.ShiftModifier
        case Qt.Key_Meta: return Qt.MetaModifier
        default: return Qt.NoModifier
        }
    }

    onClicked: begin()
    onActiveFocusChanged: {
        if (!activeFocus)
            listening = false
        else if (focusReason === Qt.TabFocusReason || focusReason === Qt.BacktabFocusReason)
            listening = true
    }
    onListeningChanged: if (!listening) {
        modifiers = Qt.NoModifier
        incomplete = false
    }
    Keys.onShortcutOverride: event => event.accepted = listening
    Keys.onPressed: event => {
        if ([Qt.Key_Escape, Qt.Key_Tab, Qt.Key_Backtab].includes(event.key))
            return
        if ([Qt.Key_Return, Qt.Key_Enter].includes(event.key) && event.modifiers === Qt.NoModifier) {
            event.accepted = true
            if (!event.isAutoRepeat) {
                if (acceptable)
                    confirmed()
                else
                    begin()
            }
            return
        }
        if (!listening)
            return
        event.accepted = true
        if (event.isAutoRepeat)
            return
        incomplete = false
        const flag = modifier(event.key)
        if (flag) {
            modifiers |= flag
            return
        }
        const value = keys.encode(event.key, event.modifiers)
        if (!value)
            return
        modifiers = Qt.NoModifier
        captured(value)
        // Keep listening after a conflict so the next chord replaces it immediately.
        listening = !acceptable
    }
    Keys.onReleased: event => {
        if (!listening || event.isAutoRepeat || !modifiers)
            return
        // Qt may still include the released key in event.modifiers.
        modifiers &= ~modifier(event.key)
        incomplete = !modifiers
    }

    background: HoverSurface {
        radius: Theme.radius
        border.width: recorder.activeFocus ? 2 : 1
        border.color: recorder.activeFocus ? recorder.palette.accent : recorder.palette.mid
        hovered: recorder.hovered
        highlighted: recorder.listening
        highlightColor: Qt.alpha(recorder.palette.accent, 0.08)
    }
    contentItem: ColumnLayout {
        spacing: 3
        RowLayout {
            Layout.alignment: Qt.AlignHCenter | Qt.AlignBottom
            spacing: 7
            Rectangle {
                visible: recorder.listening
                implicitWidth: 8
                implicitHeight: 8
                radius: 4
                color: recorder.palette.accent
                SequentialAnimation on opacity {
                    running: recorder.listening && Theme.motion
                    loops: Animation.Infinite
                    NumberAnimation { from: 1; to: 0.45; duration: 680; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.45; to: 1; duration: 680; easing.type: Easing.InOutSine }
                }
            }
            Label {
                text: recorder.status
                color: recorder.palette.accent
                font: Typography.strong
                Accessible.ignored: true
            }
        }
        Label {
            id: chord
            Layout.alignment: Qt.AlignHCenter | Qt.AlignTop
            text: recorder.keys.modifiers(recorder.modifiers) || recorder.valueLabel || recorder.hint
            font: Typography.groupTitle
            color: recorder.palette.text
            Accessible.ignored: true
        }
    }
}
