# Remote-control web applications

This directory contains the device setup guide and Progressive Web App (PWA) shells served by
Solin's remote-control host over local HTTPS or through the Hub.

- `shared/` — common Service Worker template, CSS design tokens/base rules, and zero-storage
  ES modules (`dom.js`, `i18n.js`, `api.js`, `pwa.js`).
- `setup/` — shared device trust guide template, stylesheet, and localization catalog.
- `media/` — **Solin Media** (`/remote/<code>/media/`), for browsing meeting/playlist media,
  controlling projection playback, routing scenes, and recording Program.
- `timer/` — **Solin Timer** (`/remote/<code>/timer/`), a fullscreen-first meeting clock/timer
  display with authenticated part and schedule control.

Neither app depends on external CDNs, bundlers, or browser storage (`localStorage`,
`sessionStorage`, or `indexedDB`). All domain state remains authoritative in the desktop Qt
process.

## Static hosting and Service Worker contract

Each module mounts at `<app-prefix> = /remote/<code>/<scope>` on the selected HTTPS origin.
Local mode uses the chosen IPv4 address. Internet mode uses the profile's registered subdomain. Here `<code>` is the active profile's persisted four-character ASCII code,
such as `K7M4`, and `<scope>` is `media` or `timer`. Inactive profile paths and legacy unscoped
app and setup paths return `404`.

- `GET <app-prefix>` redirects (`302`) to `<app-prefix>/`, preserving query parameters.
- The browser loads `GET <app-prefix>/` and `<app-prefix>/index.html` directly. These
  responses use `Cache-Control: no-store`, and the browser handles navigation and TLS errors.
- `GET <app-prefix>/manifest.webmanifest` serves the profile-specific manifest at a stable URL
  with `Cache-Control: no-store`. Its `id`, `scope`, and `start_url` all use `<app-prefix>/`.
  Internet connections use globe-badged install and shortcut icons. Local connections and
  in-app logos use the original artwork.
- `GET <app-prefix>/service-worker.js` is served with `Service-Worker-Allowed: <app-prefix>/`
  and `Cache-Control: no-cache, no-store, must-revalidate`. Both scopes use the same template.
- `RemoteControlWebAssets` computes a SHA-256 shell revision from the installation ID, app
  prefix, shell templates, and versioned module and shared assets (`app/…` and `shared/…`).
  Rendered shells link to those assets under `<app-prefix>/_assets/<revision>/…`
  (`public, max-age=31536000, immutable`).
- Each Service Worker handles only allowlisted versioned static assets. On activation it
  removes older cache revisions for its full app path. API requests, WebSockets, and
  navigation go directly to the host. The setup guide and certificate download are outside
  both app scopes.

### Security headers and CSP

Every response enforces:

- HTTPS only (TLS 1.2+), exact `Host` matching, and exact same-origin `Origin` validation on
  mutations and WebSocket upgrades;
- `Content-Security-Policy`: `default-src 'self'; base-uri 'none'; form-action 'self';
  frame-ancestors 'none'; object-src 'none'; script-src 'self'; style-src 'self';
  img-src 'self' data:; font-src 'self'; connect-src 'self'; manifest-src 'self';
  worker-src 'self'` (no inline scripts, no inline `style` attributes, no `element.style.*`
  mutations, and no HTML string injection);
- `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin`, and a
  restrictive `Permissions-Policy`;
- `Cache-Control: no-store` on HTML, certificate downloads, and JSON API responses.

## Local certificate trust and onboarding

Only the local listener serves the following routes. Internet links use the Hub's certificate and omit the setup link.

`GET /remote/<code>/setup/` is a public, server-rendered HTML guide with
`Cache-Control: no-store`. It shows localized device trust instructions, the verification code,
the SHA-256 fingerprint, and the installation-wide certificate download. Each request renders
links to the active profile's running apps or a status message when no remote controls are active.

`GET /remote/trust-certificate.cer` returns the public DER certificate for Solin's
installation-local Root CA (`application/pkix-cert`, `Cache-Control: no-store`). A 10-year Root
CA (`pathLenConstraint=1`) signs a 3-year private-network intermediate CA (`pathLenConstraint=0`,
critical RFC 1918 `nameConstraints`), which signs the 90-day server leaf for the selected IPv4
address. Leaf renewals hot-reload the live `SSLContext` without restarting the listener or
revoking sessions.

