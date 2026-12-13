pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

Item {
    id: header

    required property string title
    property string subtitle: ""
    property Component icon
    property int sideMargin: 20
    property bool compact: false
    property int minimumInlineSectionWidth: 0
    property alias actions: actionRow.data

    readonly property bool hasActions: actionRow.implicitWidth > 0
    readonly property int horizontalSpacing: compact ? 8 : 14
    readonly property int verticalSpacing: 4
    readonly property real contentWidth: Math.max(0, width - 2 * sideMargin)
    readonly property real inlineActionWidth: Math.max(0, contentWidth - iconTile.implicitWidth
        - minimumInlineSectionWidth - 2 * horizontalSpacing)
    readonly property bool stackActions: minimumInlineSectionWidth > 0 && hasActions
        && inlineActionWidth < Math.min(actionRow.implicitWidth, minimumInlineSectionWidth)
    readonly property real contentHeight: stackActions
        ? titleRow.height + verticalSpacing + actionRow.height
        : Math.max(titleRow.height, actionRow.height)

    implicitHeight: Math.max(70, contentHeight + 16)

    RowLayout {
        id: titleRow
        x: header.sideMargin
        y: (header.height - (header.stackActions ? header.contentHeight : height)) / 2
        width: Math.max(0, header.contentWidth
            - (header.hasActions && !header.stackActions ? actionRow.width + spacing : 0))
        height: implicitHeight
        spacing: header.horizontalSpacing

        Rectangle {
            id: iconTile
            implicitWidth: 40
            implicitHeight: 40
            Layout.alignment: Qt.AlignVCenter
            radius: 11
            readonly property color accent: appTheme.accent
            color: Qt.rgba(accent.r, accent.g, accent.b, 0.10)
            border.color: Qt.rgba(accent.r, accent.g, accent.b, 0.28)
            border.width: 1

            Loader {
                anchors.centerIn: parent
                width: 20
                height: 20
                sourceComponent: header.icon
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.alignment: Qt.AlignVCenter
            spacing: 2

            Text {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: header.title
                textFormat: Text.PlainText
                color: appTheme.textPrimary
                font.pixelSize: header.compact ? 18 : 20
                font.weight: Font.Bold
                wrapMode: Text.Wrap
                Accessible.role: Accessible.Heading
            }

            Text {
                Layout.fillWidth: true
                visible: header.subtitle !== ""
                text: header.subtitle
                textFormat: Text.PlainText
                color: appTheme.textMuted
                font.pixelSize: 12
                elide: Text.ElideRight
            }
        }
    }

    RowLayout {
        id: actionRow
        x: header.width - header.sideMargin - width
        y: header.stackActions ? titleRow.y + titleRow.height + header.verticalSpacing
            : (header.height - height) / 2
        width: Math.min(implicitWidth, header.minimumInlineSectionWidth > 0 && !header.stackActions
            ? header.inlineActionWidth : header.contentWidth)
        height: implicitHeight
        spacing: header.horizontalSpacing
    }
}
