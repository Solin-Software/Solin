pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../settings"

SettingsCategory {
    id: category
    required property var obs
    readonly property ObsStatus connection: ObsStatus { obs: category.obs }
    title: qsTr("OBS Studio")
    glyph: "obs"

    SettingsCategory.Group {
        title: qsTr("Connection")
        Setting {
            id: integration
            title: qsTr("Enable OBS Studio integration")
            description: qsTr("Connect to OBS Studio on this computer.")
            Switch {
                objectName: "obsEnabled"
                enabled: category.obs.writable
                checked: category.obs.enabled
                Accessible.name: integration.title
                onToggled: category.obs.setEnabled(checked)
            }
        }
        Setting {
            id: server
            title: qsTr("WebSocket server")
            description: category.connection.description
            keywords: qsTr("Port password")
            RowLayout {
                spacing: 8
                ObsStatus.RetryButton { obs: category.obs }
                Button {
                    objectName: "obsEditConnection"
                    Accessible.description: server.description
                    text: qsTr("Edit connection…")
                    enabled: category.obs.writable
                    onClicked: editor.open()
                }
                EditDialog {
                    id: editor
                    objectName: "obsConnectionDialog"
                    title: qsTr("OBS Studio connection")
                    canSave: category.obs.writable && port.acceptableInput
                             && Number(port.text) >= 1 && Number(port.text) <= 65535
                    onAboutToShow: {
                        port.text = String(category.obs.port)
                        password.text = category.obs.password
                    }
                    onOpened: port.forceActiveFocus(Qt.PopupFocusReason)
                    onAccepted: if (canSave) category.obs.setConnection(Number(port.text), password.text)
                    onClosed: password.clear()

                    contentItem: ColumnLayout {
                        spacing: 10
                        Label {
                            Layout.fillWidth: true
                            text: qsTr("Enable the WebSocket server in OBS Studio and enter the same port and password here.")
                            wrapMode: Text.Wrap
                            color: Theme.muted
                        }
                        Label { text: qsTr("WebSocket port") }
                        TextField {
                            id: port
                            objectName: "obsPort"
                            Layout.fillWidth: true
                            Accessible.name: qsTr("WebSocket port")
                            inputMethodHints: Qt.ImhDigitsOnly
                            validator: RegularExpressionValidator { regularExpression: /[0-9]{1,5}/ }
                        }
                        Label { text: qsTr("Password") }
                        TextField {
                            id: password
                            objectName: "obsPassword"
                            Layout.fillWidth: true
                            Accessible.name: qsTr("Password")
                            echoMode: TextInput.Password
                            inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText
                        }
                    }
                }
            }
        }
    }

    SettingsCategory.Group {
        title: qsTr("Automatic scene switching")
        Setting {
            id: media
            title: qsTr("Media scene")
            description: qsTr("Use this scene while Solin projects visual media.")
            ObsSceneChoice {
                objectName: "obsMediaScene"
                obs: category.obs
                scene: category.obs.mediaScene
                Accessible.name: media.title
                onChosen: name => category.obs.setMediaScene(name)
            }
        }
        Setting {
            id: fallback
            title: qsTr("Default scene")
            description: qsTr("Use this scene when projection ends and the previous scene is unavailable.")
            ObsSceneChoice {
                objectName: "obsDefaultScene"
                obs: category.obs
                scene: category.obs.defaultScene
                Accessible.name: fallback.title
                onChosen: name => category.obs.setDefaultScene(name)
            }
        }
    }
}