After trusting the certificate, open the desired app from the guide to install it as a PWA.
Use the browser's install menu or the app's install action when available. Media offers that
action on its sign-in screen, and Timer offers it on the public fullscreen stage.

## Scoped authentication and session isolation

Media and Timer never share credentials, rate limiters, sessions, cookies, or CSRF secrets:

| Property | Media (`RemoteScope.MEDIA`) | Timer (`RemoteScope.TIMER`) |
| --- | --- | --- |
| Prefix | `/remote/<code>/media` | `/remote/<code>/timer` |
| Cookie | `__Host-solin_remote_media_<code>` | `__Host-solin_remote_timer_<code>` |

- `POST <app-prefix>/api/auth/login` validates the username and password against that
  scope's credential store, sets `Secure; HttpOnly; SameSite=Strict; Path=/`, and returns the
  authenticated bootstrap payload including `csrfToken`.
- By default the session expires after two hours idle or twelve hours total. The optional boolean
  `staySignedIn` requests a 30-day cookie with a fixed deadline. Solin stores token digests in
  `remote-sessions.sqlite3`, scoped to the installation, profile, app, origin and credential
  verifier. Rotating the public link invalidates the retired origin without signing out LAN devices.
- `csrfToken` is kept strictly in JavaScript memory and sent as `X-CSRF-Token` on `POST`
  mutations (`/logout` and `/commands`).
- `POST <app-prefix>/api/logout` revokes the server session, closes its authenticated
  WebSockets with `4401`, and expires that scope's cookie.
- Desktop revocation accepts `<scope>:<managementId>` to revoke a single device or revokes all
  sessions in one or all scopes.

---

## Media contract (`/remote/<code>/media/api`)

`GET /remote/<code>/media/api/localization` is public and returns only `locale` and `messages` for
the sign-in screen. The following runtime routes require an authenticated `RemoteScope.MEDIA`
session.

- `GET /remote/<code>/media/api/bootstrap` — returns `serverInstanceId`, `eventSequence`, `csrfToken`,
  `principal`, `currentMeetingWeekStart`, `profile` (`id`, `name`, `theme`, `locale`,
  `messages`), `catalogRevision`, `playbackRevision`, and `playback`.
- `GET /remote/<code>/media/api/catalog` — returns sanitized `collections` (`playlist`,
  `linked_folder`, `meeting`) and `nodes` (`section`, `subsection`, `marker`, `media`) without
  exposing local paths or upstream URLs.
- `GET /remote/<code>/media/api/playback` — returns `playbackRevision`, `playbackSessionId`, `state`,
  `origin`, `title`, `mediaKind`, `queue`, `positionMs`, `durationMs`, `volume`,
  `capabilities`, and `error`.
- `GET /remote/<code>/media/api/thumbnails/{source}/{collectionId}/{nodeId}` and
  `GET /remote/<code>/media/api/collection-thumbnails/{source}/{collectionId}` — re-resolve opaque
  public catalog IDs to bounded JPEG artwork (`Cache-Control: private, max-age=300`).
- `POST /remote/<code>/media/api/commands` — idempotent UUID `commandId` envelope supporting `play`
  (fenced by `catalogRevision`), `pause`, `resume`, `seek`, `set_volume`, `previous`, `next`
  (fenced by `playbackSessionId`), and unconditional `stop`. Stop cancels pending selection
  and closes the desktop player, releasing its queue. It succeeds when already idle.
  Error codes include `catalog_stale`,
  `playback_stale`, `blocked`, `not_found`, `unavailable`, `failed`, `invalid`,
  `command_id_conflict`, `command_in_progress`.
- `GET /remote/<code>/media/api/ws` — unidirectional server-to-client WebSocket emitting atomic
  `session.snapshot` baseline followed by `catalog.snapshot`, `playback.snapshot`,
  `profile.snapshot`, `session.revoked`, and 20 s `heartbeat` frames.

### Scenes

With Scenes enabled, Media includes a `scenes` snapshot in bootstrap and `session.snapshot`
and publishes later changes as `scenes.snapshot`. The snapshot carries the active scene
`contextId` and `revision`, scene IDs and names, desired and applied scene per output,
virtual camera health, recording status and elapsed time at publication, and
server-authoritative capabilities. The browser advances the timer with its monotonic clock.

