pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

// The start form, or the code that a phone scans while receiving.
Item {
    id: connection
    required property var receive
    required property bool introductory
    readonly property bool receiving: receive.state === "receiving"
    readonly property bool working: receive.state === "starting" || receive.state === "stopping"
    // Beside each other, the code and its details take less than half the height of a stack.
    readonly property bool beside: !introductory && width >= 440
    implicitWidth: 320
    implicitHeight: form.implicitHeight + (introductory ? 0 : 32)

    function focusAction(reason: int) {
        (receiving ? copy : begin).forceActiveFocus(reason)
    }
    onReceivingChanged: if (receiving && begin.activeFocus) focusAction(Qt.TabFocusReason)

    component Note: Label {
        Layout.fillWidth: true
        horizontalAlignment: connection.beside ? Text.AlignLeft : Text.AlignHCenter
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        color: Theme.muted
        font: Typography.secondary
    }

    Rectangle {
        anchors.fill: parent
        visible: !connection.introductory
        color: Theme.card
        radius: Theme.radius
        border.color: Theme.line
    }
    GridLayout {
        id: form
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
        anchors.margins: connection.introductory ? 0 : 16
        columns: connection.beside ? 2 : 1
        columnSpacing: 20
        rowSpacing: 12

        IconButton {
            Layout.alignment: Qt.AlignHCenter
            visible: connection.introductory
            enabled: false
            Accessible.ignored: true
            background: null
            glyph: "receive"
            size: 48
            ink: Theme.accent
            implicitWidth: 56
            implicitHeight: 56
        }
        Rectangle {
            Layout.alignment: Qt.AlignCenter
            Layout.preferredWidth: connection.beside ? 168 : 212
            Layout.preferredHeight: Layout.preferredWidth
            visible: connection.receiving && !!connection.receive.qr
            color: "white"
            radius: Theme.radius
            border.color: Theme.line
            Image {
                // The picture already includes the quiet zone that scanners need.
                anchors { fill: parent; margins: 4 }
                source: connection.receive.qr
                fillMode: Image.PreserveAspectFit
                smooth: false
                cache: false
                Accessible.name: qsTranslate("RemoteSettings", "QR code")
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            spacing: connection.beside ? 8 : 12
            Note {
                text: connection.receiving ? qsTr("Scan with your phone’s camera")
                                           : qsTr("Receive from your phone")
                color: Theme.text
                font: Typography.groupTitle
                Accessible.role: Accessible.Heading
            }
            Note {
                visible: connection.introductory
                text: qsTr("Start receiving and scan the code to send photos, videos, audio, PDF, JWPUB and playlists. The phone and this computer must be on the same network.")
            }
            GridLayout {
                Layout.fillWidth: true
                visible: connection.receiving
                columns: connection.beside ? 2 : 1
                columnSpacing: 8
                rowSpacing: 12
                AppTextArea {
                    objectName: "receiveAddress"
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.max(32, contentHeight + topPadding + bottomPadding)
                    text: connection.receive.address
                    textFormat: TextEdit.PlainText
                    wrapMode: TextEdit.WrapAnywhere
                    horizontalAlignment: connection.beside ? TextEdit.AlignLeft : TextEdit.AlignHCenter
                    readOnly: true
                    Accessible.name: qsTr("Address")
                }
                CopyButton {
                    id: copy
                    objectName: "copyReceiveAddress"
                    Layout.alignment: Qt.AlignHCenter
                    label: qsTranslate("CopyAddressButton", "Copy address")
                    value: connection.receive.address
                    copyAction: () => connection.receive.copyAddress()
                }
            }
            Note {
                visible: connection.receiving
                text: qsTr("Network: %1").arg(connection.receive.networkName)
            }
            Note {
                visible: connection.receiving
                text: qsTr("Anyone on this network with the code can send files. Receiving stops after %n minutes without activity outside this page.",
                           "", connection.receive.inactivityMinutes)
            }
            ColumnLayout {
                Layout.fillWidth: true
                visible: !connection.receiving && connection.receive.networks.length > 1
                spacing: 4
                Label {
                    text: network.Accessible.name
                    color: Theme.text
                }
                ComboBox {
                    id: network
                    objectName: "receiveNetwork"
                    Layout.fillWidth: true
                    enabled: !connection.working
                    model: connection.receive.networks.map(item => ({key: item.key, text: item.name + " · " + item.address}))
                    textRole: "text"
                    valueRole: "key"
                    currentValue: connection.receive.network
                    onActivated: connection.receive.selectNetwork(currentValue)
                    Accessible.name: qsTr("Network")
                }
            }
        }
        Button {
            id: begin
            objectName: "startReceiving"
            Layout.alignment: connection.beside ? Qt.AlignRight | Qt.AlignBottom : Qt.AlignHCenter
            visible: !connection.receiving
            highlighted: true
            // Stay enabled while working, since disabling the control would drop keyboard focus.
            text: connection.receive.state === "starting" ? qsTr("Starting…")
                : connection.receive.state === "stopping" ? qsTr("Stopping…")
                : connection.receive.count ? qsTr("Receive more") : qsTr("Start receiving")
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onClicked: connection.receive.start()
        }
    }
}
