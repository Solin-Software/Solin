pragma ComponentBehavior: Bound
import QtQuick.Controls
import "../design"

AppMenu {
    id: actions
    required property var presenter
    required property bool canSend
    property string mediaKey

    MenuItem {
        text: qsTranslate("DownloadsPanel", "Play")
        onTriggered: actions.presenter.play(actions.mediaKey)
    }
    MenuItem {
        objectName: "sendMedia"
        text: qsTranslate("IngestDialogs", "Add to…")
        enabled: actions.canSend
        onTriggered: actions.presenter.send(actions.mediaKey)
    }
}
