pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import "../design"

Item {
    id: detail
    required property var editor
    required property var scene
    readonly property string sceneId: scene?.id ?? ""
    required property bool horizontal
    property bool windowCommands: false
    property bool detachable: false
    signal detachRequested()

    // With no controls, a shallow bottom dock can put both outputs beside a full-height picture.
    readonly property bool both: !editor.isRoomEditor && editor.operator.cardMode === "both"
    readonly property bool wide: horizontal && !controls.available
    readonly property real previewWidth: {
        if (!horizontal)
            return width
        if (wide)
            return Math.min(width * 0.42, height * 16 / 9)
        return Math.max(0, Math.min(380, width * 0.4, width - 336))
    }

    SceneFeed {
        id: feed
        objectName: "detailPreview"
        editor: detail.editor
        sceneId: detail.sceneId
        width: detail.previewWidth
        height: {
            if (detail.wide)
                return detail.height
            const reserved = !detail.horizontal && controls.available ? 162 : 0
            return Math.max(0, Math.min(width * 9 / 16, detail.height - routes.height - 8 - reserved))
        }
    }
    RowLayout {
        id: routes
        x: detail.wide ? feed.width + 12 : 0
        y: detail.wide ? (detail.height - height) / 2 : feed.height + 8
        readonly property real available: detail.wide ? detail.width - x : detail.previewWidth
        readonly property bool compact: available < (detail.both ? 316 : 188)
        width: Math.min(available, implicitWidth)
        spacing: 4
        SceneRoute {
            objectName: "detailProjection"
            visible: detail.both
            Layout.minimumWidth: 0
            compact: routes.compact
            editor: detail.editor
            scene: detail.scene
            bus: "projection"
        }
        SceneRoute {
            objectName: "detailProgram"
            Layout.minimumWidth: 0
            compact: routes.compact
            editor: detail.editor
            scene: detail.scene
            bus: "program"
        }
        IconButton {
            objectName: "detachScene"
            visible: detail.detachable
            enabled: detail.editor.operator.ready
            glyph: "open"
            text: qsTr("Open in a new window")
            onClicked: detail.detachRequested()
        }
    }

    QuickPtz {
        id: controls
        windowCommands: detail.windowCommands
        editor: detail.editor
        sceneId: detail.sceneId
        horizontal: detail.horizontal
        visible: available
        x: horizontal ? feed.width + 12 : 0
        y: horizontal ? 0 : routes.y + routes.height + 12
        width: Math.max(0, detail.width - x)
        height: Math.max(0, detail.height - y)
    }
}