`POST /remote/<code>/media/api/scenes/commands` uses Media session authentication, same origin,
CSRF, and the idempotent UUID `commandId` envelope. Every command carries the observed
`contextId` and `revision`. A stale command returns `scenes_stale`.

- `select_scene` takes `sceneId` and `output` (`projection` or `virtual_camera`).
- `set_virtual_camera` takes `enabled` and requires `confirmStop: true` to turn the
  output off during a recording.
- `start_recording` and `stop_recording` use the desktop recording configuration.

With previews enabled, `GET /remote/<code>/media/api/scenes/previews` upgrades to a separate
authenticated, same-origin WebSocket. Each client subscribes with
`{type: "subscribe", contextId, subscriptionId, sceneIds, cardWidth}` and acknowledges a batch with
`{type: "ack", sequence}`. A batch consists of a four-byte big-endian header length,
a UTF-8 JSON header (`contextId`, `subscriptionId`, `sequence`, and
`frames: [{sceneId, length}]`), and concatenated images in header order. A length of zero
clears that scene's preview. Cards keep their latest image between samples. The stream
retains one unacknowledged batch per client and coalesces newer frames per scene.
An unacknowledged batch closes the preview connection after five seconds. Preview
connections have their own limits of four clients per host and three per session.

Clients subscribe to all visible scene cards, up to the scene collection's limit.
The host combines requests for the same scene and rotates through the resulting set
with up to sixteen scenes per sample. Images are at most 256×144 and 16 KiB each.
LAN uses JPEG at up to two samples per second. Internet batches include `mimeType: "image/webp"`.
The server uses the card width in CSS pixels to select 144×81 every 15 seconds (up to 120 px)
or 256×144 every 40 seconds (larger cards). The client cannot request a sampling rate.
Capture stops without preview demand. Commands and state updates do not wait for a sample.

---

## Timer contract (`/remote/<code>/timer/api`)

### Public fullscreen stage (no login required)

Opening `/remote/<code>/timer/` enters the fullscreen timer stage immediately and acquires a browser
Screen Wake Lock (`navigator.wakeLock`) while visible:

- `GET /remote/<code>/timer/api/public` — unauthenticated bootstrap returning `authenticated`,
  `controlAvailable`, `serverInstanceId`, `eventSequence`, `profile` (`id`, `name`,
  `displayName`, `theme`, `locale`, `messages`), `liveRevision`, and `live`. It never
  includes the meeting schedule or `scheduleRevision`.
- `GET /remote/<code>/timer/api/ws/public` — unauthenticated, origin-checked, IP-bounded WebSocket
  emitting `public.snapshot`, `timer.live`, `profile.snapshot`, and `heartbeat`.

### Zero-tick-flooding live synchronization

`live` (`TimerLiveWireSnapshot`) carries `liveRevision`, `serverEpochMs`, `utcOffsetMinutes`,
`active`, `state` (`idle` | `running` | `stopped`), `direction` (`down` | `up`), `activePartId`,
`activePartTitle`, `activeSection`, `plannedSeconds`, `elapsedSeconds`,
and `clockConfig` (`mode`, `analogStyle`, `hourFormat24h`, `showAmpm`, `showSeconds`,
`direction`, `partTimerDisplay`, `textScalePct`, `freezeSeconds`).

The desktop emits `timer.live` only on discrete transitions (start, stop, reset, freeze revert,
`±1 s` nudge, or clock configuration changes)—never on 250 ms UI ticks. Clients extrapolate
elapsed and wall-clock time locally from a monotonic clock anchor and render Digital, Analog
(*Signature* and *Classic*), Analog + Digital, *Clock + Timer* split, and duration-sector washes
from the clock settings and live timing snapshot.

### Authenticated controller workspace

Tapping the fullscreen stage reveals an auto-hiding HUD with **Sign in** (when
`controlAvailable` is `true`), opening a modal login dialog over the live timer, or **Control
parts** when already authenticated:

- `GET /remote/<code>/timer/api/bootstrap` — authenticated baseline returning `csrfToken`, `principal`,
  `profile`, `liveRevision`, `scheduleRevision`, `live`, and `schedule`.
