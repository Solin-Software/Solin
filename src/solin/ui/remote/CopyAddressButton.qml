import "../design"

CopyButton {
    required property var remote
    required property string destination
    required property string address

    objectName: destination + "CopyAddress"
    label: qsTr("Copy address")
    value: address
    copyAction: () => remote.copyAddress(destination)
}
