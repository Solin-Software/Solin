pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GridLayout {
    id: connection
    objectName: "wifiConnection"
    // Sizing uses the width offered by the page, before layouts calculate their size hints.
    required property real availableWidth
    readonly property int qrSize: Math.round(Math.max(112, Math.min(160, availableWidth * 0.36)))
    readonly property bool compact: availableWidth < 305
    readonly property int textGap: Math.round(Math.max(6, Math.min(12, (availableWidth - 300) / 14)))
    signal keyboardFocused(Item control)

    columns: 2
    columnSpacing: Math.round(Math.max(16, Math.min(32, availableWidth * 0.055)))
    rowSpacing: 8

    Rectangle {
        objectName: "wifiQr"
        Layout.row: 0
        Layout.column: 0
        Layout.preferredWidth: connection.qrSize
        Layout.preferredHeight: connection.qrSize
        Layout.alignment: Qt.AlignTop | Qt.AlignLeft
        radius: 4
        color: receiver.qrSource === "" ? appTheme.surfaceChrome : appTheme.white

        Image {
            id: qrImage
            objectName: "wifiQrImage"
            anchors.fill: parent
            anchors.margins: 8
            source: receiver.qrSource
            fillMode: Image.PreserveAspectFit
            cache: false
            smooth: false
            Accessible.role: Accessible.Graphic
            Accessible.name: qsTranslate("WifiReceiveSession", "QR code")
        }

        Text {
            anchors.fill: parent
            anchors.margins: 12
            visible: qrImage.source.toString() === ""
            text: receiver.qrFailed ? qsTranslate("WifiReceiveSession", "Use the link")
                : qsTranslate("RemoteControlSetupDialog", "Generating QR code…")
            textFormat: Text.PlainText
            color: appTheme.textSecondary
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            wrapMode: Text.Wrap
            font.pixelSize: 13
        }
    }

    GridLayout {
        id: details
        Layout.row: connection.compact ? 1 : 0
        Layout.column: connection.compact ? 0 : 1
        Layout.columnSpan: connection.compact ? 2 : 1
        Layout.fillWidth: true
        Layout.fillHeight: !connection.compact
        Layout.minimumWidth: 0
        Layout.minimumHeight: connection.compact ? implicitHeight : connection.qrSize
        columns: 1
        rowSpacing: 0

        Text {
            objectName: "wifiConnectionTitle"
            parent: connection.compact ? connection : details
            Layout.row: 0
            Layout.column: connection.compact ? 1 : 0
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.alignment: connection.compact ? Qt.AlignVCenter : Qt.AlignTop
            text: qsTranslate("WifiReceiveSession", "Send from your phone")
            textFormat: Text.PlainText
            color: appTheme.textPrimary
            font.pixelSize: 18
            font.weight: Font.DemiBold
            wrapMode: Text.Wrap
            Accessible.role: Accessible.Heading
        }

        Text {
            Layout.row: 1
            Layout.column: 0
            Layout.fillWidth: true
            Layout.topMargin: connection.compact ? 0 : 6
            text: qsTranslate("WifiReceiveSession", "Use the same Wi-Fi network. Scan the QR code or open the link.")
            textFormat: Text.PlainText
            color: appTheme.textSecondary
            font.pixelSize: 14
            wrapMode: Text.Wrap
        }

        Item {
            Layout.row: 2
            Layout.column: 0
            Layout.fillHeight: !connection.compact
            Layout.minimumHeight: connection.textGap
        }

        AppTextField {
            id: urlField
            objectName: "wifiUrl"
            Layout.row: 3
            Layout.column: 0
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.maximumWidth: 386
            implicitHeight: 36
            cornerRadius: 6
            rightPadding: copy.width + 8
            topPadding: 6
            bottomPadding: 6
            font.pixelSize: 14
            font.family: "monospace"
            readOnly: true
            text: receiver.url
            Accessible.name: qsTranslate("WifiReceiveSession", "Upload link")
            onTextChanged: cursorPosition = 0
            onActiveFocusChanged: {
                if (activeFocus && (focusReason === Qt.TabFocusReason
                        || focusReason === Qt.BacktabFocusReason))
                    connection.keyboardFocused(urlField)
            }

            WifiReceiveButton {
                id: copy
                objectName: "wifiCopy"
                anchors.right: urlField.right
                anchors.rightMargin: 2
                anchors.verticalCenter: urlField.verticalCenter
                width: 32
                height: 32
                iconName: copied.running ? "check" : "copy"
                accent: true
                enabled: receiver.state === "active" && receiver.url !== ""
                description: copied.running ? qsTranslate("SettingsWidget", "Copied")
                    : qsTranslate("WifiReceiveSession", "Copy link")
                onClicked: if (receiver.copyLink()) copied.restart()
                onVisualFocusChanged: if (visualFocus) connection.keyboardFocused(copy)

                Timer { id: copied; interval: 1600 }
                Connections {
                    target: receiver
                    function onState_changed() {
                        if (receiver.state !== "active")
                            copied.stop()
                    }
                }
            }
        }

        Item {
            Layout.row: 4
            Layout.column: 0
            Layout.fillHeight: !connection.compact
            Layout.minimumHeight: connection.textGap
        }

        Text {
            objectName: "wifiTimeoutNote"
            Layout.row: 5
            Layout.column: 0
            Layout.fillWidth: true
            text: qsTranslate("WifiReceiveSession", "The server stops automatically after 15 minutes outside this screen.")
            textFormat: Text.PlainText
            color: appTheme.textMuted
            font.pixelSize: 13
            wrapMode: Text.Wrap
        }
    }
}
