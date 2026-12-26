pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

AppListView {
    id: list
    required property string emptyMessage
    required property bool loading
    property bool retryAvailable
    signal retry()
    Layout.fillWidth: true
    Layout.fillHeight: true
    Layout.minimumHeight: 0
    spacing: 4
    topMargin: 4
    bottomMargin: Theme.pageInset
    reuseItems: true
    // A search can replace the entire edition on each keystroke. Recycle visible
    // delegates without incubating offscreen rows for obsolete indices.
    cacheBuffer: 0
    onCountChanged: if (count && currentIndex < 0) currentIndex = 0
    activeFocusOnTab: activeFocus || count > 0
    keyNavigationEnabled: true
    highlightMoveDuration: Theme.faster
    highlightMoveVelocity: -1
    Keys.onPressed: event => {
        if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
            currentIndex = event.key === Qt.Key_Home ? 0 : count - 1
            event.accepted = true
        }
    }

    function resetPosition() {
        currentIndex = count > 0 ? 0 : -1
        positionViewAtBeginning()
    }

    ColumnLayout {
        parent: list
        visible: list.count === 0
        anchors.centerIn: parent
        width: Math.min(420, list.availableWidth)
        spacing: 10
        BusyIndicator {
            Layout.alignment: Qt.AlignHCenter
            running: visible
            visible: list.loading
        }
        Label {
            Layout.fillWidth: true
            color: Theme.muted
            text: list.emptyMessage
            textFormat: Text.PlainText
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
        }
        EditDialog.ActionButton {
            visible: list.retryAvailable && !list.loading
            Layout.alignment: Qt.AlignHCenter
            text: qsTr("Retry")
            onClicked: list.retry()
        }
    }
}
