pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: root
    objectName: "wifiReceiveView"
    color: appTheme.bg

    readonly property int pagePadding: Math.round(Math.max(16, Math.min(36, width * 0.035)))
    readonly property real contentWidth: Math.max(0, width - 2 * pagePadding)
    readonly property int sectionSpacing: Math.round(Math.max(8, Math.min(20, (width - 260) / 13)))
    readonly property bool activeSession: receiver.state === "active"
    readonly property bool showingSession: activeSession || receiver.state === "stopping"
    onActiveSessionChanged: if (!activeSession) removeDialog.close()

    Connections {
        target: receiver
        function onPage_hidden() { removeDialog.close() }
    }

    function dismissFocusOutside(scenePosition) {
        const focused = root.Window.window?.activeFocusItem
        if (focused && focused !== root && (gallery.navigationFocused
                || !focused.contains(focused.mapFromItem(null, scenePosition)))) {
            root.forceActiveFocus(Qt.MouseFocusReason)
        }
    }

    TapHandler {
        onTapped: function(point) { root.dismissFocusOutside(point.scenePosition) }
    }

    AppConfirmationPopup {
        id: removeDialog
        objectName: "wifiRemoveMediaDialog"
        property string mediaId: ""
        property string mediaTitle: ""
        heading: qsTranslate("ScenesEditorView", "Remove media")
        message: qsTranslate("WifiReceiveSession", "“%1” will be removed from the gallery.").arg(mediaTitle)
        confirmationText: qsTranslate("WifiReceiveSession", "Remove")
        confirmationObjectName: "wifiRemoveMediaConfirm"
        onConfirmationRequested: {
            const id = mediaId
            close()
            receiver.removeMedia(id)
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        AppPageHeader {
            Layout.fillWidth: true
            sideMargin: root.pagePadding
            compact: root.width < 320
            minimumInlineSectionWidth: 140
            title: qsTranslate("WifiReceiveSession", "Receive via Wi-Fi")

            icon: Image {
                source: "image://wifiicons/wifi/40/" + String(appTheme.accentText).substring(1)
            }

            actions: WifiReceiveButton {
                objectName: "wifiStop"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                wrapLabel: true
                visible: root.showingSession
                enabled: root.activeSession
                text: qsTranslate("WifiReceiveSession", "Stop receiving")
                onClicked: receiver.stop()
            }
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 1
            color: appTheme.border_
            opacity: 0.75
        }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.leftMargin: root.pagePadding
            Layout.rightMargin: root.pagePadding
            visible: !root.showingSession

            ColumnLayout {
                anchors.centerIn: parent
                width: Math.min(430, parent.width)
                spacing: 12

                Image {
                    Layout.alignment: Qt.AlignHCenter
                    Layout.preferredWidth: 40
                    Layout.preferredHeight: 40
                    source: "image://wifiicons/wifi/64/" + String(appTheme.accentText).substring(1)
                }

                Text {
                    Layout.fillWidth: true
                    Layout.topMargin: 4
                    text: qsTranslate("WifiReceiveSession", "Send from your phone")
                    textFormat: Text.PlainText
                    color: appTheme.textPrimary
                    font.pixelSize: 20
                    font.weight: Font.DemiBold
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }

                Text {
                    objectName: "wifiIdleMessage"
                    Layout.fillWidth: true
                    text: {
                        if (receiver.startErrorCode !== "") {
                            const message = qsTranslate("WifiReceiveSession", "Could not start the server.")
                            if (receiver.startErrorCode === "port_unavailable")
                                return message + "\n" + qsTranslate("WifiReceiveSession",
                                    "No network port is available in the configured range.")
                            return message
                        }
                        if (receiver.inactivityStopped)
                            return qsTranslate("WifiReceiveSession", "Server stopped due to inactivity.")
                        return qsTranslate("WifiReceiveSession", "Use the same Wi-Fi network on your phone and computer.")
                    }
                    textFormat: Text.PlainText
                    color: receiver.startErrorCode === "" ? appTheme.textSecondary : appTheme.dangerText
                    font.pixelSize: 14
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    Accessible.role: Accessible.StaticText
                }

                WifiReceiveButton {
                    objectName: "wifiStart"
                    Layout.alignment: Qt.AlignHCenter
                    Layout.topMargin: 6
                    primary: true
                    enabled: receiver.state === "idle"
                    text: enabled ? qsTranslate("WifiReceiveSession", "Start server")
                        : qsTranslate("WifiReceiveSession", "Starting server…")
                    onClicked: receiver.start()
                }
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.leftMargin: root.pagePadding
            Layout.rightMargin: root.pagePadding
            Layout.topMargin: root.sectionSpacing
            Layout.bottomMargin: 12
            visible: root.showingSession
            enabled: root.activeSession
            spacing: 0

            WifiReceiveConnection {
                id: connection
                availableWidth: root.contentWidth
                Layout.fillWidth: true
                Layout.fillHeight: false
                Layout.minimumWidth: 0
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.topMargin: root.sectionSpacing
                Layout.preferredHeight: 1
                color: appTheme.borderChrome
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: false
                Layout.minimumWidth: 0
                Layout.minimumHeight: 36
                Layout.topMargin: Math.round(root.sectionSpacing * 0.4)
                Layout.bottomMargin: Layout.topMargin
                spacing: 8

                Text {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.maximumWidth: implicitWidth
                    text: qsTranslate("WifiReceiveSession", "Received media")
                    textFormat: Text.PlainText
                    color: appTheme.textPrimary
                    font.pixelSize: 19
                    font.weight: Font.DemiBold
                    wrapMode: Text.Wrap
                    Accessible.role: Accessible.Heading
                }

                Text {
                    objectName: "wifiMediaCount"
                    text: "· " + Number(receivedMedia.count).toLocaleString(Qt.locale(), 'f', 0)
                    textFormat: Text.PlainText
                    color: appTheme.textMuted
                    font.pixelSize: 15
                    Accessible.name: Number(receivedMedia.count).toLocaleString(Qt.locale(), 'f', 0)
                }

                Item { Layout.fillWidth: true }

                WifiReceiveButton {
                    objectName: "wifiAddAll"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.maximumWidth: implicitWidth
                    visible: receivedMedia.count > 0
                    description: qsTranslate("WifiReceiveSession", "Add all to…")
                    text: root.width < 320 ? "" : description
                    iconName: text === "" ? "add" : ""
                    accent: true
                    onClicked: receiver.addAll()
                }
            }

            Text {
                objectName: "wifiEmpty"
                Layout.fillWidth: true
                Layout.topMargin: 8
                visible: receivedMedia.count === 0
                text: qsTranslate("WifiReceiveSession", "Files sent from your phone will appear here.")
                textFormat: Text.PlainText
                color: appTheme.textSecondary
                font.pixelSize: 14
                wrapMode: Text.Wrap
            }

            GridView {
                id: gallery
                objectName: "wifiGallery"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                model: receivedMedia
                reuseItems: true
                activeFocusOnTab: count > 0
                keyNavigationEnabled: true
                boundsBehavior: Flickable.StopAtBounds
                Accessible.role: Accessible.List
                Accessible.name: qsTranslate("WifiReceiveSession", "Received media")

                readonly property Item sceneFocusItem: Window.window?.activeFocusItem ?? null
                readonly property bool navigationFocused: sceneFocusItem === gallery
                    || (currentItem !== null && sceneFocusItem === currentItem)
                readonly property int gap: 16
                readonly property int columns: Math.max(1, Math.floor((width - 8) / (200 + gap)))
                readonly property int cardWidth: Math.max(1, Math.min(connection.compact ? 200 : 230,
                    Math.floor((width - 8) / columns - gap)))
                readonly property int previewHeight: Math.round(cardWidth * 9 / 16)
                readonly property int footerHeight: 40
                cellWidth: cardWidth + gap
                cellHeight: previewHeight + footerHeight + gap

                ScrollBar.vertical: AppScrollBar { visible: gallery.contentHeight > gallery.height }

                TapHandler {
                    onTapped: function(point) { root.dismissFocusOutside(point.scenePosition) }
                }

                Keys.onPressed: function(event) {
                    if (!navigationFocused || !currentItem
                            || (event.key !== Qt.Key_Return && event.key !== Qt.Key_Enter))
                        return
                    event.accepted = true
                    if (!event.isAutoRepeat)
                        currentItem.preview()
                }

                delegate: Item {
                    id: cell
                    required property int index
                    required property string mediaId
                    required property string mediaTitle
                    required property string mediaKind
                    required property string thumbnailSource
                    width: gallery.cellWidth
                    height: gallery.cellHeight

                    function preview() {
                        receiver.playMedia(mediaId)
                    }

                    WifiReceivedMediaCard {
                        width: gallery.cardWidth
                        height: implicitHeight
                        previewHeight: gallery.previewHeight
                        footerHeight: gallery.footerHeight
                        mediaTitle: cell.mediaTitle
                        mediaKind: cell.mediaKind
                        thumbnailSource: cell.thumbnailSource
                        highlighted: cell.GridView.isCurrentItem && gallery.navigationFocused
                        onPreviewRequested: cell.preview()
                        onKeyboardFocused: gallery.positionViewAtIndex(cell.index, GridView.Contain)
                        onAddRequested: receiver.addMedia(cell.mediaId)
                        onRemoveRequested: {
                            removeDialog.mediaId = cell.mediaId
                            removeDialog.mediaTitle = cell.mediaTitle
                            removeDialog.open()
                        }
                    }
                }
            }
        }
    }
}
