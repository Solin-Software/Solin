pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

AppPage {
    id: page
    required property var automation
    required property var keys
    maximumContentWidth: Theme.formMaxWidth
    trailingGutter: ScrollPolicy.gutter
    subtitle: qsTr("Automations")
    title: qsTr("Shortcuts and controls")
    findAction: Action {
        onTriggered: {
            search.forceActiveFocus(Qt.ShortcutFocusReason)
            search.selectAll()
        }
    }
    headerControls: AppSearchField {
        id: search
        Layout.preferredWidth: Math.min(300, Math.round(page.width * 0.4))
        placeholderText: tabs.currentIndex ? qsTr("Search events or shortcuts") : qsTr("Search actions or shortcuts")
        Accessible.name: placeholderText
        live: true
        Keys.onEscapePressed: text = ""
    }
    subheader: PageTabs {
        id: tabs
        titles: [qsTr("Receive"), qsTr("Send")]
        onCurrentIndexChanged: search.text = ""
    }

    SearchQuery { id: query; query: search.text }
    AutomationLabels { id: labels; keys: page.keys }

    component Panel: AutomationPanel {
        store: page.automation
        strings: labels
        filter: query
        onClearSearch: search.text = ""
    }
    TabPanels {
        anchors.fill: parent
        anchors.leftMargin: page.viewportLeftInset
        anchors.rightMargin: page.viewportRightInset
        anchors.topMargin: Theme.pageSpacing
        currentIndex: tabs.currentIndex
        Panel { incoming: true }
        Panel { incoming: false }
    }
}
