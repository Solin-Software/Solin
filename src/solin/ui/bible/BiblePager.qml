pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

RowLayout {
    id: pager
    required property string prefix
    required property int page
    required property int pageCount
    required property bool busy
    readonly property alias description: counter.text
    signal requested(int number)

    spacing: 8
    ButtonNavigation {
        id: movement
        buttons: [previous, next]
        columns: buttons.length
    }
    component PageButton: IconButton {
        required property int direction
        ink: enabled ? Theme.text : palette.buttonText
        focusPolicy: movement.tabStop === this ? Qt.TabFocus : Qt.NoFocus
        Keys.onPressed: event => movement.handle(event)
        onClicked: {
            // Both arrows are disabled while the next frame is rendered.
            if (activeFocus) counter.forceActiveFocus(Qt.TabFocusReason)
            pager.requested(pager.page + direction)
        }
    }
    PageButton {
        id: previous
        objectName: pager.prefix + "Previous"
        direction: -1
        text: qsTranslate("PlayerBar", "Previous")
        glyph: "chevron-left"
        enabled: !pager.busy && pager.page > 1
    }
    Label {
        id: counter
        readonly property bool turning: pager.busy
        onTurningChanged: {
            if (!turning && activeFocus)
                Qt.callLater(() => {
                    if (counter.activeFocus) movement.tabStop?.forceActiveFocus(Qt.TabFocusReason)
                })
        }
        objectName: pager.prefix + "PageCount"
        Layout.minimumWidth: 100
        font.features: Typography.tabular.features
        horizontalAlignment: Text.AlignHCenter
        text: pager.pageCount > 0 ? qsTranslate("BiblePreview", "Page %1 of %2").arg(pager.page).arg(pager.pageCount) : "—"
    }
    PageButton {
        id: next
        objectName: pager.prefix + "Next"
        direction: 1
        text: qsTranslate("PlayerBar", "Next")
        glyph: "chevron-right"
        enabled: !pager.busy && pager.page < pager.pageCount
    }
}
