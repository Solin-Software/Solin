# Solin technical reference

Solin uses Python, PySide6, Qt Quick Controls and a private libobs runtime.
See [Contributing](../CONTRIBUTING.md) for setup and verification or
[Installing Solin](installation.md) to use a release.

| Area | Topics |
| --- | --- |
| Desktop | [Architecture](#architecture), [profiles](#profiles), [migration](#profile-migration), [navigation](#window-and-navigation), [design system](#design-system) |
| Preparation | [Meetings](#meetings), [JW music](#jw-music), [Bible projection](#bible-projection), [Bible audio](#bible-audio), [Bible video](#bible-video), [JW videos](#jw-videos), [Library](#library), [receiving files](#receiving-files), [playlists and media tree](#media-tree), [linked folders](#linked-folders), [browser](#browser) |
| Presentation | [Projection](#quick-access-and-projection), [playback and import](#playback-and-import), [scenes](#scenes), [compositions](#compositions), [timers](#timers) |
| Integrations | [Settings and automation](#settings-and-automation), [Hub transport](#hub-transport), [online room](#online-room), [remote access](#remote-access) |
| Maintenance | [Performance](#responsiveness), [translation](#translation), [distribution and updates](#distribution-and-updates), [licensing](licensing.md), [release notes](release-notes/README.md), [architecture decisions](adr/README.md) |

## Architecture

[bootstrap.py](../src/solin/bootstrap.py) sets the Qt style, constructs engine-owned services and injects them through `setInitialProperties`. [Main.qml](../src/solin/ui/Main.qml) keeps a single [AppShell](../src/solin/ui/shell/AppShell.qml) and native frame alive. A single content loader hosts either [ProfileEntry](../src/solin/ui/profiles/ProfileEntry.qml) or a disposable [Workspace](../src/solin/ui/Workspace.qml).

```mermaid
flowchart TD
    Boot[Bootstrap] --> Shell[Main · AppShell]
    Boot --> Frame[WindowFrame]
    Frame --> Shell
    Boot --> Controller[ProfileController]
    Controller --> Worker[StorageWorker]
    Worker --> DB[ProfileRepository · SQLite]
    Controller --> Session[ProfileSession]
    Shell --> Host{Active session?}
    Host -->|No| Entry[ProfileEntry]
    Shell --> Flow[ProfileFlow · on demand]
    Entry --> Controller
    Flow --> Controller
    Session --> Tree[MediaTree per destination]
    Tree --> Worker
    Session --> Workspace
    Host -->|Yes| Workspace[Workspace · NavigationHost]
    Workspace --> Rail[SideBar]
    Workspace --> Stack[SectionHost · One StackView per section]
    Workspace --> Playback[Playback · PlayerBar and preview]
    Session --> Commands[MediaCommands]
    Commands <--> Controls[System media controls]
    Controls <--> Taskbar[Windows thumbnail toolbar]
```

| Boundary | Responsibility | Extension rule |
| --- | --- | --- |
| [Python features](../src/solin/features) | Domain behavior, Qt presenters, persistence and I/O, grouped by capability | Keep independent logic free of window and QML dependencies. |
| [Core](../src/solin/core) | Shared services and domain contracts | Keep the interfaces independent of the pages that use them. |
| [Platform](../src/solin/platform) | OS integration and native window lifecycle | Isolate OS APIs behind adapters. Keep the system frame fallback usable. |
| [QML features](../src/solin/ui) | Composition, input, transitions and view state | Request operations through properties, signals and slots. Keep page-local controls near the page. |
| [Design](../src/solin/ui/design) and [shell](../src/solin/ui/shell) | Shared controls, visual roles, focus, navigation and layout | Promote behavior here when it has a shared contract across features. |

Add Python features under `src/solin/features/<capability>` and presentation under `src/solin/ui/<capability>`. Compose cross-feature dependencies at startup, in the session or at the QML composition boundary. A view may observe an existing model and send commands. Backend code must not search the visual tree, import the bootstrap module or depend on a page's lifetime. Keep ownership explicit across threads and the Qt object tree.

The [decision records](adr/README.md) describe the architecture at the time of each decision.
For the documents cited by ADR-0001 and ADR-0002, see the archived
[Scenes plan](https://github.com/Solin-Software/Solin/blob/2ce33b9ae78707175a1df6ecfa1dbe079c6df77a/docs/native-scenes-engine-implementation-plan.md),
[performance methodology](https://github.com/Solin-Software/Solin/blob/2ce33b9ae78707175a1df6ecfa1dbe079c6df77a/docs/native-media-performance.md)
and [build instructions](https://github.com/Solin-Software/Solin/blob/2ce33b9ae78707175a1df6ecfa1dbe079c6df77a/docs/building.md).

## Profiles

- [Profile setup](../src/solin/ui/profiles/ProfileSetup.qml) starts with the system language and theme. Both choices preview immediately. The second step requires a unique name and an explicit JW media language. Meeting times are optional and automatic downloads start off. Create saves the entire draft atomically. One profile opens directly. Multiple profiles require an explicit choice each launch.
- The monogram above Settings opens the profile picker. Arrow keys navigate profiles. Tab and Shift+Tab move between the list and commands. **New profile** uses the same exit path as **Leave profile**. Canceling the exit keeps the workspace intact. During setup, Esc or Back returns to the previous step without losing edits. From the first step it returns to the picker if profiles exist. Cancel discards the draft and restores the system appearance and language.
- **Leave profile** ends the session and returns to explicit selection, even with one profile. Renaming preserves identity and the current session. Deleting the active profile returns to entry even if one remains. Deleting the last opens creation. Local profiles separate preferences within an OS account and provide no authentication.
- Switching profiles, leaving, closing the main window and installing an automatic update use the same [session confirmation](../src/solin/ui/profiles/ProfileFlow.qml). Installation always asks. Switching, leaving and closing ask when a temporary playlist, pending import, unsaved Bible theme, unsaved composition with confirmation enabled, online room or playback session would be affected. Cancel keeps the session open. Pending writes and destination reads must succeed before playback and the workspace close. Activation cancels meeting work and waits for scans, transfers, preparation tasks and the previous playback supervisor to finish. Each activation builds fresh services and opens Meetings. Storage errors keep the current session available for recovery.

### Profile storage

The [bootstrap](../src/solin/bootstrap.py) sets both Qt organization and application names to `Solin` for installed builds and `SolinDev` for source runs. Each has a separate cache, camera credential namespace and single-instance endpoint. The storage worker serializes writes to `desktop/solin.sqlite3` under Qt's [AppLocalDataLocation](https://doc.qt.io/qt-6/qstandardpaths.html#StandardLocation-enum). The desktop directory separates managed files from file-based profiles, even where local and roaming data share a root. SQLite 3.37 or later is required for [STRICT tables](https://www.sqlite.org/stricttables.html).

The primary desktop instance writes [diagnostics](../src/solin/diagnostics.py) to `logs/solin.log` beside the profile database. The file rotates at 2 MiB with five backups. The writer uses a bounded queue with capacity reserved for critical events. Excess events may be dropped. Shutdown allows one second to drain accepted events. A stalled disk can leave the last records unwritten.

The log includes application and Qt versions, platform, Python warning and error sites and classified QML warnings. During the desktop session, exceptions escaping the application boundary, Python thread failures and callbacks reported through `sys.excepthook` retain the exception class and up to 16 innermost module, function and line references. The original hooks still run. The same sanitization applies to logged exceptions. Native crash dumps and errors before logging starts are outside this scope.

The media supervisor records libobs startup, readiness, failures and exits, plus changes in camera error codes. A cleared issue can also mean the source was removed. [Media failure metadata](../src/solin/core/media/diagnostics.py) distinguishes local files, resolved cached downloads, remote streams and generated content. Kind and extension are allowlisted suffix hints. Unknown suffixes stay private. Neither field verifies the codec or file contents.

The log excludes free-form messages, media paths, camera URLs and credentials. Set `SOLIN_MEDIA_STDERR=1` only for local troubleshooting. It forwards raw media process output to the terminal and can expose sensitive data.

Use [structured events](../src/solin/core/diagnostics.py) for operational state changes. Use fixed event and field names, integer measurements and known enum codes. The event constructor checks these constraints at runtime. Keep any additional destinations downstream of sanitization. Console output and crash dumps have different privacy properties.

```mermaid
erDiagram
    legacy_profiles |o--o| profiles : maps
    profiles ||--o{ monitor_allocations : assigns
    profiles ||--o{ schedules : owns
    profiles ||--o{ background_song_preferences : configures
    profiles ||--o{ zoom_preferences : configures
    profiles ||--o{ bindings : assigns
    profiles ||--o{ event_rules : orders
```

- Each UUID owns its name and scalar options. Foreign keys cascade profile deletion. A single read transaction loads a validated [snapshot](../src/solin/features/profiles/model.py) before activation.
- QML observes [Preferences](../src/solin/features/profiles/preferences.py) and issues named commands. [ProfileController](../src/solin/features/profiles/controller.py) coalesces edits and submits immutable before/after values. A failed write restores the previous checkpoint while retaining newer edits for retry.
- The [repository](../src/solin/features/profiles/repository.py) commits only changed columns and records in one transaction. Concurrent edits to the same scalar use the last committed value. Conflicting changes to a display assignment, schedule, binding or rule abort the batch. Other instances see committed changes on reload.

### Profile transfer

**Manage profiles** offers **Import profile** and a per-row **Export profile** command. Import is also available during initial setup. Each `.solinprofile` contains one saved profile. Treat it as private. It can include folder paths, network addresses, camera endpoints, automations and artwork from hidden layers.

```mermaid
flowchart LR
    UI[ProfileFlow] --> Controller[ProfileController]
    Controller --> Worker[StorageWorker]
    Worker --> Repository[ProfileRepository]
    Repository -->|consistent read| Package[Profile package]
    Package -->|validate and stage| Preview[Name and omissions]
    Preview -->|confirm| Copy[New UUID and one SQLite transaction]
    Preview -->|cancel| Cleanup[Discard staging]
```

- [Interchange](../src/solin/features/profiles/transfer.py) uses a bounded ZIP with a versioned JSON manifest and content-addressed PNGs for personal Bible themes and compositions. The worker flushes pending edits before export. Saved [preferences](../src/solin/features/profiles/portable.py), meeting times, shortcuts and rules, custom timer plans, annual text edits, scenes and recording settings travel together. Paths remain references. Playlists, meeting content, downloads, run history, installation settings, credentials, invitations and device approvals stay local. OBS connections that used a password start disabled.
- The file format evolves independently of SQLite and the application release. Keep compatible additions in `profile.settings`. Missing options use current defaults. Unknown fields, unsupported values and incompatible groups appear in the preview. Interdependent records such as an automation set import as a unit. Reject an unreadable container, invalid assets or an unsupported envelope version. [Database upgrades](#profile-migration) still run when opening local storage.
- Confirmation consumes the reviewed copy once. A name collision gets a numeric suffix at preview time. A later conflict or storage failure aborts the import and rolls back new artwork. The current session stays open. Without a session, the user chooses a profile explicitly.

### Shared media storage

Keep binary files on the filesystem and durable metadata in SQLite. The [catalog](../src/solin/core/media/catalog.py) lives in the same database as the profiles. Its rows survive profile removal and meeting expiry. Each media worker opens its own short-lived connection. Never pass a connection across threads or hold a write transaction during network requests, hashing or file operations.

```mermaid
flowchart LR
    Profiles[Profile trees] -->|URL or expected digest| Catalog[(media_assets)]
    Catalog -->|SHA-256 of original bytes| Images[media_assets/]
    Catalog -->|SHA-256 of full URL| Downloads[media/]
    Catalog -->|name, title, type and size| List[Shared downloads]
```

- **Identity.** The key pairs a family with a digest. Image and download keys use different inputs. The extension fixes the relative filename. Keep occurrence titles and edits in the owning tree. The shared record stores the available title, filename, size, type and original URL for downloads. External user files stay outside the catalog.
- **Publication.** Record the identity before atomically publishing the binary. Only a completed file is available for playback. A database row alone never proves availability. Remove bytes before retiring the record. Preserve image identity while references remain so repair restores the same path. Tree references can exist before download or after eviction.
- **Recovery.** Before expiry, the [media migration](../src/solin/features/profiles/media_migration.py) matches completed downloads against saved URLs and verifies legacy image sidecars against their SHA-256 when bytes exist. Retire matching JSON only after a successful batch commit. Keep invalid or conflicting inputs for inspection. An old download whose last URL was already lost retains its available file information. A hash cannot recover a missing URL.

### Profile migration

On first startup, the [storage worker](../src/solin/features/profiles/worker.py) checks the current environment’s file-based profiles before opening the catalog. The [source adapter](../src/solin/features/profiles/legacy.py) reads `profiles.json` under Qt’s `AppDataLocation`, profile files and native preferences. Installed builds import from `Solin`. Source runs import from `SolinDev`.

- **Completion and retry.** The [repository](../src/solin/features/profiles/repository.py) commits the batch and its completion marker together. A missing or empty registry also completes this check. A failed first import can be retried or skipped for this session. Run `solin --import-profiles` to check again, for example after restoring a backup.
- **Scope.** Import saved preferences, meeting schedules and recent trees, personal playlists, timer schedules, scenes, [compositions](#compositions), linked folders, automations, room and remote settings. Only an explicit beta preference enables beta updates. Stage and moderator approvals belong to the room. Devices previously approved for remote control through the room must sign in to the separate remote control service. TLS identities and remote sessions stay local to an installation.
- **Rollback.** The importer leaves the original registry, native preferences, credentials and profile files in place. Returning to an older release restores access to that snapshot. Changes in SQLite are not written back. User media and linked folders remain references to shared files. Downloads and caches are not duplicated.

- **Unsupported meeting items** — Keep the occurrence, its title and its position. Store the original source details in meeting metadata. A media row with no type and no path is an inert placeholder. Exclude it from playback queues, artwork, file checks, downloads and bulk removal of additional media. The operator can still move, rename or remove it explicitly.
- **Identity.** A fingerprint of the source ID and creation time maps to a UUID. Duplicate names receive numeric suffixes. Per-profile import revisions preserve local edits. Deletion retains a mapping with no destination, so another import cannot recreate a removed profile.
- **SQLite upgrades.** [Schema initialization](../src/solin/features/profiles/schema.py) upgrades a versioned database in one transaction and validates the result before recording its `user_version`. Unknown or newer databases are rejected without modification. To allow a downgrade, keep a backup from before the upgraded release first opens the database. A backup taken after migration still requires a release that supports the newer schema.
- **Extending storage** — Model durable structured state in the feature and write it through the same local database. Keep large files and regenerable caches separate. Add a schema upgrade for layout changes and incompatible changes to stored documents. Schema 51 adds per-theme Bible reference formats and a revisioned theme library while preserving existing font and scale preferences. Extend the source adapter and the central import transaction for new legacy data, applying only missing revisions to the mapped, still-existing UUID. Never rerun earlier steps or use display names as identifiers. Test upgrades, failed batches, retries and deletion with disposable sources.

## Window and navigation

`WindowFrame` selects a presentation before QML loads and attaches to the native surface after creation. Each surface has its own `ExitStack`. Release resources in reverse order on partial failure, recreation and destruction.

Each profile remembers the main window's normal bounds relative to its display's work area and whether it was maximized or fullscreen. Minimizing preserves the last visible state. If the display is unavailable, the window opens centered on the primary display. Wayland compositors control positioning. [ProfileWindow](../src/solin/features/profiles/window.py) uses the profile storage worker and flushes pending geometry on profile changes and exit.

- **Windows** extends the client area with `WM_NCCALCSIZE`. QML supplies caption geometry. The Win32 adapter accounts for per-monitor scaling, implements [hit testing](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-nchittest), tracks hover and forwards caption presses. QML handles capture, cancellation and Qt window commands. The OS owns drag and resize. Back and the app icon occupy the same rail-width slot.
- **macOS** uses a compact unified AppKit toolbar. Back stays in place and is disabled at the root. The frame color extends under the transparent toolbar and [ApplicationWindow](https://doc.qt.io/qt-6/qml-qtquick-controls-applicationwindow.html) applies safe areas. Native appearance follows the selected scheme.
- **Other backends**, forced native frames and adapter failures use system decoration with a Back-only strip below it. Back is disabled at the root.

| Context | Navigation contract |
| --- | --- |
| Root section | Register a `Section` with a stable key in Workspace. `bottom` fixes Settings below the menu. `SectionHost` loads roots asynchronously on first visit. Each section keeps its own stack for the profile session. Switching resumes the last page. Reselecting the active section returns to its root and emits `resetRequested` there. Meetings returns to the current week. |
| Detail | Push onto the active stack. Use `openSectionDetail` for explicit destinations that replace a saved path. Fade with `Theme.fast`. Block reentry while the stack is busy. |
| Local tab | Move the indicator and panel in the selection direction. Keep history unchanged. |
| Player preview | Push and dismiss immediately. The queue panel consumes Back first. Set `retainOnSectionChange` to false to dismiss the preview on section changes while preserving the underlying page and playback. |

Back, Alt+Left and the platform equivalent on macOS use `AppShell.back()`. Close an open menu first, then offer the command to the active page through `canGoBack` and `backRequested`, then pop one detail. Modal guards suspend global commands. Test state retention by opening a playlist, switching sections and returning to Playlists.

The sidebar expands over the page, including the labeled toggle aligned with the page header. The scrim and input shield cover the header, page and player. Outside presses dismiss the menu without activating or hovering underlying controls. Tab stays within the expanded menu. Esc dismisses it. Only the destinations scroll. Keep the toggle, profile and settings fixed.

Set `defaultGroup` to a shared [SectionGroup](../src/solin/ui/shell/SectionGroup.qml) on related sections. The sidebar shows the children of a group inline when expanded or in a flyout when compact. The selection indicator moves to the group when its children are hidden. Groups have no page or history. Each member keeps its own stack. Set `Section.attention` to a translated description of a pending change. It appears as a dot and as the accessible description of the section, or of its group while the section is hidden.

Each profile can reorder the menu and move sections into or out of groups under Settings. The workspace opens in the first section of the menu. [SidebarLayout](../src/solin/ui/shell/SidebarLayout.qml) combines the declared sections with the saved keys. The declared order is the default and places a group at its first member. A section missing from the saved order follows its nearest default neighbor, unknown keys are skipped until the next edit, and empty groups are hidden. Read the current group from the layout. Keep the `sections` list fixed, since its indices identify the page stacks. A profile that uses the default order saves nothing, so it follows later changes to the default.

### Quick access and projection

- Declare a [WorkspaceTool](../src/solin/ui/shell/WorkspaceTool.qml) in [Workspace](../src/solin/ui/Workspace.qml) with a stable key, translated title, glyph and panel component. The default is a temporary modal flyout. Set `allowedDocks` to `WorkspaceTool.Right`, `WorkspaceTool.Bottom` or their bitwise union. The rail reserves 48 logical pixels. Opening the flyout covers the right dock without resizing the page. Both panel headers align with the page header. The rail stays interactive so operators can switch tools directly. Pressing the active tool, pressing Esc or clicking the shaded workspace dismisses the flyout. Accent highlights only the tool open in the flyout. A docked or embedded tool keeps the resting icon with a neutral mark, because its panel is already visible and the button still works. The browser yields to the same overlay guard as other app flyouts.
- When a page hosts a tool directly, bind `embedded` to suspend its separate dock and handle `embeddedRequested` to reveal and focus the existing panel. Bind `embeddedVisible` if compact layouts can hide that panel. The saved dock is restored when leaving the page.
- A dock shows one panel at a time, with tabs for multiple tools. Each feature saves where its tool is docked, and the profile saves one tab order for all tools and the open tab of each dock. [QuickAccessRail](../src/solin/ui/shell/QuickAccessRail.qml) derives the tabs from both, so the order never depends on which tool loads first. A newly pinned tool goes last. A tool that is unavailable, still loading or hosted by the open page returns to its place, and to the front if its tab was open. Pin through `NavigationHost.pinTool` to record the order. The right dock temporarily yields its space when its smallest size would leave the remaining workspace below the window minimum width. The rail still opens those tools temporarily. The pin command then stays focusable, explains the lack of space and does nothing. Set `unavailableReason` on [IconButton](../src/solin/ui/design/IconButton.qml) for the same behavior elsewhere. Keyboard activation on the rail enters the pinned tool at its `ToolPanel.entryFocus`. Esc leaves details first, then returns to the rail without unpinning. Dock selection belongs to the workspace. Views can be unloaded. Keep long-lived state and connections in the feature service.
- [NavigationHost](../src/solin/ui/shell/NavigationHost.qml) sets the space and size limits for each [ToolDock](../src/solin/ui/shell/ToolDock.qml). Docks and editor panels share the [divider behavior](#design-system). Drag the divider or focus it and use the arrow keys, Home and End. A drag saves on release and Escape cancels it.
- **Monitors** opens temporarily. Secondary displays default to media. A timer reservation persists while the clock is hidden and needs explicit confirmation to release. Bulk actions skip reserved displays and the windowed preview.
- **Windowed preview** defaults to off. Each profile remembers the switch and reopens the preview on activation. Closing the preview itself turns the switch off. Closing Solin or switching profiles preserves the setting.
- **Floating preview.** On the primary display, open at a 50 logical pixel inset from the available upper-left corner with 30% of the available height. Dragging the picture requests a system move. Qt Quick constrains edge and corner drags to 16:9. A temporary Qt cursor override lasts through the resize even outside the window. Double-click to toggle primary fullscreen. Esc restores the previous bounds. A compositor such as Wayland can choose the initial position. Only the producer-paced floating preview requests a zero swap interval on Direct3D to reduce stalls during resize.
- **Audience windows.** Media and clock windows [cover their assigned display](../src/solin/platform/display_output.py) and suppress pointer and mouse actions. With shared Spaces on macOS, the frameless window stays on the desktop because native fullscreen blanks the operator's display. Other configurations use Qt fullscreen. [WindowFade](../src/solin/ui/design/WindowFade.qml) animates media window opacity on Windows, Cocoa and X11 with compositing. Reduced motion and other backends use immediate transitions. Re-enabling mid-fade retains the same output. Disconnection, ownership transfer and shutdown bypass animation.
- [DisplayTopology](../src/solin/features/monitors/displays.py) observes Qt screen, geometry and primary changes. Serial numbers take precedence over display names for storage. Without serials, port or geometry changes can affect identification. Commands address the live connection and recheck ownership before applying. [Monitors](../src/solin/features/monitors/presenter.py) publishes the desired outputs independently of the panel. [ProjectionOutputs](../src/solin/ui/monitors/ProjectionOutputs.qml) manages one window per active handle. The profile stores the preview flag separately from physical display overrides (off or timer).

### Idle screen

- **Settings → General** shows the annual text. Refresh replaces the current edit only after a successful official lookup. Editing renders a separate draft. Save commits the text and reference to SQLite for this profile, year and JW media language. Cancel leaves the projected frame untouched.
- [YearText](../src/solin/features/yeartext/presenter.py) checks the local year on activation, application focus and day boundaries. It reads the profile override, then the shared official cache, then WOL. An unavailable translation falls back to the interface's publication language. Workers parse and store the result and render a 1920 × 1080 PNG with the bundled JW mark. A local serif face is available immediately. The [font service](../src/solin/features/yeartext/fonts.py) downloads and converts Wt ClearText Bold, caches the versioned font and requests a new frame when ready. The font and generated artwork are disposable files.
- **Monitors → Idle screen** accepts a local image or video for this session. The same command is available on eligible [tree rows](../src/solin/ui/media_tree/TreeCommands.qml), including completed downloads. It uses the full source. [IdleScreen](../src/solin/features/monitors/idle.py) holds cache leases and commits a replacement on engine acknowledgement. A rejected selection leaves the previous one intact. Reset restores the latest annual text. Switching profiles discards the media selection.
- The [sidecar](../src/solin/core/media/sidecar/background.py) prepares candidates off the control thread. A single muted video loops at normal speed while a delivery or preview scene needs it. Leaving the last consumer retires the live decoder and prepares a fresh one for a restart at zero. Preparation captures the first frame once in BGRA inside the sidecar. Moving frames stay on the native rendering path. Each audience display fits the source to its own canvas.

```mermaid
flowchart LR
  Text[Annual text] --> Idle[Idle source]
  Local[Session image or video] --> Idle
  Video[Foreground visual] --> Program[Solin content]
  Idle -->|No visual or audio only| Program
  Program --> Scenes[Scenes]
  Scenes --> Displays[Displays and shareable window]
  Video --> Operator[Expanded player]
  Audio[Audio artwork] --> Operator
```

## Design system

[Qt FluentWinUI3](https://doc.qt.io/qt-6/qtquickcontrols-fluentwinui3.html) supplies the control style. For new interactions, start with the shared [design components](../src/solin/ui/design/). Consult [Windows controls and patterns](https://learn.microsoft.com/en-us/windows/apps/design/controls/) for WinUI 3 interaction guidance and [Fluent 2](https://fluent2.microsoft.design/) for visual design. Check actual API support in the Qt documentation for the [pinned PySide6 version](../pyproject.toml). Preserve Qt semantics for keyboard, accessibility and editing. Customize shared components in one place. Some Qt controls use a fallback style. Check actual controls on the target backend before relying on a platform-specific behavior.

- **Typography** comes from [Typography.qml](../src/solin/ui/design/Typography.qml). Use semantic roles such as `Typography.body`, `rowStrong`, `groupTitle`, `pageTitle` and `pageSubtitle`. Partial fonts inherit the family and unspecified attributes from Qt. Keep tabular digits for aligned times. Avoid hardcoding a Windows font on other platforms. Chinese, Japanese and Korean need an explicit family from [script_fonts](../src/solin/core/script_fonts.py), or Qt mixes their typefaces within a word. [InteractionWindow](../src/solin/ui/design/InteractionWindow.qml) and the application font apply it on every language change. Painters that choose their own family call `localized_font`. Validate clipping and fallback glyphs with long translations and display scaling. See [Fluent typography](https://fluent2.microsoft.design/typography), [Windows type guidance](https://learn.microsoft.com/en-us/windows/apps/design/signature-experiences/typography) and [Qt font inheritance](https://doc.qt.io/qt-6/qml-qtquick-controls-control.html#font-prop).
- **Color and geometry** come from [Theme.qml](../src/solin/ui/design/Theme.qml). It selects the active scheme through `Application.styleHints.colorScheme`. Edit [ThemeColors.qml](../src/solin/ui/design/ThemeColors.qml) for both the live palette and the appearance previews. Pair `accent` with `accentText` for selections. The rail keeps the frame color and `overlayScrim` separates it from content. Review previews, persistence, Fluent controls and native chrome together when adding a scheme.
- **Icons** live in [design/icons](../src/solin/ui/design/icons) as standalone SVGs. Use `Theme.icon(name)` and [Qt control icon colors](https://doc.qt.io/qt-6/qtquickcontrols-icons.html) for monochrome controls. Reuse one file across colors and themes. For icon-only actions, set the target dimensions on [IconButton](../src/solin/ui/design/IconButton.qml) and the SVG extent with `size`. The shared control removes the style's text padding so compact targets can display their requested icons. Supply `activeGlyph` only for a distinct selected shape or fill, following [Fluent iconography](https://fluent2.microsoft.design/iconography). Translucent fills preserve the outline's contrast. Keep accessible names in translated QML. Keep feature illustrations in `artwork/` beside the QML files. Separate foreground icons and labels from background effects.
- **Menu commands.** Use [AppMenu.OptionalItem](../src/solin/ui/design/AppMenu.qml) with `included` for commands that apply only to certain selections. Excluded commands leave the menu model, including its spacing and width calculations. Use `enabled` for temporarily unavailable commands and `AppMenu.Items` for model-generated choices.
- **Right-clicks.** [RightClickArea](../src/solin/ui/design/RightClickArea.qml) gives the frontmost target an exclusive grab so a click in a flyout cannot also activate the surface beneath it. Moving beyond the system drag threshold cancels the click.
- **Row context menus.** Attach [ContextHandler](../src/solin/ui/design/ContextHandler.qml) to the row body. It extends `RightClickArea` with a passive touchscreen hold so the view can still scroll. Follow the [Windows context menu conventions](https://learn.microsoft.com/windows/apps/develop/ui/controls/menus-and-context-menus) and offer the same commands as More. Exclude independent controls, drag grips and interactive thumbnails. Check `held` before invoking the primary button action on release. Use [ContextKeys](../src/solin/ui/design/ContextKeys.js) for Menu and Shift+F10. Anchor pointer requests at the gesture and keyboard requests at the current row.
- **Media grids.** [MediaGrid](../src/solin/ui/design/MediaGrid.qml) and [MediaCard](../src/solin/ui/design/MediaCard.qml) share geometry, artwork, duration and keyboard focus between the video picker and received files. Set `subtle` on cards inside dialogs, which are already raised surfaces.
- **Page messages.** [InfoStrip](../src/solin/ui/design/InfoStrip.qml) shows a lasting state inside the page, with an optional action and a dismiss button.
- **Reorderable lists.** Pair [ReorderListView](../src/solin/ui/design/ReorderListView.qml) with [ReorderSlot](../src/solin/ui/design/ReorderSlot.qml) for flat, fixed-height lists. Provide the handle and row content. Use [ReorderMenu](../src/solin/ui/design/ReorderMenu.qml) for a single-pointer alternative to dragging. Keep the model stable during the gesture. Convert visual indices to domain order at the boundary and reconcile the pending order when the worker responds. Hierarchical media edits retain their own geometry and drop rules.
- **Panels and forms.** Use [PanelFlyout](../src/solin/ui/design/PanelFlyout.qml) for panels that already draw their own background and margins. [FormScrollPane](../src/solin/ui/design/FormScrollPane.qml) keeps a focused field visible when a dialog has limited height.
- **Dividers.** [PanelResizer](../src/solin/ui/design/PanelResizer.qml) uses the smaller of the available space and the configured maximum. Zero preference fills that range. A saved size shrinks only as needed and returns when space allows. Use `fits` to switch to a flyout below the minimum. Bind `preferredValue` to the profile and persist only `chosen`. [EditorSidePanel](../src/solin/ui/design/EditorSidePanel.qml) reserves the canvas first, then sizes the right panel before the left. Both scene editors share widths. Compositions has its own pair.
- **Image panning.** Use [PanArea](../src/solin/ui/design/PanArea.qml) for the thumbnail and the expanded image. Pressing closes the hand immediately. Movement still follows the surface's drag threshold. During an active pan, the handler retains the grab while a window-local hover shield keeps the closed-hand cursor and suppresses unrelated hover feedback. The shield accepts no buttons.
- **Color choice.** [ColorButton](../src/solin/ui/design/ColorButton.qml) shows a color and opens its picker. For other openers, such as a menu command, give [ColorPickerFlyout](../src/solin/ui/design/ColorPickerFlyout.qml) a parent and call `choose()`. Both report `chosen` only after the user confirms a different color, following the [Windows color picker guidance](https://learn.microsoft.com/en-us/windows/apps/develop/ui/controls/color-picker). The owner validates and stores it. Set `alphaEnabled` only where transparency is supported. Avoid the `ColorDialog` of Qt, which has no FluentWinUI3 variant and opens a separate window on Windows.
- **Hover feedback** uses [HoverSurface](../src/solin/ui/design/HoverSurface.qml) for custom backgrounds. Bind the control's hover state and give presses or selection priority with `highlighted`. Only pointer entry and exit animate, using `Theme.hoverDuration` (83 ms, immediate for reduced motion or high contrast). Keep geometry stable and preserve the built-in style for standard Qt controls.
- **Motion and accessibility** use `Theme.motion` and `Theme.highContrast`. A manual theme change fades a temporary snapshot unless reduced motion or software rendering requires an immediate switch. Keep focus visible, give icon buttons translated names and combine color with shape, text or a selection indicator. Verify contrast for custom surfaces. Explicit high-contrast behavior varies by component.

### Page composition

[AppPage](../src/solin/ui/shell/AppPage.qml) lays out the header before the body in keyboard order. The body keeps its viewport height when the section is hidden so scrolling to the end survives section switches. Bind a section title to its translated `Section` title.

| Slot | Purpose |
| --- | --- |
| `title`, `subtitle` | Vertically centered title block with optional secondary text and fixed row height |
| `actions` | Primary commands move into More actions when space runs out |
| `secondaryActions` | Infrequent commands share the same menu at every width |
| `leadingControls` | Controls before the title, such as Collapse in the preview |
| `headerControls` | Persistent controls with adaptive widths, such as settings search |
| `subheader` | Optional fixed row with implicit height for filters or PageTabs |

Use `PageTabs` with `TabPanels.currentIndex` bound to the tab index. Keep panel order consistent with labels. Arrows move focus and Enter or Space commits. The selection indicator sits inside the hit area. The secondary divider is subtler than the primary divider.

Apply `viewportLeftInset` and `viewportRightInset` to the body. Set `trailingGutter: ScrollPolicy.gutter` for a scrolling trailing edge. The header and tabs use `Theme.pageHeaderInset` independently. Limit the shortcut form with `maximumContentWidth` and `Theme.formMaxWidth`. In wide settings, keep categories at the left and center only the form within the available column.

Use `ScrollPane` for forms and `AppListView` for vertical lists. Size content with `availableWidth`. Keep space for the scrollbar hit area and visual gap even when it disappears. Put breathing room **inside** the scrollable content or in `ListView.topMargin` and `bottomMargin`. The viewport should reach its dividers to avoid clipping rows prematurely. Use `framedDelegates` for external focus rings. Confirm that a mouse drag scrolls without triggering a button.

### Input and focus

- Tab and Shift+Tab traverse groups. `ButtonNavigation` takes buttons in visual order and a column count. Arrows move focus, Home and End reach the extremes, Enter and Space activate. Lists keep ListView navigation. Settings distinguishes focused and selected categories.
- One `FocusPolicy` per window observes the active page and popups. A passive PointHandler releases focus on outside presses, including when a ListView gives focus to a plain delegate. The current row stays selected for keyboard reentry. The Qt Overlay handles dismissal. Search field edges focus the editor. Suggestions and combo lists retain their owner's focus through selection.
- Use `AppMenu` for transient choices, [AppFlyout](../src/solin/ui/design/AppFlyout.qml) for custom popup content and [AppDialog](../src/solin/ui/design/AppDialog.qml) for modal dialogs. Use `EditDialog` for drafts. End a flyout that needs confirmation with [FlyoutActions](../src/solin/ui/design/FlyoutActions.qml). Use [DialogFooter](../src/solin/ui/design/DialogFooter.qml) for a single button instead of `standardButtons`, which Qt retranslates only while the dialog is open. Keep the Fluent dialog surface visible behind forms and lists. Pair descriptions and controls with [DialogOption](../src/solin/ui/design/DialogOption.qml). Reserve filled cards for distinct interactive objects such as draggable schedule entries. Verify nested dialogs with software rendering, where the Fluent shadow effect cannot paint the dialog body. Keep the modal overlay even when transparent. Setting `dim: false` removes the hover shield while outside presses can still be consumed. `InteractionWindow.PopupGuard` blocks window commands until the last popup disappears. Qt's overlay handles pointer events. Give independent commands an explicit tab focus policy and restore focus after dismissal.
- Use `AppSearchField`, `AppTextField` and `AppTextArea` for editing. These and TimePicker share InputBackground. The focused fill and underline change together, immediately in high contrast or reduced motion.

## Meetings

[MeetingWeeks](../src/solin/features/meetings/weeks.py) owns the session's local Monday-to-Sunday window. The header offers two previous weeks, the current week and five upcoming weeks. Switching sections preserves the selection. The tree header uses the opened meeting’s kind and date, independent of later changes to the week selector. The Memorial shows its exact day. A new session starts on the current week. At Monday rollover or resume, follow the current week or retain a browsed date while it remains available.

The [page](../src/solin/ui/meetings/MeetingsPage.qml) formats the selected dates and any configured local times in the UI language. The Memorial follows its own [calendar](../src/solin/features/meetings/memorial_calendar.py) and publication. Its card appears in the event week beginning seven days before the date, or when already saved.

| Mode | Meeting structure | Audio and video |
| --- | --- | --- |
| Manual by default | Activate a card to prepare the publication and its embedded images. Activate the ready card to edit the tree. | Play online or use the cloud button to save a file. |
| Automatic | Prepare this week, next week and any other week visited. | Prefetch eligible weekly items for this week and next. Official items in subsections and Memorial media stay on demand. |

- **Language.** Settings → General groups the interface and [JW media](../src/solin/ui/settings/MediaLanguagePicker.qml) selectors. Settings → Meetings holds the schedule and download switch. Settings → Media and files holds the JW video quality preference. The JW language is independent of the interface and supports sign languages. The [catalog](../src/solin/core/jw/languages.py) is cached for 30 days. An unsuccessful refresh retains the last usable list. Without a cached list, setup offers the media languages bundled with the interface.
- **Preparation.** A [session coordinator](../src/solin/features/meetings/presenter.py) schedules bounded workers for JW lookups, validated JWPUB extraction and progressive link resolution. QML receives card state and opens the existing tree editor. The storage worker owns publication and edit transactions. Late responses must still match the session, destination and source. A failed lookup can be retried by reopening the tree.
- **Card artwork.** Use the thumbnail linked to the weekly document or study article. If it is absent, display the built-in artwork. The Memorial uses its invitation. Repair earlier issue covers from a checksum-matched cached JWPUB without republishing the media tree.
- **Refresh.** On activation, revalidate saved publications even in manual mode. Keep saved trees available during refresh. Merge by source identity and preserve operator changes, local additions and explicit deletions. Partial publications retain missing items for later repair. Official section labels follow the interface language at display time. Publication content and operator titles keep their own text. The [meeting store](../src/solin/features/meetings/storage.py) shares the generic tree tables and keeps origin metadata separate. Expire weeks before the selectable range across profiles. Unused covers and superseded preview extracts have a one-day grace period.
- **Publications.** The [JWPUB cache](../src/solin/core/jw/archive.py) shares a 512 MiB retention budget across profiles. Expire entries unused for 30 days, then evict least recently used entries, favoring this week's and next week's dependencies. Active packages may exceed the budget. Discard oversized archives after their last reader exits. Temporary extraction has a separate combined limit of 2 GiB and 100,000 members.
- **Illustrations.** The [asset store](../src/solin/core/media/publication_assets.py) shares originals by SHA-256. A worker pins newly published bytes through SQLite commit or rollback. [Collection](../src/solin/features/meetings/maintenance.py) checks saved paths and applied editions across profiles, including hidden official occurrences. Manual removal retains filename metadata until the last reference expires.
- **Delete additional media.** The [meeting index](../src/solin/features/meetings/mapping.py) selects manual media by provenance at each group and at the root, including collapsed descendants. Offer the command only for a nonempty scope. Confirm the count against the same tree revision. Keep official occurrences, groups, markers and external originals. Confirm any [linked file removal](#linked-folders) separately from the logical edit. Removing an occurrence leaves the independent playback queue intact. Apply the remaining removals as one edit.
- **Restore.** A complete edition supplies the [official layout](../src/solin/features/meetings/canonical.py). Reconstruct missing baselines from verified local packages or the next complete publication. More actions offers restoration only for changes to official content. Confirmation restores hidden items, hierarchy, order, names and colors in one revision-checked write. Preserve manual additions, folding and compatible media state. Never use an edited layout as the original.
- **Policy.** [Application flags](../src/solin/features/meetings/policy.py) are independent of the profile download switch. `AUTO_RECOVER_PREPARED_MEETING_IMAGES` and `AUTO_UPDATE_PREPARED_MEETINGS` default on. Opening a saved meeting or detaching its shared document checks the local files. Each event allows one repair attempt for missing publication images when enabled. Repair checks local packages before remote ones and requires an exact image digest. An unavailable original can trigger an edition update. Disabling either policy exposes the corresponding Retry or Update action. `KEEP_MEETING_IMAGES_FOR_MANUAL_CLEANUP` defaults off. Enabling it retains originals for manual removal alongside shared audio and video.
- **Offline files.** A [download service](../src/solin/core/media/downloads.py) shares each URL across occurrences, prioritizes explicit requests and commits completed files atomically to a shared directory keyed by the full URL. Meeting expiry leaves these downloads intact. Remove them explicitly under Settings → Media and files → Shared downloads. Deletion checks local references, file identity and active playback. Disabling automatic download withdraws the meeting prefetch requests. Transfers continue for other consumers. Each new playback request prefers the local copy. A running stream keeps its source.

## JW music

The profile controller shares one [language catalog](../src/solin/core/jw/language_catalog.py) across setup and sessions. Each session owns a [MusicLibrary](../src/solin/features/music/service.py) and one download service. Opening the profile and changing media language load metadata only. All catalog I/O runs on bounded workers.

- Read `session.music.snapshot(section)` and observe `changed(section, snapshot)`. Check `available_sections` for supported modalities. It is `None` until the language can be classified. Use `language_unavailable` to distinguish a failed classification from a pending lookup. Each supported section has a snapshot even while loading. Spoken languages offer `Section.VIDEO` and `Section.AUDIO` for numbered songs (sjjm) and `Section.CLIPS` for Original Songs in audio (AudioOriginalSongs). Sign languages offer both numbered songs (sjj) and Original Songs (osg) as videos. Check `requested.language`, `collection.key.language` and `fallback` before displaying results.
- SQLite stores each [edition](../src/solin/features/music/storage.py) by actual language and format. A successful refresh replaces its tracks and variants atomically. Missing or 30-day-old editions refresh automatically. Call `refresh(section)` or `refresh()` to force a lookup. Failures retain the last good edition, even if expired. Only a missing primary edition permits a fallback to the interface language. The primary remains due for retry.
- Request `download(section, track_key, owner=...)` or `download_all(section, owner=...)` with a distinct owner per independent operation. Observe `session.downloads.itemChanged` and `batchChanged`, then use `cancel(owner)` to release only that consumer. One transfer serves all owners of a URL. Interactive requests take priority over batches and automatic prefetch. Batch progress weights each distinct URL equally.
- [Video quality](../src/solin/core/jw/quality.py) applies per track to new JW downloads, including meetings. The default is 720p. Choose the nearest lower tier if necessary, then the smallest higher tier if none is lower. Changing this preference leaves stored files and ongoing transfers intact. All available variants stay in the catalog.
- Separate URLs keep separate paths even when the filenames match. Within a download service, URLs with the same provider checksum wait for an active transfer of those bytes. The [media catalog](../src/solin/core/media/catalog.py) verifies the file before sharing it across URLs and retires aliases with the file. If no matching file was published, the next request tries its own URL.

### Background songs

```mermaid
flowchart LR
    MusicLibrary -->|audio edition| BackgroundSongs
    Occurrence -->|local time| BackgroundSongs
    Playback -->|audio or video session| BackgroundSongs
    BackgroundSongs -->|open and adjust gain| BackgroundAudio
    BackgroundAudio -->|decoder state| BackgroundSongs
    BackgroundSongs -->|scheduled fade| MeetingCommands
    MeetingCommands -->|manual start or stop| BackgroundSongs
```

**Settings → Meetings → Background song** enables a temporary tool on the right rail. Creating a profile with a meeting time enables it initially. Editing the schedule later preserves the switch. Existing profiles with no saved preference start with it off.

- [BackgroundSongs](../src/solin/features/background_songs/service.py) runs for the active profile even with the tool closed. Use its command target for `background.start`, `background.stop`, `background.next` and `background.retry`. A manual start works without a schedule. A manual stop suppresses automatic restart for that occurrence.
- Playback starts before the next regular meeting on the same local day. The default 5-second fade starts 55 seconds before the meeting and ends 50 seconds before it. Both values accept zero. Joining during the fade uses the remaining budget. Resume reconciles the wall clock without replaying missed meeting actions.
- Use the audio song edition in shuffled cycles. Sign languages have no separate audio edition. Play leased downloads when available and stream other tracks. After a failure, prefer available local tracks and retry with bounded backoff. An engine disconnect requires explicit retry.
- The [sidecar audio channel](../src/solin/core/media/sidecar/background_audio.py) has a separate decoder, serial and monitor gain. It leaves the projection graph, player queue and microphone automation unchanged. A foreground audio or video session silences the song over 200 ms, including pause, mute and silent passages. The song continues advancing. Closing or replacing that session with a still, browser or timer restores the configured volume unless a stop is underway.

### Library

The [Library page](../src/solin/ui/library/LibraryPage.qml) uses two lazy session presenters. Both expose virtualized lists. Switching sections preserves each search. Numeric song searches match the song number. The catalog, picker, downloads and playback queue share the numbered title from the selected edition. Text searches ignore accents and case.

```mermaid
flowchart LR
    MusicLibrary --> LibraryCatalog
    DownloadService --> LibraryCatalog
    DownloadService --> OfflineLibrary
    SharedDownloads --> OfflineLibrary
    SharedDownloads --> Meetings
    LibraryCatalog --> Playback
    OfflineLibrary --> Playback
```

- [Songs and Original Songs](../src/solin/features/library/catalog.py) capture the full edition on playback. Direct play starts with the chosen track and keeps the saved order. Play all and Shuffle pass a temporary `order` to `Playback.request`. Manual changes through `Playback.setOrder` update the profile and supersede pending choices. Download all confirms the pending files across the entire edition. Requests keep their original variant and owner until completion or cancellation.
- [Downloaded](../src/solin/features/library/offline.py) plays one local file. Sort by name (default, with numeric runs in natural order), modification date or size. The profile stores the field and direction. Use More, right-click, press and hold or Shift+F10 for file commands. Select or Ctrl+A enters multiple selection. Escape clears it. Filtering clears selection to keep destructive actions scoped to visible results.
- [SharedDownloads](../src/solin/features/library/downloads.py) scans and removes files on a worker. Confirmation captures file identities. A removal affects all profiles. Replaced or in-use downloads remain protected. A batch invalidates consumers once, even after partial failure.

## Bible projection

Open **More → Bible → Projection**. Download the standard edition once in the profile's JW media language. The [offline catalog](../src/solin/features/bible/epub.py) resolves book names from the installed EPUB. It shares installation and [range gestures](../src/solin/features/bible/selection.py) with [Bible audio](#bible-audio). No recording or timing data is required.

Search for a book and chapter separately. Select a range, several passages or the entire chapter. Whole verses share a page when they fit. **One verse per page** starts each verse on a fresh page. Oversized verses continue across pages.

- **Appearance** selects a built-in or personal theme. Font, size and reference format save automatically per theme and profile. At 100% the body uses the design size. Reset restores the selected theme's defaults. The reference can show the full selection (default), the verses visible on that page including continuations and gaps, or just the book and chapter.
- **Theme editor** previews a draft at its own settings. Expand Layout, Bible reference, Verses or Background to edit its settings. Turn pages here without changing the projection preview. Choose a starting design or create a new one. Save a copy of a built-in theme or update, duplicate, rename or delete a personal theme. Copies leave the active selection unchanged. Drafts survive tab switches. Replacing a modified draft or leaving the profile asks for confirmation.
- **Layout** places the reference above, below or beside the text. Side columns mirror with reading direction. Drag the divider or use the arrow keys to change a column width or vertical margin. Reading and Night fix the header, rule and body start. Other designs can center the whole group or just the body. The [layout engine](../src/solin/features/bible/projection/regions.py) reserves space before pagination. Long references shrink first, then fall back to book and chapter. Media titles retain the full selection.
- **Exchange** uses the menu next to the theme name. [Export theme](../src/solin/features/bible/projection/transfer.py) writes the current design and any background image to a versioned `.solinbibletheme` package. Fonts travel by family name. Quick settings and Bible text stay local. Import adds a personal copy and numbers duplicate names. A batch updates the library only if every package validates. Opening a file from the desktop follows the same flow.
- **Backgrounds** use a [managed copy](../src/solin/core/media/managed_images.py) in the profile's [Bible theme storage](../src/solin/features/bible/projection/storage.py). Fit, zoom, position, blur and optional tint leave the chosen text colors intact. Unused images are collected when the library next opens, so a queued export can finish with the original picture.

```mermaid
flowchart LR
    EPUB --> Selection
    Selection --> Layout
    Editor -->|explicit save| Themes[Profile themes]
    Themes --> Appearance
    Appearance -->|design and quick settings| Layout
    Appearance -->|initial style| Video[Bible video picker]
    Output[First media output] --> Layout
    Layout --> Pages[Immutable pages]
    Pages --> Preview
    Pages -->|all pages and starting index| Player
    Pages -->|all or current| Ingest
    Ingest -->|PNG batch| Destination
```

- **Preview.** The [layout worker](../src/solin/features/bible/projection/layout.py) measures the passage at the output aspect ratio, defaulting to 1920 × 1080. Frames are bounded to 4096 pixels per side. Resizing the window scales the current image. Changing style or output recomputes the layout around the displayed verse.
- **Project.** The [player](../src/solin/features/playback/presenter.py) receives the entire [image sequence](../src/solin/core/media/pages.py) at the previewed page. It renders pages and thumbnails on demand. Editing the next passage leaves the player in control of the submitted sequence.
- **Add to…** sends all pages by default. The adjacent menu offers just the current page. Choose a [destination and position](#media-tree) for the batch. [Ingest](../src/solin/features/ingest/pipeline.py) prepares the PNGs sequentially before submitting the batch. The destination's normal image duplicate policy applies. [Linked folders](#linked-folders) publish individual files.

## Bible audio

In Meetings or Playlists, **Add media → Bible audio…** opens the [picker](../src/solin/ui/ingest/BiblePicker.qml) in the profile's JW media language. A chapter opens with no selection. Choose **Select all** or use the platform’s Select All shortcut in the grid for the full recording. A chapter without usable markers requires **Whole chapter** confirmation.

Selecting a verse enables **Add**. Select it again to keep it separate before starting another range, or choose a different endpoint to complete the range. To deselect a verse in a completed range, click it. Dismiss the tag to remove the entire range. Disjoint cuts remain independently editable and can be repeated in both destinations.

When several verses are available, selecting all of them includes the chapter introduction. If only one verse is selectable, choosing it requests just that verse. Use **Select all** to include the introduction.

```mermaid
flowchart LR
    JW[Publication links] -->|index and selected book| Catalog[Audio catalog]
    Catalog <--> SQLite
    JW -->|optional EPUB| Reader[Indexed text]
    Reader -->|one chapter| Selection
    Catalog -->|markers| Timeline
    Timeline -->|coverage and warnings| Selection
    Selection -->|confirmed batch| Ingest
    Ingest --> Tree[Meeting or playlist]
    Tree -->|stream or cache| MP3[Chapter recording]
```

- **Catalog.** The [workers](../src/solin/features/bible/service.py) request the standard `nwt` edition. They show only available books and chapters. Saved snapshots are usable offline and refresh after 30 days or on request. A new snapshot replaces the book's recordings and ordered markers atomically.
- **Text.** The **Download Bible** button installs the [EPUB and navigation index](../src/solin/features/bible/epub.py) together. Preview reads one chapter on demand. The text is optional. Book and chapter numbers identify the same passage across the two sources.
- **Timing.** [Timeline](../src/solin/features/bible/domain.py) uses absolute chapter milliseconds and exclusive ends. `at()` distinguishes introductions, gaps, individual verses, groups and ambiguous positions. When markers cannot isolate a selection, the picker offers the wider coverage or the entire chapter. Review the proposed cut before adding and adjust it manually if needed. A catalog refresh never rewrites a saved trim.
- **Downloads.** Items share a full chapter recording. When an item specifies a checksum, [offline availability](../src/solin/features/media_tree/transfers.py) requires a verified match even if another recording used the same URL.
- **Storage.** The native playlist preserves the original request, recording identity and offsets. JWL exchange carries the book, chapter, language and cuts but can lose requested verse ranges and the file checksum.
- **Pending cuts.** When resolving a pending chapter cut without a saved checksum, including a JWL import, Solin requires the saved and published durations to be known and differ by less than one millisecond. Otherwise the cut stays pending. Picker cuts already have a recording URL. If the catalog omits its checksum, playback does not compare the decoded duration with the catalog duration.

## Bible video

In Meetings or Playlists, choose **Add media → Bible video…**. Download the Bible text if prompted. The picker starts with the active **Bible → Appearance** theme. The picker shares the [theme library](../src/solin/features/bible/projection/library.py) and per-theme settings with projection. Changing the theme here affects only this export. Confirmation captures the design, background identity and settings for the entire selection. **One verse per page** follows the profile setting.

- **Selection.** Each selectable verse needs text and an individual recording marker. Grayed-out verses are skipped even when selecting a range or using **Select all**. Each confirmation produces one MP4. Disjoint ranges play back to back in chapter order. The introduction and skipped verses are excluded.
- **Pages.** The [video layout](../src/solin/features/bible/projection/layout.py) balances whole verses across pages. It reduces the font uniformly by up to 5% only when that saves pages. A verse too large for a page gets its own page and shrinks further as needed. A new range always starts a fresh page. Within each range, cuts follow the first marker of the next page.
- **Delivery.** After the [position is chosen](#media-tree), the [import service](../src/solin/features/ingest/controller.py) requests the shared recording, reusing a matching download. The [worker](../src/solin/features/bible/video.py) stages the pages and invokes the [offline encoder](../native/media_extract/README.md#offline-video). The completed H.264/AAC video plays independently of the text, theme and recording cache. The worker’s `VIDEO_PROFILE` sets the export resolution (720p by default), frame rate, quality, encoder preset and per-channel audio bitrate.

```mermaid
flowchart LR
    Markers --> Selection
    EPUB --> Selection
    Selection -->|timed verses| Layout
    Appearance --> Layout
    Layout -->|pages and source intervals| Encoder
    Downloads -->|chapter MP3| Encoder
    Encoder -->|one MP4| Ingest
    Ingest --> Tree[Meeting or playlist]
```

## JW videos

**Add media → JW.org videos…** opens a [picker](../src/solin/ui/ingest/VideoPicker.qml) over the full on-demand catalog in the profile's media language. There is no fallback to another language.

```mermaid
flowchart LR
    Mediator[Mediator API] -->|index, latest and sections| Workers
    Workers <-->|one edition per section| SQLite
    Workers --> VideoLibrary
    VideoLibrary -->|changed| VideoPicker
    VideoPicker -->|row insertions| Grid[Virtualized grid]
    Grid -->|key| Ingest
    VideoPicker -->|node at preferred quality| Ingest
```

- **Loading.** [VideoLibrary](../src/solin/features/videos/service.py) does nothing until the picker opens. It publishes saved sections first, then requests the index and the latest videos, followed by missing sections or those older than 12 hours, four at a time. One response usually carries a whole section. Aggregated responses can stop at 700 distinct videos, so [large sections](../src/solin/core/jw/videos.py) are completed from the subcategories that may have been cut, three at a time. For paginated categories, the worker follows the advertised offsets and total. A missing or inconsistent continuation leaves the previous edition and its timestamp intact. Closing the picker lets the download finish. Changing the media language cancels it and discards late results.
- **Storage.** [Sections](../src/solin/features/videos/storage.py) are saved atomically by language and shared across profiles. The index is saved first, so an interrupted download resumes at the missing sections. A failed or unexpectedly empty reply keeps the last good section. Refresh requests every section again.
- **Presentation.** [VideoPicker](../src/solin/features/videos/presenter.py) lists distinct videos, newest first. Search requires every term and ignores accents and case. Audio descriptions repeat other titles, so they appear only under their own category. [VideoRows](../src/solin/features/videos/rows.py) applies arriving sections as contiguous insertions, removals and updates. The [grid](../src/solin/ui/ingest/VideoGrid.qml) anchors the focused card, or the first visible one, around each change. Only a new search or category resets the model.
- **Selection.** One click or Enter closes the picker and adds the video at the profile's [video quality](../src/solin/core/jw/quality.py). Editions with burned-in subtitles are used only when no other exists. The occurrence keeps its publication, issue, document and track for later link recovery and export.
- **Requests.** [Transport](../src/solin/core/jw/transport.py) bounds JSON before and after gzip expansion. Catalogs and artwork use the shared [HTTPS policy](#https-clients).

## Receiving files

**More → Receive** shows a QR code that opens an upload page on a phone in the same network. Files become items that can be projected or added to a playlist or meeting. The link uses plain HTTP because no authority issues certificates for private addresses and a visitor should not have to install one. Files cross the local network unencrypted, and anyone on it with the address can send files while the session is open.

```mermaid
flowchart LR
    Phone -->|one PUT per file| UploadServer
    UploadServer -->|complete file in a stage| Receive
    Receive -->|worker| Pipeline[Import pipeline]
    Pipeline --> Assets[Managed assets]
    Pipeline -->|nodes| Rows[ReceivedRows]
    Rows -->|open| Playback
    Rows -->|add| Ingest
```

- **Session.** [UploadServer](../src/solin/features/receive/server.py) runs on [its own thread](../src/solin/core/local_http.py), listens only on the selected private address and takes the first free port from 8766. Every start creates a new address, which is the only authorization and gives access to uploads alone. [Receive](../src/solin/features/receive/presenter.py) belongs to the profile session, so receiving continues on other pages. It stops when the network disappears or after 15 minutes without activity away from the page. It never moves to another network by itself.
- **Transfer.** The phone offers a name and size, then sends the raw body. [Upload rules](../src/solin/features/receive/uploads.py) check the type, size, free disk space and session limits before any content is sent. Chunks go straight to a stage folder, and each disk write slows a sender that is faster than the disk. An incomplete file is deleted.
- **Items.** The import pipeline that serves playlists and meetings turns each file into items, one per PDF page or playlist entry. A publication waits as one card until the operator chooses its media. Files that cannot be opened are listed by name.
- **Destinations.** Added items stay in the list and are marked only after the destination saves them, so a failed save loses nothing. Removal is immediate and can be undone until the page closes.
- **Storage.** Received media are [managed assets](../src/solin/features/ingest/assets.py). The list lasts as long as the profile session. The next startup deletes files that no playlist or meeting uses, along with stages left by a crash.
- **Phone page.** [HTML, CSS and script](../src/solin/resources/receive/) are static files without inline code and share the color tokens of the [web apps](../src/solin/resources/remote_control/README.md). [Its text](../src/solin/features/receive/page.py) uses the desktop catalogs under the `ReceiveWeb` context. The page is rendered when a session starts and again when the desktop language or theme changes. Pictures are requested as JPEG because Qt has no HEIC decoder in the shipped builds.

Run `python -m pytest -k receive`. Test uploads from real iOS and Android devices, including the QR code, a HEIC picture, a long video and a locked screen, and check the firewall prompt on first use.

## Timers

[ProfileSession](../src/solin/features/profiles/session.py) owns two independent clocks. [TimerWorkspace](../src/solin/features/timer/workspace.py) connects the [Timer page](../src/solin/ui/timer/TimerPage.qml) to the same services used by projection and reports. Opening the page, its quick panel or the first media output loads the schedule. Only a visible part view requests workbook assignments.

```mermaid
flowchart LR
    Operator[Timer page, quick panel and remote] --> Commands
    Commands --> Timers -->|timestamped request| Worker[Profile storage worker]
    Worker --> Session[TimerSession and state machine] --> SQLite
    Worker -->|committed plan and anchor| Timers
    Workbook[Workbook lookup] -->|validated assignments| Timers
    Timers --> Parts[Part clock]
    Parts --> Panel[Operator and speaker clocks]
    Parts --> PDF[Report worker]
    Timers --> Countdown --> Frames[Latest frame worker] --> Playback
```

- **Lifecycle** — Call [timers.load()](../src/solin/features/timer/service.py) on demand. The worker materializes a new week's part IDs once. Submit [commands](../src/solin/features/timer/commands.py) through `execute`. A true return admits one request. Wait for `saved`, inspect `error` on failure and reload a stale plan. [Transactions](../src/solin/features/timer/operations.py) check the profile revision and custom schedule revision. Closing the session cancels lookups and deadlines.
- **Parts** — Weekly and custom schedules retain planned durations, overrides and recorded results. Starting another part stops the preceding part in the same transaction. Stop holds the elapsed result for three seconds by default. A running part prevents schedule changes. Pacing can forecast the finish and distribute corrections by weight. The first start freezes the execution window. Reset releases that window once all results are cleared.
- **Readings** — Read the immutable `plan` after a change. Use `parts.sample()` for the current clock and forecast. Subscribe to `parts.tick` and pair `set_demand(consumer_id, True)` with release on hide or teardown. A delayed wake samples the current instant. No tick accesses SQLite or scans the schedule.
- **Operator** — [Schedule rows](../src/solin/features/timer/rows.py) have stable identities. Time changes update the active reading without resetting the list. The panel sits beside the list or above it at compact sizes. [Week navigation](../src/solin/ui/design/WeekNavigation.qml) shares the previous, next and current week actions with Meetings. Meetings and Schedules share one part list and clock. Each tab keeps its own selector. Switching back restores the meeting and week or the last custom schedule in the session. A running part prevents switching schedules but leaves Countdown available. Start the next part directly, or choose a part from its menu. Corrections adjust elapsed time and start timestamps. Restart and reset require confirmation. [Custom schedules](../src/solin/features/timer/custom_editor.py) support direct section edits while stopped. Right-click a section, use its actions button or press Shift+F10 to edit its name and appearance, add a part or delete an empty section. Each action commits independently. The full schedule editor keeps its changes in a draft until saved. Drag a part to the lower edge of a section to place it after the section. The rail previews membership. Use Tab for row actions, Enter to edit and Alt+Up or Alt+Down to move. Timing and pacing groups times, adjustment weights and break estimates in separate tabs. An earlier end time means the following day.
- **Quick panel** — Enable **Show the timer** in **Settings → General → Navigation**. It is off by default. Turning it off hides the panel, keeps the running part and remembers the placement. [TimerPanel](../src/solin/ui/timer/TimerPanel.qml) and the page share one [presenter](../src/solin/features/timer/presenter.py) and [PartPanel](../src/solin/ui/timer/PartPanel.qml), so remote commands update both. The bottom dock reads from left to right: the part, its clock and what comes next. Narrow docks stack the last under the first. The arrows select a part without starting it and explain why they are unavailable at either end or during a run. The panel names the current schedule and links to the page, which owns week, meeting and schedule selection. The page suspends the dock while open. Each view declares its demand through [TimerObserver](../src/solin/ui/timer/TimerObserver.qml). The presenter counts views, so a panel can move between docks without stopping the clock.
- **Speaker displays** — [Clock settings](../src/solin/ui/timer/ClockSettingsDialog.qml) group pacing and monitor reservations under General. Appearance controls the clock and the part timer. Show clock opens the reserved displays or falls back to a floating window. The floating clock follows normal window stacking, shares [window gestures](../src/solin/ui/design/FloatingWindowInput.qml) with the media preview and resizes freely. Double-click toggles full screen on the primary display. Escape restores the window first, then closes it. Hiding the clock keeps reservations. [ClockFace](../src/solin/ui/timer/ClockFace.qml) composes the wall clock and part timer from one reading. A change of composition fades through black using the latest reading at the handoff. Second ticks, sizing and reduced motion bypass the transition. Both analog styles share markings and an inner sector that shows the remaining time or overrun for less than one hour. Display size previews across open windows and saves once on release. A saved preference alone never opens speaker windows.
- **Reports** — [PDF export](../src/solin/features/timer/report.py) captures the committed plan, clock sample and translated labels together. A worker paginates the report and writes it atomically. Switching profiles cancels pending work.
- **Workbook** — Use `request_workbook(True)` while showing an eligible midweek schedule and release demand before editing. [Lookup](../src/solin/features/timer/workbook.py) uses asynchronous WOL requests and worker parsing. The active week, media language and request generation guard the result. Variable sections are the default autofill scope. Timing history and manual overrides take precedence.
- **Countdown** — [Countdown](../src/solin/features/timer/countdown.py) accepts a duration or a local clock target. Automation defaults to off, with a ten-minute lead adjustable from ten seconds to two hours. Presentation defaults to circular, with annual text as an alternative. Only settings persist. [Countdown output](../src/solin/features/timer/countdown_output.py) renders the latest requested frame off the GUI thread. It borrows the annual artwork when available and falls back to the dial while waiting. Manual starts can use the player alone. Automatic starts require an idle player and a visible media window on an active output. The window remains eligible after a confirmed renderer outage, even if its GPU connection closed first. Placement, invalid-frame and GPU failures disqualify that output. After other media displaces an automatic countdown, the same meeting can resume with a fresh output token. Annual artwork carries its measured footer layout so the preview keeps the same composition before, during and after a run. The operator and audience see the same remaining fraction on the dial or the bar beneath the annual countdown. Automatic runs divide time remaining by the scheduled lead, including after late starts and restarts. Each run keeps its interval until replaced. Manual runs measure from activation. Manual cancellation suppresses that occurrence. Zero blinks every 400 ms for five seconds. The destination must release only the run it owns.

## Settings and automation

Declare categories, groups and options in [SettingsPage](../src/solin/ui/settings/SettingsPage.qml). Wide windows show categories beside the form. Compact windows open a category one level deeper. Editors load on first display and are reused for search. The standard Find shortcut searches all categories without accent or case sensitivity. Esc in the field or Back restores the previous view.

Choose a simple selector for short lists, a searchable combo for long catalogs, contextual suggestions for ambiguous entities, and a dialog for related values that commit together. In **Receive** and **Send**, search by category, action or event. Choosing an option resumes shortcut recording when applicable. Esc preserves the previous selection. The closed selector and saved rows retain the category or scene output.

- **Language** uses `LanguagePicker` and `SearchableComboBox` for names, codes and aliases. Only explicit selection changes language. Esc cancels filtering.
- **Meeting times** can be edited offline. The optional [SearchField](https://doc.qt.io/qt-6/qml-qtquick-controls-searchfield.html) sends a name to jw.org after four characters and a 900 ms pause. [MeetingLookup](../src/solin/features/meetings/lookup.py) requests times only for the selected ID, cancels superseded requests and clears its cache on dismissal. A valid result replaces the draft, leaving unpublished slots unset. An error or missing result leaves the draft intact. Save commits only days and local `HH:mm` values. During profile creation the result also suggests an editable name until the user supplies one. Cancel discards the draft.
- **Directory identity** stays in the lookup layer. Never infer a link from the profile name.
- **TimePicker** exchanges `HH:mm` through `value` and `timeEdited`. Display follows the locale unless `twelveHour` overrides it. Type consecutive digits, use Left and Right to select segments, or adjust with Up, Down and the wheel. `minuteStep` controls minute increments. Space, F4 and the clock open the selector. Enter confirms and Esc discards the preview.
- **Command targets** — [PythonCommand](../src/solin/ui/design/PythonCommand.qml) binds a stable key to a target’s `availableCommands` and `execute(key)`. Call the same target from other clients on its owning thread. Queue cross-thread requests. Each invocation rechecks current state. Acceptance does not imply transport completion or permission to move a live camera. Use the active profile for playback and a separate [PTZ context](../src/solin/features/scenes/ptz.py) per camera selection. Focus navigation, popups and held gestures remain local to the view.
- **Receive** — Under **Settings → Automations → Shortcuts and controls**, assign multiple shortcuts to a player command, projection toggle, timer action or scene. A scene belongs to a collection and output. Missing targets stay editable. The [input adapter](../src/solin/features/automations/input.py) yields to dialogs, text entry and page shortcuts. Windows also supports game controllers and background hotkeys. Background registration defaults to on. Prefer modified shortcuts or function keys to avoid intercepting typing in other applications. A registration conflict leaves the shortcut local.
- **Send** — Enable automatic output per profile. Each event can send several keyboard shortcuts or operate an LCUS-1 USB relay. Tests send real commands even when automation is off. Keyboard output supports Windows, macOS with Accessibility access and Linux X11 with xdotool. Automatic relay detection requires a single compatible device. Choose the port explicitly when using several. End rules restore the idle relay state on startup and exit. During playback they wait 1.5 seconds to avoid switching between consecutive presentations.
- **Events** — [AutomationEvents](../src/solin/features/automations/events.py) distinguishes visual media from video. Audio-only playback does not trigger either. Windows Zoom phases trigger on successful completion. Enabling a Before or After rule splits the combined meeting action. An imported shortcut that would feed back into an active input stays visible but does not execute.
- **OBS Studio** — Enable the local WebSocket v5 server and configure its port and password in **Settings → OBS Studio**. The password uses the system credential store. This integration controls an external OBS instance independently of the embedded playback engine.
  - **Quick panel** — Switch scenes and control recording. Each profile remembers the placement (temporary, right or bottom) and view (thumbnails by default or compact list). Bottom thumbnails share the [single horizontal row](../src/solin/ui/design/SceneCardGrid.qml) with Scenes. Scroll with the wheel or navigate with arrows, Home and End. Enter or Space switches the live scene.
  - **Live scene locator** — When OBS is connected with at least 20 scenes, thumbnail view offers a locator in all three placements. Select it to reveal the live scene without switching. The compact list omits this control.
  - **Return** — Select a media scene for automatic switching when visual content has an audience window. While that scene is on air, right-click another thumbnail or press Menu or Shift+F10 to set the return target, marked by a short line. Otherwise, projection ends on the previous scene or the configured default if unavailable. A manual scene change takes precedence.
  - **Snapshots** — Visible cards request JPEGs up to 256 × 144 over the existing connection, one at a time, at most four per second in total and one per scene every two seconds. Closing the panel, minimizing the window or choosing the list stops new captures.

```mermaid
flowchart LR
    Input[Keyboard or controller] --> Controls[Profile bindings] --> Targets[Media, screens, timer and scenes]
    Player[Playback and outputs] --> Events[Profile events]
    Zoom[Completed Zoom commands] --> Events
    Events --> Rules[Enabled rules] --> Worker[Keyboard and relay worker]
    Events --> OBS[OBS WebSocket client]
    Panel[OBS quick panel] --> OBS
```

| Lifetime | State |
| --- | --- |
| Persistent | Each profile stores theme, language, volume, speed, order, repeat, meeting times, media language, automatic download, JW video quality, keyboard and controller bindings, event rules and OBS settings. |
| Session | Navigation, playback queue, mute and last audible volume. |

### Automatic screen sharing

Video start preferences and automatic sharing are off by default. They work independently of the Windows [meeting controls](#zoom-meetings).

- **Settings → Media and files → Playback → Start videos paused** opens a video paused at the start of its playable interval. Audio playback is unchanged.
- **Settings → Media and files → Playback → Announce songs** takes precedence for directly selected, untrimmed song videos longer than five seconds. It shows the first 3.5 seconds of media time silently, then pauses. Play restarts the video from zero using the current volume. Queue advances skip the announcement.
- **Settings → Automations → Screen sharing in Zoom** requires the same global share toggle shortcut in both applications. Open the Zoom sharing dialog on the primary display, select the target position in Solin, close the dialog and enable sharing. Recalibrate after changing the layout or display scaling.

The [coordinator](../src/solin/features/automations/screen_share.py) serializes native input on a worker. A visual presentation with an attached audience window starts sharing. A preview or virtual camera alone does not qualify. Consecutive visuals share one session. Ending visual content, disabling sharing or removing the last audience output requests a stop. A video awaiting sharing starts paused. If sharing fails, regular video waits for Play.

The [platform adapters](../src/solin/platform/screen_share/) support Windows, macOS with Accessibility and System Events access, and Linux X11 with libX11 and xdotool. Wayland is unsupported. The default guard checks that a new Zoom dialog owns the target before clicking and observes its dismissal. This is desktop automation without a Zoom session API. Verify the selected content in Zoom and avoid toggling sharing independently during playback.

### Zoom Meetings

On Windows, **Settings → Automations → Integrations** controls the Zoom Meetings tool. It starts enabled. Open it from the right rail or pin it on the right. Playback microphone control, hand monitoring and hand alerts on the clock start off. Other platforms expose neither the setting nor the tool.

- **Meeting commands.** Start connects audio, enables the operator microphone and video, then mutes participants. Before or after disconnects audio, stops video, allows participants to unmute and requests unmute. Cancellation stops further work. Completed steps remain in effect. The [profile command target](../src/solin/features/zoom/presenter.py) stays active independently of panel visibility.
- **Background song.** The optional link appears when [background songs](#background-songs) are enabled and starts off. An accepted manual Start fades the music. A successful Before or after requests music if idle. The scheduled fade requests Start once at its beginning, including microphone and video activation. A busy or absent meeting loses the trigger. Cancelling, unlinking or leaving the profile invalidates pending starts.
- **Microphone.** Follow [foreground audio](#foreground-audio-activity) only when opted in. Restore only a mute owned by this automation in the same meeting. A manually muted microphone must stay muted.
- **Raised hands.** Enabling monitoring requests the Participants panel once. Closing it pauses monitoring until reopened. Participant actions use a current reference and check the target again before acting. Names stay in memory. The clock shares one manual hand alert between the timer page and both Zoom tabs. Source runs and packaged betas offer a raised-hands test without a meeting. It shows sample names on the panel and active timer displays, then restores the current alerts when stopped.
- **Windows boundary.** [ZoomService](../src/solin/features/zoom/service.py) serializes requests over asynchronous pipes. The [worker](../src/solin/platform/windows/zoom/worker.py) owns UI Automation and validates the meeting window and process before acting. A missing meeting, changed target or worker failure invalidates queued work. Run `uv run solin --verify-zoom-runtime` on Windows to verify the runtime bindings. Use a test meeting with host privileges to qualify the installed client and its language.

## HTTPS clients

Python workers use [the shared TLS policy](../src/solin/core/tls.py) for outbound HTTPS. Use `https_handler()` with urllib, `https_connector()` for each aiohttp session and `client_context()` for direct HTTPS connections. Keep contexts private to their worker and never mutate them after publication. Truststore delegates verification to macOS Security, Windows CryptoAPI or the Linux OpenSSL trust store. The development Hub CA is scoped to its own connection. Qt Network, native playback and the local HTTPS server have separate TLS lifecycles.

## Hub transport

[Hub](../src/solin/core/hub/) supplies the online room and remote access with the same endpoint, host key and bridge. Each service owns its registration, local listener and tunnel lifetime. Neither service needs the other to be running.

- [resolve_hub()](../src/solin/core/hub/settings.py) selects `meet.solin.run` when a host key is available. Release builds use the [embedded key](../scripts/embed_hub_key.py) only for that domain. In development, `SOLIN_HUB_API_KEY` supplies the key, `SOLIN_MEETING_SERVER` overrides the endpoint (empty disables it) and `SOLIN_MEETING_SERVER_CERT` selects a CA file.
- Call [HubTransport.post(path, body)](../src/solin/core/hub/http.py) from a worker. It sends authenticated JSON, rejects redirects and returns `{}` for an empty success. Use `HubError.status` for HTTP decisions. It is `None` when no response arrived.
- [find_bridge()](../src/solin/core/hub/binaries.py) locates the compiled bridge under `runtime/room` independently of Galene. [HubTunnel](../src/solin/core/hub/tunnel.py) starts the [native tunnel](../native/room/README.md#tunnel) to forward traffic to a loopback port. Keep route codes, credentials, invitation links and free-form errors out of logs.

## Online room

Use **Online room** to configure hosting, invitations, devices and audio per profile. Hosting starts disabled on new profiles. It works independently of Zoom, screen sharing and the virtual camera. A scheduled room can open automatically from 30 minutes before the meeting. Open a room manually to host an unscheduled session. Closing a panel leaves the meeting running. Ending the meeting or leaving the profile disconnects everyone.

- **Runtime.** After media preparation, run `uv run --locked python -m tools.native room` with Go (see [go.mod](../native/room/go.mod)), a C/C++ toolchain, pkg-config, static Opus, Meson and Ninja. The [builder](../tools/native/room.py) stages Galene and the audio/video bridge under `build/runtime/room`. Rebuild after replacing the runtime. The [browser clients](../src/solin/resources/hosted_meeting_web/) are served from the application package. [Their text](../src/solin/features/room/pages.py) uses the desktop catalogs under the `RoomWeb` context. The server fills in each page in the language of the visitor's `Accept-Language` header, independently of the desktop.
- **Access.** Public invitations require a [configured Hub](#hub-transport) and successful registration. A source checkout without a host key defaults to the local network. Browsers require a secure context for camera and microphone capture. Use loopback for local development or a trusted HTTPS origin for other devices.
- **Moderation.** Admit attendees and manage requests to speak in the room or its quick panel. The microphone grants or ends a speaking turn. A new turn requires an authenticated event connection. If that connection drops, a published comment continues, but an unanswered grant expires. The attendee page invites the person to speak only after the hall’s receiver reports their audio, plus 500 ms. If the media connects without that report, it falls back to two seconds. **Done** keeps an open microphone for 1.5 seconds so the last word is heard, or until the page goes to the background. Muting from the operator or moderator is immediate. The hand dismisses a request without opening audio. Pin the panel on the right to keep it visible on other pages. Approve stage and moderator browsers individually. Each connection proves its credential independently. To replace a registered key, revoke the device first. The moderator roster exposes only staff names and roles. Verified staff pages can request a watch-only token to show the program video. It is off by default, connects only while its picture is on screen, and stays out of attendance. Every picture starts muted, including after a reload or reconnection. A badge on it turns the sound on until that picture ends. Approvals expire after 183 days or can be revoked in the room settings. At the 100-device limit, a new approval replaces the least recently active device. Losing approval closes the device’s staff and video connections, even in an idle room. The browser retains its local key, but access requires fresh approval. The speaker clock combines hand queues independently.
- **Stage and moderator connections.** Both pages ping the runtime every 10 seconds and reconnect if no message arrives within 8 seconds of a ping. If the page is still disconnected one second after detecting the loss, it shows a warning. If the Hub or local server answers `/healthz`, the warning suggests checking that Solin is open and the computer is connected to the network. Otherwise, it suggests checking the device’s connection. On a local network, stopping Solin also makes `/healthz` unreachable. If the same page reconnects while its approval request is still pending, the new socket takes over that request. A reload or another tab has a different page ID. Moderation controls stay disabled until the authenticated connection receives a fresh view.
- **Parts.** A prepared part reserves one to four remote participants. Each participant controls their own camera. Spotlight waits for the composition and both active outputs to acknowledge the take before enabling microphone controls. Camera access and decoded frames are optional. A shared [participant grid](../src/solin/core/media/sidecar/room_grid.py) displays a person icon wherever video is unavailable. Scene changes retain authorized streams, including during full-screen media.
- **Reconnection.** Losing the event or media connection reserves the assignment for 30 seconds. A page that returns before the hall notices the loss, such as a phone changing networks, retires its own previous media connection before joining. Other tabs on the same device cannot take over its camera. Each new publication must match the participant, source and stream. A fresh generation retires the old decoder even if camera-off and camera-on updates coalesce. A participant may resume only their own active camera in the same assignment. Ending the part, losing the assignment or expiring the grace period revokes access. Before spotlight, the full group must match. On air, departures reflow the grid in place while the remaining participants keep their original slots and microphone permissions. The last departure releases the outputs. A returning device cannot rejoin an expired seat automatically. These changes leave the saved lineup intact.
- **Room scenes.** Each profile has one persistent room collection. Its [editor](../src/solin/ui/scenes/ScenesPage.qml) shares the camera catalog, presets, compositor and [scene editing rules](#scenes) with the application. Selection, automation, transitions and undo history are independent. The participant layer resolves to a private grid at runtime. Other sources are Solin content, cameras and nested room scenes. Neither people nor video slots are saved with the collection.
- **Spotlight.** [Routing](../src/solin/features/scenes/routing.py) sends one room scene to Program and any active projection. Room cards in the active part switch both outputs. The app panel keeps its previews and offers **View part** while its output controls are locked. Each handoff re-evaluates the last confirmed visual against the incoming collection, without a player command. With automatic switching enabled, opening an image or video selects the marked scene. The default inset is a manual choice for that presentation. On return, the app resumes its own independent routes. A normal return releases participants after the last outgoing transition. Revocation immediately removes private video.
- **Audio.** The broadcast mixes foreground media, background music and a separate hall input. The input supports delay, gain and acoustic echo cancellation using the remote playback reference. Audible media closes the hall gate. Confirmed terminal silence can release it early. Release waits for the configured hall delay plus 500 ms. While broadcasting with hall audio enabled, saving a new input device, gain or delay updates the running capture. Delay changes also realign the echo reference on the publisher's media stream. Echo cancellation and remote playback routing are fixed for the session. A refusal of microphone permission leaves the hall input off.

```mermaid
flowchart LR
    UI[Room page and quick panel] --> Room[Profile room service]
    Room --> Session[Admission and WebRTC sessions]
    Session <--> Galene[Local Galene]
    Galene <--> Hub[Optional public tunnel]
    Room --> Parts[Participant assignments]
    Parts --> Grid[Video or person icon]
    Grid --> Layouts[Room scenes]
    Content[Solin content and cameras] --> Layouts
    Content --> App[Application scenes]
    Layouts --> Scenes[Output routing]
    App --> Scenes
    Scenes --> Projection
    Scenes --> Program
    Program --> Publisher[Room publisher]
    Mix[Media and gated hall input] --> Publisher
    Publisher --> Galene
    Galene --> Receiver[Participant audio and video]
    Receiver --> Parts
    Receiver -->|Echo reference| Mix
```

Run `python -m pytest tests/ui/test_room.py tests/ui/test_room_scene_editor.py tests/integration/test_hosted_meeting_service.py tests/integration/test_room_profiles.py tests/integration/test_scene_program.py` for the desktop, lifecycle and storage contracts. With both runtimes staged and `SOLIN_TEST_GPU=1`, [the local loopback test](../tests/integration/test_online_room.py) opens and ends a room twice on the loopback interface with hall capture disabled. This does not verify public reachability or acoustic echo cancellation.

## Remote access

Remote access is off by default. Under **Settings → Remote access**, choose one transport per profile, enable remote control, then configure credentials and enable Media or Timer. Both PWAs use the same [host](../src/solin/features/remote/host.py), command handlers and profile routes in either mode. A profile change retires the listener.

- **Local network** (default). Select a private IPv4 interface. Solin serves HTTPS on port 8765. Open the setup guide on a device on the same trusted network and compare the certificate verification code with the desktop. The desktop can also export the public certificate. A network change never selects another adapter automatically.
- **Internet.** The [publisher](../src/solin/features/remote/publication.py) reserves a random 128-bit subdomain per profile and Hub. The desktop keeps its separate ownership secret in the profile database. It connects an outbound [tunnel](../src/solin/core/hub/tunnel.py) to a loopback-only listener. Public TLS terminates at the Hub. No local certificate guide, network selection or running Online Room is required. The Hub must support remote registration, wildcard DNS and TLS. An unavailable Hub never falls back to LAN. **New link** retires the previous address for both apps before publishing another. Failed revocations resume on the next connection.
- **Sessions.** The right rail lists authenticated devices per app and counts public timer viewers separately. Revoke one session or sign everyone out. Changing credentials or disabling an app invalidates that app’s sessions. Remembered logins are scoped to the [web app and origin](../src/solin/resources/remote_control/README.md#scoped-authentication-and-session-isolation).
- **Media.** Browse saved playlists, linked folders and prepared meetings independently of desktop navigation. Reading the catalog never prepares a meeting. Both clients use the same queue builder and playback protection. Remote actions include starting paused, controlling playback, switching scenes and managing recording. Scene previews are sampled on demand.
- **Timer.** Anyone who can open the Timer link can view it fullscreen, including over the internet. **By default, viewers can see the names of people with raised hands.** Sign in to operate the timer, edit schedules or download a report. The Timer page on all platforms and the Windows Zoom tool share a manual indicator. This signals the speaker through a clock display or remote timer. It does not raise a hand in Zoom. Automatic names take priority until cleared. Removing the last display destination clears the manual indicator.
- **[Feature policy](../src/solin/core/remote_control/features.py).** Scenes and previews, timer credentials, schedule edits and custom schedules default on. Remote pacing edits default off. Hand visibility supports public names, public counts, authenticated viewers only or disabled.

```text
Settings → RemoteAccess → RemoteHost ┬ HTTPS on selected LAN address
                               ↕     └ Loopback HTTP ↔ outbound tunnel ↔ Hub HTTPS
                Snapshot adapters + queued commands
                   ↙           ↓             ↘
              Playback       Scenes       Timer + hand alerts
```

Run `python -m pytest -k remote` for protocol, lifecycle, storage, desktop and loopback checks. Use a desktop with fonts for PDF generation. Verify certificate trust and standalone installation on the intended mobile platforms separately.

## Distribution and updates

[Release](../.github/workflows/release.yml) validates a tag on main, waits for Quality and the Windows, macOS and Linux builders, then publishes a complete set of assets with a versioned manifest. Keep the [localized notes](release-notes/README.md) independent of the installed UI languages. Run `python scripts/release.py check-notes` before preparing a release.

```text
uv.lock + tools.native → Nuitka → stage resources and verify workers
    → installer / DMG / AppImage → upgrade checks → GitHub release + manifest
    → update coordinator → settings and rail → verified download → platform installer
```

- [Main builds](../.github/workflows/main-build-cache.yml) populate the [Nuitka compilation cache](../.github/actions/cache-nuitka/action.yml). Releases restore compatible objects before embedding the Hub key and never save the resulting cache. A cache miss triggers a full compilation. All packaging and verification steps still run.
- Use the target workflows for SDKs, architecture and signing. The [shared packager](../scripts/package_runtime.py) stages Qt Quick imports, FluentWinUI3, SideView, translations, app resources and the private runtime. All three platforms qualify extraction, room helpers, sidecar playback and native browser startup.
- Add QML imports to the [module list](../scripts/package_qml_runtime.py). The [Nuitka plugin](../packaging/nuitka/solin_qml.py) excludes dependencies of the discarded SDK plugins. Staging follows the selected modules’ native dependencies. Packaged builds reject Qt WebEngine because SideView uses the system browser.
- Run `<executable> --verify-browser-runtime <new-profile-directory>` in a graphical session to check QML signal delivery and host creation offline. Supply an unused path inside a temporary directory. The caller owns cleanup after the browser processes exit. On Windows the packaged tests wait for the entire Job Object before removing the profile.
- On macOS, build with the locked uv environment. Source builds of `cryptography` link OpenSSL statically, like the upstream wheels. [Bundle checks](../scripts/finalize_macos_bundle.py) reject dynamic OpenSSL dependencies in that binding before signing. The [macOS probe](../src/solin/platform/macos_runtime.py) loads Python SSL and cryptography and checks the camera loader and GPU surface. Keep upgrade and rollback tests in [disposable environments](../tests/e2e/).
- [Packaged HTTPS qualification](../tests/e2e/_runtime.py) runs `<executable> --verify-https-runtime` with Python's OpenSSL certificate paths pointed at missing locations. Both clients must receive authenticated HEAD responses from `api.github.com`. No credentials, profile or API quota are required for a successful TLS check. DNS and outbound HTTPS are required.
- Every build runs [graphics qualification](../tests/e2e/_runtime.py) on a native desktop or Xvfb. Reproduce it from the checkout with `<executable> --verify-graphics-runtime tests/fixtures/media_extract/video.mp4`. The packaged app must decode and advance the silent MP4. On compatible devices it must also display the red video, switch to green live content and update to blue on the same surface. The JSON report identifies the Qt renderer, device and result. Only a missing Metal device, the Windows basic software adapter or missing EGL sharing extensions can skip pixel checks. Unexpected backends, failed probes and timeouts fail the job.
- The [macOS bundle test](../tests/e2e/test_macos_app_upgrade_smoke.py) also runs `<executable> --verify-graphics-runtime --window-capture`. It checks the editor surface for a red window, loss of signal and black pixels after closure, then a blue replacement with the same title. The probe never requests Screen Recording access. Missing permission or unsupported hardware produces an explicit skip. Once capture is available, discovery, pixel or reconnection failures fail the test.
- The [branding generator](../tools/branding.py) renders [Solin](../src/solin/resources/assets/solin.svg) for the desktop and Solin Media. Solin Timer and each registered document type have their own SVGs. Windows uses multi-resolution ICO files, macOS bundles ICNS files, Linux installs 512 px PNGs and the web apps include separate maskable and touch icons. See [development setup](../CONTRIBUTING.md#run).
- On macOS, [the icon compiler](../scripts/macos_icons.py) generates standard and Retina sizes from 1024 px artwork, runs Apple’s `iconutil` and checks the decoded sizes and small-icon pixels. The app and DMG use the same compiled icon. Every macOS build verifies the mounted volume icon before testing the extracted app.
- Manual builds enable `run_release_smoke_tests` by default for upgrade checks against an available predecessor. Linux also uses `run_packaged_smoke_test` for AppImage startup and file handling. These switches do not disable graphics qualification. Release builds require every platform job to pass.
- **Settings → Updates** controls the whole installation. The installed channel initializes the preference once. A separate filter includes betas in release history, loaded five versions at a time. [Checks](../src/solin/core/updates/coordinator.py) run after startup and on demand. The rail offers compatible updates. The [note renderer](../src/solin/core/updates/notes.py) parses Markdown on the request worker. Only validated HTTPS links open on demand. Remote markup and images stay inactive. Downloads can run during live activity. The app checks the size and SHA-256 against the current offer before reusing a cached package. Only an explicit second action starts installation or opens the verified package. Automatic Windows updates use the [profile confirmation](#profiles) before launch. New interruptions while setup starts require fresh approval. The installer waits for a graceful exit. Assisted Windows and Linux updates reveal the file in its folder. macOS opens the disk image.
- **Notifications** stay in the bell until explicitly read. The [inbox](../src/solin/features/distribution/inbox.py) retains up to 500 deliveries per profile, newest first, including offline. The v1 request includes a random installation ID, version, platform and interface language code. Packaged builds use the public service. Source runs use a local development server on port 5000. No notice opens a window or follows a link automatically.

## Browser

The browser requires SideView Quick 0.7.0 for zoom, reload shortcuts, site cookie clearing and overlay snapshots. WebView2 Runtime is required on Windows. Linux uses WebKitGTK 4.1 and XCB. On macOS the native view uses WKWebView.

- **Pointer.** The toolbar toggles the active tab's pointer highlight. Tap Ctrl twice to dim the page around the pointer, then tap Ctrl once or use the same button to restore the previous highlight. The effect is part of the captured page. Qt and the native document report isolated taps to the same browser command without consuming shortcuts.
- **Navigation.** [BrowserPage](../src/solin/ui/browser/BrowserPage.qml) initially opens WOL and defers JW.ORG until selected. Home follows the interface locale. Media language is independent. Address input accepts searches, HTTP(S) and local files. Tabs share a profile session and SQLite-backed zoom (25–500%). Site data belongs to the native browser engine.
- **Reload.** F5 reloads normally. Ctrl+F5 asks the current native view to clear cookies applicable to its confirmed HTTP(S) URL. Shared domain cookies can affect related pages. Only the matching successful request can reload that document. Navigation invalidates pending work. Closing the tab or changing profiles retires the view. Never fall back to a global clear.
- **Cast.** [Browser](../src/solin/features/browser/presenter.py) subscribes to the pinned view by stable tab key. Switching tabs, opening a drawer or leaving Browser keeps the original view alive. Keep the source window visible. Minimized or hidden top-level windows can suspend capture. Closing the pinned tab stops its presentation. Starting playback supersedes it. Aspect lock samples [projection geometry](../src/solin/core/projection.py) once from the first media display, falling back to 16:9.
- **Overlays.** Request an engine snapshot before covering native content. Reveal the sidebar when the native host is hidden and restore it after the drawer closes. Cropping pauses live publication, uses normalized coordinates against the displayed snapshot and sends the selected pixels as a still. Cancellation resumes the live source.
- **Transfers.** Page scripts report untrusted media targets and viewport coordinates. [Native controls](../src/solin/ui/browser/BrowserMediaActions.qml) authorize projection with one click after rechecking the source. Right-click an image or video to project, save or add a saved copy to a playlist or meeting. Ordinary download links still open the download dialog. Only the transfer service writes files. Saved PDFs, JWPUBs and JWLPLAYLISTs use the same destination, selection and placement rules as local imports. Office files can be saved and require LibreOffice to import. Only media can be projected directly. Tree edits and playback never own the operator's originals.

```mermaid
flowchart LR
    Tab[Selected SideView] --> Output[Frame output]
    Output --> Inbox[Latest image]
    Still[Crop or still] --> Inbox
    Inbox --> Worker[Media supervisor]
    Worker -->|BGRA shared memory| Input[libobs content source]
    Input --> Graph[Preview scene]
    Graph -->|GPU| Preview[Qt Quick preview]
```

The GUI hands off an implicitly shared image. [FramePublisher](../src/solin/core/media/frames.py) converts on the supervisor thread. One frame may be in flight and one newer frame may be pending. The [channel](../src/solin/core/media/frame_channel.py) reuses a mapping only after the [sidecar](../src/solin/core/media/sidecar/content.py) has copied it. An epoch identifies the active presentation. This input uses CPU memory. The GPU preview contract starts at the OBS render target.

## Scenes

Open **Scenes** to edit a collection. Enable a display or the shareable window in **Monitors** to take a scene live. Selection changes only the editor. The initial media scene shows Solin content, including the idle screen. Sources include local cameras, RTSP streams, application windows and nested scenes. A single camera configuration is shared across collections within the current Solin profile. Camera settings list direct and nested references in the collection being edited. Both editors share capture diagnostics and live output indicators from the renderer, including outgoing transitions. Capture and PTZ diagnostics use known error codes without driver messages or credentials. The Add camera dialog suggests a name from a local device, an existing camera or ONVIF discovery. A manually edited name takes priority. Naming a reused source affects only its layer in the current scene.

- **Workspace** — Resize or collapse the side panels. As the editor narrows, Scenes switches to a flyout first, followed by Sources. Widening the editor restores the docked layout and respects manual collapses. Drag a grip, choose **Reorder** in the context menu or use Alt+Up and Alt+Down to move the selection in either list. The top source is in front. Escape cancels a drag.
- **Window capture** — Choose **Add source → Window capture** with the target window open. The [scene worker](../src/solin/core/media/sidecar/window_capture.py) reads selectable windows on demand. Only the chosen target and its video settings are saved with the layer. **Configure window capture** changes the target without disturbing placement. Capture has no audio. Identical inputs share a [source](../src/solin/core/media/sidecar/window_sources.py) across destinations and transitions within a profile.
  - Windows uses the [dedicated window module](../native/media_playback/README.md). The default requires an exact title. Titles can coincide across applications. Class or executable matching can select a different window after a restart. Check the preview before going live. Automatic mode chooses between BitBlt and Windows Graphics Capture. Only the latter supports changing the client-area setting.
  - macOS uses [ScreenCaptureKit](../native/media_playback/README.md). Grant Solin screen recording access from the picker, then refresh. Reopen Solin if macOS requests it. Reconnection requires a unique match for the application and exact title. Renaming the window during capture does not change the saved title.
  - Linux uses XComposite for X11 windows, including those exposed by XWayland. Matching uses title and class, discarding the temporary XID. Native Wayland windows are unsupported.
  - A missing or minimized window may stop delivering video. **No signal** indicates an unavailable source or missing dimensions. A loaded capture can reacquire a matching window while the source is showing. Use **Refresh** in the dialog to rescan after opening or restoring a window.
- **Source options** — Right-click a visible source on the canvas, use the row menu or press Shift+F10 on the selection. Choose **Fit** or **Mirror horizontally** for immediate edits. Open **Source properties** to apply fit, mirror, rotation, placement and crop as one undoable edit. The empty canvas is outside the tab order.
- **Edit** — Drag or resize a selected layer, or nudge it with the arrow keys. Shift increases the keyboard step. Ctrl suppresses movement snapping. Escape cancels the current gesture. A drag only updates the editor until release. A failed write discards the draft. A confirmed edit updates every composition that uses the scene, including nested uses.
- **Crop** — Hold Alt and drag a handle to trim the fitted layer. The handle crosses any empty margin before cutting into the picture. The remaining pixels stay in place. The editor and compositor share [framing geometry](../src/solin/core/scenes/framing.py). A visual trim stores the original source crop in `crop.beforeFit` so the fit can be reconstructed after a resize. Without that field the compositor crops the input before fitting it.
- **Frame** — F opens source framing. **Fill canvas from crop** expands the shorter axis around the visible center before cropping the other axis. It works on visible, unlocked, unrotated layers and uses the authored geometry when the input is offline.
- **Project** — [Routing](../src/solin/features/scenes/routing.py) keeps the base scene separate from a temporary choice during visual playback. With automatic switching enabled and a media scene assigned, a visual activates that scene. Audio alone does not. Choose cut, dissolve, fade through black or merge for the collection or override it per destination scene. The audience transition runs for a new visual presentation even inside the same scene and on return to idle. Seeking, reframing, live frame updates and editor selection do not start a transition. The retiring decoder unloads while OBS scene references keep its silent picture available.
- **Store** — [SceneStore](../src/solin/features/scenes/store.py) lazily opens the workspace on the first editor, operator or output request. Startup probes activation without creating a workspace. A worker validates references and rejects cycles, conflicting revisions and oversized documents. The catalog and changed collections commit together in SQLite under a single workspace revision. The room collection is separate from the list of switchable scene profiles. Undo and redo retain up to 100 authoring snapshots in memory. Creating a scene profile leaves the current collection, history and outputs intact. Explicit activation switches collections and clears history. Live selection and shared camera settings stay outside that history.
- **Network cameras** — Choose **Find with ONVIF** in the RTSP camera dialog. Search the local network or enter a device address, then load and choose a stream. [Discovery](../src/solin/core/cameras/onvif_discovery.py) runs on demand. Capture and control can use separate logins. Reusing a stream login requires an explicit choice. For a local or RTSP camera, select **ONVIF** under PTZ and choose **Find PTZ settings** to query control profiles independently. This leaves the capture source intact. You can edit PTZ while a saved local device is disconnected if its device and capture mode stay unchanged.
- **Camera controls** — Configure ONVIF with a profile token, VISCA over IP or VISCA over serial for a camera. Select its layer or a containing scene and open **Camera controls**. Speed is shared per camera for the current profile session. Hold a direction or zoom button to move. Releasing, closing the controls or losing focus ends manual motion. The [executor](../src/solin/core/cameras/ptz/engine.py) serializes each camera and requests a stop if renewals lapse for 750 ms. A stop request cannot guarantee a disconnected device has stopped.
- **Detached scene window** — Press 1–9 to recall a preset in list order or Ctrl+Page Up/Down to cycle cameras. Tab and Shift+Tab navigate controls. Space stops manual motion while it is active. Focus the motion pad to hold an arrow or +/−. Preset commands respect on-air confirmation. The docked panel leaves these window shortcuts to the workspace.
- **Presets** — Store the current view on the camera, link a remote preset or enter an absolute ONVIF position. Quick save suggests a numbered name automatically. ONVIF supplies a token. VISCA uses the first slot unassigned in Solin from 1–127, then 0. Use the preset dialog to specify a slot. A hardware write must succeed before the local reference is saved. After confirmation, deleting a preset removes its local reference and related entry actions across the current profile’s collections in one transaction. The hardware preset stays intact. Only cameras in the selected scene or its nested sources offer new entry actions. Existing assignments to removed sources can still be cleared. An acknowledged hardware save requests a single preview still. Refresh it explicitly to show a new position. JPEGs live in a per-profile cache with opaque references in SQLite. Missing images fall back to a label.
- **Capture mode** — Leave a local camera on Automatic or select a listed mode. When the device reports additional choices, **Custom resolution** checks a size against the Linux device’s supported grid. **Custom FPS** appears for a selected format with additional frame rates on Linux or macOS. Enter a decimal or an exact fraction such as `30000/1001`. Apply the draft, then save the camera. Windows uses the combinations enumerated by DirectShow. Only the resolved format is saved. Reopening the settings revalidates it against the current inventory.
- **Operate** — Open **Scenes** on the Quick Access Rail. [SceneGrid](../src/solin/ui/scenes/SceneGrid.qml) uses two columns in the flyout and right dock, and a single scrollable row in the bottom dock. With at least 20 scenes, a locator for each displayed output reveals its live or prepared scene without taking it. Arrows move between scenes while preserving the focused command. Home and End reach the first and last scene. Tab and Shift+Tab traverse available commands on the current card and then leave the grid. Enter or Space activates the focused command. Pinning, card mode and window geometry are per profile.
- **Card mode** — Choose **Output options → Show one output** in the editor. **Entire thumbnail** (default) takes the scene on the virtual camera. Hover or use keyboard focus to reveal controls at the top left and a detached window action at the top right. **Button below thumbnail** moves the take action below the image. **Off (both outputs)** shows separate projection and virtual camera buttons. In both footer layouts, the thumbnail opens controls. The preference affects the operator panel and detached views. Changing it leaves routing, delivery and editor selection intact.
- **Previews** — Only visible cards request GPU feeds. Thumbnails are sampled at 320×180 and approximately 13 fps. Full-rate detail, detached views and preset captures take priority within the shared feed budget. A camera warning on a card refers to a visible source in that scene or a nested scene. Retry requests camera reconciliation independently of virtual camera delivery.
- **Preparation** — Both destinations accept explicit scene changes without activating outputs. The outlined selection is prepared or pending. A solid fill requires confirmed delivery. An explicit Program take can move a physical PTZ camera even with the virtual camera off. Enabling delivery does not repeat that recall. Opening controls or locating a scene never requests movement.
- **Outputs** — Projection and virtual camera have independent base scenes. Virtual camera starts disabled in a fresh collection and remembers the last choice. During automatic visual playback, choosing a composition containing Solin content is temporary. Choosing a camera-only composition changes the base. Right-click the destination button or use the keyboard menu key to change only the return destination. Temporary choices expire on the next confirmed visual presentation, including consecutive videos. Pausing, seeking and reframing retain the current choice. Switching automation off holds the current destinations. Re-enabling it in the same session restores the prior return for each route unless manually changed.
- **Use both outputs when sending** — Check this option in a scene’s menu to link its manual takes. Checking it does not change the active scene. Sending the scene to either destination selects it on both without enabling disabled outputs. Choosing an ordinary scene on one route restores the other if it still has a linked scene.
- **Program gate** — The [gate](../src/solin/features/scenes/program.py) keeps the current virtual camera scene while the next scene prepares. If the renderer fails during preparation or preset recall, recovery keeps the previous scene until a new take succeeds. Entry actions run once per reachable camera on an operational change of program. Each preset has its own deadline and failure policy. A superseded take cannot switch the new program. Loading, editing and projection-only changes never request movement. Manual movement of an on-air camera requires permission until it goes off air. Each on-air preset recall requires confirmation.
- **Virtual camera** — The sidecar publishes the main mix at 1920×1080, NV12, BT.709 limited. Windows delivers 30 fps through the [DirectShow filters](../native/virtual_camera/README.md) and a user/session-scoped shared ring. A development build alone does not register a device. macOS and Linux deliver the 60 fps canvas rate. macOS uses an installed OBS camera extension. Linux requires the OBS virtual camera output and v4l2loopback. [Output health](../src/solin/core/media/sidecar/virtual_camera/) tracks delivered frames and bounds automatic retries. Toggle the output off and on to restart after failure. Delivery can require CPU memory independently of the GPU path to Qt Quick.
- **Recording** — Enable the virtual camera and wait for delivery, then choose **Record** on the panel. This records Program independently of the projected scene. The elapsed time replaces the action label. Stop to finalize the MP4 before changing collections or disabling the virtual camera. Leaving a profile requests a stop. A rail indicator stays visible while the panel is closed.
- **Recording settings** — Open **Output options → Recording…** in the scene editor. Each profile stores a destination (Videos/Solin by default), 360p, 540p, 720p (default) or 1080p, and independent microphone and system audio choices. Both default to system devices. System audio includes other applications. On macOS, Qt requests microphone access and [Core Audio taps](https://developer.apple.com/documentation/coreaudio/capturing-system-audio-with-core-audio-taps) handle system audio with separate authorization. Disable either input or change devices during recording. Resolution and folder changes require an idle recorder.
- **Recording pipeline** — The [worker](../src/solin/core/media/sidecar/recording_commands.py) uses H.264 and AAC with the in-process MP4 muxer. Set `SOLIN_RECORD_HW_ENCODE=0` to force x264. The [file service](../src/solin/features/scenes/recording_files.py) checks for at least 256 MiB free, journals a private staging path and publishes without replacing existing files after muxer confirmation and MP4 validation. Interrupted files remain in their `.part` directories for inspection. They may not be playable.
- **Capture** — [Device discovery](../src/solin/core/cameras/discovery.py) uses a cancellable helper process. Keep device identity separate from the display name. RTSP credentials belong in the OS credential store. Only an opaque reference accompanies the endpoint in SQLite and IPC. Authenticated capture requires the patched decoder. [Captures](../src/solin/core/media/sidecar/cameras.py) shares muted sources across outputs and releases them after their last use, including outgoing transitions.

```mermaid
flowchart LR
  Page[Qt Quick editor] -->|Release or confirm| Store[SceneStore worker]
  Page -->|Latest draft| Channel[SceneChannel]
  Store -->|Composition only| Channel
  Rail[Quick Access Rail and scene windows] -->|Take or set return| Store
  Rail --> Controls[Profile camera controls]
  Page -->|Explicit operation| Controls
  Controls -->|Asynchronous commands| PTZ[ONVIF or VISCA]
  Controls -->|Acknowledged preset| Store
  Channel -->|Control IPC| Worker[Sidecar scene worker]
  Worker --> Graph[libobs graph]
  Worker -->|Discover on request| Windows[Window capture module]
  Windows -->|Choices and capabilities| Channel
  Windows -->|Shared video input| Graph
  Sources[Solin content] --> Graph
  Capture[Shared camera input] -->|Original or committed filters| Graph
  Capture -->|Private draft filters| Image[Image adjustment preview]
  Worker -->|Latest settings per feed| Image
  Graph -->|Draft and selection| Editor[Editor GPU surface]
  Graph -->|Committed composition| Outputs[Audience GPU surfaces]
  Graph -->|Main mix| Camera[Virtual camera sink]
  Graph -->|Visible feeds| Rail
  Worker -->|Destination prepared| Gate[Program gate]
  Gate -->|Entry actions| Controls
  Gate -->|Approved take| Channel
  Player[Player input] --> Preview[Independent player preview]
  Player --> Sources
```

**Camera image adjustments.** Choose **Adjust image…** on a saved local or RTSP source. The [image controls](../src/solin/core/media/image_adjustments.py) belong to the profile camera catalog, outside scene undo history. The [sidecar](../src/solin/core/media/sidecar/image_filters.py) shares committed SDR correction and sharpening across outputs before placement. Neutral and disabled settings bypass the filters. If the optional filters are missing, capture continues with the original image.

The [dialog](../src/solin/ui/scenes/CameraImageDialog.qml) previews a private draft until saving succeeds. Changing routes or selecting another scene keeps the draft. Switching collections or removing the camera closes it. If another editor changes the same camera’s image settings, saving is blocked until the operator reloads the saved values. Saving publishes the committed revision to every use of the camera.

[SceneChannel](../src/solin/features/scenes/channel.py) admits one edit at a time and replaces queued pointer updates with the latest. The [graph](../src/solin/core/media/sidecar/graph.py) prepares independent canvases over shared sources. Graphics callbacks signal changes in size or availability. Camera discovery, authentication and opening stay outside the UI and render callbacks. Closing the page detaches the editor independently of the active projection.

## Compositions

The [editor](../src/solin/features/compositions/editor.py) keeps one working document and its undo history per active profile. Save explicitly to retain a template. Built-in templates are localized starting points. A background picture is a locked image layer at the back of the stack. The canvas fits a fixed design surface to the viewport. Resizing the window changes the display scale without changing text layout or requesting new artwork.

```text
Document -> Qt Quick artwork -> captured image -> player queue
                                             -> PNG file
                                             -> shared media destination picker
         -> template library or portable package
```

- **Storage**. The [repository](../src/solin/features/compositions/repository.py) stores up to 100 personal templates with up to 64 layers each, preferences and palette in a revision-checked SQLite record. Imported pictures are immutable, content-addressed PNGs in profile storage. The first load reclaims unreferenced managed images.
- **Output**. Project sends an independent still to normal playback with thumbnail and framing support. The queue owns the frame in memory. Edits only affect subsequent captures. PNG export and sending to a meeting or playlist use the same artwork without editor controls. The design follows the output resolution by default, bounded to 3840 by 2160. Software rendering approximates blur by resampling.
- **Exchange**. A [`.solincomposition`](../src/solin/features/compositions/transfer.py) is a versioned ZIP with a manifest and referenced user images. Built-in artwork uses stable identifiers. Fonts are referenced by family. `INCLUDE_HIDDEN_LAYERS` defaults to false and excludes hidden layers and their unreferenced images. Opening a package validates it and adds a new template without starting playback.

## Media tree

[Playlists](../src/solin/features/playlists) and Meetings use the same editor. Personal playlists belong to the active profile. Meetings keep separate destinations per date, publication kind, language and sign variant.

```mermaid
flowchart LR
    Files[File picker, drop or system open] --> Import[Ingest worker]
    Publication[JWPUB selection] --> Import
    Import --> Assets[Managed files]
    Import --> Destination[Playlist or meeting]
    Library[Library, songs or browser] --> Destination
    Destination --> Storage[SQLite worker]
    Destination --> Player[Playback service]
    Destination --> Trim[Private trim preview]
    Trim -->|Save offsets| Destination
```

- **Transfer.** Import or export `.solinplaylist` and `.jwlplaylist` in the catalog. The native format preserves the tree in a ZIP package with a versioned JSON manifest, embedded local media and references to online sources. JW Library exchange uses its supported playlist model. Imported JW tracks without a playable URL keep their place and can be resolved again later.
- **Native compatibility.** Playable Bible recordings use ordinary audio URLs and trims in schema 1. Older versions can play them but may discard Bible metadata on re-export. Only playlists with a pending Bible reference need schema 2 to identify the book and chapter without a URL. Solin reads both versions.
- **Ingest.** Drop files into either tree or choose Add media. The [pipeline](../src/solin/features/ingest/pipeline.py) imports JWLPLAYLIST, selected JWPUB items and PDF pages. Office documents require a local LibreOffice installation. When a workbook omits song labels, match its local references by document, paragraph and track. Only provisional JWPUB titles can be replaced during link resolution or retry. Renaming an item preserves the operator’s choice. Extracted assets are shared by content and collected on startup after checking stored references across profiles. External originals stay in place. The shared destination picker searches personal playlists, groups meetings by week and offers configured linked folders. Its selection is independent of the Meetings page.
- **Generated media.** Solin applies the chosen position to the latest tree after rendering. If the selected section disappears, choose a new position without rendering again. Startup [cleanup](../src/solin/features/ingest/assets.py) reclaims abandoned image and video staging directories after a forced exit.
- **System open.** Pass local paths to `uv run solin` or use a registered application handler. The [file adapter](../src/solin/platform/file_open) sends each local `.solinprofile` to [import review](#profile-transfer), even before profile selection. Other files wait for an active session. A single media file opens the expanded preview. Playlist archives import into the catalog. Composition and Bible theme packages open in their respective editors. Other selections open as a temporary playlist. Save it before reopening the profile. Registering file associations belongs to packaging.
- **Trim.** The [editor](../src/solin/features/media_tree/trim.py) uses a [private decoder](../src/solin/core/media/sidecar/trim.py) in the profile's shared libobs process. Each session opens muted. The preview has its own timeline, cache lease and GPU surface. Closing the editor releases only its resources. A native process failure affects all channels. Unmuting is audible locally and may be captured by system audio recording. Save applies offsets to that occurrence on the next playback. A saved base duration fixes the endpoint of a trimmed tail. A free end follows the decoded duration. Cancel leaves the stored range intact.

- **Interaction.** Drop local images, audio or videos into the list, or choose Add files. Drag the visible grip to reorder and drag the rest of a row to scroll. Drop media on an expanded group header to insert before the group, or in its body to insert inside. Collapsed groups stay closed. Their upper and lower halves insert before and after the group, respectively. Open empty groups reserve one media-sized drop target that also opens the file picker. Both edges of a divider between sections target the root. The top half of a media card inserts before it in the same list. Moving sideways across the insertion gap preserves that destination. After the last child, horizontal position can select the enclosing level. Esc cancels. Arrow keys navigate, F2 edits, Delete removes and Shift+F10 opens the menu. Move to provides the same destinations without dragging.
- **Playback requests.** Playback protection is enabled by default under Settings → Media and files → Playback. While playing, the timeline shows progress without a draggable handle. Pause before replacing media or seeking. A card press selects the row. Only its Play button requests playback. Right or Tab walks from the focused card through the available actions in visual order, Download then Play. Left or Shift+Tab reverses that path. Play stays aligned when Download disappears. From Play, Up and Down follow adjacent Play buttons and return to row navigation at a group, marker or unavailable file. Enter or Space activates Play. Tab from Play leaves the tree. With protection off, activating the card itself sends the request. Missing files and pending transfers cannot start playback. The [session](../src/solin/features/profiles/session.py) resolves requests by occurrence key.
- **Prepare an image.** Use Ctrl+wheel on the [thumbnail](../src/solin/ui/media_tree/ImageThumbnail.qml) to zoom, drag the enlarged image to pan and use the reset button to clear the crop. With the row focused, hold Ctrl and press plus, minus, an arrow or zero. Use Command on macOS. Thumbnail gestures always use the projection aspect and bounded pan, including the first full-coverage zoom stop. The preview switches do not change this rule.
- **Prepared state.** Each occurrence owns its normalized transform. The list updates the edited row immediately and coalesces writes on the storage worker. Play snapshots pending edits even before the transaction completes. Editing a thumbnail never changes a live presentation.
- **Reuse.** Inject a [MediaTree](../src/solin/features/media_tree/controller.py) into [MediaTreeView](../src/solin/ui/media_tree/MediaTreeView.qml). Each profile activation supplies a stable destination key and a [Policy](../src/solin/features/media_tree/domain.py). Playlists permit repeated videos and keep markers in their original subsection. Meetings permit markers to move between subsections and restrict duplicate media except for Bible audio. Local files use normalized paths. Online items retain their URL even when available offline. Each occurrence has its own ID and editable label. Relinking changes one occurrence. Removing a reference preserves external originals. Managed files follow the [linked folder policy](#linked-folders).
- **Hierarchy.** The root accepts sections and media. Sections accept subsections and media. Subsections accept markers and media. A move includes all descendants and addresses a sibling slot after removing the source. Removing a group removes its contents by default. Opting to keep media promotes them in display order while discarding nested groups and markers.
- **Persistence.** The shared storage worker prepares edits, checks revisions and writes the changed nodes and predecessor links in one transaction. SQLite scopes parent and predecessor references to the same profile and destination. A failed edit restores the committed rows. A revision conflict reloads the destination. Replacing a session cancels scans and waits for pending writes.
- **Presentation.** The worker sends visible row changes to the GUI-owned [list model](../src/solin/features/media_tree/rows.py). The viewport owns the grab across delegate reuse. Like [Qt TreeView](https://doc.qt.io/qt-6/qml-qtquick-treeview.html), the editor displays a flat projection. AppListView supplies the shell's scrolling policy. Visible rows paint adjoining slices of their containing groups, including the keyboard focus outline. Pointer selection keeps the list ready for keyboard input and hides the outline. Header hover spans the full group width. Action buttons and grips own their hover independently of the card. Media cards and empty drop targets share a 72 px hit height. Sections own the color rail and matching title. Grips follow the card edge at each level, with extra clearance for the section rail. Folding clips the instantiated rows at a shared moving edge and fades their contents independently of the enclosing rail. Subsection headers keep their height during the transition. Both effects respect reduced motion. The standard [FluentWinUI3 delegate falls back to Fusion](https://doc.qt.io/qt-6/qtquickcontrols-fluentwinui3.html#current-state).
- **Row actions.** The list and drag preview reuse the same row geometry. Load the group action or protected Play button only when applicable. The transfer slot to its left hosts Download, Retry or progress and releases its item when ready. Return focus to the row if its focused action disappears.
- **Drag geometry.** The [drag layer](../src/solin/ui/media_tree/TreeDragLayer.qml) keeps the pointer offset and reuses [TreeRow](../src/solin/ui/media_tree/TreeRow.qml) in a viewport-sized virtualized preview. Each visible source row reserves its height at the drop site. Collapsed descendants stay hidden. Presses follow the visible grip, while drops use the final layout. The [insertion indicator](../src/solin/ui/media_tree/TreeDropIndicator.qml) follows a projected gap. Committing a drop never replays its motion.
- **Layout motion.** The worker detects changes in sibling order or parent. The model brackets each reordering and gap placement. [TreeLayoutMotion](../src/solin/ui/media_tree/TreeLayoutMotion.qml) captures the painted positions of live delegates by occurrence ID, applies the final layout and animates the remaining offsets in both axes. The [group surfaces](../src/solin/ui/media_tree/TreeGroupMotion.qml) interpolate their edges together. Move to, official restoration and refreshes share this path. Keep initial loads and metadata updates still, and let ListView handle ordinary insertions, removals and folds.
- **Nested drops.** Where a subsection ends with its section, the bottom of the content targets the enclosing section and the outer divider targets the root. Measure the inner zone from the content edge so changing the insertion depth cannot shift it with the trailing padding. Empty targets retain their hit area up to these boundaries.
- **File handling.** The [scanner](../src/solin/features/media_tree/scanner.py) reads audio and video metadata without extracting pictures. The profile database stores path, type, title and duration in milliseconds with each occurrence. The card and queue reuse that duration. The active timeline follows the playback engine. Unknown durations stay blank. The tree shows duration once, in a badge on the thumbnail. The subtitle shows the media format.

### Media panel

The panel opens and plays prepared meetings and playlists beside any page. Editing stays on the Meetings and Playlists pages. It is on by default and docks only to the right. **Settings → General → Navigation** hides it.

```mermaid
flowchart LR
    Rail[Quick access rail or right dock] --> View[MediaPanel.qml]
    View --> Panel[MediaPanel presenter]
    Panel -->|Own week, first click prepares| Meetings
    Panel -->|Own tab and search| Catalogs[Playlists and linked folders]
    Panel --> Rows[Read-only rows]
    Rows --> Tree[Shared MediaTree]
    Page[Meetings and Playlists pages] --> Tree
    Panel <-->|Expanded groups| Worker[Storage worker]
    View -->|Play or open the page| Workspace
```

- **State.** The [presenter](../src/solin/features/media_panel/presenter.py) keeps the week, tab, search and open collection for the session, so moving the panel between the flyout and the dock preserves them. `Meetings.follow` serves progress and automatic preparation to more than one selected week.
- **Tree.** [Panel rows](../src/solin/features/media_panel/rows.py) project the same tree the page edits. Edits, downloads and missing files reach both views.
- **Expanded groups.** [Storage](../src/solin/features/media_panel/storage.py) copies the state of each group from the page when the panel first sees it. From then on both change independently. Removing a group removes its saved state. If storage fails, the panel uses the page state for the session.
- **Input.** Only the Play button starts media. The arrow keys move through the rows and expand groups. Enter plays or toggles the current row. Esc leaves the search or the open collection before it reaches the dock.

### Linked folders

Select a profile's root in **Settings → Media and files → Linked folder**. New profiles start unlinked. [Profile migration](#profile-migration) restores the previous linked path. Unlinking stops observation on this computer and leaves the directory intact. The folder provider transports files between computers.

```text
Playlists / Meetings / Send to
              │
         Media tree ── SQLite (profile, revision, local edits)
                            ↕
Folder notifications → folder worker ↔ v1 journal and media files
```

- **Playlists.** Each ordinary immediate subfolder is a playlist. Files at the root are ignored. Sending local media copies it into the destination. Anyone with folder access can read it. Empty folders need no shared journal. Reset starts a new history from the last verified local playlist.
- **Meetings.** A dated subfolder such as `2026-12-16 MW` or `2026-12-20 WE` matches the corresponding meeting week. Creation uses the schedule. Media goes to Living as Christians or Public Talk, respectively, falling back to the tree root. The Memorial has no linked folder. With or without sync, each new batch goes after the first item in the target section, or first if the section is empty. Without a sync marker, each computer imports files independently. A valid `.solin_sync/meeting/active.json` selects the shared document. An unreadable marker suspends reconciliation. A remote deactivation preserves available cached files even if other cache deletions arrived first. Open trees recheck file availability on folder events and manual refresh, independently of tree revisions. Disable sync before deleting a meeting folder.
- **Collaboration.** The [worker](../src/solin/features/linked_folders/workspace.py) observes files, coalesces notifications and retries incomplete reads with backoff. The [journal](../src/solin/core/linked_sync/journal.py) exchanges immutable v1 JSON operations under `.solin_sync`. Converted assets use `.solin_cache`. SQLite stays local. The [reconciliation policy](../src/solin/features/linked_folders/reconcile.py) keeps section expansion local by default. Set `LOCAL_SECTION_EXPANSION` to false to share it.
- **Deletion.** Removing the last reference to managed media requires confirmation. Whole-folder deletion includes its contents and can propagate to other computers. Local [playback leases and deletion guards](../src/solin/core/media/deletion.py) protect active files. The owner verifies scope and content identity. Shared removal records the logical change before retiring the file to recovery storage. Cleanup can remain pending. Other clients and external file operations are outside this confirmation boundary.
- **Verification.** Run `python -m pytest -k "linked or tree_removal or media_deletion"` and `python benchmarks/linked_folders.py --runs 10` in the project environment. The benchmark measures local replicas and forced signature checks, excluding cloud delivery.

## Playback and import

Add local files to a playlist or meeting, then press Play on an audio, video or image row. The session owns the [playback service](../src/solin/features/playback/service.py) and its [Qt presenter](../src/solin/features/playback/presenter.py). New profiles default to **None** for playback order. Direct play ends after the selected track unless the operator changes the order or enables repeat. The local Stop shortcut retains a timed queue. Remote Stop, the desktop Close button and natural exhaustion release it. A new selection replaces the previous presentation.

The bar remains below the active page during navigation. At a given window width, the bar keeps every command in place. Images and browser presentations release the timeline space to the page above the bar and disable timed controls. Previous and Next remain available for images in mixed queues. Standalone frame publishers supply a stable source identifier and a title to `Playback.present`. The workspace resolves the localized subtitle from the source. File tracks display their format.

An image is an occurrence in the queue. It holds indefinitely, preserves order and repeat preferences and supports manual navigation without a timeline. The latest-only image worker applies EXIF orientation and limits the long edge to 4096 pixels. The supervisor uploads one frame through the shared content channel. The first frame already includes the prepared placement. Switching tracks invalidates stale reads and starts a new epoch.

Direct Play on the active occurrence can reuse the projected image when only its framing changes. The [queue worker](../src/solin/features/playback/preparation.py) verifies the source bytes against the loaded SHA-256 digest. The presenter rechecks the session, occurrence and applied transform before sending a placement command without another decode or upload. An unchanged placement, a different occurrence, changed bytes or queue navigation follows the normal open path.

- **Frame an image.** In the expanded [image stage](../src/solin/ui/playback/ImageStage.qml), drag to pan and use pinch, Ctrl+wheel or `+` / `=` / `-` to zoom from 10% to 1000%. Turn on aspect matching to see the projection boundaries (first media display or 16:9). The optional bounds control limits panning and snaps zoom at the first crossing of full coverage. Both switches default off and belong to the profile.
- **Apply to projector.** The operator edits the prepared image locally. [Framing](../src/solin/features/playback/framing.py) keeps a draft and the last submitted transform for the current occurrence across preview collapse. Apply sends only the normalized center offset and zoom to libobs. Reset restores the full image on both sides. The sidecar eases changes over 2.1 seconds, retargets from the current position and skips animation for reduced motion. Changing occurrences clears the draft. The profile retains the switches. Manual adjustments never overwrite the prepared tree framing.

```mermaid
flowchart LR
    Tree -->|occurrence key and pending transforms| Session
    Session --> Queue[Snapshot worker]
    Queue --> Service[Playback service]
    Service <--> Presenter
    Controls[Bar and preview] <--> Presenter
    Presenter -->|prepared still| Editor[Qt Quick draft]
    Editor -->|apply or reset| Presenter
    Service <--> Supervisor[QThread and QProcess]
    Trim[Trim editor] <--> Supervisor
    Supervisor <-->|framed control messages| Sidecar
    subgraph Sidecar[Private process]
        Source[Patched media source] --> Graph[Shared input and per-target scenes]
        Frames[Browser or still frame source] --> Graph
        Idle[Prepared idle source] -->|Audience only| Graph
        Source --> Audio[Audio monitoring]
        Graph --> Producer[GPU publisher per target]
        Private[Trim decoder] --> Preview[Private GPU publisher]
    end
    Preview -->|shared graphics resources| Trim
    Producer -->|shared graphics resources| Surface[GpuSurface]
    Surface --> Scene[Qt Quick scene graph]
```

- **Queue.** Play captures the tree in document order, including folded descendants and repeated files. Missing paths, unresolved links, groups and markers are excluded. A worker builds the immutable sequence and finds the selected occurrence. Edits affect the next tree request. Changing order restarts the cycle at the current occurrence. Manual Previous and Next follow document order.
- **System media controls.** The [Windows thumbnail toolbar](../src/solin/platform/windows/taskbar.py) stays attached to the main window across profiles. The [active profile](../src/solin/features/profiles/media_controls.py) enables Play/Pause for timed media and each navigation button only for an adjacent queue item, subject to playback protection. Unlike in-app navigation, these buttons never wrap. All three are disabled during selection and after playback stops. Other platforms currently omit this integration.
- **Control.** The [supervisor](../src/solin/core/media/engine.py) starts lazily. The [sidecar](../src/solin/core/media/sidecar/) owns libobs, the decoders, monitoring and scenes. Each open starts a new epoch within its channel. Commands and replies for retired epochs are discarded. On Windows the process runs [above normal priority](../src/solin/platform/scheduling.py) without power throttling, because late audio is audible and it has no window of its own. A failed handshake, timeout or crash requires a new command to start again. The supervisor restores the confirmed idle choice. Foreground audio never restarts automatically. Profile retirement shuts down the old session.
- **Preview.** The [QML host](../src/solin/ui/playback/PlaybackPreview.qml) attaches [GpuSurface](../native/video_surface/plugin.cpp) for visible video and browser previews. The sidecar reports the source dimensions. One texture size per attachment preserves the source aspect ratio, capped by the physical display and 3840 pixels per axis. The Qt scene graph fits the image over the themed background. Window and queue resizing never rebind the producer. Collapse detaches the target without reopening the source. Audio uses embedded artwork or a fallback. Back and Esc close the queue panel before the preview. Shortcuts and the player share volume and mute.
- **Surface lifetime.** A GPU receiver waits for a frame notification without a startup deadline. The supervisor owns process startup and heartbeat timeouts. Capture health and GPU errors are reported independently. On process loss, [persistent surfaces](../src/solin/ui/playback/PersistentSurface.qml) discard their textures. When the next process is ready, visible projection windows, scene previews and the editor create fresh endpoints. If the last receiver disconnected before process loss was reported, an operator retry asks visible surfaces to reconnect. The [scene presenter](../src/solin/features/scenes/presenter.py) rebuilds the composition from current demand, excluding retired room sessions. Loading and failure indicators stay on the operator side.
- **Graphics.** The [native adapters](../native/video_surface/platform/) use D3D11 shared textures on Windows, IOSurface and Metal on macOS, and DMA-BUF with EGL on Linux. The Qt render thread imports a texture using its own graphics device. GPU copies are permitted. No video pixels pass through Python, Qt signals or CPU staging between the OBS render target and Qt. Decoder internals and static artwork are separate. Unsupported devices show a retry action while playback continues. The [media protocol](../src/solin/core/media/protocol.py) carries the initial pause flag in the open request and reserves independent bindings for the operator preview, trim editor, scene editor, up to 31 audience targets and up to 12 auxiliary feeds. Each [surface](../src/solin/core/media/sidecar/surface.py) owns a scene view and publisher. Targets for the same input share a decoder and clock. The canvas renders at 60 fps to pace 24, 25 and 60 fps media evenly on common displays. Recording and online room video encode at 30 fps. Projected stills use the applied framing. Audience windows use black letterboxing and the [idle screen](#idle-screen) when there is no foreground visual. The player stays closed during idle and shows artwork during audio. A target failure is reported in Monitors. Other targets continue.

| Automatic order | Repeat off | Repeat on |
| --- | --- | --- |
| Off | Close after this track | Repeat this track |
| Next | Close after the last track | Wrap to the first |
| Random | Close after one cycle | Draw a fresh cycle, avoiding adjacent repeats when possible |

### Foreground audio activity

Register each consumer with [Playback.audio](../src/solin/features/playback/audio.py) using `monitor(owner, True)` and release it with `monitor(owner, False)` on retirement. The first registration enables measurement for timed foreground media. The last release stops it. Read `expected` and observe `expectedChanged` for effective playback audio, including transport, volume and mute. `source_silent` describes decoder silence independently of operator volume.

The [sidecar](../src/solin/core/media/sidecar/activity.py) keeps a live meter ready while [bounded local analysis](../src/solin/core/media/extraction/silence.py) looks for terminal silence. A conclusive result uses the presentation clock so pauses within a track do not count as its end. Remote sources and unavailable, inconclusive or timed-out analysis use the live meter with hysteresis and an advancing playback clock. `SOLIN_PLAYBACK_SILENCE_HOLD_MS` sets the live hold (default 700 ms). Zero disables measurement. Only state crosses the process boundary.

### Media artwork

The tree, queue, bar and audio preview share one [artwork service](../src/solin/core/media/assets/service.py) per profile activation. For a new view, expose `assets.url(path, media_type)` as a model role and bind it to [MediaThumbnail](../src/solin/ui/design/MediaThumbnail.qml) with the media type. Clear the source when recycling a delegate. Use the default media type icon for all compact thumbnails. Only the expanded audio stage supplies an illustrated fallback. Reserve `current=True` for the active track. Live video stays on the GPU preview path.

- **Demand.** A visible card subscribes by normalized path. Repeated occurrences share one job and keep independent playback keys. Unsubscribing the last consumer cancels the work. A session token rejects late results after profile changes.
- **Delivery.** Two workers handle file checks, cache access, [extraction](../src/solin/core/media/probe.py) and scaling. Web pictures use a separate queue with six workers, so a slow network does not delay local files or the reverse. Audio uses embedded artwork, video can also use a sampled frame and still images respect orientation. The [Qt adapter](../src/solin/core/media/assets/provider.py) delivers completed images through a queued signal. The synchronous image provider only returns an already prepared, implicitly shared image.
- **Storage.** A 64 MiB memory cache fronts a [disk cache](../src/solin/core/media/assets/cache.py) of up to 512 MiB of PNGs per profile. `CacheLocation/artwork/<profile hash>/index.sqlite3` records file keys, revisions, checksums and eviction order. The cache is disposable and excluded from profile migration. A size or modification time change invalidates the image on the next file check. If the original is missing, the tree dims the last available thumbnail or shows a type icon and disables Play.

## Responsiveness

Run `uv run --locked python -m benchmarks.media_assets path/to/video.mp4` with a prepared extractor to compare cold, disk and memory delivery. It measures submission through worker completion, excluding scene graph rendering and child process RSS.

Run `uv run --locked python -m benchmarks.library` to measure synchronous batch submission and GUI timer intervals during 164 small loopback transfers in a hidden Library with 1,200 synthetic languages. The timer measures event delivery, excluding rendering. Use a visible window to investigate frame pacing. Keep download progress notifications separate from catalog and language bindings.

Run `uv run --locked python -m benchmarks.bible_projection` for cold and warm text selection, pagination, theme changes and rendering at 1080p and 4K. The benchmark reports P50/P95 timings and sampled RSS for short and long synthetic passages. Use `uv run --locked python -m benchmarks.bible --projection` to include the Qt preview, simulated transport submission and a three-page playlist write. Neither benchmark measures physical display latency.

Run `uv run --locked python -m benchmarks.bible` to measure the [Bible picker](#bible-audio) with a synthetic index of 66 books, 50 chapters in the selected book and a warm 176-verse text fixture. It times the open dialog, book selection, a two-range preview and the saved playlist batch through the next frame. It also reports synchronous GUI work, catalog payloads, chapter reads and sampled RSS. It excludes network and EPUB parsing time. [Download tests](../tests/integration/test_chapter_downloads.py) count transfers against a local HTTP server.

Run `uv run --locked python -m benchmarks.videos` to measure the visible [video picker](#jw-videos) with 3,780 synthetic videos in 14 compressed replies. It reports P50/P95 for the first rows, the complete list, GUI timer gaps and search through the next presented frame, plus RSS after warmup. Replies arrive at once and artwork is synthetic, so this is a worst case for the GUI thread and excludes network time.

Run `uv run --locked python -m benchmarks.playback --cpus 4 --load 8 --duty 0.8` to measure video cadence and audio delivery while eight busy threads compete for the same four logical CPUs. It generates a clip with an FFmpeg build that includes libx264, or takes one with `--video`. The report covers uneven and skipped frames, the longest frame, audio lateness, silence at the monitor, CPU and RSS. `--fps`, `--canvas-fps` and `--normal-priority` isolate each cause. CPU affinity approximates a small processor, but not its GPU, driver or thermal limits. A duty of 1 leaves no time for idle-priority driver threads, which can hold the Windows loader lock and delay opening or closing any decoder.

Run `uv run --locked python -m benchmarks.receive` to send one 256 MiB video and a batch of small pictures over loopback into the visible [receive page](#receiving-files), with the sender in another process. It reports throughput, the worst GUI timer gap and memory growth per run. Loopback is faster than any Wi-Fi, so this measures the application rather than the network.

Run `uv run --locked python -m benchmarks.media_tree` to compare moving one item and an expanded section with 1,000 and 10,000 synthetic media rows. It reports RSS and P50/P95 after warmup for drag start, gap movement, worker preparation and Qt publication. The harness times these stages synchronously in isolation. Use a real window and the QML Profiler for frame timing. The benchmark excludes SQLite, rendering and file probes.

Follow [Qt Quick performance guidance](https://doc.qt.io/qt-6/qtquick-performance.html). Keep visual objects and item model notifications on the GUI thread. Use completion signals and bounded work. Keep file reads, decoding and expensive transformations outside input handlers. Avoid polling, nested event loops and `processEvents()` in application UI code.

| Area | Boundaries to measure |
| --- | --- |
| Import | Separate file scanning, model insertion and the next rendered frame. Compare one large file, many small files, artwork, duplicates and invalid files. Separate queue construction from Qt model publication. |
| Shutdown | Worker cancellation interrupts file probes. A supervised shutdown deadline bounds the wait for a stuck child. Verify cancellation with slow files and measure exit latency. |
| Views | Asynchronous QML loading still runs JavaScript on the GUI thread. Compare first load, repeated visits, search and resident memory as cached sections and editors accumulate. |
| Audio | For live playback compare buffer timestamps through repeated preview changes. A playing state alone cannot establish continuity. |

Run `uv run --locked python -m benchmarks.profiles` to measure hidden-window startup with an existing profile and repeated switches through Meetings initialization. The benchmark checks for a single session and a single running storage worker after deferred deletions and reports warmup, P50, P95 and RSS. It excludes database seeding, process startup and frame presentation.

Use `uv run --locked python -m benchmarks.profiles --storage --runs 100` to isolate validated reads and committed volume changes with zero and 100 event rules. Both modes use temporary databases. Compare runs on the same filesystem, Python, SQLite and Qt builds.

Use the [room scene benchmark](../benchmarks/room_scenes.md) to compare participant capture lifetime, first-frame latency and memory across media switches with one or four private inputs.

Run `uv run --locked python -m benchmarks.publish` for synthetic queue submission and publication measurements. On a real graphics device run `uv run --locked python -m benchmarks.video_surface VIDEO --runs 20` with a local video. It measures launch through first texture import, repeated paused attachment P50/P95 and GUI RSS. This excludes display scanout and does not verify pixel content. Check a known moving pattern, seek, resize, collapse, switch tracks and exit during playback. Validate each OS on real graphics hardware before release.

## Translation

Write complete English messages in QML with `qsTr()`. In Python, use literal `QCoreApplication.translate` calls in a stable context. The [extractor](../tools/qt.py) scans the UI and selected feature directories. [Main.qml](../src/solin/ui/Main.qml) sets `Qt.uiLanguage` for every supported language, including English. The engine reloads the matching QM file. Missing messages fall back to their English source. [Languages](../src/solin/languages.py) first loads Qt's own catalogs for the same language, which cover key names and other texts from Qt. Qt has no catalogs for Indonesian, Swahili or Tagalog and leaves gaps in others, so [qt_messages](../tools/qt_messages.py) lists the texts of its controls that Solin translates itself. Use the selected locale for dates, numbers and times. Format clock readings with seconds through [clock_text](../src/solin/core/clock_text.py), because some locales separate them with a period. Qt has no equivalent of the CLDR [interval formats](https://www.unicode.org/reports/tr35/tr35-dates.html#intervalFormats), so date ranges are whole translatable patterns in [MeetingDates](../src/solin/ui/meetings/MeetingDates.qml). Take their order and separators from CLDR. The [web apps](../src/solin/resources/remote_control/shared/scripts/i18n.js) only distinguish `one` and `other`, so the `other` text must suit every remaining number.

Reuse existing translations in context. The [JW glossary](translations/jw_glossary.json) maps English terms to localized wording for translators. Use Qt language codes for its locales, such as `fil` for Tagalog. For additional guidance, consult the [official terminology guide](https://www.jw.org/en/global-communications/terminology-guide/) in the target language, such as [Brazilian Portuguese](https://www.jw.org/pt/informacoes-autoridades-jornalistas/guia-de-terminologia/). See the [translation skill](../.agents/skills/solin-translation/SKILL.md) for review steps.

- Each [catalog](../src/solin/ui/i18n) covers the whole UI, except [English](../src/solin/ui/i18n/qml_en.ts), which contains only grammatical number forms extracted with `lupdate -pluralonly`. Review translated messages in the context of the feature.
- For [plural messages](https://doc.qt.io/qt-6/i18n-source-translation.html#handle-plural-forms), pass a count as in `qsTr("Added %n tracks", "", added)`. Use `%1` and `.arg()` for other values. Check 0, 1 and 2 while switching languages on an open page. Qt groups zero with one in Brazilian Portuguese and with two in English. Polish, Russian and Ukrainian have three forms.
- After changing a message or the window type API, run `uv run --locked python tools/qt.py --update`. Translate new entries in the TS files and run it again. Commit the TS sources. Git ignores the QM binaries. The [wheel hook](../tools/resources.py) compiles them on `uv run`, like the app icons. See [development setup](../CONTRIBUTING.md#run). Development builds omit unfinished drafts. Wheels, packaged releases and the normal [Qt check](../tools/qt.py) reject unfinished or invalid messages. The Qt check also rejects stale TS files. Keep the same arguments in every plural form. Their order may change.
- Add a locale to the [interface catalog](../src/solin/core/languages.py) with its native label, search aliases, Qt catalog basename, JW path, WOL edition and default media code. Keep the preferred regional variant first. Resolution tries the exact locale, then its first shipped variant, then English. The picker, profile validation and Qt tooling use the same entries. Regenerate the translations and check both directions, including browser actions and the native toolbar. Use the code reported by `QLocale.name()`, since Qt replaces some aliases, and name the catalog after its language. The independent JW media override takes precedence. No schema change is needed.
