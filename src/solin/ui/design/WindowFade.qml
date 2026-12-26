import QtQuick

// Animate the native window, keeping the scene and its texture attached until dismissal.
NumberAnimation {
    required property Window host
    property bool enabled: true
    readonly property bool animated: enabled && Theme.motion
        && ["windows", "cocoa", "xcb"].includes(Qt.platform.pluginName)
    signal dismissed()

    target: host
    property: "opacity"
    duration: to === 1 ? 480 : 380
    easing.type: to === 1 ? Easing.OutCubic : Easing.InCubic
    Component.onCompleted: if (animated) host.opacity = 0
    onAnimatedChanged: if (!animated && running) complete()
    onFinished: if (to === 0) dismissed()

    function setShown(shown: bool) {
        const end = shown ? 1 : 0
        if (running && to === end)
            return
        stop()
        if (!animated || host.opacity === end) {
            if (shown)
                host.opacity = 1
            else
                dismissed()
            return
        }
        from = host.opacity
        to = end
        start()
    }
}
