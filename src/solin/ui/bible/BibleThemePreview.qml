pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Item {
    id: panel
    required property var editor
    required property bool adjusting
    readonly property var spec: editor.spec
    readonly property bool lateral: ["side", "end"].includes(spec.placement)
    readonly property bool movable: lateral || spec.vertical !== "group"
    readonly property bool ready: editor.ready && !editor.busy && preview.status === Image.Ready
    readonly property real ratio: editor.aspectRatio > 0 ? editor.aspectRatio : 16 / 9

    Image {
        id: preview
        objectName: "bibleEditorPreview"
        anchors.centerIn: parent
        anchors.verticalCenterOffset: -(controls.height + 8) / 2
        width: Math.min(panel.width, Math.max(0, panel.height - controls.height - 8) * panel.ratio)
        height: width / panel.ratio
        source: panel.editor.preview
        cache: false
        mipmap: true
        Accessible.role: Accessible.Graphic
        Accessible.name: qsTranslate("PlaybackPreview", "Preview")

        Accessible.description: controls.description
        HoverHandler { id: hover }

        Rectangle {
            id: margins
            readonly property real inset: preview.width * panel.spec.margin_x
            // The side containing the reference uses a margin relative to its own width.
            readonly property bool leadingBand: panel.lateral && panel.editor.dividerPosition < 0.5
            anchors.fill: parent
            anchors.leftMargin: leadingBand ? inset * panel.spec.split : inset
            anchors.rightMargin: panel.lateral && !leadingBand ? inset * panel.spec.split : inset
            anchors.topMargin: preview.height * panel.spec.margin_y
            anchors.bottomMargin: anchors.topMargin
            visible: panel.ready && (hover.hovered || divider.visualFocus || pointer.dragging || panel.adjusting)
            color: "transparent"
            border.color: "#BFFFFFFF"
            Rectangle {
                anchors.fill: parent
                anchors.margins: -1
                color: "transparent"
                border.color: "#80000000"
            }
        }

        Control {
            id: divider
            objectName: "bibleEditorDivider"
            readonly property real position: pointer.dragging ? pointer.draft : panel.editor.dividerPosition
            readonly property bool highlighted: pointer.containsMouse || pointer.dragging || visualFocus
            visible: panel.ready && panel.movable
            enabled: visible
            focusPolicy: Qt.StrongFocus
            width: panel.lateral ? 24 : preview.width
            height: panel.lateral ? preview.height : 24
            x: panel.lateral ? Math.round(preview.width * position - width / 2) : 0
            y: panel.lateral ? 0 : Math.round(preview.height * position - height / 2)
            Accessible.role: Accessible.Slider
            Accessible.name: qsTranslate("BibleThemeEditor", "Divider")
            Accessible.onIncreaseAction: move(0.01)
            Accessible.onDecreaseAction: move(-0.01)
            background: null

            function move(step: real) {
                panel.editor.moveDivider(Math.max(0, Math.min(1, position + step)))
            }

            Keys.onPressed: event => {
                if (event.key === Qt.Key_Escape && pointer.dragging)
                    pointer.dragging = false
                else if (event.key === (panel.lateral ? Qt.Key_Left : Qt.Key_Up))
                    move(-0.01)
                else if (event.key === (panel.lateral ? Qt.Key_Right : Qt.Key_Down))
                    move(0.01)
                else
                    return
                event.accepted = true
            }

            Rectangle {
                anchors.centerIn: parent
                visible: divider.highlighted || hover.hovered
                width: panel.lateral ? 3 : parent.width
                height: panel.lateral ? parent.height : 3
                color: "#E6FFFFFF"
                border.color: "#99000000"
            }
            Rectangle {
                anchors.centerIn: parent
                width: panel.lateral ? 14 : 40
                height: panel.lateral ? 40 : 14
                radius: 7
                color: Theme.highContrast ? palette.window : Theme.card
                border.color: divider.highlighted ? Theme.accent : Theme.muted
                border.width: divider.highlighted ? 2 : 1
                DividerGrip {
                    anchors.centerIn: parent
                    horizontal: !panel.lateral
                    width: horizontal ? 22 : 2
                    height: horizontal ? 2 : 22
                    active: divider.highlighted
                }
            }
            MouseArea {
                id: pointer
                anchors.fill: parent
                hoverEnabled: true
                preventStealing: true
                cursorShape: panel.lateral ? Qt.SizeHorCursor : Qt.SizeVerCursor
                property bool dragging: false
                property real draft
                property real offset

                function fraction(mouse: MouseEvent): real {
                    const point = mapToItem(preview, mouse.x, mouse.y)
                    return panel.lateral ? point.x / preview.width : point.y / preview.height
                }

                onPressed: mouse => {
                    divider.forceActiveFocus(Qt.MouseFocusReason)
                    draft = divider.position
                    offset = fraction(mouse) - draft
                    dragging = true
                }
                onPositionChanged: mouse => {
                    if (dragging)
                        draft = Math.max(0, Math.min(1, fraction(mouse) - offset))
                }
                onReleased: {
                    if (dragging && draft !== panel.editor.dividerPosition)
                        panel.editor.moveDivider(draft)
                    dragging = false
                }
                onCanceled: dragging = false
            }
        }
    }

    BiblePager {
        id: controls
        anchors.horizontalCenter: preview.horizontalCenter
        anchors.top: preview.bottom
        anchors.topMargin: 8
        prefix: "bibleEditor"
        page: panel.editor.page
        pageCount: panel.editor.pageCount
        busy: panel.editor.previewBusy || panel.editor.busy
        onRequested: number => panel.editor.setPage(number)
    }

    ProgressBar {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        visible: panel.editor.busy || panel.editor.previewBusy
        indeterminate: visible
        Accessible.name: qsTranslate("PlaybackPreview", "Preview")
    }
}
