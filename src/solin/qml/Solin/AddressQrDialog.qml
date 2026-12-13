pragma Translator: "SettingsWidget"
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Dialog {
    id: dialog

    required property string address
    required property var copyAddress
    property url qrImage
    property bool qrBusy: false
    property string qrError: ""
    property string introduction: ""
    property string scanHeading: ""
    property string scanDescription: ""
    property Component details
    readonly property bool compact: width < 480

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(680, parent ? Math.max(0, parent.width - 24) : 680)
    height: Math.min(implicitHeight, 720, parent ? Math.max(0, parent.height - 24) : 720)
    padding: compact ? 16 : 24
    spacing: 16
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape

    onAddressChanged: copyButton.clearConfirmation()
    onClosed: copyButton.clearConfirmation()
    onOpened: {
        viewport.contentY = 0
        closeButton.forceActiveFocus(Qt.PopupFocusReason)
    }

    background: Rectangle {
        radius: 16
        color: appTheme.surface
        border.color: appTheme.border
    }

    header: RowLayout {
        spacing: 12
        Text {
            Layout.fillWidth: true
            Layout.leftMargin: dialog.padding
            Layout.topMargin: dialog.padding
            text: dialog.title
            color: appTheme.textPrimary
            font.pixelSize: 21
            font.weight: Font.DemiBold
            wrapMode: Text.WordWrap
            Accessible.role: Accessible.Heading
        }
        SettingsButton {
            id: closeButton
            objectName: "addressQrClose"
            Layout.rightMargin: dialog.padding
            Layout.topMargin: dialog.padding
            Layout.preferredWidth: 44
            text: "×"
            font.pixelSize: 24
            Accessible.name: qsTr("Close")
            onClicked: dialog.close()
        }
    }

    contentItem: Item {
        id: viewportHost
        implicitHeight: body.implicitHeight

        Flickable {
            id: viewport
            objectName: "addressQrViewport"
            anchors.fill: parent
            anchors.rightMargin: scrollBar.width
            clip: true
            contentWidth: width
            contentHeight: body.implicitHeight
            boundsBehavior: Flickable.DragAndOvershootBounds
            flickableDirection: Flickable.VerticalFlick

            function revealFocusedItem() {
                if (!dialog.opened)
                    return
                const window = viewport.Window.window
                const focused = window && window.activeFocusItem
                let ancestor = focused
                while (ancestor && ancestor !== body)
                    ancestor = ancestor.parent
                if (ancestor)
                    viewport.positionViewAtChild(focused, Flickable.Contain)
            }

            // Reflow can move the focused control without changing the viewport height.
            onWidthChanged: Qt.callLater(revealFocusedItem)
            onHeightChanged: Qt.callLater(revealFocusedItem)
            onContentHeightChanged: Qt.callLater(revealFocusedItem)

            Connections {
                target: viewport.Window.window
                enabled: dialog.opened
                function onActiveFocusItemChanged() { Qt.callLater(viewport.revealFocusedItem) }
            }

            ScrollBar.vertical: AppScrollBar {
                id: scrollBar
                objectName: "addressQrScrollBar"
                parent: viewportHost
                anchors.top: parent.top
                anchors.right: parent.right
                anchors.bottom: parent.bottom
            }

            ColumnLayout {
                id: body
                width: viewport.width
                spacing: 20

                Text {
                    Layout.fillWidth: true
                    visible: text.length > 0
                    text: dialog.introduction
                    color: appTheme.textSecondary
                    font.pixelSize: 15
                    wrapMode: Text.Wrap
                }
                GridLayout {
                    Layout.fillWidth: true
                    columns: dialog.compact ? 1 : 2
                    columnSpacing: 24
                    rowSpacing: 16

                    Rectangle {
                        Layout.preferredWidth: Math.min(188, viewport.width)
                        Layout.preferredHeight: Layout.preferredWidth
                        Layout.alignment: Qt.AlignHCenter | Qt.AlignTop
                        radius: 10
                        // Keep a white scanning surface in both themes.
                        color: "white"

                        Image {
                            objectName: "addressQrImage"
                            anchors.fill: parent
                            anchors.margins: 6
                            source: dialog.qrImage
                            fillMode: Image.PreserveAspectFit
                            smooth: false
                            visible: status === Image.Ready
                            Accessible.name: qsTr("QR code")
                        }
                        Text {
                            anchors.fill: parent
                            anchors.margins: 14
                            text: dialog.qrBusy ? qsTr("Generating QR code…") : dialog.qrError
                            visible: !dialog.qrImage.toString()
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                            wrapMode: Text.Wrap
                            color: "#303740"
                            font.pixelSize: 13
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Layout.alignment: dialog.compact || dialog.scanHeading.length > 0
                                          ? Qt.AlignTop : Qt.AlignVCenter
                        spacing: 12

                        Text {
                            Layout.fillWidth: true
                            visible: text.length > 0
                            text: dialog.scanHeading
                            color: appTheme.textPrimary
                            font.pixelSize: 16
                            font.weight: Font.DemiBold
                            wrapMode: Text.Wrap
                        }
                        Text {
                            Layout.fillWidth: true
                            visible: text.length > 0
                            text: dialog.scanDescription
                            color: appTheme.textSecondary
                            font.pixelSize: 13
                            wrapMode: Text.Wrap
                        }
                        AppTextField {
                            objectName: "addressQrAddress"
                            Layout.fillWidth: true
                            readOnly: true
                            text: dialog.address
                            Accessible.name: dialog.title
                        }
                        SettingsButton {
                            id: copyButton
                            objectName: "addressQrCopy"
                            Layout.fillWidth: true
                            enabled: dialog.address.length > 0
                            text: qsTr("Copy address")
                            confirmationText: qsTr("Copied")
                            onClicked: {
                                if (dialog.copyAddress())
                                    showConfirmation()
                                else
                                    clearConfirmation()
                            }
                        }
                    }
                }
                Loader {
                    Layout.fillWidth: true
                    visible: sourceComponent !== null
                    sourceComponent: dialog.details
                }
            }
        }
    }
}
