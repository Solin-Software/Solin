Solin has been completely redesigned, with an interface rebuilt from scratch to make it easier to use before and during the meeting. This version also brings steadier playback, various optimizations, the **Online room**, in beta, and remote control over the internet.

### Upgrade notes

> [!IMPORTANT]
>
> **Profiles and settings are imported automatically** the first time this version opens. The original files are left unchanged. Going back to an earlier version restores the data as it was before the update, without any later changes.
>
> **Anything already downloaded from JW.org must be downloaded again for offline use.** This includes meeting media, songs, and videos added through search. The items remain in meetings and playlists and can be played over the internet. If **Download media automatically** is on, the main media for this week’s and next week’s meetings is downloaded with no action needed. For everything else, use the cloud button next to each item.
>
> **Solin now requires macOS 14.4 or later.** Macs that cannot be updated can stay on Solin 26.36.0.
>
> **To keep using remote control on the local network, reinstall the security certificate** on each phone or tablet and sign in again. Follow the guide in **Settings → Remote access → Set up a device**. Existing usernames and passwords still work.

### Added

- **New interface:**
  - Every screen has been rebuilt, and buttons, menus, and dialogs follow the same pattern throughout the app. Keyboard navigation, accessibility, and high-contrast support have also been improved.
  - Panels from the bar on the right can be pinned beside the page. This makes it possible to follow the **Timer** or switch scenes from anywhere in Solin.
  - The new **Media** panel plays items from the week’s meetings and from playlists without leaving the current page.
  - In **Settings → General**, the side menu can be rearranged and the theme can follow the system.
- **Online room (beta):**
  - Online meetings can now be held in Solin itself. Remote attendees join through a link in the browser, with nothing to install, and can raise their hand to comment.
  - For talks or demonstrations, up to four remote participants can appear on the hall screens and in the broadcast.
- **Remote control over the internet:**
  - In **Settings → Remote access**, choose **Internet** under **Access via** to use Solin Media and Solin Timer even outside the hall’s network.
  - Unlike on the local network, the browser shows no security warning in this mode and there is no certificate to install.
  - On personal devices, it is possible to stay signed in for 30 days.
- **Bible:**
  - Bible passages can now be projected directly from Solin, with a choice of verses, visual theme, and font. The text can also be added to a meeting or playlist.
  - In meetings and playlists, **Add media** now has a **Bible audio** option, which makes it possible to add the audio of the selected verses.
  - The **Bible video** option, in the same menu, creates a video with the text of the selected verses and the audio reading. The pages change as the narration moves forward.
- **Floating clock:** In addition to full screen on a monitor, the Timer clock can be opened in a floating window that can be moved and resized.
- **Automations:**
  - With a compatible USB relay (LCUS-1), Solin can turn off the stage lights when a video starts and turn them back on when it ends.
  - The start and end of a video can also send a keyboard shortcut to another app, without images triggering the command.
  - The shortcuts that control Solin, previously available for media, scenes, screens, and the timer, now also adjust the volume and mute the sound.
- **Controls on the Windows taskbar:** Hovering over the Solin icon on the taskbar shows a preview of the window with buttons to pause, resume, or change media. This makes it possible to control playback while another program is open.

### Changed

- **Steadier playback:** During playback, Solin now loads the next few seconds of audio and video before they are needed. This reduces stuttering and sound dropouts on slower computers or when the internet connection briefly drops in quality.
- **Smoother motion:** Projection has gone from 30 to 60 frames per second.
- **Meetings and playlists:** Lists with many media items open faster, respond better during editing, and use less memory.
- **Compositions:** The former **Talk theme** can now be used to create any image with text and photos. The earlier templates are still available, and the image can be projected, saved as PNG, or added to a meeting or playlist.
- **Receiving files over Wi-Fi:** In **Receive**, several phones can now send photos, videos, and other files to the computer at the same time. The maximum size of each file has increased from 2 GB to 8 GB.
- **OBS Studio:** The panel now shows a thumbnail of each scene instead of only its name, which makes it easier to recognize the right scene before switching.
- **JW.org video quality:** In **Settings → Media and files**, the quality of future downloads can be chosen to save space or get a better picture.
- **Windowed preview:** If it was on, the window used to share the projection opens again when Solin starts.
- The **[user guide](https://solin.run/guide/)** has been updated for the new interface.

### Fixed

- **IP cameras (RTSP):** The live picture stays closer to real time, without building up a delay over the course of the meeting.
- **Trimmed media:** When repeating, playback returns to the selected start point rather than the beginning of the file.

### Removed

- **OBS Studio:** The OBS picture can no longer be received through DistroAV/NDI and projected. Switching scenes and recording in OBS from Solin are still available.
- **Auto-download on play:** Use the cloud button to download an item, or turn on **Download media automatically** to prepare meetings in advance.
- **Opening panels on hover:** The scenes and OBS panels now open with a click and can stay pinned.
- **Zoom polls:** Solin no longer creates the attendance report from CSV files.
