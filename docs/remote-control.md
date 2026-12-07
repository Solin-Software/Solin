# Remote-control architecture

This reference describes Solin's local remote-control host, device trust, and isolated
web applications. For step-by-step setup and operation, see the
[user guide](https://solinav.vercel.app/guide/). For the underlying architectural rationale,
see [ADR-0003](adr/0003-host-isolated-remote-web-apps-on-one-local-tls-listener.md).

Solin can expose profile-scoped Progressive Web Apps (PWAs) on one selected private RFC 1918
IPv4 interface over HTTPS (`8765`). Remote control is disabled by default, never binds to
wildcard interfaces, and must not be forwarded through a router or exposed to the public
Internet.

## Hosted remote applications

One shared HTTPS listener hosts the active profile's web applications behind a master
remote-control switch and per-service toggles. On the first activation of remote access,
Solin generates a four-character code and saves it to the profile. Each code is unique within
the installation and stays the same when the profile is renamed. Solin reserves the code after
profile deletion so an old shortcut cannot open a different profile. For example, a profile
with the code `K7M4` opens Timer at `/remote/K7M4/timer/`.

- **Media (`/remote/<code>/media/` — Solin Media)** offers authenticated browsing of meeting
  trees, playlists, and linked folders, with live playback state and transport controls (play,
  pause, resume, seek, volume, previous/next, and stop). The **Scenes** tab routes the active
  scene profile to Projection and Virtual camera, controls the virtual camera, and starts
  or stops Program recording with the desktop settings. Filesystem paths, media URLs,
  and catalog editing are never exposed.
- **Timer (`/remote/<code>/timer/` — Solin Timer)** shows the fullscreen-first live clock and
  active part without signing in. The authenticated workspace runs and edits meeting and
  custom schedules according to server-authoritative capabilities. The authenticated
  controller workspace shows the pacing forecast and schedule window when available and can
  export the active schedule as a PDF.

Each profile and app pair has its own PWA identity, start URL, and scope. Media and Timer have
distinct icons and can be installed side by side. The running host returns `404` for inactive
profile paths and legacy unscoped paths. If you installed an app before the URL change, use the
current setup guide to install it at its new URL. Enabling or disabling one service in
Settings updates the running host in place without dropping sessions on the other.

Under **Remote access → App names**, set an optional location name of up to eight characters
for the current profile. Settings previews the names of the enabled apps in the profile language.
Clearing the location restores the default names. Saving updates the device guide, app pages,
and install manifests. Devices with an installed app may need to approve the name update or
reinstall it.

## Device trust

The QR code and address under **Remote access → Set up a device** open
`GET /remote/<code>/setup/` on the shared HTTPS host. The localized guide shows a verification
code, the Root CA SHA-256 fingerprint, and device-specific trust instructions. Compare the
verification code with the one displayed by Solin before trusting the certificate. The guide ends
with links to the active profile's running apps or a message when no remote controls are active.

`GET /remote/trust-certificate.cer` downloads the installation's public DER-encoded Root CA
certificate. Its private key stays on the desktop. Trusting the certificate once on a device
establishes a secure context for both apps, enabling Service Workers and standalone installation.
Choose an app from the guide and install it from the app's install action or the browser menu.
For direct access from a trusted device, the **QR code** button beside each active app's
address in **Remote access** opens that app's QR code and copyable address.

Renewing the 90-day server leaf hot-reloads TLS in place without replacing the Root CA or
dropping active sessions. Changing the selected private IPv4 address restarts the listener on
the new address and revokes active sessions while preserving the Root CA so trusted devices
need not reinstall it. Root CA expiry or unrecoverable key loss fails closed and requires
explicit trust replacement.

## Authentication, isolation, and supervision

The profile code selects an address. Access to protected endpoints requires authentication.
Media and Timer maintain strictly separate credentials, `scrypt` password verifiers, login rate
limiters, server-side session stores, `__Host-`-prefixed `Secure; HttpOnly; SameSite=Strict`
cookies, in-memory CSRF tokens, and WebSocket pools. Authenticating on one app never grants
access to the other, and rotating credentials in one scope revokes only that scope's sessions.

The desktop quick-access toolbar surfaces active services, public Timer viewer counts, and
authenticated devices grouped by scope, allowing per-device or global session revocation without
interrupting projection or the running timer.

## Protocol reference

The Media remote ships with two code-level flags enabled. `MEDIA_REMOTE_ALLOW_SCENES`
controls availability of the Scenes workspace and its API. `MEDIA_REMOTE_SCENE_PREVIEWS`
controls whether scenes include live previews. Media shows only Virtual camera controls
when the page opens. The Outputs menu can add Projection controls for the open page or
turn the virtual camera on or off. Switching off the virtual camera while recording
requires confirmation and finalizes the recording.

Custom schedule management is enabled for authenticated timer controllers by default.
Changing pacing settings remotely requires a separate capability.

The base HTTP, WebSocket, caching, CSP, and command contract for both web applications is
documented in
[`src/solin/resources/remote_control/README.md`](../src/solin/resources/remote_control/README.md).
