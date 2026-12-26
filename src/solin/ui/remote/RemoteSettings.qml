pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../settings"

SettingsCategory {
    id: category
    required property var remote
    readonly property var snapshot: remote.state
    readonly property bool internet: snapshot.internet
    readonly property string internetWarning: snapshot.publicHandNames
        ? qsTr("Anyone with the link can see the timer and the names of people with raised hands. Sign in to control parts.")
        : qsTr("Anyone with the link can see the timer. Sign in to control parts.")
    title: qsTr("Remote access")
    glyph: "devices"

    SettingsCategory.Group {
        title: qsTranslate("ObsSettings", "Connection")
        Setting {
            id: mode
            title: qsTr("Access via")
            readonly property list<string> choices: [qsTr("Local network"), qsTr("Internet")]
            keywords: choices.join(" ")
            ComboBox {
                objectName: "remoteMode"
                Accessible.name: mode.title
                enabled: !category.snapshot.busy
                implicitWidth: 238
                model: mode.choices
                currentIndex: category.internet ? 1 : 0
                onActivated: index => category.remote.setInternet(index === 1)
            }
        }
        Setting {
            id: host
            title: qsTr("Remote control")
            description: category.snapshot.error || category.snapshot.statusMessage
            Switch {
                objectName: "remoteEnabled"
                Accessible.name: host.title
                Accessible.description: host.description
                checked: category.snapshot.enabled
                enabled: !category.snapshot.busy && (checked || category.internet || !!category.snapshot.network)
                onToggled: category.remote.setEnabled(checked)
            }
        }
    }

    SettingsCategory.Group {
        title: mode.choices[category.internet ? 1 : 0]
        entries: category.internet ? [link, location] : [network, setup, location]
        readonly property Setting privateNetwork: Setting {
            id: network
            title: qsTr("Private network")
            description: qsTr("Connect both devices to the same network.")
            RowLayout {
                spacing: 4
                Component.onCompleted: if (visible) category.remote.refreshNetworks()
                onVisibleChanged: if (visible) category.remote.refreshNetworks()
                ComboBox {
                    objectName: "remoteNetwork"
                    Layout.preferredWidth: 238
                    Accessible.name: network.title
                    enabled: !category.snapshot.busy
                    model: [{label: qsTr("Select a private network…"), value: ""},
                            ...category.snapshot.networkOptions]
                    textRole: "label"
                    valueRole: "value"
                    currentValue: category.snapshot.network
                    onActivated: if (currentValue !== category.snapshot.network)
                        category.remote.setNetwork(currentValue)
                }
                IconButton {
                    objectName: "refreshNetworks"
                    glyph: "reload"
                    text: qsTr("Refresh networks")
                    enabled: !category.snapshot.busy
                    onClicked: category.remote.refreshNetworks()
                    Keys.onReturnPressed: click()
                    Keys.onEnterPressed: click()
                }
            }
        }
        readonly property Setting guide: Setting {
            id: setup
            title: qsTr("Set up a device")
            description: qsTr("Install the certificate and add the apps to your phone or tablet.")
            keywords: qsTr("QR code")
            EditDialog.ActionButton {
                objectName: "remoteSetup"
                text: qsTr("Open guide")
                Accessible.name: setup.title
                enabled: category.snapshot.setupEnabled
                onClicked: category.remote.openQr("setup")
            }
        }
        readonly property Setting sharedLink: Setting {
            id: link
            title: qsTr("Shared link")
            description: category.snapshot.timer.enabled ? category.internetWarning : ""
            keywords: qsTranslate("RoomActions", "New link…")
            EditDialog.ActionButton {
                objectName: "rotateLink"
                text: link.keywords
                Accessible.description: link.description
                enabled: !category.snapshot.busy && !!category.snapshot.linkOrigin
                onClicked: {
                    confirm.origin = category.snapshot.linkOrigin
                    confirm.open()
                }
                EditDialog {
                    id: confirm
                    property string origin
                    title: qsTr("Generate a new link?")
                    acceptText: qsTranslate("RoomActions", "Replace")
                    canSave: !!origin && origin === category.snapshot.linkOrigin && !category.snapshot.busy
                    onCanSaveChanged: if (visible && !canSave) reject()
                    onAccepted: if (canSave) category.remote.rotateLink()
                    contentItem: DialogMessage {
                        text: qsTr("The current link will stop working for both apps.")
                    }
                }
            }
        }
        readonly property Setting appLocation: Setting {
            id: location
            title: qsTr("Location name")
            keywords: qsTr("App names")
            description: category.snapshot.locationName || qsTr("Use the default app names.")
            EditDialog.ActionButton {
                objectName: "remoteLocation"
                text: qsTranslate("YearTextCard", "Edit")
                Accessible.name: location.title
                enabled: !category.snapshot.busy
                onClicked: names.open()
                RemoteEditDialog {
                    id: names
                    remote: category.remote
                    title: location.title
                }
            }
        }
    }

    component AppGroup: SettingsCategory.Group {
        id: app
        required property string scope
        required property string summary
        required property string appName
        readonly property var config: category.snapshot[scope]

        Setting {
            title: app.appName
            description: app.summary
            Switch {
                objectName: app.scope + "Enabled"
                Accessible.name: app.appName
                Accessible.description: app.summary
                checked: app.config.enabled
                enabled: !category.snapshot.busy && category.snapshot.enabled
                         && (checked || !app.config.credentialsRequired || !!app.config.username)
                onToggled: category.remote.setScopeEnabled(app.scope, checked)
            }
        }
        Setting {
            title: qsTr("Access credentials")
            description: app.config.username ? qsTr("Configured as %1").arg(app.config.username)
                : app.config.credentialsRequired ? qsTr("Set a username and password to enable this app.")
                : qsTr("Optional for fullscreen viewing.")
            keywords: qsTr("Username and password")
            EditDialog.ActionButton {
                objectName: app.scope + "Credentials"
                text: app.config.username ? qsTranslate("YearTextCard", "Edit") : qsTr("Set up")
                Accessible.name: editor.title
                enabled: !category.snapshot.busy
                onClicked: editor.open()
                RemoteEditDialog {
                    id: editor
                    remote: category.remote
                    title: qsTr("%1 credentials").arg(app.title)
                    scope: app.scope
                }
            }
        }
        Setting {
            title: qsTr("App address")
            description: app.config.endpoint
            keywords: [qsTr("QR code"), qsTranslate("CopyAddressButton", "Copy address")].join(" ")
            RowLayout {
                CopyAddressButton {
                    remote: category.remote
                    destination: app.scope
                    address: app.config.endpoint
                }
                EditDialog.ActionButton {
                    objectName: app.scope + "Qr"
                    text: qsTr("QR code")
                    Accessible.name: qsTr("%1 QR code").arg(app.title)
                    enabled: app.config.qrEnabled
                    onClicked: category.remote.openQr(app.scope)
                }
            }
        }
    }

    AppGroup {
        scope: "media"
        appName: qsTranslate("_RemoteControlWeb", "Solin Media")
        title: qsTranslate("Workspace", "Media")
        summary: qsTr("Browse meetings and playlists and control playback.")
    }
    AppGroup {
        scope: "timer"
        appName: qsTranslate("_RemoteControlWeb", "Solin Timer")
        title: qsTranslate("Workspace", "Timer")
        summary: category.internet ? category.internetWarning
            : category.snapshot.publicHandNames
            ? qsTr("Anyone on this network can see the timer and the names of people with raised hands. Sign in to control parts.")
            : qsTr("View the timer in fullscreen without signing in, or sign in to control parts.")
    }
}
