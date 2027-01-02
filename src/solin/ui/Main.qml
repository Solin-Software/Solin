pragma ComponentBehavior: Bound
import QtQuick
import Solin.I18n
import "profiles"
import "shell"

AppShell {
    id: app
    required property var distribution
    required property var profiles
    required property var fileOpen
    required property QtObject meetingLookup
    required property QtObject shortcutKeys
    readonly property string systemLanguage: Languages.resolve(Qt.locale().name)
    property string language: systemLanguage
    readonly property int themePreference: appearance.scheme
    property bool closePending: false
    property bool closeApproved: false
    property bool creating: false
    readonly property Workspace workspace: host.item as Workspace
    readonly property var current: profiles.catalog.find(p => p.key === profiles.activeId)
    locale: Qt.locale(language)
    inputBlocked: profiles.busy
    navigation: host.item
    readonly property bool fileOpenBlocked: popupBlocking || (dialogs.item as ProfileFlow)?.pickingFile === true
    onFileOpenBlockedChanged: fileOpen?.setBlocked(fileOpenBlocked)

    function applyLanguage(code: string) {
        code = Languages.resolve(code || systemLanguage)
        Languages.loadQtTexts(code)
        Qt.uiLanguage = code
        // Workspace rebuilds localized models synchronously when language changes.
        language = code
        profiles.sort(code)
    }

    Component.onCompleted: {
        applyLanguage(systemLanguage)
        appearance.apply(Qt.Unknown, false)
    }
    function finishClose() {
        closeApproved = true
        close()
        closeApproved = false
    }

    onClosing: event => {
        event.accepted = false
        if (profiles.busy) {
            closePending = true
            return
        }
        if (!closeApproved) {
            distribution.cancelInstall()
            if (!actions().prepare("close")) return
        }
        closePending = false
        event.accepted = profiles.requestClose()
        if (event.accepted) distribution.acceptClose()
    }

    Connections {
        target: app.distribution
        function onInstallRequested() { app.actions().request("install") }
        function onCloseRequested() { app.finishClose() }
    }

    Connections {
        target: app.profiles
        function onImportReady(name: string, skipped: var) {
            app.actions().reviewImport(name, skipped)
        }
        function onRetiring() {
            if (app.workspace) app.workspace.retiring = true
            host.sourceComponent = null
        }
        function onSucceeded(action: string) {
            const prefs = app.profiles.session?.preferences
            if (action === "profileImport" && !prefs) {
                app.creating = false
                app.applyLanguage(app.systemLanguage)
                appearance.apply(Qt.Unknown, false)
            }
            const destination = prefs ? sessionView : entryView
            if (host.sourceComponent !== destination) {
                app.applyLanguage(prefs?.language || app.systemLanguage)
                appearance.apply(prefs?.theme ?? Qt.Unknown, false)
                host.sourceComponent = destination
                if (prefs) app.creating = false
            } else app.profiles.sort(app.language)
            if (app.closePending) {
                app.closePending = false
                Qt.callLater(app.close)
            }
        }
        function onFailed(reason: string) {
            app.closePending = false
            if (app.workspace) app.creating = false
            app.actions().reportError(reason, !host.item)
        }
        function onCloseReady() { Qt.callLater(app.finishClose) }
    }

    Loader {
        id: host
        anchors.fill: parent
        focus: true
        enabled: !app.inputBlocked
    }

    ThemeTransition {
        id: appearance
        target: host
    }

    Component {
        id: entryView
        ProfileEntry {
            meetingLookup: app.meetingLookup
            controller: app.profiles
            creating: app.creating
            language: app.language
            theme: app.themePreference
            onLanguageChosen: code => app.applyLanguage(code)
            onThemeChosen: scheme => appearance.apply(scheme, true)
            onChosen: profile => app.profiles.activate(profile.key)
            onCreateRequested: app.creating = true
            onCanceled: {
                app.applyLanguage(app.systemLanguage)
                appearance.apply(Qt.Unknown, false)
                app.creating = false
            }
            onManageRequested: app.actions().manage()
            onImportRequested: app.actions().importProfile()
            onSubmitted: (name, setup) => app.profiles.create(name, setup)
        }
    }

    Component {
        id: sessionView
        Workspace {
            meetingLookup: app.meetingLookup
            session: app.profiles.session
            distribution: app.distribution
            shortcutKeys: app.shortcutKeys
            theme: app.themePreference
            language: app.language
            navigationBlocked: app.navigationBlocked
            shortcutsBlocked: app.shortcutsBlocked
            onLanguageChosen: code => {
                preferences.setLanguage(code)
                app.applyLanguage(code)
            }
            onThemeChosen: scheme => {
                preferences.setTheme(scheme)
                appearance.apply(scheme, true)
            }
            footerIcon: Monogram { initials: app.current?.initials ?? "" }
            footerDescription: qsTr("Switch or manage profiles")
            footerText: app.current?.name ?? ""
            onFooterRequested: button => {
                if (!app.navigationBlocked) app.actions().showPicker(button)
            }
        }
    }

    function actions(): ProfileFlow {
        dialogs.active = true
        return dialogs.item as ProfileFlow
    }

    Loader {
        id: dialogs
        anchors.fill: parent
        active: false
        sourceComponent: ProfileFlow {
            controller: app.profiles
            delivery: app.distribution
            workspace: app.workspace
            onLeaveRequested: forCreation => {
                app.creating = forCreation
                app.profiles.leave()
            }
            onExitRequested: app.finishClose()
        }
    }
}
