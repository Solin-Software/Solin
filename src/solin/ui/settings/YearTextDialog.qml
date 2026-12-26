pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

EditDialog {
    id: dialog
    required property var yearText
    readonly property bool saving: yearText.status === "saving"
    property bool submitted: false

    title: qsTr("Edit annual text")
    preferredWidth: 560
    closePolicy: saving ? Popup.NoAutoClose : Popup.CloseOnEscape
    canSave: !saving && quote.text.trim().length > 0
        && (quote.text.trim() !== yearText.quote || reference.text.trim() !== yearText.reference)

    // Snapshot once. A fetch may finish while the operator is typing.
    onAboutToShow: {
        submitted = false
        quote.text = yearText.quote
        reference.text = yearText.reference
        render.stop()
        yearText.renderDraft(quote.text, reference.text)
    }
    onOpened: quote.forceActiveFocus(Qt.TabFocusReason)
    onAboutToHide: {
        render.stop()
        yearText.clearDraft()
    }

    Connections {
        target: dialog.yearText
        enabled: dialog.visible && dialog.submitted
        function onSaved() { dialog.accept() }
    }
    Timer {
        id: render
        interval: 180
        onTriggered: dialog.yearText.renderDraft(quote.text.trim(), reference.text.trim())
    }

    contentItem: ColumnLayout {
        spacing: 6
        ProjectionPreview {
            Layout.alignment: Qt.AlignHCenter
            Layout.bottomMargin: 6
            source: dialog.yearText.draftPreview
        }
        Label {
            id: quoteLabel
            text: qsTr("Scripture")
            font: Typography.strong
            color: Theme.text
        }
        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: 80
            clip: true
            AppTextArea {
                id: quote
                readOnly: dialog.saving
                textFormat: TextEdit.PlainText
                wrapMode: TextEdit.Wrap
                Accessible.name: quoteLabel.text
                KeyNavigation.priority: KeyNavigation.BeforeItem
                KeyNavigation.tab: reference
                onTextChanged: if (dialog.visible) render.restart()
            }
        }
        Label {
            id: referenceLabel
            text: qsTr("Bible reference")
            font: Typography.strong
            color: Theme.text
        }
        AppTextField {
            id: reference
            Layout.fillWidth: true
            readOnly: dialog.saving
            Accessible.name: referenceLabel.text
            onTextChanged: if (dialog.visible) render.restart()
            onAccepted: if (dialog.canSave) save.click()
        }
        Label {
            Layout.fillWidth: true
            id: feedback
            Layout.minimumHeight: metrics.height
            FontMetrics { id: metrics; font: feedback.font }
            text: dialog.submitted && dialog.yearText.status === "error"
                ? qsTr("Could not save the annual text. Try again.") : ""
            color: Theme.text
            wrapMode: Text.WordWrap
        }
    }

    footer: DialogButtonBox {
        defaultButton: save
        EditDialog.ActionButton {
            id: save
            objectName: "saveYearText"
            text: dialog.saving ? qsTr("Saving…") : dialog.acceptText
            enabled: dialog.canSave
            DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
            onClicked: {
                dialog.submitted = true
                dialog.yearText.save(quote.text.trim(), reference.text.trim())
            }
        }
        EditDialog.ActionButton {
            text: qsTranslate("EditDialog", "Cancel")
            enabled: !dialog.saving
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
        }
    }
}
