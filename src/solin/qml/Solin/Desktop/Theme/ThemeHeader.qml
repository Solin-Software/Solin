import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

RowLayout {
    id: header

    required property var theme
    required property var session
    property bool actionsEnabled: true
    readonly property bool compact: width < 630
    readonly property bool projectionActive: session.projectionActive
    signal saveAsRequested()
    signal exportRequested()
    signal projectRequested()

    layoutDirection: Qt.locale().textDirection
    spacing: 6
    enabled: actionsEnabled

    Action {
        id: saveAction
        text: qsTranslate("TalkThemeEditorView", "Save")
        enabled: header.session.canSave && !header.session.rendering && !header.session.importing
        onTriggered: header.session.save()
    }

    Action {
        id: saveAsAction
        text: qsTranslate("TalkThemeEditorView", "Save as preset")
        enabled: !header.session.rendering && !header.session.importing
        onTriggered: header.saveAsRequested()
    }

    Action {
        id: exportAction
        text: qsTranslate("TalkThemeEditorView", "Export image")
        enabled: !header.session.rendering && !header.session.importing
        onTriggered: header.exportRequested()
    }

    Action {
        id: projectAction
        text: qsTranslate("TalkThemeEditorView", "Project")
        enabled: header.session.canProject && !header.session.rendering && !header.session.importing
        onTriggered: header.projectRequested()
    }

    Action {
        id: projectionAction
        text: header.projectionActive ? qsTranslate("ProjectionBar", "Stop projection") : projectAction.text
        enabled: header.projectionActive || projectAction.enabled
        onTriggered: {
            if (header.projectionActive)
                header.session.stopProjection()
            else
                header.projectRequested()
        }
    }

    Label {
        Layout.leftMargin: 12
        Layout.fillWidth: true
        text: qsTranslate("MainWindow", "Talk theme")
        color: header.theme.textPrimary
        font.weight: Font.DemiBold
        elide: Text.ElideRight
    }

    ToolButton { visible: !header.compact; action: saveAction; palette.buttonText: header.theme.textPrimary }
    ToolButton { visible: !header.compact; action: saveAsAction; palette.buttonText: header.theme.textPrimary }
    ToolButton { visible: !header.compact; action: exportAction; palette.buttonText: header.theme.textPrimary }

    ToolButton {
        visible: header.compact || header.projectionActive
        Layout.rightMargin: 8
        text: "⋯"
        Accessible.name: qsTranslate("AdvancedTimerPage", "More")
        palette.buttonText: header.theme.textPrimary
        onClicked: actionsMenu.popup()

        Menu {
            id: actionsMenu
            palette.window: header.theme.surfaceChrome
            palette.windowText: header.theme.textPrimary
            palette.text: header.theme.textPrimary

            MenuItem { visible: header.compact; height: visible ? implicitHeight : 0; action: saveAction }
            MenuItem { visible: header.compact; height: visible ? implicitHeight : 0; action: saveAsAction }
            MenuItem { visible: header.compact; height: visible ? implicitHeight : 0; action: exportAction }
            MenuItem { visible: header.projectionActive; height: visible ? implicitHeight : 0; action: projectAction }
        }
    }

    ToolButton {
        objectName: "desktopThemeProjectionAction"
        visible: header.session.canProject
        action: projectionAction
        palette.buttonText: header.theme.textPrimary
        Layout.rightMargin: 8
    }
}
