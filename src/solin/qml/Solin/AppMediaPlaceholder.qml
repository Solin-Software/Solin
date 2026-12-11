pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: placeholder
    property url iconSource
    property bool showBadge: true
    property bool highlighted: false

    radius: 6
    gradient: Gradient {
        GradientStop { position: 0; color: appTheme.accentTint }
        GradientStop { position: 1; color: appTheme.mediaPlaceholder }
    }

    Rectangle {
        anchors.centerIn: parent
        visible: placeholder.showBadge && placeholder.iconSource.toString() !== ""
        width: 40
        height: width
        radius: 11
        color: placeholder.highlighted ? appTheme.hoverStrong : appTheme.surface2
        border.color: appTheme.border
        border.width: 1
        Behavior on color {
            ColorAnimation { duration: 150; easing.type: Easing.OutCubic }
        }

        Image {
            anchors.centerIn: parent
            width: 20
            height: width
            source: placeholder.iconSource
        }
    }
}
