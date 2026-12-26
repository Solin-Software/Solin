pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "ReleaseTarget.js" as Target

ColumnLayout {
    id: card
    required property var delivery
    property bool showCheck: true
    readonly property var updates: delivery.updates
    readonly property bool downloading: delivery.transfer === "downloading"
    readonly property bool offered: updates.status === "available"
    readonly property Item entry: action.visible ? action : check
    spacing: 10
    component Detail: Label {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
        color: Theme.muted
    }

    Detail {
        objectName: "updateStatus"
        color: Theme.text
        font: Typography.leadStrong
        text: {
            switch (card.delivery.transfer) {
            case "downloading": return qsTr("Downloading update…")
            case "installing": return qsTr("Verifying update…")
            case "closing": return qsTr("Closing Solin…")
            }
            if (card.delivery.packageReady)
                return qsTr("Solin %1 is ready to install").arg(card.updates.availableVersion)
            switch (card.updates.status) {
            case "checking": return qsTr("Checking for updates…")
            case "failed": return qsTr("Couldn’t check for updates")
            case "available": return qsTr("Solin %1 is available").arg(card.updates.availableVersion)
            case "incompatible": return qsTr("Solin %1 is unavailable for this system").arg(card.updates.availableVersion)
            case "current": return qsTr("Solin is up to date")
            default: return qsTr("Solin %1").arg(card.updates.currentVersion)
            }
        }
        Accessible.role: Accessible.Heading
    }
    Detail {
        text: qsTr("Installed version · %1").arg(card.updates.currentVersion)
        visible: card.updates.status !== "idle"
    }
    Detail {
        text: qsTr("Requires %1 or later. Detected version · %2")
            .arg(Target.requirement(card.updates.platform, card.updates.minimumOs))
            .arg(card.updates.detectedOs || "—")
        visible: card.updates.status === "incompatible" && !!card.updates.minimumOs
    }
    Detail {
        visible: card.offered
        text: [Target.name(card.updates.platform),
               Qt.locale(Qt.uiLanguage).formattedDataSize(card.updates.downloadSize)].join(" · ")
    }
    Detail {
        visible: card.updates.isDowngrade
        text: qsTr("This stable version is older than your beta. Back up your data before continuing.")
    }
    Detail {
        visible: !!text
        text: {
            switch (card.delivery.transfer) {
            case "failed": return qsTr("Couldn’t download or open the update. Please try again.")
            case "finished": return qsTr("Download verified. Follow the installation steps on your system.")
            default: return ""
            }
        }
    }
    ProgressBar {
        Layout.fillWidth: true
        visible: card.delivery.transferring || card.updates.status === "checking"
        indeterminate: visible && (!card.downloading || card.delivery.percent < 0)
        to: 100
        value: Math.max(0, card.delivery.percent)
        Accessible.name: qsTr("Update progress")
    }
    Flow {
        Layout.fillWidth: true
        spacing: 8
        Button {
            id: action
            objectName: card.downloading ? "cancelDownload" : card.delivery.packageReady ? "installUpdate" : "downloadUpdate"
            visible: card.offered || card.downloading
            enabled: card.downloading || (card.delivery.writable && !card.delivery.transferring)
            highlighted: !card.downloading
            text: {
                if (card.downloading) return qsTr("Cancel download")
                if (!card.delivery.packageReady) return qsTr("Download")
                switch (card.updates.action) {
                case "install": return qsTr("Install")
                case "open": return qsTr("Open installer")
                default: return qsTr("Show in folder")
                }
            }
            onClicked: {
                if (card.downloading) card.delivery.cancel()
                else if (!card.delivery.packageReady) card.delivery.download()
                else card.delivery.requestInstall()
            }
        }
        Button {
            id: check
            objectName: "checkUpdates"
            visible: card.showCheck
            enabled: card.delivery.writable && !card.delivery.transferring && card.updates.status !== "checking"
            text: qsTr("Check for updates")
            onClicked: card.updates.check()
        }
    }
}
