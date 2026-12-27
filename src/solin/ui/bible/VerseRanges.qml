pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts
import "../design"

ListView {
    id: ranges
    required property var catalog
    required property string prefix
    readonly property string hint: catalog.anchor
        ? qsTranslate("BiblePicker", "Select the last verse or select %1 again to keep it separate.").arg(catalog.anchor)
        : qsTranslate("BiblePicker", "Select a verse, then select another to mark a range.")
    signal emptied()

    objectName: prefix + "Ranges"
    Layout.fillWidth: true
    Layout.minimumWidth: 0
    Layout.preferredHeight: 44
    orientation: ListView.Horizontal
    model: ranges.catalog.intervals
    clip: true
    leftMargin: 4
    rightMargin: 4
    spacing: 6
    boundsBehavior: Flickable.StopAtBounds
    acceptedButtons: ScrollPolicy.dragButtons
    activeFocusOnTab: count > 0
    highlightMoveDuration: Theme.fast
    ScrollBar.horizontal: ScrollBar { policy: ScrollBar.AsNeeded }
    delegate: FocusScope {
        id: entry
        required property int index
        required property string modelData
        width: tag.implicitWidth
        height: ranges.height
        EditDialog.ActionButton {
            id: tag
            objectName: ranges.prefix + "Range"
            anchors.verticalCenter: parent.verticalCenter
            focus: true
            focusPolicy: Qt.NoFocus
            text: entry.modelData
            leftPadding: 12
            rightPadding: 10
            implicitWidth: contentItem.implicitWidth + leftPadding + rightPadding
            contentItem: RowLayout {
                spacing: 8
                Label {
                    text: tag.text
                    color: tag.palette.buttonText
                    font.features: Typography.tabular.features
                    Accessible.ignored: true
                }
                IconImage {
                    source: Theme.icon("close")
                    sourceSize: Qt.size(14, 14)
                    color: tag.palette.buttonText
                    Accessible.ignored: true
                }
            }
            Accessible.name: qsTranslate("BiblePicker", "Remove %1").arg(tag.text)
            onClicked: {
                const previous = entry.index
                ranges.catalog.removeInterval(previous)
                if (ranges.count) ranges.currentIndex = Math.min(previous, ranges.count - 1)
                else ranges.emptied()
            }
        }
    }
}
