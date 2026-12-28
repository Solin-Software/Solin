pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

GridView {
    id: grid
    required property var catalog
    readonly property bool books: !catalog.book
    readonly property bool verses: catalog.chapter > 0
    readonly property var selected: catalog.selected
    property var extra: []
    property var disabledVerses: new Set()
    readonly property int firstEnabled: nextEnabled(0, 1)
    readonly property int anchor: catalog.anchor
    readonly property int columns: Math.max(1, Math.floor((width - rightMargin) / (books ? 146 : 50)))
    property bool keyboard: false

    model: books ? catalog.books : verses ? catalog.verses : catalog.chapters
    rightMargin: ScrollPolicy.gutter
    cellWidth: Math.max(1, Math.floor((width - rightMargin) / columns))
    cellHeight: 46
    clip: true
    cacheBuffer: cellHeight
    reuseItems: true
    keyNavigationEnabled: !disabledVerses.size
    activeFocusOnTab: firstEnabled >= 0 || activeFocus
    boundsBehavior: Flickable.StopAtBounds
    acceptedButtons: ScrollPolicy.dragButtons
    highlightMoveDuration: Theme.fast
    ScrollBar.vertical: VerticalScrollBar {}

    function nextEnabled(start: int, step: int): int {
        for (let i = start; i >= 0 && i < count; i += step) {
            if (!disabledVerses.size || !disabledVerses.has(model[i])) return i
        }
        return -1
    }

    onModelChanged: {
        currentIndex = firstEnabled
        positionViewAtBeginning()
    }
    onFirstEnabledChanged: {
        if (currentIndex < 0 || disabledVerses.has(model[currentIndex])) currentIndex = firstEnabled
    }
    onActiveFocusChanged: {
        keyboard = activeFocus
        if (activeFocus && firstEnabled >= 0) {
            if (currentIndex < 0) currentIndex = firstEnabled
            positionViewAtIndex(currentIndex, GridView.Contain)
        }
    }
    PointHandler {
        onActiveChanged: if (active) grid.keyboard = false
    }
    Keys.onPressed: event => {
        keyboard = true
        if (verses && event.matches(StandardKey.SelectAll)) {
            if (firstEnabled >= 0) catalog.selectAll()
        } else if (event.key === Qt.Key_Home) currentIndex = firstEnabled
        else if (event.key === Qt.Key_End) currentIndex = nextEnabled(count - 1, -1)
        else if (disabledVerses.size) {
            let step
            switch (event.key) {
            case Qt.Key_Left: step = -1; break
            case Qt.Key_Right: step = 1; break
            case Qt.Key_Up: step = -columns; break
            case Qt.Key_Down: step = columns; break
            default: return
            }
            const next = nextEnabled(currentIndex + step, step)
            if (next >= 0) currentIndex = next
        } else return
        event.accepted = true
    }

    delegate: AbstractButton {
        id: tile
        required property int index
        required property var modelData
        readonly property int number: modelData.number ?? modelData
        readonly property bool selected: grid.verses && grid.selected.includes(number)
        readonly property bool additional: grid.verses && grid.extra.includes(number)
        readonly property bool outlined: activeFocus && grid.keyboard
        enabled: !grid.disabledVerses.has(number)
        width: grid.cellWidth
        height: grid.cellHeight
        padding: 6
        hoverEnabled: true
        focusPolicy: Qt.NoFocus
        text: modelData.title ?? number.toLocaleString(Qt.locale(), "f", 0)
        Accessible.name: text
        Accessible.selected: selected
        Accessible.description: additional ? grid.catalog.coverage : ""
        ToolTip.visible: (hovered || outlined) && label.truncated
        ToolTip.delay: 500
        ToolTip.text: text
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
        onClicked: {
            grid.currentIndex = index
            if (grid.books) grid.catalog.selectBook(number)
            else if (grid.verses) grid.catalog.selectVerse(number)
            else grid.catalog.selectChapter(number)
        }

        background: Rectangle {
            color: "transparent"
            radius: Theme.radius
            border.width: tile.outlined ? 2 : 0
            border.color: Theme.highContrast ? tile.palette.text : Theme.text

            HoverSurface {
                anchors.fill: parent
                anchors.margins: 3
                radius: 5
                hovered: tile.hovered
                baseColor: Theme.highContrast ? tile.palette.button : tile.enabled ? Theme.inputFill : Theme.inputDisabled
                highlighted: tile.selected || tile.additional || tile.down
                highlightColor: Theme.highContrast ? (tile.selected ? tile.palette.highlight : tile.palette.button)
                                                   : tile.selected ? Theme.accent : Theme.tint
                border.color: Theme.highContrast ? tile.palette.text : tile.additional ? Theme.accent : Theme.line
                border.width: tile.additional ? 2 : tile.selected ? 0 : 1

                Rectangle {
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: 3
                    visible: tile.selected
                    width: grid.anchor === tile.number ? 5 : 14
                    height: grid.anchor === tile.number ? 5 : 2
                    radius: height / 2
                    color: label.color
                }
            }
        }
        contentItem: Label {
            id: label
            text: tile.text
            textFormat: Text.PlainText
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            font: tile.selected ? Typography.bodyStrong : Typography.body
            color: !tile.enabled ? tile.palette.disabled.buttonText
                 : Theme.highContrast ? (tile.selected ? tile.palette.highlightedText : tile.palette.buttonText)
                                      : tile.selected ? Theme.accentText : Theme.text
            elide: Text.ElideRight
            Accessible.ignored: true
        }
    }
}
