pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

SettingsCategory {
    id: category
    required property string version
    title: qsTr("About")
    glyph: "info"

    SettingsCategory.Group {
        title: "Solin"
        standalone: true
        Setting {
            id: about
            readonly property string installed: qsTranslate("UpdateCard", "Installed version · %1").arg(category.version)
            readonly property string purpose: qsTr("Audio and video for meetings at the Kingdom Hall.")
            title: qsTr("Contribute")
            description: qsTr("Solin is free. Contributions are optional and help cover operating costs.")
            keywords: [installed, purpose, "solin.run"].join(" ")

            ColumnLayout {
                spacing: 16
                RowLayout {
                    spacing: 14
                    Image {
                        source: "../../resources/assets/icon-96.png"
                        Layout.preferredWidth: 48
                        Layout.preferredHeight: 48
                        Accessible.ignored: true
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 4
                        Label {
                            Layout.fillWidth: true
                            text: about.purpose
                            textFormat: Text.PlainText
                            font: Typography.row
                            color: Theme.text
                            wrapMode: Text.Wrap
                        }
                        Label {
                            Layout.fillWidth: true
                            text: about.installed
                            font: Typography.secondary
                            color: Theme.muted
                            wrapMode: Text.Wrap
                        }
                    }
                    EditDialog.ActionButton {
                        text: "solin.run"
                        icon.source: Theme.icon("open")
                        onClicked: Qt.openUrlExternally("https://solin.run/")
                    }
                }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: support.implicitHeight + 32
                    color: Theme.card
                    border.color: Theme.line
                    radius: Theme.radius
                    RowLayout {
                        id: support
                        anchors.centerIn: parent
                        width: parent.width - 40
                        spacing: 18
                        Label {
                            Layout.fillWidth: true
                            text: about.description
                            font: Typography.body
                            color: Theme.text
                            wrapMode: Text.Wrap
                        }
                        EditDialog.ActionButton {
                            objectName: "contribute"
                            text: about.title
                            Accessible.description: about.description
                            icon.source: Theme.icon("open")
                            onClicked: Qt.openUrlExternally("https://solin.run/contribute/")
                        }
                    }
                }
                Label {
                    Layout.fillWidth: true
                    text: qsTr("This app is independent and is not affiliated with or endorsed by the Watch Tower Bible and Tract Society of Pennsylvania or any of its associated organizations.")
                    font: Typography.secondary
                    color: Theme.muted
                    wrapMode: Text.Wrap
                }
            }
        }
    }
}