- `GET /remote/<code>/timer/api/schedule` — authenticated `TimerScheduleWireSnapshot` containing
  `scheduleRevision`, `weekMonday`, `weekLabel`, `isCurrentWeek`, `meetingType`, section-styled
  `parts` (including per-part `durationEditable` and `sectionIconKey`), and server-authoritative `capabilities`
  (`controlParts`, `adjustPlannedMinutes`, `setPlannedSeconds`, `setSectionCount`,
  `switchMeetingType`, `navigateWeeks`, `manageCustomSchedules`, `managePacing`, `exportPdf`).
  With `manageCustomSchedules` enabled, `customSchedule` describes the active custom schedule,
  including its ID, title, revision, and ordered root parts and sections. Sections carry their
  persisted `icon` and `color` choices, including when empty.
- `GET /remote/<code>/timer/api/schedule.pdf?scheduleRevision={revision}` — authenticated download of
  the desktop timer report, available for a non-empty schedule with `exportPdf`. Returns an
  `application/pdf` attachment with `Cache-Control: no-store`, or `409` for a stale revision.
- `GET /remote/<code>/timer/api/custom-schedules` — authenticated, on-demand custom schedule catalog;
  unavailable when the capability or adapter is disabled. The Qt adapter obtains each snapshot on
  the main thread. Part progress contains `state`, accumulated `elapsedSeconds`,
  `startedAtEpoch`, and `firstStartedEpoch`. Catalog details are not sent to public viewers.
- `GET /remote/<code>/timer/api/ws` — authenticated WebSocket emitting `session.snapshot` (`live` +
  `schedule` + `profile`), `timer.live`, `timer.schedule`, `profile.snapshot`,
  `session.revoked`, and `heartbeat`.
