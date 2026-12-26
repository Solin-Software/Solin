pragma Singleton
import QtQuick

ThemeColors {
    dark: Application.styleHints.colorScheme === Qt.Dark
    readonly property bool highContrast: Application.styleHints.accessibility.contrastPreference === Qt.HighContrast
    readonly property bool motion: Application.styleHints.accessibility.motionPreference !== Qt.ReducedMotion
    readonly property int standard: motion ? 200 : 0
    readonly property int foldDuration: motion ? 235 : 0
    readonly property int fast: motion ? 145 : 0
    readonly property int faster: motion ? 83 : 0
    readonly property int hoverDuration: highContrast ? 0 : faster
    readonly property int gutter: 32
    readonly property int pageInset: 16
    readonly property int formMaxWidth: 1280
    readonly property int panelMaxWidth: 360
    readonly property int rail: 56
    readonly property int pageHeaderHeight: 56
    readonly property int pageHeaderInset: 11
    readonly property int pageSpacing: 20
    readonly property int radius: 8

    function icon(name: string): url {
        return Qt.resolvedUrl("icons/" + name + ".svg")
    }
}
