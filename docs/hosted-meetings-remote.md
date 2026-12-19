# Hosted meetings: remote control page (`/r`)

Specification agreed on 2026-12-18. It adds a remote-control page to meetings that Solin hosts itself, next to the stage page (`/s`) and the moderator page (`/m`) described in [hosted-meetings-access.md](hosted-meetings-access.md).

**Status:** agreed, not implemented.

## Why

The remote control that Solin has today ([remote-control.md](remote-control.md)) works only on the hall's network:
- the phone must be on the same network as the Solin computer;
- each device has to trust Solin's own certificate first;
- it has a separate username and password.

`/r` goes through the hub instead. It uses the hub's real HTTPS certificate, works from any network, and needs nothing installed on the phone. Access works like `/m`: the operator approves each device.

`/r` is **not** the existing remote web app sent through the tunnel. It is a new page and connection, built the way `/m` is built. Behind it, it uses the same Solin code as the existing remote, so a command from `/r` does exactly what the same command does from the LAN remote.

The LAN remote stays as it is.

## Pages

| Address | Page | Who |
|---|---|---|
| `meet.solin.run/<code>` | Attendee | Everyone with the link and password |
| `meet.solin.run/<code>/s` | Stage | The device on the platform, read-only |
| `meet.solin.run/<code>/m` | Moderator | Remote moderators, approved by the operator |
| `meet.solin.run/<code>/r` | **Remote control** | **Remote operators, approved by the operator** |

## When it works

- **Only while the meeting is open.** `/r` is served by the meeting, like `/s` and `/m`, so it is reachable inside the meeting's window (start − 30 min … start + 2 h + 30 min), or once the operator has used **Open now**.
- **Outside that time** the hub answers for the code, as it does for every other page. When the meeting ends, the page says the remote is only available during meeting times, not just "disconnected".
- **Hub limits** are unchanged. `/r` uses the meeting's tunnel, so it adds no tunnel time.
- **Without a hub,** the meeting is served on the hall's network, and `/r` is too, at the hall's LAN address.

## Access

`/r` uses the device approval of `/s` and `/m`, with a new role, **remote**.

**Joining:**
1. **Name and the meeting password.**
2. **The operator's approval.** The console shows the request apart from the lobby: "**Wants remote control**: Name".
3. **On approval, the browser creates a device key,** the same kind as a moderator's: a non-extractable WebCrypto key pair (ECDSA P-256) in IndexedDB. The hall stores only the public key. On every later visit, the page signs a fresh challenge.
4. **Later visits** skip the password and the approval.

