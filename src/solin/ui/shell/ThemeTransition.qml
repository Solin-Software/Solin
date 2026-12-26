pragma ComponentBehavior: Bound
import QtQuick
import "../design"

Loader {
    id: transition
    required property Item target
    property int scheme: Qt.Unknown
    anchors.fill: target
    active: false

    function apply(value: int, animate: bool) {
        // Retire any pending capture before previewing another choice or changing profiles.
        active = false
        scheme = value === Qt.Light || value === Qt.Dark ? value : Qt.Unknown
        if (animate && Theme.motion && target.visible && target.Window.window?.visible
                && target.GraphicsInfo.api !== GraphicsInfo.Software)
            active = true
        else
            Application.styleHints.colorScheme = scheme
    }

    sourceComponent: ShaderEffectSource {
        sourceItem: transition.target
        live: false
        Component.onCompleted: scheduleUpdate()
        onScheduledUpdateCompleted: {
            Application.styleHints.colorScheme = transition.scheme
            fade.start()
        }
        NumberAnimation on opacity {
            id: fade
            running: false
            from: 1
            to: 0
            duration: 220
            easing.type: Easing.OutQuad
            onFinished: transition.active = false
        }
    }
}
