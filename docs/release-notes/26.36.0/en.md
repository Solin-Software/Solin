The **media remote** now lets you switch scenes and start or stop recordings from a phone or tablet. Set a shortcut to send a specific scene live from the keyboard or, on Windows, from a USB controller. On macOS, scene recordings can now include the microphone and system audio.

### Upgrade notes

> [!IMPORTANT]
>
> **The remote apps have moved to new addresses.** If you already installed Solin Media or Solin Timer, reinstall them using the new addresses in **Settings → Remote access**.

### Added

- In **Remote access → App names**, add a location such as “Hall” or “Home” to the names the remote apps use when installed.
- Open **Scenes** in the media remote to see live previews, switch scenes for the virtual camera and projector, and start or stop recording.
- In **Settings → Automations → Control Shortcuts**, assign keys to advance to the next media item, start the next timer part, or send a specific scene to the projector or virtual camera. On Windows, buttons on a USB controller also work while another app is in front.
- For **scene recordings on macOS**, choose **Microphone** and **System audio** to capture what’s said and what’s played on the Mac. Allow access when macOS prompts you.
- Sign in to the **remote Solin Timer** and use **Export PDF** to download the report directly to your phone or tablet.

### Changed

- The **expanded and fullscreen player** keeps showing the media even when you switch scenes on the projector.
- The **Receive via Wi-Fi** page has been redesigned.
- **Timer**
  - Parts are now numbered. Midweek meeting parts use workbook titles when available.
  - Restarting or resetting a completed part now asks for confirmation before changing its recorded time.
- In **Zoom on Windows**, when Solin identifies a silent ending in a local video, **Mute microphone during playback** now waits until that point to unmute the microphone. This prevents the microphone from toggling during silent stretches in the middle of the video.
- If a video is missing in **Browse JW.org**, select the green checkmark to search all categories again.
- The **[user guide](https://solinav.vercel.app/guide/)** now explains how to set up cameras, build scenes, and use shortcuts during a meeting.

### Fixed

- Fixed an **occasional crash when opening Solin** on Windows and macOS.
- The **remote apps** could get stuck on “Solin is unreachable” when another Solin installation started using the same address. You can now reload the page normally to reconnect without having to clear the browser cache.
