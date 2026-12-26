pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../settings"

SettingsCategory {
    id: category
    required property var delivery
    readonly property var updates: delivery.updates
    readonly property bool writable: delivery.writable && !delivery.transferring
    title: qsTr("Updates")
    glyph: "update"

    SettingsCategory.Group {
        title: qsTr("Software update")
        standalone: true
        Setting {
            title: qsTr("Check for updates")
            keywords: qsTr("Download and install")
            ColumnLayout {
                spacing: 10
                Label {
                    visible: category.delivery.upgraded
                    text: qsTr("Updated to Solin %1").arg(category.updates.currentVersion)
                    color: Theme.accent
                }
                Button {
                    visible: category.delivery.saveFailed
                    text: qsTr("Retry loading update preferences")
                    onClicked: category.delivery.retrySettings()
                }
                UpdateCard {
                    Layout.fillWidth: true
                    delivery: category.delivery
                }
                Label {
                    visible: !!category.updates.changelog.length
                    text: qsTranslate("UpdatesPanel", "What’s new")
                    font: Typography.bodyStrong
                }
                ReleaseNotes { entries: category.updates.changelog }
            }
        }
    }
    SettingsCategory.Group {
        title: qsTr("Update channel")
        Setting {
            id: channel
            title: qsTr("Receive beta versions")
            description: qsTr("Try new features before release. Beta versions may be less stable. This applies to all profiles.")
            Switch {
                objectName: "receiveBeta"
                enabled: category.writable
                Accessible.name: channel.title
                Accessible.description: channel.description
                checked: category.delivery.receiveBeta
                onToggled: category.delivery.setReceiveBeta(checked)
            }
        }
    }
    SettingsCategory.Group {
        title: qsTr("Release history")
        standalone: true
        Setting {
            title: qsTr("Release notes")
            keywords: qsTr("Include beta versions")
            ColumnLayout {
                spacing: 10
                CheckBox {
                    objectName: "showBetaHistory"
                    text: qsTr("Include beta versions")
                    enabled: category.writable
                    checked: category.updates.showBetaHistory
                    onToggled: category.updates.showBetaHistory = checked
                }
                ReleaseNotes { entries: category.updates.history }
                BusyIndicator {
                    running: category.updates.historyLoading
                    visible: running
                    implicitHeight: 28
                    implicitWidth: 28
                }
                Button {
                    objectName: "loadHistory"
                    visible: !category.updates.historyLoading && (category.updates.historyFailed
                             || !category.updates.history.length || category.updates.hasMore)
                    enabled: category.delivery.writable
                    text: category.updates.historyFailed ? qsTr("Retry loading release notes")
                        : category.updates.history.length ? qsTr("Show more") : qsTr("View release notes")
                    onClicked: {
                        if (category.updates.historyFailed || !category.updates.history.length)
                            category.updates.loadHistory()
                        else category.updates.loadMore()
                    }
                }
            }
        }
    }
}
