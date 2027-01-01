pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "shell"
import "meetings"
import "library"
import "playlists"
import "ingest"
import "design"
import "monitors"
import "browser"
import "scenes"
import "bible"
import "compositions"
import "timer"
import "media_tree"
import "media_panel"
import "playback"
import "receive"
import "settings"
import "remote"
import "distribution"
import "automations"
import "background_songs"
import "zoom"
import "obs"
import "room"

NavigationHost {
    id: app
    required property QtObject meetingLookup
    required property var session
    required property var distribution
    readonly property bool updateInRail: true
    // A panel closes and a page loads asynchronously. Reveal the destination once both are done.
    property var pendingDestination: null
    function openFromPanel(section: Section, reveal: var) {
        pendingDestination = { section, reveal }
        dismissTool()
        Qt.callLater(continueToDestination)
    }
    function continueToDestination() {
        if (navigationBlocked || !pendingDestination) return
        const { section, reveal } = pendingDestination
        app.returnToSection(app.sections.indexOf(section))
        if (!app.activePage) return
        pendingDestination = null
        reveal(app.activePage)
    }
    onNavigationBlockedChanged: if (!navigationBlocked && pendingDestination) Qt.callLater(continueToDestination)
    onActivePageChanged: if (activePage && pendingDestination) Qt.callLater(continueToDestination)

    function openMedia(context: string, kind: string) {
        if (kind !== "playlist" && kind !== "linked") {
            openFromPanel(meetingsSection, () => session.meetings.show(context))
            return
        }
        const linked = kind === "linked"
        openFromPanel(playlistsSection, page => {
            (linked ? session.playlists.linked : session.playlists).open(context)
            // Going back returns to the list that holds the playlist.
            page.showLinked(linked)
        })
    }

    function openSettingsCategory(category: string) {
        openFromPanel(settingsSection, page => page.showCategory(category))
    }
    required property var shortcutKeys
    required property string language
    required property int theme
    signal languageChosen(string code)
    signal themeChosen(int scheme)
    readonly property var preferences: session.preferences
    readonly property var schedule: preferences.schedule
    rightPanelWidth: preferences.panelSizes.right
    bottomPanelHeight: preferences.panelSizes.bottom
    onRightPanelWidthChosen: width => preferences.setPanelSize("right", width)
    onBottomPanelHeightChosen: height => preferences.setPanelSize("bottom", height)
    rightPanelTool: preferences.rightPanelTool
    bottomPanelTool: preferences.bottomPanelTool
    onRightPanelToolChosen: key => preferences.setRightPanelTool(key)
    onBottomPanelToolChosen: key => preferences.setBottomPanelTool(key)
    sidebarOrder: preferences.sidebarLayout
    panelOrder: preferences.panelOrder
    onPanelOrderChosen: keys => preferences.setPanelOrder(keys)

    function impactMessage(reason: string): string {
        switch (reason) {
        case "playlists": return qsTr("Unsaved temporary playlists will be discarded.")
        case "import": return qsTr("The pending import will be canceled.")
        case "receive": return qsTr("The file being received will be canceled.")
        case "bibleTheme": return qsTr("Unsaved changes to the Bible theme will be discarded.")
        case "composition": return qsTr("Unsaved changes to the composition will be discarded.")
        case "room": return qsTr("The online meeting will end for everyone.")
        case "playback": return qsTr("The current track will close.")
        default: return ""
        }
    }

    Component.onCompleted: session.scenes.start(qsTr("Default"), qsTr("Media"), qsTr("Camera"))
    readonly property var player: session.playback
    tools: [
        WorkspaceTool {
            key: "monitors"
            title: qsTr("Monitors")
            glyph: "monitors"
            MonitorPanel {
                monitors: app.session.monitors
                idle: app.session.idle
            }
        },
        WorkspaceTool {
            id: roomTool
            key: "room"
            title: roomSection.title
            glyph: roomSection.glyph
            readonly property RoomPage page: app.activePage as RoomPage
            embedded: !!page && app.session.room.live
            embeddedVisible: !!page?.showingPeople
            onEmbeddedRequested: keyboard => page.showParticipants(keyboard)
            allowedDocks: WorkspaceTool.Right
            savedDock: app.session.room.pinned ? WorkspaceTool.Right : WorkspaceTool.Temporary
            badge: app.session.room.lobby.count + app.session.room.hands.count
            activity: app.session.room.live ? qsTr("Live") : ""
            onDockRequested: destination => app.session.room.setPinned(destination === WorkspaceTool.Right)
            RoomPanel {
                room: app.session.room
                editor: app.session.scenes
            }
        },
        WorkspaceTool {
            key: "scenes"
            title: scenesSection.title
            attention: {
                switch (app.session.scenes.recording.state) {
                case "idle": return ""
                case "recording": return qsTr("Recording in progress")
                case "stopping":
                case "finalizing": return qsTr("Saving recording…")
                default: return qsTr("Starting recording…")
                }
            }
            glyph: "scenes"
            allowedDocks: app.session.scenes.operator.ready
                          ? WorkspaceTool.Right | WorkspaceTool.Bottom : WorkspaceTool.Temporary
            savedDock: app.session.scenes.operator.ready ? app.session.scenes.operator.dock : WorkspaceTool.Temporary
            onDockRequested: destination => app.session.scenes.operator.setDock(destination)
            ScenePanel {
                editor: app.session.scenes
                onWindowRequested: sceneId => sceneWindows.open(sceneId)
                onViewPartRequested: {
                    if (!app.session.room.groups.active) return
                    app.session.room.setGroupsTab(true)
                    app.revealTool(roomTool)
                }
            }
        },
        WorkspaceTool {
            key: "timer"
            title: timerSection.title
            glyph: timerSection.glyph
            readonly property TimerPage page: app.activePage as TimerPage
            available: app.preferences.timerInRail
            embedded: !!page
            embeddedVisible: !!page?.showingSchedule
            onEmbeddedRequested: keyboard => page.showSchedule(keyboard)
            activity: app.session.timer.parts.summary.running ? qsTranslate("PartPanel", "In progress") : ""
            allowedDocks: WorkspaceTool.Right | WorkspaceTool.Bottom
            savedDock: app.preferences.timerDock
            onDockRequested: destination => app.preferences.setTimerDock(destination)
            TimerPanel {
                workspace: app.session.timer
                onScheduleRequested: keyboard => app.openFromPanel(timerSection, page => page.showSchedule(keyboard))
                onTimingRequested: app.openFromPanel(timerSection, page => page.configureTime())
                onEditRequested: app.openFromPanel(timerSection, page => page.editSchedule())
            }
        },
        WorkspaceTool {
            key: "media"
            title: qsTr("Media")
            glyph: "media"
            available: app.preferences.mediaInRail
            allowedDocks: WorkspaceTool.Right
            savedDock: app.preferences.mediaDock
            onDockRequested: destination => app.preferences.setMediaDock(destination)
            MediaPanel {
                media: app.session.mediaPanel
                folders: app.session.playlists.linked
                schedule: app.schedule
                onPlayRequested: key => app.session.playFrom(media.store, key)
                onPageRequested: app.openMedia(media.context, media.kind)
                onListsRequested: app.openFromPanel(playlistsSection, page => page.showLinked(media.linked))
            }
        },
        WorkspaceTool {
            key: "song"
            title: qsTranslate("SettingsPage", "Background song")
            glyph: "audio"
            available: app.session.backgroundSongs.enabled
            activity: app.session.backgroundSongs.playing ? qsTranslate("BackgroundSongPanel", "Playing") : ""
            BackgroundSongPanel { songs: app.session.backgroundSongs }
        },
        WorkspaceTool {
            key: "zoom"
            title: qsTranslate("SettingsPage", "Zoom Meetings")
            glyph: "zoom"
            available: !!app.session.zoom?.enabled
            allowedDocks: WorkspaceTool.Right
            savedDock: app.session.zoom?.dock ?? WorkspaceTool.Temporary
            onDockRequested: destination => app.session.zoom.setDock(destination)
            ZoomPanel { zoom: app.session.zoom }
        },
        WorkspaceTool {
            key: "obs"
            title: qsTranslate("ObsSettings", "OBS Studio")
            glyph: "obs"
            available: app.session.obs.enabled
            allowedDocks: WorkspaceTool.Right | WorkspaceTool.Bottom
            savedDock: app.session.obs.dock
            onDockRequested: destination => app.session.obs.setDock(destination)
            ObsPanel {
                obs: app.session.obs
                onSettingsRequested: app.openSettingsCategory("obs")
            }
        },
        RemoteTool { remote: app.session.remote },
        WorkspaceTool {
            key: "updates"
            bottom: true
            title: qsTranslate("UpdateSettings", "Updates")
            glyph: "download"
            available: app.updateInRail && (app.distribution.updates.compatible
                       || app.distribution.transfer === "downloading")
            UpdatesPanel {
                delivery: app.distribution
                onSettingsRequested: app.openSettingsCategory("updates")
            }
        },
        WorkspaceTool {
            key: "notices"
            bottom: true
            title: qsTr("Notifications")
            glyph: "bell"
            badge: app.distribution.inbox.unread
            activity: badge ? qsTr("Unread · %1").arg(badge) : ""
            NoticePanel { inbox: app.distribution.inbox }
        }
    ]
    RemoteAddressDialog { remote: app.session.remote }
    PresetCapture { editor: app.session.scenes }
    SceneWindows {
        id: sceneWindows
        editor: app.session.scenes
    }
    PresetCapture { editor: app.session.scenes.roomEditor }
    SceneWindows {
        id: roomSceneWindows
        editor: app.session.scenes.roomEditor
    }
    Component {
        id: roomScenesPage
        ScenesPage {
            preferences: app.preferences
            title: qsTranslate("RoomPage", "Room scenes")
            editor: app.session.scenes.roomEditor
            onWindowRequested: sceneId => roomSceneWindows.open(sceneId)
        }
    }
    ClockOutputs { output: app.session.timer.clock }
    ProjectionOutputs {
        id: projections
        monitors: app.session.monitors
        player: app.player
    }
    Connections {
        target: app.session.screenShare
        function onRaiseOutputs() { projections.raiseVisible() }
    }
    ShareNotice { service: app.session.screenShare }
    readonly property PlaybackPreview preview: activePage as PlaybackPreview
    onPreviewChanged: if (!preview) player.detachPreview()
    Connections {
        target: app.player
        function onTrackChanged() {
            if (!app.player.hasSession && app.preview)
                app.dismiss(app.preview)
        }
    }
    Component {
        id: previewPage
        PlaybackPreview {
            retainOnSectionChange: false
            player: app.player
            shortcutsEnabled: !!app.preview && !app.shortcutsBlocked
            onCollapseRequested: app.dismiss(app.preview)
            Shortcut {
                sequence: "Escape"
                enabled: !!app.preview && !app.shortcutsBlocked
                onActivated: app.back(Qt.ShortcutFocusReason)
            }
        }
    }
    function togglePreviewPage() {
        if (preview)
            dismiss(preview)
        else
            push(previewPage, {}, StackView.Immediate)
    }

    function closePresentation(reason: int) {
        player.closeSession()
        activePage?.forceActiveFocus(reason)
    }

    bottomBar: player.hasSession ? playerBar : null
    Component {
        id: playerBar
        PlayerBar {
            player: app.player
            subtitle: player.current.mediaType === "browser" ? browserSection.title
                      : player.current.mediaType === "timer" ? qsTr("Countdown")
                      : player.current.format
            commands: app.session.mediaCommands
            preferences: app.preferences
            expanded: !!app.preview
            onTogglePreview: app.togglePreviewPage()
            onCloseRequested: reason => app.closePresentation(reason)
        }
    }
    QtObject {
        readonly property var controls: app.session.automation.controls
        readonly property bool blocked: app.shortcutsBlocked || app.session.screenShare.starting
        readonly property list<string> reserved: app.activePage?.pageShortcuts ?? []
        readonly property TimerPage timer: app.activePage as TimerPage
        readonly property bool emptySchedule: !!timer?.emptySchedules
        onEmptyScheduleChanged: app.session.setEmptyScheduleVisible(emptySchedule)
        onBlockedChanged: controls?.setGuard(blocked, reserved)
        onReservedChanged: controls?.setGuard(blocked, reserved)
        Component.onCompleted: {
            controls.setGuard(blocked, reserved)
            controls.attach(app.Window.window)
        }
    }

    Component {
        id: meetingDetail
        MeetingTreePage {
            id: detail
            session: app.session
            idleBusy: app.session.idle.busy
            onIdleRequested: key => app.session.idleFrom(detail.store, key)
            onPlayRequested: key => app.session.playFrom(detail.store, key)
        }
    }

    Connections {
        target: app.session
        function onExpandRequested() {
            if (!app.preview)
                app.togglePreviewPage()
        }
    }
    IngestDialogs { session: app.session }
    Connections {
        target: app.session.bibleProjection.editor
        function onOpenRequested() { app.openFromPanel(bibleSection, page => page.showEditor()) }
    }
    Connections {
        target: app.session.compositions
        function onOpenRequested() { app.selectSection(app.sections.indexOf(compositionsSection), false) }
    }
    onLanguageChanged: {
        session?.compositions.retranslate()
        session?.bibleProjection.themesChanged()
        session?.biblePicker.themesChanged()
        session?.timer.parts.translate()
    }
    Connections {
        target: app.session.playlists.linked
        function onFailed(reason: string) {
            if (reason === "duplicate") return
            playlistFailure.show(reason, false)
        }
        function onMeetingFailed(reason: string) {
            playlistFailure.show(reason, true)
        }
        function onOpened(store: QtObject) {
            app.openSectionDetail(app.sections.indexOf(playlistsSection), playlistDetail, {store, catalog: app.session.playlists.linked})
        }
    }
    Connections {
        target: app.session.playlists
        function onFailed(reason: string) {
            const catalog = app.activePage as PlaylistsPage
            if (reason === "duplicate" && catalog?.submittingName) return
            playlistFailure.show(reason, false)
        }
        function onOpened(store: QtObject) {
            app.openSectionDetail(app.sections.indexOf(playlistsSection), playlistDetail, { store })
        }
    }
    AppDialog {
        id: playlistFailure
        objectName: "playlistFailure"
        property string reason
        property bool meeting
        function show(error: string, forMeeting: bool) {
            reason = error
            meeting = forMeeting
            open()
        }
        title: meeting ? qsTranslate("MeetingFolderControl", "Meeting folder") : playlistsSection.title
        footer: DialogFooter { text: qsTranslate("FlyoutActions", "OK"); role: DialogButtonBox.AcceptRole }
        contentItem: DialogMessage {
            text: playlistFailure.reason === "in_use" ? qsTranslate("MediaTreePage", "File in use. Stop playback or close the preview, then try again.")
                : playlistFailure.reason === "busy" ? qsTranslate("MediaTreePage", "The linked folder is busy. Try again shortly.")
                : playlistFailure.reason === "unavailable" ? qsTranslate("PlaylistsPage", "Linked folder unavailable")
                : playlistFailure.meeting ? qsTranslate("MeetingFolderControl", "Could not update the meeting folder. Refresh to try again.")
                : playlistFailure.reason === "conflict" ? qsTranslate("PlaylistsPage", "The playlist changed. Try again.")
                : playlistFailure.reason === "duplicate" ? qsTranslate("PlaylistsPage", "A playlist with this name already exists.")
                : qsTranslate("PlaylistsPage", "Could not complete the playlist operation. Try again.")
        }
    }
    Component {
        id: playlistDetail
        MediaTreePage {
            id: playlistPage
            property var catalog: app.session.playlists
            title: catalog.title
            Connections {
                target: playlistPage.catalog
                function onChanged() {
                    const owner = playlistPage.StackView.view
                    if (owner?.currentItem === playlistPage && !playlistPage.catalog.current)
                        owner.popCurrentItem(StackView.Immediate)
                }
            }
            idleBusy: app.session.idle.busy
            session: app.session
            onIdleRequested: key => app.session.idleFrom(store, key)
            onPlayRequested: key => app.session.playFrom(store, key)
            secondaryActions: [
                ...(catalog.temporary ? [savePlaylist] : []),
                playList, shuffleList
            ]
            Action {
                id: savePlaylist
                text: qsTr("Save playlist…")
                onTriggered: {
                    playlistName.text = playlistPage.title
                    saveDialog.open()
                }
            }
            Action {
                id: playList
                text: qsTr("Play all")
                enabled: playlistPage.store.ready
                onTriggered: app.session.playAll(playlistPage.store, false)
            }
            Action {
                id: shuffleList
                text: qsTr("Shuffle")
                enabled: playlistPage.store.ready
                onTriggered: app.session.playAll(playlistPage.store, true)
            }
            EditDialog {
                id: saveDialog
                title: qsTr("Save playlist")
                canSave: !!playlistName.text.trim()
                contentItem: TextField { id: playlistName; maximumLength: 255 }
                onAccepted: playlistPage.catalog.change("save", "", playlistName.text)
            }
        }
    }

    readonly property SectionGroup more: SectionGroup {
        key: "more"
        title: qsTr("More")
        glyph: "apps"
    }
    sections: [
        Section {
            id: meetingsSection
            key: "meetings"
            title: qsTr("Meetings")
            glyph: "meetings"
            activeGlyph: "meetings-active"
            MeetingsPage {
                id: overview
                meetings: app.session.meetings
                Connections {
                    target: overview.meetings
                    function onOpenRequested(store: QtObject, kind: string, meetingDay: string) {
                        if (app.activePage === overview)
                            app.push(meetingDetail, { store, kind, meetingDay })
                    }
                }
                title: meetingsSection.title
                weeks: app.session.meetingWeeks
                schedule: app.schedule
            }
        },
        Section {
            id: browserSection
            key: "browser"
            title: qsTr("Browser")
            glyph: "browser"
            activeGlyph: "browser-active"
            BrowserPage {
                title: browserSection.title
                browser: app.session.browser
                preferences: app.preferences
                language: app.language
                occluded: app.overlayActive
            }
        },
        Section {
            id: roomSection
            key: "room"
            title: qsTr("Online room")
            glyph: "room"
            activeGlyph: "room-active"
            RoomPage {
                title: roomSection.title
                room: app.session.room
                editor: app.session.scenes
                onPinRequested: pinned => app.pinTool(roomTool, pinned ? WorkspaceTool.Right : WorkspaceTool.Temporary)
                onScenesRequested: app.push(roomScenesPage)
            }
        },
        Section {
            id: scenesSection
            key: "scenes"
            title: qsTr("Scenes")
            glyph: "scenes"
            activeGlyph: "scenes-active"
            ScenesPage {
                preferences: app.preferences
                title: scenesSection.title
                editor: app.session.scenes
                onWindowRequested: sceneId => sceneWindows.open(sceneId)
            }
        },
        Section {
            id: timerSection
            key: "timer"
            title: qsTr("Timer")
            glyph: "timer"
            activeGlyph: "timer-active"
            TimerPage {
                title: timerSection.title
                workspace: app.session.timer
                preferences: app.preferences
                meetingLookup: app.meetingLookup
            }
        },
        Section {
            id: playlistsSection
            key: "playlists"
            title: qsTr("Playlists")
            glyph: "playlists"
            activeGlyph: "playlists-active"
            PlaylistsPage { catalog: app.session.playlists }
        },
        Section {
            id: librarySection
            key: "library"
            title: qsTr("Library")
            glyph: "library"
            activeGlyph: "library-active"
            defaultGroup: app.more
            LibraryPage {
                title: librarySection.title
                catalog: app.session.library
                ingest: app.session.ingest
                offline: app.session.offline
                player: app.player
            }
        },
        Section {
            id: receiveSection
            key: "receive"
            title: qsTr("Receive")
            glyph: "receive"
            activeGlyph: "receive-active"
            defaultGroup: app.more
            attention: app.session.receive.unseen ? qsTr("New items received") : ""
            ReceivePage {
                title: receiveSection.title
                receive: app.session.receive
            }
        },
        Section {
            id: compositionsSection
            key: "compositions"
            title: qsTr("Compositions")
            glyph: "compositions"
            activeGlyph: "compositions-active"
            defaultGroup: app.more
            CompositionsPage {
                preferences: app.preferences
                editor: app.session.compositions
                title: compositionsSection.title
            }
        },
        Section {
            id: bibleSection
            key: "bible"
            title: qsTr("Bible")
            glyph: "book"
            activeGlyph: "book-active"
            defaultGroup: app.more
            BiblePage {
                catalog: app.session.bibleProjection
                title: bibleSection.title
            }
        },
        Section {
            id: settingsSection
            key: "settings"
            attention: !app.updateInRail && app.distribution.updates.compatible
                       ? qsTranslate("UpdateSettings", "Updates") : ""
            title: qsTr("Settings")
            glyph: "settings"
            activeGlyph: "settings-active"
            bottom: true
            SettingsPage {
                distribution: app.distribution
                sidebar: app.sidebar
                remote: app.session.remote
                preferences: app.preferences
                linkedFolders: app.session.playlists.linked
                title: settingsSection.title
                yearText: app.session.yearText
                backgroundSongs: app.session.backgroundSongs
                zoom: app.session.zoom
                obs: app.session.obs
                sharing: app.session.screenShare
                shortcutKeys: app.shortcutKeys
                meetings: app.session.meetings
                languageCatalog: app.session.languageCatalog
                mediaLanguage: app.preferences.mediaLanguage
                videoQualities: app.preferences.videoQualities
                videoQuality: app.preferences.videoQuality
                meetingsAutoDownload: app.preferences.meetingsAutoDownload
                onMediaLanguageChosen: code => app.preferences.setMediaLanguage(code)
                onVideoQualityChosen: height => app.preferences.setVideoQuality(height)
                onMeetingsAutoDownloadToggled: value => app.preferences.setMeetingsAutoDownload(value)
                meetingLookup: app.meetingLookup
                schedule: app.schedule
                onScheduleEdited: value => app.preferences.setSchedule(value)
                theme: app.theme
                language: app.language
                onOpenShortcuts: app.push(automationPage)
                onLanguageChosen: code => app.languageChosen(code)
                onThemeChosen: scheme => app.themeChosen(scheme)
            }
        }
    ]

    Component {
        id: automationPage
        AutomationPage { automation: app.session.automation; keys: app.shortcutKeys }
    }
}
