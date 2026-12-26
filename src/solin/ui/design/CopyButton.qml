import QtQuick
import QtQuick.Controls

Button {
    id: button
    required property string label
    required property string value
    required property var copyAction

    enabled: !!value
    text: feedback.running ? feedback.message : label
    Accessible.name: label
    implicitWidth: Math.max(implicitBackgroundWidth + leftInset + rightInset,
                            Math.ceil(Math.max(normal.advanceWidth, success.advanceWidth, failure.advanceWidth))
                            + leftPadding + rightPadding)
    TextMetrics { id: normal; font: button.font; text: button.label }
    TextMetrics { id: success; font: button.font; text: feedback.success }
    TextMetrics { id: failure; font: button.font; text: feedback.failure }
    CopyFeedback { id: feedback; target: button }
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()
    onValueChanged: feedback.stop()
    onClicked: feedback.report(copyAction())
}