**Rules:**
- **The approval is the real gate.** The password is shared with every attendee, so it only gets the request in front of the operator.
- **Badge:** the device appears in Solin's console with a **Remote control** badge, with its name and when it was last seen.
- **Removal:** the operator can remove the device at any time. Removal closes its connection at once, and its next command is refused. To use `/r` again, the device asks again and the operator approves it again.
- **Expiry:** like moderators, after about six months.
- **New link** removes remote devices too, together with stage and moderator devices. Its confirmation text mentions remote control.
- **Changing only the password** keeps approved remote devices, as it does for the others.
- **Several roles on one device:** the browser keeps a separate device identity and key for each role. A phone that is both moderator and remote control has two entries, each approved once, each with its own badge.
- **Without a secure context** (plain HTTP on the hall's network, no hub), WebCrypto is unavailable. The device falls back to a random secret kept in the browser, as `/m` does.

## A new link for each meeting

- In "a new link for each meeting" mode, the `/r` address changes with every meeting.
- **The console shows the current meeting's `/r` link and its QR code.** The person running the remote scans it before the meeting.
- The device stays approved, because approvals belong to the congregation and the key belongs to the browser. So on the new link, the remote opens directly, without a name, password or approval.
- **An old `/r` link does not redirect to the new one.** Anyone who had an old link could otherwise reach the new meeting's code, which defeats a new link per meeting. The old address shows "no longer valid", like the attendee page.
- In "same link for every meeting" mode, the address never changes.

## What the page does

The page has three tabs: **Media**, **Scenes** and **Timer**. Every action is checked again in Solin, against the device's role and Solin's current state. A button that Solin cannot carry out right now is disabled.

### Media

- **Lists:** the current meeting's media, by section, in the meeting's colours; and the playlists.
- **Commands:** **play** an item, **pause**, **resume** and **stop**, as round icon buttons (each with its name for screen readers and on hover).
- **Shows:** what is playing, and whether it is playing or paused, in a bar at the bottom of every tab.
- **Not included for now:** seek, volume, previous and next.
- **Back end:** the catalog and the playback state come from `RemoteMediaAdapter`. Commands go through `ProjectionCommandSession`, which rejects commands that are stale or duplicated, as it does for the LAN remote.
- **Thumbnails:** each video and image has a small thumbnail beside its title, for reference only (documents and audio have none).
  - They are the LAN remote's thumbnails (`RemoteMediaAdapter.load_thumbnail`), shrunk to 128×72 JPEGs, about 3 KB each.
  - The page asks only for the ones it lacks, up to 12 at a time, with `{type: "thumbnails", items: [{collectionId, nodeId, thumbnailId}]}`; the meeting answers `{type: "thumbnails", thumbnails: {thumbnailId: url}}`, for items on the page only.
  - The page keeps them in `localStorage` by thumbnail id, which changes when the media does, so each crosses the hub about once. It drops the ones no longer listed.
  - They have their own rate limit, so they never hold commands back; when asked too often the meeting answers `busy` and the page tries again 5 seconds later.

### Scenes

- **Lists** the scenes, each a card with its picture and name; the virtual camera's scene is outlined.
- **Only while the virtual camera is on:** with it off, the scenes (and their pictures) are hidden and a short note says to turn it on.
- **Layout:** the scenes come first; recording and the virtual camera sit at the bottom of the screen (above the playing bar when it shows), the camera's state as a badge (green when on).
- **Commands:**
  - **select the virtual camera's scene** by tapping its card, as in Solin's scenes strip (with the projection controls hidden): the chosen card is outlined. The projection's scene is left to Solin; a projection choice from `/r` is refused;
  - **turn the virtual camera on or off**.
- **Pictures:** each scene has a still picture. There is no live feed.
  - The page gets the pictures when it opens, then refreshes them every minute, only while the page is visible.
  - They are small JPEGs, of the same size and quality as the LAN remote's previews.
  - They come over the device's WebSocket as `data:image/jpeg` URLs, so there is no extra route or token. The page sends `{type: "pictures"}`; the meeting answers `{type: "pictures", pictures: {sceneId: url}}`.
  - The meeting takes them at most once a minute for each device, and shares one set among devices that ask close together. A device that asks too soon (a reload) gets the last set, marked `early`.
- **Back end:** the scene state and commands come from `SceneRemoteOperations`. The pictures come from Solin's existing scene previews (`RemoteScenePreviewHub.capture`): the scenes are rendered only until each has one picture.

### Recording

On the Scenes tab:
- **Commands:** **start** and **stop** recording Program.
- **Shows:** a recording indicator and the elapsed time.
- **Errors:** when recording isn't available or fails, the page says so. The state comes from the same snapshot as the LAN remote.

### Timer

- **Shows:**
  - the current meeting's parts, in order, with the active part highlighted;
  - the active part's countdown or count-up.
- **The page counts the clock itself.** Solin sends the time the part started and its length, not an update every second, which keeps traffic through the hub low.
- **Commands:**
  - **start** a part: the next part not yet done is selected, and the operator can pick another;
  - **stop** the running part;
  - **reset** a part.
- **Not included:** adding or removing time, changing the meeting or week, and editing schedules or pacing.
- **Back end:** the Timer remote's adapter, with its start-part, stop-part and reset-part commands.

## Connection

The page talks to the meeting over the staff WebSocket (`/<code>/api/staff`), like `/s` and `/m`. No cookies are used.

1. **Hello:** `{type: "hello", role: "remote", device, secret}`.
2. **Then** the usual sequence: login, then pending, then challenge and proof, then ready.
3. **When ready,** the meeting sends the device a view:
   - **media:** the catalog for this meeting, plus the playlists, and the playback state;
   - **scenes:** the scenes, the outputs and recording;
   - **timer:** the parts and the live state.

   The view is sent again whenever one of those changes, and not at all when nothing did: changes are gathered for 150 ms, and a view the device already has is not sent again. Fields that change every second (playback position, recording elapsed time) are left out. The view carries `now`, the meeting computer's clock in epoch ms, and the page runs the Timer and recording clocks from it.
4. **Commands:** `{type: "remote", id, family, payload}`, where `family` is `media`, `scenes` or `timer`, and `payload` is the same command object the LAN remote sends (with its `commandId`, so a repeated command runs once).
   - The meeting checks that the device has the remote role.
   - It turns the message into the existing command objects (`PlayCommand`, `PauseCommand`, `ResumeCommand`, `StopCommand`; `SelectSceneCommand`, `SetVirtualCameraCommand`, start and stop recording; `StartPartCommand`, `StopPartCommand`, `ResetPartCommand`), with the revisions the view gave.
   - It answers `{type: "result", id, ok, error: {code, message}}`. The page shows refusals in plain words, such as "Solin changed in the meantime. Check and try again." A device removed while its command ran gets no answer.
5. **Limits:**
   - commands per device: a burst of 8, then about 2 a second (8 per 4 seconds);
   - picture requests: one batch per minute per device;
   - the meeting's existing limits on failed passwords per client address.

**Threads:** the meeting runs on its own asyncio thread, and the media, scene and Timer adapters live on Qt's thread. The meeting service links them:
- views come from the adapters' thread-safe snapshots;
- commands are handed to the adapters on Qt's thread, and their results are sent back.

## Solin console

- **Requests:** "Wants remote control: Name", with Approve and Refuse buttons, next to the moderator and stage requests.
- **Device list:** approved remote devices, each with a **Remote control** badge, the time it was last seen, whether it is connected now, and **Remove**.
- **Link:** the current meeting's `/r` link, with **Copy** and **Show QR code**.
- **Note:** a device that reconnects from a different network than last time gets the same informational note as moderators.

## Hub

No change is needed:
- `/<code>/r` already matches the hub's meeting route, and goes through the meeting's tunnel to the hall;
- the meeting password is checked for `/r` exactly where it is checked for `/s` and `/m` today;
- approved devices prove themselves to the hall directly.

## Security notes

- **The hub sees the traffic.** TLS ends at the hub, so the hub could read the remote's commands and pictures, as it can for the rest of the meeting.
- **One origin for every hall.** Every congregation's pages are on `meet.solin.run`. Device keys in IndexedDB can be used by any page on that origin, as is already true for `/m`. A page served by another hall's Solin could, in principle, use the key that hall A gave a device.
  - Today, a device key is only meaningful to the hall that approved it. Another hall would need the device id and a live challenge from hall A.
  - The full fix is a separate origin per hall (for example `<code>.solin.run`). It needs a wildcard certificate and is not part of this work.
- **Remote devices have real power:** they control the projection, the virtual camera that attendees see, and recording. That is why each one needs the operator's approval, uses a device key, and can be removed at once.

## Implementation outline

**Solin, meeting side** (`core/hosted_meeting`):
- add the `remote` role to `StaffRole`, to the staff flow in `meeting_core` and to the device registry, with its own pending limit;
- serve `/<code>/r`, with `remote.html` and `remote.js` built on `staff.js`;
- in `staff.js`, use a device key for the remote role as for moderators;
- send the device a view, and accept and route its commands;
- send scene pictures over the WebSocket, at most once a minute per device;
- removal and New link close remote connections.

**Solin, Qt side:**
- the meeting service links the meeting runtime to `RemoteMediaAdapter`, the scenes adapter and the Timer adapter;
- these adapters must work while the LAN remote is switched off. Today the media catalog may only be built while the LAN remote runs;
- the console shows remote requests, badges, removal, the `/r` link and the QR code.

**Translations:**
- every new string on the page goes into the page's message catalog, in en / pt / es first;
- every new `tr`/`qsTr` string in the console goes into all 18 `.ts` catalogs, which the translation contract test requires.

**Tests:**
- **Core (unit):**
  - the remote role through login, approval, proof and removal;
  - each command family, with a refusal when the role is wrong or the revision is stale;
  - removal closes the connection;
  - New link wipes remote devices.
- **Runtime:** the view and its updates, and the command limits.
- **Browser:** real Chromium with a device key, like the `/m` tests:
  - first visit, approval, then a later visit without a password;
  - play, then pause, then stop;
  - selecting a scene;
  - starting and stopping a part.
- **Through the local hub** in `solin-hub/local`: `/r` through the tunnel, with the hub's password check.

## Still open, for later

- **`/r` outside meeting times:** a "keep the remote link open" switch, with its own limit on the hub.
- **More media controls:** seek, volume, previous and next, with throttling, since each command goes through the hub.
- **More Timer controls:** adding or removing time, the meeting type and week, and schedules.
- **Permissions per device:** for example a device for the Timer only.
- **A separate origin per hall.**
