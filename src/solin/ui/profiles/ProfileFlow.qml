pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs as Dialogs
import "../design"

Item {
    id: flow
    required property var controller
    required property var delivery
    required property var workspace
    signal exitRequested()
    signal leaveRequested(bool forCreation)
    property bool forCreation: false
    property var target: null
    property string operation: ""
    property list<string> reasons
    property string version
    property Panel activePanel: null
    readonly property bool pickingFile: importer.visible || exporter.visible
    readonly property bool endingSession: operation === "close" || operation === "install"
        || controller.endsSession(operation, target?.key ?? "")
    function reportError(reason: string, startup: bool) {
        failure.reason = reason
        failure.startup = startup
        failure.open()
    }

    function choose(profile: var) {
        if (profile.key === controller.activeId) return
        target = profile
        request("open")
    }

    function leave(create: bool) {
        flyout.close()
        forCreation = create
        request("leave")
    }

    function edit(profile: var) {
        target = profile
        manager.close()
        form.reset(profile)
        editor.open()
    }

    function manage() {
        manager.open()
    }

    function importProfile() {
        if (!controller.busy) importer.open()
    }

    function reviewImport(name: string, skipped: var) {
        review.begin(name, skipped, "")
    }

    function request(action: string) {
        if (prepare(action)) commit()
    }

    function prepare(action: string): bool {
        if (confirm.visible || controller.busy) return false
        operation = action
        version = action === "install" ? delivery.updates.availableVersion : ""
        reasons = endingSession && workspace ? controller.session.interruptionReasons() : []
        if (action === "remove" || action === "install" || reasons.length) {
            confirm.open()
            return false
        }
        return true
    }

    function commit() {
        switch (operation) {
        case "close": exitRequested(); break
        case "install": delivery.confirmInstall(version, reasons); break
        case "open": controller.activate(target.key); break
        case "leave": leaveRequested(forCreation); break
        case "rename": controller.rename(target.key, form.name); break
        case "remove": controller.remove(target.key); break
        }
    }

    function showPicker(button: Item) {
        flyout.parent = button
        flyout.open()
    }

    // Qt can restore window focus at the end of an exit transition, after
    // the next dialog has already taken focus.
    function restorePanelFocus() {
        if (activePanel && !activePanel.activeFocus)
            activePanel.forceActiveFocus(Qt.PopupFocusReason)
    }

    Connections {
        target: flow.controller
        function onProfileImported(key: string, name: string) {
            if (flow.controller.activeId) {
                manager.open()
                members.currentIndex = flow.controller.catalog.findIndex(profile => profile.key === key)
                members.revealCurrent()
            }
            feedback.show(qsTr("Profile imported") + " · " + name)
        }
        function onProfileExported() {
            feedback.show(qsTranslate("CompositionsPage", "Export complete"))
        }
        function onSucceeded(action: string) {
            editor.close()
            if (action === "rename" || (action === "remove" && flow.controller.catalog.length
                && flow.controller.activeId === manager.activeAtOpen)) manager.open()
        }
    }

    AppFlyout {
        id: flyout
        objectName: "profileFlyout"
        background: Rectangle {
            color: Theme.surface
            radius: Theme.radius
            border.color: Theme.line
        }
        width: 332
        padding: 14
        topPadding: 8
        bottomPadding: 8
        margins: 8
        x: parent ? parent.width + 6 : 0
        y: parent ? parent.height - height : 0
        onAboutToShow: choices.focusList((parent as AbstractButton)?.visualFocus ? Qt.TabFocusReason : Qt.PopupFocusReason)
        onActiveFocusChanged: if (opened && !activeFocus) close()
        onClosed: {
            if (flow.activePanel)
                flow.restorePanelFocus()
            else if (parent && !flow.controller.busy)
                parent.forceActiveFocus(Qt.PopupFocusReason)
        }
        contentItem: ProfilePicker {
            id: choices
            availableHeight: Math.min(488, flow.height - 48)
            controller: flow.controller
            compact: true
            onChosen: profile => {
                flyout.close()
                flow.choose(profile)
            }
            onCreateRequested: flow.leave(true)
            onLeaveRequested: flow.leave(false)
            onManageRequested: {
                flyout.close()
                flow.manage()
            }
        }
    }

    component Panel: AppDialog {
        id: panel
        width: Math.min(480, parent.width - 2 * Theme.gutter)
        enabled: !flow.controller.busy
        closePolicy: flow.controller.busy ? Popup.NoAutoClose : Popup.CloseOnEscape
        onAboutToShow: flow.activePanel = panel
        onAboutToHide: if (flow.activePanel === panel) flow.activePanel = null
        onClosed: flow.restorePanelFocus()
    }

    Panel {
        id: manager
        objectName: "profileManager"
        property string activeAtOpen
        title: qsTr("Manage profiles")
        onAboutToShow: activeAtOpen = flow.controller.activeId
        onOpened: members.forceActiveFocus(Qt.TabFocusReason)
        footer: DialogButtonBox {
            EditDialog.ActionButton {
                objectName: "manageImport"
                text: importer.title
                DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
                onClicked: flow.importProfile()
            }
            EditDialog.ActionButton {
                text: qsTr("Close")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
        contentItem: ProfileList {
            id: members
            managing: true
            model: flow.controller.catalog
            activeId: flow.controller.activeId
            implicitHeight: heightFor(flow.height - 180)
            onChosen: profile => flow.edit(profile)
            onOptions: (profile, anchor, position) => {
                optionsMenu.profile = profile
                optionsMenu.popup(anchor, position.x, position.y)
            }
        }
    }

    AppMenu {
        id: optionsMenu
        objectName: "profileMenu"
        property var profile
        MenuItem {
            objectName: "editProfile"
            text: editor.title
            onTriggered: flow.edit(optionsMenu.profile)
        }
        MenuItem {
            objectName: "exportProfile"
            text: exporter.title
            onTriggered: review.begin(optionsMenu.profile.name, [], optionsMenu.profile.key)
        }
    }

    Dialogs.FileDialog {
        id: importer
        objectName: "profileImport"
        title: qsTr("Import profile")
        nameFilters: [qsTr("Solin profile (*.solinprofile)")]
        onAccepted: if (!flow.controller.busy && selectedFile.toString())
            flow.controller.inspectProfile(selectedFile)
    }

    Dialogs.FileDialog {
        id: exporter
        objectName: "profileExport"
        title: qsTr("Export profile")
        fileMode: Dialogs.FileDialog.SaveFile
        nameFilters: importer.nameFilters
        defaultSuffix: "solinprofile"
        onAccepted: if (!flow.controller.busy && review.exportKey && selectedFile.toString())
            flow.controller.exportProfile(review.exportKey, selectedFile)
    }

    Panel {
        id: review
        objectName: "profileReview"
        property string profileName
        property string exportKey
        property list<string> skipped
        property bool fromManager
        readonly property bool importing: !exportKey
        title: importing ? importer.title : exporter.title

        function begin(name: string, omissions: var, key: string) {
            fromManager = manager.visible
            manager.close()
            profileName = name
            skipped = omissions
            exportKey = key
            details.resetPosition()
            open()
        }

        onOpened: reviewCancel.forceActiveFocus(Qt.TabFocusReason)
        onRejected: {
            if (importing) flow.controller.cancelImport()
            if (fromManager) manager.open()
        }
        onAccepted: {
            if (importing) {
                flow.controller.confirmImport()
            } else {
                manager.open()
                exporter.open()
            }
        }
        contentItem: ProfileTransferSummary {
            id: details
            profileName: review.profileName
            skipped: review.skipped
            implicitHeight: Math.min(contentHeight, flow.height - 180)
        }
        footer: DialogButtonBox {
            EditDialog.ActionButton {
                objectName: "confirmProfileTransfer"
                text: review.importing ? qsTranslate("PlaylistsPage", "Import") : qsTranslate("PlaylistsPage", "Export")
                highlighted: enabled
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            EditDialog.ActionButton {
                id: reviewCancel
                text: qsTr("Cancel")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
    }

    ToolTip {
        id: feedback
        objectName: "profileFeedback"
        parent: flow
        timeout: 2400
        width: Math.min(implicitWidth, flow.width - 2 * Theme.gutter)
        x: (flow.width - width) / 2
        y: flow.height - height - Theme.pageInset
        contentItem: Label {
            text: feedback.text
            textFormat: Text.PlainText
            elide: Text.ElideRight
            color: feedback.palette.toolTipText
        }
    }

    Panel {
        id: editor
        objectName: "profileEditor"
        title: qsTr("Edit profile")
        onOpened: form.focusName()
        onRejected: manager.open()
        contentItem: ProfileNameField {
            id: form
            controller: flow.controller
            onSubmitted: flow.request("rename")
        }
        footer: DialogButtonBox {
            EditDialog.ActionButton {
                text: qsTr("Delete profile")
                enabled: !flow.controller.busy
                DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
                onClicked: flow.request("remove")
            }
            EditDialog.ActionButton {
                text: qsTr("Save")
                highlighted: enabled
                enabled: form.canSubmit
                DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
                onClicked: form.submitted()
            }
            EditDialog.ActionButton {
                text: qsTr("Cancel")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
    }

    Panel {
        id: confirm
        objectName: "sessionConfirmation"
        readonly property bool exiting: flow.operation === "close"
        readonly property bool installing: flow.operation === "install"
        readonly property bool valid: !installing || (flow.delivery.packageReady
            && flow.delivery.updates.availableVersion === flow.version && flow.delivery.updates.action === "install")
        onValidChanged: if (!valid && visible) reject()
        readonly property bool deleting: flow.operation === "remove"
        readonly property bool leaving: flow.operation === "leave"
        readonly property bool startingSetup: leaving && flow.forCreation
        title: exiting ? qsTr("Close Solin?") : installing ? qsTr("Install Solin %1?").arg(flow.version)
               : deleting ? qsTr("Delete profile?") : startingSetup ? qsTr("Leave to create a new profile?")
               : leaving ? qsTr("Leave profile?") : qsTr("Switch profiles?")
        onAboutToShow: cancel.forceActiveFocus(Qt.TabFocusReason)
        onOpened: cancel.forceActiveFocus(Qt.TabFocusReason)
        contentItem: DialogMessage {
            text: {
                const messages = []
                if (confirm.installing) {
                    if (flow.delivery.updates.isDowngrade)
                        messages.push(qsTr("You’re switching to an older stable version."))
                    messages.push(qsTr("Solin will close to install the update."))
                } else if (confirm.deleting) {
                    messages.push(qsTr("“%1” and all its settings will be permanently deleted.").arg(flow.target?.name ?? ""))
                } else if (!confirm.exiting) {
                    messages.push(confirm.startingSetup ? qsTr("If you cancel setup, you’ll return to profile selection.")
                        : confirm.leaving ? qsTr("Return to the profile picker?")
                        : qsTr("Switch to “%1”?").arg(flow.target?.name ?? ""))
                }
                if (flow.workspace && flow.reasons.length)
                    messages.push(flow.reasons.map(reason => flow.workspace.impactMessage(reason)).join("\n"))
                return messages.join("\n\n")
            }
            visible: !!text
        }
        footer: DialogButtonBox {
            EditDialog.ActionButton {
                text: confirm.exiting ? qsTr("Close") : confirm.installing ? qsTr("Install")
                    : confirm.deleting ? qsTr("Delete") : confirm.leaving ? qsTr("Leave") : qsTr("Switch")
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            EditDialog.ActionButton {
                id: cancel
                text: qsTr("Cancel")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
        property bool reviewAgain: false
        onAccepted: {
            if (!valid) return
            if (flow.endingSession && flow.workspace
                    && flow.controller.session.interruptionReasons().some(reason => !flow.reasons.includes(reason))) {
                reviewAgain = true
                return
            }
            flow.commit()
        }
        onClosed: {
            if (reviewAgain) {
                reviewAgain = false
                flow.request(flow.operation)
            }
        }
    }

    Panel {
        id: failure
        objectName: "profileFailure"
        property string reason
        property bool startup
        readonly property bool closingApp: reason === "close"
        title: qsTr("Profile unavailable")
        contentItem: DialogMessage {
            text: failure.reason === "duplicate" ? qsTr("This profile name is already in use.")
                : failure.reason === "profileRead" ? qsTr("Could not read the profile file.")
                : failure.reason === "profileWrite" ? qsTr("Could not export the profile.")
                : failure.reason === "profileImport" ? qsTr("Could not import the profile.")
                : failure.reason === "import" ? qsTr("Could not import profiles. You can try again or continue without importing.")
                : failure.reason === "save" || failure.closingApp ? qsTr("Changes could not be saved. Check local storage and try again.")
                : qsTr("The profile operation failed. Check local storage and try again.")
        }
        closePolicy: startup ? Popup.NoAutoClose : Popup.CloseOnEscape
        footer: DialogButtonBox {
            EditDialog.ActionButton {
                objectName: "skipProfileImport"
                visible: failure.reason === "import"
                text: qsTr("Skip for now")
                DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
                onClicked: {
                    failure.close()
                    flow.controller.skipImport()
                }
            }
            EditDialog.ActionButton {
                visible: failure.closingApp
                text: qsTr("Exit without saving")
                DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
                onClicked: flow.controller.discardAndClose()
            }
            EditDialog.ActionButton {
                visible: failure.startup || failure.closingApp || failure.reason === "save"
                text: qsTr("Retry")
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            EditDialog.ActionButton {
                text: failure.closingApp ? qsTr("Cancel") : qsTr("Close")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
        onAccepted: {
            if (closingApp) flow.exitRequested()
            else if (reason === "save") flow.controller.retrySave()
            else flow.controller.start()
        }
        onRejected: if (startup) flow.exitRequested()
    }
}