- `POST /remote/<code>/timer/api/commands` — requires `__Host-solin_remote_timer_<code>`, same `Origin`, and
  `X-CSRF-Token`. Rejects unknown fields and enforces idempotency (`commandId`) plus optimistic
  concurrency (`scheduleRevision` on schedule-bound mutations):
  - `start_part` (`scheduleRevision`, `partId`)
  - `stop_part` (optional `partId`)
  - `reset_part` (`scheduleRevision`, `partId`)
  - `adjust_part` (`scheduleRevision`, `partId`, `deltaSeconds` in `{-60, -1, 1, 60}`)
  - `set_part_seconds` (`scheduleRevision`, `partId`, `plannedSeconds` `1..86399`; meeting
    operations enforce their own minimum)
  - `set_section_count` (`scheduleRevision`, `section` in `{"ministry", "living"}`, `count` `1..8`)
  - `set_meeting_type` (`meetingType` in `{"midweek", "weekend"}`)
  - `set_pacing_mode` (`scheduleRevision`, `mode` in `{"off", "monitor", "automatic"}`)
  - `navigate_week` (`target` in `{"previous", "next", "current"}`)
  - `create_custom_schedule` (`scheduleRevision`, `title`, optional `firstPart` object containing
    `title` and `plannedSeconds`, created atomically with the schedule)
  - `duplicate_custom_schedule` (`scheduleRevision`, `scheduleId`, `customRevision`, `title`)
  - `delete_custom_schedule`, `select_custom_schedule` (`scheduleRevision`, `scheduleId`, `customRevision`)
  - `select_meeting_schedule`, `reset_all` (`scheduleRevision`)
  - `rename_part` (`scheduleRevision`, `partId`, nullable `title`)
  - `edit_part` (`scheduleRevision`, `partId`, optional `title` and `plannedSeconds`):
    saves both supplied fields atomically. Omitted fields are unchanged; `title: null`
    restores a meeting part’s canonical title. At least one field is required. Title edits
    require the same capabilities as `rename_part`; duration edits require those of
    `set_part_seconds` and obey its state and range restrictions. Custom parts have no
    canonical title and reject `title: null`. Meeting part snapshots include optional
    `titleOverridden` and localized `canonicalTitle` metadata.
  - `edit_custom_schedule` (`scheduleRevision`, `scheduleId`, `customRevision`, `action`, `values`)
  - `replace_custom_schedule_entries` (`scheduleRevision`, `scheduleId`, `customRevision`,
    `entries`) atomically replaces the ordered structure. Entries are root parts
    (`type`, optional `id`, `title`, `plannedSeconds`) or sections (`type`, optional `id`,
    `title`, optional `icon` and `color`, `parts`). New entries can omit their ID. Existing IDs
    preserve their progress. Requires `manageCustomSchedules`.
  - `replace_custom_timing_settings` (`scheduleRevision`, `scheduleId`, `customRevision`,
    nullable `startTime` and `endTime`, optional `untrackedSeconds`, `weights`, `beforeParts`,
    and `closingSeconds`) atomically replaces the supplied timing settings. Omitted optional
    fields preserve their values, while a null estimate clears it. `weights` and `beforeParts`
    map part IDs to values. Requires both `manageCustomSchedules` and `managePacing`.

  `set_pacing_mode` requires `managePacing` (see below). The custom-schedule commands
  (`create_custom_schedule`, `duplicate_custom_schedule`, `delete_custom_schedule`,
  `select_custom_schedule`, `select_meeting_schedule`, `reset_all`, `rename_part`, and
  `edit_custom_schedule`) require `manageCustomSchedules`. Successful create and duplicate
  results include `createdScheduleId`, including on replay. Edit `values` use the snake-case
  operation arguments. Actions are `add_part` (`title`, `planned_seconds`, optional `section_id`,
  `before_id`); `add_section` (`title`, optional `before_id`); `rename_part` (`part_id`, `title`);
  `rename_section` (`section_id`, `title`); `set_section_icon` (`section_id`, `icon` in
  `{"default", "none", "treasures", "ministry", "living", "public_talk", "watchtower",
  "book", "people", "microphone", "music", "video", "calendar", "clock", "marker",
  "check"}`); `set_section_color` (`section_id`, nullable `color` in `#rrggbb` or
  `"default"`); `rename_schedule` (`title`); `move_part` (`part_id`,
  optional `section_id`, `before_id`); `move_section` (`section_id`, optional `before_id`);
  `delete_part` (`part_id`); `delete_section` (`section_id`); and `set_part_seconds` (`part_id`,
  `planned_seconds`). Null or omitted optional positions append at the root or section. Each edit
  is one operation; clients refresh the catalog on demand. The adapter revalidates the custom
  revision on the Qt thread. While a custom schedule is active with this capability disabled,
  timer mutations against it are blocked, while public live viewing remains available.
  Changing the active week, meeting type, or schedule requires stopping the running part first.

  Authenticated schedule snapshots carry the profile's `pacingMode` and an availability code
  in `pacingAvailability`. `missing_window` indicates that start and end are missing.
  `awaiting_reset` indicates a configured window that applies after resetting the current run.
  `no_projection` covers empty or historical schedules without enough timing data.
  When availability is `ready`, `pacing` supplies the projection and parts carry
  `effectiveSeconds` and their resolved `adjustmentWeight`. Clients show pacing when the mode
  is `monitor` or `automatic` in the authenticated controller workspace. The
  `managePacing` capability controls changes to the settings.
  The clock can derive the projected finish from
  `max(now, projection_anchor_epoch) + projection_tail_seconds`. When `complete` is true,
  use the anchor as the frozen projection. Times use Unix seconds. The payload also gives the
  tolerance and remaining adjustment capacity in each direction. Public viewers receive the
  active clock and countdown.

  `managePacing` governs editing. It enables `set_pacing_mode`,
  which changes the profile preference. A running part keeps its current target.
  With `manageCustomSchedules` also enabled,
  custom edits include `set_pacing_window` (nullable `start_time` and `end_time` in `HH:MM`, optional
  `untracked_seconds`) and `set_adjustment_weight` (`part_id`, `adjustment_weight` in `0..100`). A zero
  weight removes the explicit selection. If no parts are selected, all parts of at least 60 seconds
  receive equal weight. Custom catalog entries carry the configured weights and, when a window exists,
  provide it in `pacingConfig`. `set_pacing_transition` requires `before_part_id` (a stable part ID or null
  for closing) and `estimated_seconds` (a nonnegative integer or null to remove the estimate).
  When estimates exist, `pacingConfig.transitions` contains `before_parts` (a mapping from part
  IDs to seconds) and nullable `closing_seconds`. Setting both endpoints to null clears the window.

  Error codes: `schedule_stale`, `blocked`, `not_found`, `unavailable`, `failed`, `invalid`,
  `command_id_conflict`, `command_in_progress`, `duration_budget`. A `duration_budget` error
  includes `availableSeconds` and `requestedSeconds`. On `schedule_stale`, the client fetches the
  current state from `/remote/<code>/timer/api/schedule`. On `401` or `session.revoked`, the client
  drops smoothly back to the live public fullscreen stage without blanking the timer.
