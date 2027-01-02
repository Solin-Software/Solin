pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Shapes
import "../design"

FocusScope {
    id: entry
    required property QtObject meetingLookup
    required property var controller
    required property bool creating
    required property string language
    required property int theme
    readonly property bool first: controller.catalog.length === 0
    readonly property bool showingForm: first || creating
    readonly property ProfileSetup setup: page.item as ProfileSetup
    readonly property bool hasHistory: (setup?.details ?? false) || (creating && !first)
    signal chosen(var profile)
    signal manageRequested()
    signal importRequested()
    signal createRequested()
    signal canceled()
    signal languageChosen(string code)
    signal themeChosen(int scheme)
    signal submitted(string name, var values)

    function back(reason: int) {
        if (setup?.details)
            setup.back(reason)
        else if (hasHistory)
            canceled()
    }

    Keys.onEscapePressed: event => {
        event.accepted = hasHistory && !event.modifiers && !(Window.window as InteractionWindow)?.popupBlocking
        if (event.accepted)
            back(Qt.ShortcutFocusReason)
    }

    Rectangle { anchors.fill: parent; color: Theme.frame }

    Loader {
        id: page
        anchors.centerIn: parent
        width: entry.showingForm ? parent.width : Math.min(456, parent.width - 2 * Theme.gutter)
        height: entry.showingForm ? parent.height : (item as Item)?.implicitHeight ?? 0
        focus: true
        sourceComponent: entry.showingForm ? creation : selection
    }

    Component {
        id: creation
        ProfileSetup {
            controller: entry.controller
            meetingLookup: entry.meetingLookup
            first: entry.first
            language: entry.language
            theme: entry.theme
            onLanguageChosen: code => entry.languageChosen(code)
            onThemeChosen: scheme => entry.themeChosen(scheme)
            onCanceled: entry.canceled()
            onImportRequested: entry.importRequested()
            onSubmitted: (name, values) => entry.submitted(name, values)
        }
    }

    Component {
        id: selection
        ColumnLayout {
            id: content
            spacing: 22

            ColumnLayout {
                id: header
                Layout.fillWidth: true
                spacing: 12
                Shape {
                    Layout.alignment: Qt.AlignHCenter
                    implicitWidth: 48
                    implicitHeight: 48
                    layer.enabled: true
                    layer.samples: 4
                    layer.textureSize: Qt.size(2 * width, 2 * height)
                    layer.smooth: true
                    Accessible.ignored: true
                    ShapePath {
                        strokeColor: Theme.highContrast ? Theme.text : Theme.accent
                        strokeWidth: 3
                        fillColor: "transparent"
                        capStyle: ShapePath.RoundCap
                        joinStyle: ShapePath.RoundJoin
                        PathSvg {
                            path: "M17 5a8 8 0 1 1 0 16a8 8 0 1 1 0-16Z "
                                + "M8 27h18a5 5 0 0 1 5 5c0 7-6 11-14 11S3 39 3 32a5 5 0 0 1 5-5Z"
                        }
                        PathSvg {
                            path: "M31 9a6.5 6.5 0 1 1 0 11M36 27h5a4 4 0 0 1 4 4c0 5-4 9-10 9"
                        }
                    }
                }
                Label {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                    text: qsTr("Choose a profile")
                    font: Typography.title
                    color: Theme.text
                    Accessible.role: Accessible.Heading
                }
            }

            ProfilePicker {
                Layout.fillWidth: true
                Component.onCompleted: focusList(Qt.OtherFocusReason)
                availableHeight: entry.height - header.implicitHeight - 2 * Theme.gutter - content.spacing
                controller: entry.controller
                onChosen: profile => entry.chosen(profile)
                onManageRequested: entry.manageRequested()
                onCreateRequested: entry.createRequested()
            }
        }
    }
}
