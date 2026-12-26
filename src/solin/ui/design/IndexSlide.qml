import QtQuick

Translate {
    id: offset
    required property int currentIndex
    required property bool viewVisible
    property int previousIndex: -1

    Component.onCompleted: previousIndex = currentIndex
    onCurrentIndexChanged: {
        if (previousIndex >= 0 && currentIndex >= 0 && viewVisible && Theme.motion) {
            slide.from = currentIndex > previousIndex ? 16 : -16
            slide.restart()
        }
        previousIndex = currentIndex
    }

    readonly property NumberAnimation slide: NumberAnimation {
        target: offset
        property: "x"
        to: 0
        duration: Theme.fast
        easing.type: Easing.OutCubic
    }
}
