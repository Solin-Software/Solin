import QtQuick
import QtQuick.Controls
import "../design"

FocusScope {
    id: page
    default property alias contentData: body.data
    property alias contentColor: body.color
    readonly property Item header: heading
    property string title
    property alias titleBadge: heading.titleBadge
    property alias titleContent: heading.titleContent
    property alias subtitle: heading.subtitle
    property alias actions: heading.actions
    property alias secondaryActions: heading.secondaryActions
    property alias leadingControls: heading.leadingControls
    property alias headerControls: heading.controls
    property alias subheader: heading.subheader
    property real maximumContentWidth: Infinity
    property real trailingGutter: 0
    readonly property real centeringInset: Math.max(0, Math.ceil((width - maximumContentWidth) / 2))
    readonly property real viewportLeftInset: Math.max(Theme.pageInset, centeringInset)
    readonly property real viewportRightInset: Math.max(0, viewportLeftInset - trailingGutter)
    property Action findAction
    property list<string> pageShortcuts
    property bool canGoBack: false
    property bool overlayReady: true
    property bool retainOnSectionChange: true
    signal resetRequested()
    signal backRequested(int reason)

    // Keep the header's space while hidden so scroll views retain their end position.
    PageHeader {
        id: heading
        width: page.width
        title: page.title
        horizontalInset: Math.max(Theme.pageHeaderInset, page.centeringInset)
    }

    Rectangle {
        id: body
        anchors.top: heading.bottom
        anchors.bottom: parent.bottom
        width: parent.width
        color: "transparent"
    }
}
