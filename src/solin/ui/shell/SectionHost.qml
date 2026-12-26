pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

StackLayout {
    id: host
    required property bool retiring
    required property list<Section> sections
    // Stay empty until the owner chooses the initial section, so that no other page loads.
    currentIndex: -1
    readonly property SectionStack currentStack: itemAt(currentIndex) as SectionStack
    readonly property AppPage currentPage: currentStack?.page ?? null

    function returnToRoot(index: int) {
        const target = itemAt(index) as SectionStack
        if (target.depth > 1)
            target.popToIndex(0, StackView.Immediate)
    }

    Repeater {
        model: host.sections
        delegate: SectionStack {}
    }

    component SectionStack: StackView {
        id: stack
        required property Section modelData
        readonly property AppPage page: (currentItem === root ? root.item : currentItem) as AppPage
        focus: StackLayout.isCurrentItem

        initialItem: Loader {
            id: root
            active: stack.StackLayout.isCurrentItem || item !== null
            asynchronous: !host.retiring
            sourceComponent: stack.modelData.page
        }

        pushEnter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Theme.fast } }
        pushExit: Transition { NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Theme.fast } }
        popEnter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Theme.fast } }
        popExit: Transition { NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Theme.fast } }
    }
}
