pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

AppPage {
    id: view
    required property list<SettingsCategory> categories
    readonly property real editorWidth: form.width
    trailingGutter: ScrollPolicy.gutter
    readonly property real bodyWidth: width - viewportLeftInset - viewportRightInset - trailingGutter
    readonly property bool compact: bodyWidth < 800

    readonly property string panelTitle: search.active ? qsTr("Search results")
                                                     : categories[selectedIndex]?.title ?? ""
    subtitle: compact && !showingList ? panelTitle : ""
    property int selectedIndex: 0
    property bool categoryOpen: false
    readonly property bool showingList: compact && !categoryOpen && !search.active
    canGoBack: search.active || (compact && categoryOpen)

    onResetRequested: {
        field.text = ""
        categoryOpen = false
        scroll.resetPosition()
    }

    onBackRequested: reason => {
        if (search.active) {
            field.text = ""
            field.focus = false
        } else {
            categoryOpen = false
            navigation.positionViewAtIndex(navigation.currentIndex, ListView.Contain)
        }
        if (reason !== Qt.MouseFocusReason && showingList)
            navigation.forceActiveFocus(Qt.BacktabFocusReason)
    }

    onSelectedIndexChanged: scroll.resetPosition()

    SearchQuery {
        id: search
        query: field.text
        onQueryChanged: scroll.resetPosition()
    }

    findAction: Action {
        onTriggered: {
            field.forceActiveFocus(Qt.ShortcutFocusReason)
            field.selectAll()
        }
    }

    function selectCategory(index: int, keyboard: bool) {
        field.text = ""
        selectedIndex = index
        navigation.currentIndex = index
        categoryOpen = true
        if (compact) {
            navigation.focus = false
            if (keyboard) {
                form.ensurePolished()
                scroll.nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
            }
            scroll.resetPosition()
        }
    }

    headerControls: AppSearchField {
        id: field
        Layout.preferredWidth: Math.min(320, Math.round(view.width * 0.46))
        placeholderText: qsTr("Search all settings")
        Accessible.name: placeholderText
        live: true
        Keys.onEscapePressed: text = ""
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: view.viewportLeftInset
        anchors.rightMargin: view.viewportRightInset
        spacing: Math.max(0, Theme.gutter - ScrollPolicy.gutter)

        SettingsNavigation {
            id: navigation
            Layout.preferredWidth: 238 + ScrollPolicy.gutter
            Layout.fillWidth: view.compact
            Layout.fillHeight: true
            compact: view.compact
            searching: search.active
            visible: !view.compact || view.showingList
            model: view.categories
            selectedIndex: view.selectedIndex
            onChosen: (index, keyboard) => view.selectCategory(index, keyboard)
        }

        ScrollPane {
            id: scroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: !view.showingList
            contentHeight: form.y + form.implicitHeight + Theme.gutter

            ColumnLayout {
                id: form
                anchors.horizontalCenter: parent.horizontalCenter
                width: Math.min(scroll.availableWidth, Theme.formMaxWidth)
                y: Theme.pageSpacing + 4
                spacing: Theme.pageSpacing

                Label {
                    visible: !view.compact
                    Layout.fillWidth: true
                    Layout.preferredHeight: 28
                    verticalAlignment: Text.AlignVCenter
                    text: view.panelTitle
                    font: Typography.panelTitle
                    color: Theme.text
                    elide: Text.ElideRight
                    Accessible.role: Accessible.Heading
                }

                Repeater {
                    model: view.categories
                    delegate: ColumnLayout {
                        id: category
                        required property SettingsCategory modelData
                        required property int index
                        readonly property bool hasResults: children.some(item => item instanceof SettingsGroup && item.shown)
                        visible: hasResults
                        Layout.fillWidth: true
                        spacing: form.spacing

                        Repeater {
                            model: category.modelData.groups.filter(group => group.available)
                            delegate: SettingsGroup {
                                required property SettingsCategory.Group modelData
                                section: modelData
                                categoryName: category.modelData.title
                                selected: view.selectedIndex === category.index
                                filter: search
                                onReveal: item => scroll.positionViewAtChild(item, Flickable.Contain)
                            }
                        }
                    }
                }
                Label {
                    visible: search.active && !form.children.some(item => item instanceof ColumnLayout && item.visible)
                    Layout.fillWidth: true
                    Layout.topMargin: 48
                    horizontalAlignment: Text.AlignHCenter
                    text: qsTr("No settings found. Try a different word.")
                    color: Theme.muted
                    wrapMode: Text.WordWrap
                }
            }
        }
    }
}
