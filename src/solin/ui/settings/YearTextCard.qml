pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

Rectangle {
    id: card
    required property var yearText
    property string languageLabel: yearText.languageLabel
    readonly property bool loading: yearText.status === "loading"
    readonly property bool saving: yearText.status === "saving"

    implicitHeight: contents.implicitHeight + 32
    color: Theme.card
    border.color: Theme.line
    radius: Theme.radius

    RowLayout {
        id: contents
        anchors.centerIn: parent
        width: parent.width - 32
        spacing: 18

        ProjectionPreview {
            source: card.visible ? card.yearText.preview : ""
            Accessible.ignored: false
            Accessible.role: Accessible.Graphic
            Accessible.name: [card.yearText.quote, card.yearText.reference].join(" ")
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 6
            Label {
                Layout.fillWidth: true
                text: [card.yearText.year, card.languageLabel, card.yearText.custom ? qsTr("Custom") : ""]
                    .filter(Boolean).join(" · ")
                textFormat: Text.PlainText
                font: Typography.rowStrong
                color: Theme.text
            }
            Label {
                id: status
                Layout.fillWidth: true
                Layout.minimumHeight: 3 * metrics.height
                FontMetrics { id: metrics; font: status.font }
                font: Typography.secondary
                wrapMode: Text.WordWrap
                text: card.loading ? qsTr("Updating annual text…")
                    : card.yearText.status === "error" ? qsTr("Could not update the annual text. Try again.")
                    : card.yearText.custom ? qsTr("Refresh replaces your custom text with the official annual text.")
                    : qsTr("Shown when the projector is idle unless you choose other media in Monitors.")
                color: Theme.muted
            }
            RowLayout {
                spacing: 8
                EditDialog.ActionButton {
                    objectName: "refreshYearText"
                    text: qsTr("Refresh")
                    icon.source: Theme.icon("reload")
                    enabled: !card.loading && !card.saving
                    Accessible.description: status.text
                    onClicked: card.yearText.refresh()
                }
                EditDialog.ActionButton {
                    objectName: "editYearText"
                    text: qsTr("Edit")
                    enabled: !card.saving
                    Accessible.name: editor.title
                    onClicked: editor.open()
                }
            }
        }
    }

    YearTextDialog {
        id: editor
        yearText: card.yearText
    }
}
