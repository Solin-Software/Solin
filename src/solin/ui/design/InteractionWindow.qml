import QtQuick
import QtQuick.Controls
import QtQuick.Templates as T
import Solin.I18n

ApplicationWindow {
    readonly property bool popupBlocking: _blockers > 0
    readonly property string uiLanguage: Qt.uiLanguage
    property int _blockers: 0

    // Every control and popup inherits this font. The style only covers its own scripts.
    onUiLanguageChanged: font = Languages.font(font, uiLanguage)

    // Popup.visible spans both transitions, including the period after focus returns.
    component PopupGuard: QtObject {
        required property T.Popup popup
        readonly property InteractionWindow host: popup.visible
            ? popup.parent?.Window.window as InteractionWindow : null
        property InteractionWindow registered

        function moveTo(next: InteractionWindow) {
            if (registered === next)
                return
            if (registered)
                registered._blockers--
            registered = next
            if (registered)
                registered._blockers++
        }

        onHostChanged: moveTo(host)
        Component.onDestruction: moveTo(null)
    }
}
