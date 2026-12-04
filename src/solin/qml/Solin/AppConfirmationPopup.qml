pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    id: dialog

    required property string heading
    required property string message
    required property string confirmationText
    property string confirmationObjectName: ""
    property string errorMessage: ""
    property color accent: appTheme.accentSelection
    signal confirmationRequested()

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: parent ? Math.max(0, Math.min(360, parent.width - 32)) : 360
    padding: 20
    modal: true
    dim: true
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    onOpened: cancel.forceActiveFocus()

    Overlay.modal: Rectangle { color: appTheme.black; opacity: 0.50 }
    background: Rectangle {
        radius: 16
        color: appTheme.surface
        border.color: appTheme.borderStrong
        border.width: 1
    }

    contentItem: ColumnLayout {
        spacing: 12
        Accessible.role: Accessible.Dialog
        Accessible.name: dialog.heading
        Accessible.description: dialog.message

        Text {
            Layout.fillWidth: true
            text: dialog.heading
            textFormat: Text.PlainText
            color: appTheme.textPrimary
            font.pixelSize: 16
            font.weight: Font.Bold
            wrapMode: Text.Wrap
            Accessible.role: Accessible.Heading
        }

        Text {
            Layout.fillWidth: true
            text: dialog.message
            textFormat: Text.PlainText
            color: appTheme.textSecondary
            font.pixelSize: 13
            wrapMode: Text.Wrap
        }

        Text {
            Layout.fillWidth: true
            visible: text !== ""
            text: dialog.errorMessage
            textFormat: Text.PlainText
            color: appTheme.danger
            font.pixelSize: 12
            wrapMode: Text.Wrap
        }

        GridLayout {
            id: actions
            readonly property bool stacked: dialog.availableWidth
                < cancel.implicitWidth + confirm.implicitWidth + columnSpacing

            Layout.fillWidth: stacked
            Layout.alignment: Qt.AlignRight
            columns: stacked ? 1 : 2
            columnSpacing: 8
            rowSpacing: 8

            ConfirmationButton {
                id: cancel
                objectName: "confirmationCancel"
                Layout.fillWidth: actions.stacked
                Layout.minimumWidth: 0
                text: qsTranslate("NameDialog", "Cancel")
                onClicked: dialog.close()
            }

            ConfirmationButton {
                id: confirm
                objectName: dialog.confirmationObjectName
                Layout.fillWidth: actions.stacked
                Layout.minimumWidth: 0
                text: dialog.confirmationText
                primary: true
                onClicked: dialog.confirmationRequested()
            }
        }
    }

    component ConfirmationButton: AppActionButton {
        id: action
        property bool primary: false
        implicitWidth: Math.ceil(labelMetrics.advanceWidth) + leftPadding + rightPadding
        implicitHeight: Math.max(34, implicitContentHeight + topPadding + bottomPadding)
        horizontalPadding: 13
        verticalPadding: 6

        TextMetrics {
            id: labelMetrics
            text: action.text
            font: label.font
        }

        contentItem: Text {
            id: label
            text: action.text
            textFormat: Text.PlainText
            color: action.primary ? appTheme.white
                : action.hovered ? appTheme.textPrimary : appTheme.textSecondary
            font.pixelSize: 13
            font.weight: Font.DemiBold
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            wrapMode: Text.Wrap
        }

        background: Rectangle {
            radius: 8
            color: action.primary
                ? (action.down ? Qt.darker(dialog.accent, 1.28)
                    : action.hovered ? Qt.darker(dialog.accent, 1.12) : dialog.accent)
                : action.down ? appTheme.hoverStrong
                : action.hovered ? appTheme.hover : "transparent"
            border.width: action.activeFocus ? 2 : 1
            border.color: action.activeFocus
                ? (action.primary ? appTheme.white : dialog.accent)
                : action.primary ? "transparent"
                : action.hovered ? appTheme.borderStrong : appTheme.border_
            Behavior on color {
                enabled: !action.down
                ColorAnimation { duration: 130 }
            }
            Behavior on border.color { ColorAnimation { duration: 130 } }
        }
    }
}
