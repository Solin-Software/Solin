pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import Solin.Window
import "../design"

InteractionWindow {
    id: window
    required property WindowFrame frame
    required property list<string> backSequences
    required property var navigation
    property bool inputBlocked: false
    readonly property bool menuOpen: navigation?.menuOpen ?? false
    readonly property bool hasHistory: navigation?.hasHistory ?? false
    readonly property bool shortcutsBlocked: menuOpen || popupBlocking || inputBlocked
    readonly property bool navigationBlocked: inputBlocked || popupBlocking || (navigation?.busy ?? false)
    readonly property bool canGoBack: hasHistory && !navigationBlocked
    readonly property string backLabel: qsTranslate("WindowHeader", "Back")
    readonly property real backExtent: (titleBar.item as WindowHeader)?.backExtent ?? 0
    readonly property real captionHeight: titleBar.height
    title: Application.name
    // Screen availability changes during full screen. Size only the initial window.
    Component.onCompleted: {
        width = Math.min(1080, Screen.desktopAvailableWidth - 48)
        height = Math.min(760, Screen.desktopAvailableHeight - 70)
    }
    minimumWidth: 680
    minimumHeight: 530
    color: Theme.frame
    palette.highlight: Theme.accent
    palette.highlightedText: Theme.accentText
    palette.accent: Theme.accent
    readonly property real captionButtonWidth: (titleBar.item as WindowHeader)?.buttonWidth ?? 0
    property int captionHover: -1

    function back(reason: int) {
        if (!navigationBlocked)
            navigation?.back(reason)
    }

    // The shared tooltip moves between windows and lives outside the padded content.
    Binding {
        readonly property Window host: titleBar.ToolTip.toolTip.parent?.Window.window ?? null
        readonly property real safeTop: host?.SafeArea.margins.top ?? 0
        target: titleBar.ToolTip.toolTip
        property: "topMargin"
        when: safeTop > 0
        value: safeTop
    }

    header: Loader {
        id: titleBar
        active: window.frame.presentation !== WindowFrame.NativeToolbar
        visible: active
        sourceComponent: WindowHeader {
            integrated: window.frame.presentation === WindowFrame.ClientTitle
            hoveredButton: window.captionHover
            hasHistory: window.hasHistory
            canGoBack: window.canGoBack
            backLabel: window.backLabel
            onBack: reason => window.back(reason)
        }
    }

    Shortcut {
        sequences: [...window.backSequences]
        enabled: !window.navigationBlocked && (window.hasHistory || window.menuOpen)
        autoRepeat: false
        onActivated: window.back(Qt.ShortcutFocusReason)
    }

    Shortcut {
        sequences: [StandardKey.Find]
        enabled: !window.shortcutsBlocked && (window.navigation?.activePage?.findAction?.enabled ?? false)
        onActivated: window.navigation.activePage.findAction.trigger()
    }

    FocusPolicy {
        host: window
        overlay: window.Overlay.overlay
    }
}
