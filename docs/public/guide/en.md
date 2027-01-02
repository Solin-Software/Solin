eyebrow: User guide
description: Install Solin, prepare meeting media, time each part and welcome participants to an online room.
updated: Updated January 1, 2027
toc_title: On this page

# Solin User Guide

Get started with Solin, from setting up your congregation’s profile to presenting media and welcoming remote participants.

## Getting Started <!-- #getting-started -->

### Download and Install <!-- #download-and-install -->

On the download page, choose the version for the computer you will use at the meeting.

- **Windows** — On Windows 10 version 1809 or later, run the 64-bit installer and follow the prompts.
- **macOS** — For macOS 14.4 or later, choose Apple Silicon or Intel to match your Mac. Open the DMG and drag Solin to Applications.
- **Linux** — In the AppImage file properties, allow the file to run as a program, then open it. Check the system requirements below.

{{linux_requirements}}

After installation, open Solin and test playback well before the meeting. To check for a new version, go to **Settings → Updates**.

<!-- actions -->

- [Download Solin](../) <!-- primary -->

### Initial Setup <!-- #initial-setup -->

Choose the interface language and theme, then select **Continue**. You can see both changes right away.

Enter a **Profile name** and choose the **JW media language**. This can differ from the interface language. To add meeting times, select **Choose** and look up the congregation or enter the times manually.

Automatic downloads are off by default. To prepare this week’s and next week’s meetings, select **Download media automatically**. Select **Create profile** to save.

If you enter meeting times when creating the profile, Solin enables background songs before meetings. To change this, go to **Settings → Meetings → Background song**.

In **Settings → General**, set **Interface** for menus and **JW media** for publications and media. You can choose different languages.

To copy settings, select the profile initials, then **Manage profiles → … → Export profile**. The `.solinprofile` file includes saved automations, folder paths and artwork in themes and compositions, including hidden layers. Keep it private. Playlists, playback files and credentials stay on the original computer.

Choose **Import profile** during initial setup or in **Manage profiles**. Only open files you trust. Review any settings Solin will skip, then import a new copy or cancel. Existing profiles stay unchanged.

<!-- callout -->

> **Several congregations sharing a computer**
>
> Create a profile for each congregation. To add another, select the profile initials at the bottom left and choose **New profile**. If you have more than one profile, Solin asks which one to use at startup.

<!-- figures -->

![Interface language and theme choices](assets/welcome.webp)

![First profile form with Lakeside as the profile name](assets/onboarding.webp "You can enter meeting times now or later.")

![Profile picker showing Lakeside and Riverside](assets/profiles.webp "Each profile has its own settings.")

## Prepare and Present a Meeting <!-- #prepare-a-meeting -->

### Check the Week’s Media <!-- #check-meeting-media -->

In **Meetings**, choose the week and find the midweek or weekend meeting. If you see **Download meeting**, select it and wait for preparation to finish. Open the meeting card to check the order of the media.

Drag files from your computer into the list or select **Add media**. Expand the subsections and use the cloud button to download each file you need offline. Test sound and video before the audience arrives.

<!-- figures -->

![Two meeting cards with a download option for the weekend meeting](assets/meetings.webp "The midweek meeting is ready to open. Check inside for files that still need to be downloaded.")

### Choose a Display and Play Media <!-- #present-media -->

Open **Monitors** on the right. Under **Secondary displays**, turn on the display connected to the projector or TV. To share just the presentation in another app, turn on **Windowed preview** and share that window.

Open an item in the meeting list and check the selected display. Use the controls at the bottom to pause or resume. Select the **X** on the player to close the media when you finish.

To prepare a separate sequence, use **Playlists**. Under **More**, open **Library** and choose **Songs** or **Original Songs**. To create an image with text, open **Compositions**.

To play from any page, open **Media** in the bar on the right. It lists the week’s meetings and your playlists. Use **Pin to the right** to keep it open. To hide it, turn off **Show the media panel** in **Settings → General**.

### Time the Parts <!-- #time-meeting-parts -->

In **Timer → Meetings**, check the week and meeting type. Select the part and press **Start** when the speaker begins. Press **Stop** at the end. The recorded time appears under **Result**. Use **Export PDF** to save the meeting times.

Use **Schedules** to build your own program and **Countdown** to display the time remaining before a meeting.

<!-- figures -->

![Timer with the parts list on the left and Opening Comments controls on the right](assets/timer.webp "Check the selected part and target time before you start.")

## Linked Folder and Collaboration <!-- #linked-folder-collaboration -->

Use a linked folder to organize playlists and meeting media. To prepare together on several computers, choose a folder shared through Dropbox, OneDrive, or a similar service.

### Link a Folder <!-- #linked-folder-setup -->

<!-- steps -->

1. **Choose the main folder**

   Open **Settings** → **Media and files** → **Linked folder** and click **Browse…**. On each computer, select the local copy of the same shared folder. Make the media available offline if your cloud service downloads files on demand.
2. **Create a linked playlist**

   Open **Playlists** → **Linked folders** and click **Create folder**. You can also create a subfolder directly inside the main folder and add media there. Solin picks up changes as they arrive on each computer.

<!-- callout -->

> **Unlinking and deleting have different effects**
>
> **Unlink** in Settings leaves the folder and its files on disk. **Delete folder…** removes the selected subfolder and its files. Your cloud service may also remove them from other computers.

### Organize Playlists and Meetings <!-- #linked-folder-routing -->

Use subfolders directly inside the linked folder. Solin ignores loose files in the main folder.

- Give a playlist folder a descriptive name, such as **Songs for the meeting**. It appears under **Playlists** → **Linked folders**.
- Name a midweek meeting folder `YYYY-MM-DD MW`. Its media goes under **Living as Christians**.
- Name a weekend meeting folder `YYYY-MM-DD WE`. Its media goes under **Public Talk**.

Pick any date from Monday through Sunday of the intended week. For example, `2026-07-08 MW` belongs to the week of July 6–12, 2026. Keep at most one folder for each meeting type per week. If Solin finds two for the same meeting, consolidate them into one.

### Sync the Entire Meeting <!-- #linked-folder-meeting-sync -->

Open the midweek or weekend meeting and click **Folder**. To share only added files, click **Create folder** if needed, then **Open folder** and add the media. Each computer imports those files locally.

To share the meeting structure, media order, and edits made in Solin, click **Enable synchronization**. Solin reuses the matching folder or creates one. Other computers pick up the changes as the cloud service copies them locally.

<!-- callout -->

> **Before deleting a meeting folder**
>
> Choose **Disable synchronization…** and confirm. This stops meeting sync for all linked computers and keeps the folder and its visible files. **Delete folder…** is a separate action that removes the folder, its files, and the corresponding meeting items.

## Idle Screen <!-- #idle-screen -->

Show an image or video in place of the annual text whenever Solin has no visual media to project.

### How the Idle Screen Works <!-- #idle-screen-overview -->

The idle screen appears between items and during audio-only playback. Videos loop without sound. Your selection lasts for the current profile session.

### Choose Media from the Computer <!-- #idle-screen-from-computer -->

On the quick access bar, open **Monitors**. Under **Idle screen**, click **Choose media…** and select an image or video. Use **Restore annual text** beside the selection to return to the annual text.

### Use Media Already in Solin <!-- #idle-screen-from-solin -->

In a meeting or playlist, open the context menu for an available image or video. Choose **Set as idle screen…** and confirm with **Set as idle screen**. Wait for any download to finish first. Solin uses the full source without the item's crop or trim.

## Remote Control <!-- #remote-control -->

Use Solin Media to control playback or Solin Timer to follow and operate the timer from another device on your local network or over the internet.

### Enable Remote Control <!-- #remote-control-enable -->

Keep Solin open on the computer running the meeting.

<!-- figures -->

![Remote access settings before Remote control is enabled](assets/remote-access.webp)

<!-- steps -->

1. **Choose how to connect**

   Go to **Settings** → **Remote access**. For local access, select the private network shared by both devices. To connect from another network, choose **Internet**. Turn on **Remote control**.
2. **Set up each app you want to use**

   In **Media** or **Timer**, click **Set up** next to **Access credentials**. Enter a username and a password of 6–128 characters, confirm the password, and click **Save**. Then turn on **Solin Media** or **Solin Timer**. Each app has its own credentials.

<!-- callout -->

> **Who can see the timer**
>
> By default, anyone who can open the Timer link can see the timer and the names of people with raised hands. Sign in to operate it. To retire a shared internet link, generate a new one. This replaces both apps’ links.

### Set Up and Trust a Device <!-- #remote-control-certificate -->

For internet access, open the link or scan the QR code for the desired app. Skip certificate setup. For local access, install Solin’s certificate once on each device.

<!-- steps -->

1. **Open the setup guide**

   In **Remote access**, find **Set up a device** and click **Open guide**. Scan the QR code or open the displayed address on the other device. If the browser shows a privacy warning on this first visit, continue only if the address matches the one shown in Solin.
2. **Verify and install the certificate**

   Compare the **Verification code** in Solin and on the setup page. Install the certificate only if the codes match. Follow the guide for your device, including enabling full trust after installation on iPhone or iPad.
3. **Open a remote app**

   Reopen the guide and choose one of the active apps at the bottom. For later visits, scan **QR code** or use **Copy address** next to the app's address in **Remote access**.

### Install and Use Remote Control <!-- #remote-control-use -->

Install either app from your browser's menu to open it from your home screen. Look for **Install app** or **Add to Home Screen**. You can also use the app directly in the browser. On a personal device, you can stay signed in for 30 days. Leave this option off on shared devices.

- In **Solin Media**, sign in, open **Meetings** or **Playlists**, and press the play button beside an item. Use the playback controls to pause, resume, move between supported items, adjust volume, or stop.
- In **Scenes**, select a scene for the virtual camera. Use **Outputs** to show projection controls or turn the virtual camera on or off. If available, use the recording button above the scene list. Solin saves the recording on the host computer.
- In **Solin Timer**, open the fullscreen display to follow along. Sign in with the Timer credentials to operate it.

<!-- callout -->

> **Manage signed-in devices**
>
> Open **Remote sessions** from the quick access bar. You can disconnect a device or select **Disconnect all** to sign out all authenticated devices. Fullscreen viewers without a sign-in stay connected.

## Solin Scenes <!-- #solin-scenes -->

Arrange cameras, application windows, projected media, and other scenes in a layout you can use in the hall or for an online meeting.

### How Solin Scenes Work <!-- #solin-scenes-overview -->

**Projection** and **Virtual camera** have independent scene selections. Projection appears on the displays or shareable window enabled in **Monitors**. The virtual camera sends the Program feed to apps such as Zoom. A video meeting in Solin’s [Online Room](#online-room) uses the same Program feed and can run with the virtual camera off.

A new scene profile starts with **Media** and **Camera**. **Media** contains a **Solin content** source that shows what Solin is projecting or the idle screen. **Camera** can start empty. Selecting a scene in the editor opens it for editing. To send it, use **Projection** or **Virtual camera** above the canvas, or use its card in the quick-access panel.

<!-- callout -->

> **Scene profiles**
>
> Use **Scene profiles** in the **Scenes** header to keep separate layouts for different halls or events. Select a profile by name to use it. If you’re recording, stop and wait for the file to finish saving before switching profiles.

<!-- figures -->

![Solin Scenes editor with a landscape image filling the Media scene](assets/solin-scenes-workspace.webp "The Media scene displays what Solin is projecting.")

### Set Up the Virtual Camera <!-- #solin-scenes-virtual-camera -->

- On **Windows**, the Solin installer registers **Solin Virtual Camera**.
- On **macOS**, keep OBS Studio installed for **OBS Virtual Camera**. Open OBS Studio once and [approve its camera extension](https://obsproject.com/kb/virtual-camera-troubleshooting#install-or-remove-the-virtual-camera) in System Settings if prompted. Stop the virtual camera in OBS before enabling it in Solin. You can then close OBS Studio.
- On **Linux**, load the [`v4l2loopback` module](https://github.com/obsproject/obs-studio/wiki/install-instructions#prerequisites-for-all-versions). Solin sends video directly to the loopback device. Look for **OBS Virtual Camera** or the device’s configured name in your meeting app.

<!-- steps -->

1. **Enable the virtual camera in Solin**

   In **Scenes**, open **Output options** and turn on **Virtual camera**, or use the switch in the **Scenes** quick-access panel. Wait until **Starting…** disappears.
2. **Select the device in your meeting app**

   Choose the device listed above for your system. Send **Camera** and then **Media** to **Virtual camera** and check that the picture changes in the meeting app.

<!-- callout -->

> **If the camera fails to start**
>
> On Windows, check that you used the Solin installer. On macOS, check that the OBS extension is approved and OBS has stopped sending video to it. On Linux, check that the loopback module is loaded and the device is available. Then turn **Virtual camera** off and back on in Solin.

The virtual camera sends video only. Follow the [meeting audio setup](#audio-for-online-meetings) to send sound.

### Build Scenes and Add Cameras <!-- #solin-scenes-setup -->

<!-- steps -->

1. **Create or organize scenes**

   Use **New scene** (+) in the **Scenes** list. If the list is hidden, open it with **Show scenes**. Drag the handles to reorder scenes. Use the row menu or right-click for **Rename…**, **Duplicate**, or **Delete…**.
2. **Add a local or network camera**

   Under **Sources**, choose **Add source** (+) → **Camera…**. Select a saved camera, choose a device under **Local camera**, or select **New network camera (RTSP)**. Start with **Capture mode** set to **Automatic** for a local device. Choose a supported mode if you need a specific format.

   For RTSP, enter the URL under **Stream address** and enter any user name and password in their own fields. **Find with ONVIF…** can search the local network or query a camera address. Select the camera, load its streams, and choose **Use stream**. If discovery finds nothing, try entering the camera address directly.
3. **Add projected content or reuse a layout**

   From **Add source**, choose **Solin content** to show what Solin is projecting, or **Scene…** to place another scene inside this one. For example, add the **Camera** scene to **Media** and shrink it to an inset.
4. **Arrange the layers**

   Drag the handles in **Sources**. The top source is in front. Use the eye and lock icons to hide a source or protect its placement. Drag a source on the canvas to move it or pull a handle to resize it. Right-click a source for **Fit**, **Mirror horizontally**, or **Source properties…** for precise placement, rotation, and crop.

<!-- callout -->

> **Shared camera settings**
>
> Right-click a camera and choose **Adjust image…** to preview brightness, contrast, saturation, gamma, hue and sharpness. Only the preview changes until you save. Saving applies the settings to all scenes that use this camera.
>
> **Configure camera…** changes the connection and PTZ settings wherever the saved camera is used in the current Solin profile. To change the label of just this layer, use **Rename…**.

<!-- figures -->

![Camera dialog showing the RTSP stream address and ONVIF discovery](assets/solin-scenes-camera.webp "Enter the RTSP stream address or find an ONVIF camera on your network.")

![Image adjustments for the Front camera with a grayscale preview of the color bars](assets/solin-scenes-image-adjustments.webp "Set Saturation to its minimum to preview the camera image in black and white.")

### Show an Application Window <!-- #solin-scenes-window-capture -->

Use window capture to show a presentation without sharing your entire desktop. This video-only source works on Windows, macOS, and Linux (X11 or XWayland). It doesn’t need microphone access. On macOS, Solin uses ScreenCaptureKit to capture only the selected window.

<!-- steps -->

1. **Choose a window**

   Open the app and make sure the window isn’t minimized. In **Scenes**, select the scene you want to use. Under **Sources**, choose **Add source** (+) → **Window capture…**.

   On macOS, if the window picker asks for permission, click **Request access**. Enable Solin in **System Settings** → **Privacy & Security** → **Screen & System Audio Recording**. Restart Solin if prompted.

   If you just granted access or the window is missing, click **Refresh**. Select the window from the list.
2. **Check how Solin finds the window again**

   On Windows, start with **Capture method** set to **Automatic**. By default, the title must match exactly. If it changes with each document, you can set **Match priority** to **Same application**. Check the preview before sending the scene because another window from that app may be captured.

   On macOS, Solin looks for a window in the same app with the exact title it had when you selected it. If there are no matches or more than one, the source shows **No signal**. A title change won’t interrupt live capture. To reconnect, restore the original title and make sure only one window in that app has it.

   On Linux, both the window title and class must match.
3. **Add and test the source**

   Click **Add**. Solin saves your choice and tries to resume capture when you reopen the window. If you see **No signal**, restore the window or open the source menu and choose **Configure window capture…** to select it again.

<!-- callout -->

> **If you need to show the window in the hall and online**
>
> Open the scene menu and select **Use both outputs when sending**. When you send the scene, Solin shows the window on the projection screens and the virtual camera at the same time.

<!-- figures -->

![Window capture dialog showing Meeting slides with Same application selected](assets/solin-scenes-window.webp "On Windows, check which window appears in the preview when you switch documents.")

### Scene Editing Shortcuts <!-- #solin-scenes-editing-shortcuts -->

With the canvas or list in focus, use the shortcuts below. On macOS, use `Option` for `Alt` and `Command` for `Ctrl`.

- Use the arrow keys to move an unlocked source. Hold `Shift` for larger steps or hold `Ctrl` while dragging to bypass snapping.
- Drag a handle to resize proportionally. Hold `Shift` to resize freely or `Alt` to crop an edge.
- Select a visible, unlocked, unrotated source and press `F` to frame it. Drag the frame or move it with the arrow keys. Drag a corner or scroll over the frame to adjust zoom. Press `Enter` to apply or `Esc` to cancel.
- Press `F2` to rename the selected scene or source, depending on focus. Press `Ctrl+R` to reset the selected source’s transform. `Esc` cancels a gesture or clears the canvas selection.
- In either list, press `Alt+↑` or `Alt+↓` to move the focused item. Press `Shift+F10` to open its menu.

### Automatic Switching and Transitions <!-- #solin-scenes-automation -->

<!-- steps -->

1. **Choose a media scene**

   Use the default **Media** scene or open another scene’s menu and choose **Set as media**.
2. **Check automatic switching**

   In **Output options**, turn on **Auto-switch media**. When Solin starts presenting an image or video, both outputs use the media scene. Audio alone leaves them where they are. When the visual presentation ends, each output goes back to its own return scene.

   During playback, sending a scene that includes **Solin content** makes a temporary change that lasts until the next visual presentation or until projection ends. A camera-only scene becomes that output’s return scene. To set a return scene without changing what’s live, right-click the desired scene’s output button, or focus it and press `Shift+F10`.
3. **Choose a transition**

   Open **Transition** in the **Scenes** header and choose **Cut**, **Dissolve**, **Fade through black**, or **Merge**. **Cut** switches immediately. The others accept durations from 50 to 10,000 ms. Use **Scene transition…** in a scene’s menu to override the profile setting for that scene.

<!-- callout -->

> **Send a scene to both outputs**
>
> In the scene menu, select **Use both outputs when sending**. Then click either **Projection** or **Virtual camera** to send the scene to both outputs at once.

### Quick Access, Recording, and Camera Control <!-- #solin-scenes-live-and-recording -->

<!-- steps -->

1. **Open the quick-access scene panel**

   Select **Scenes** on the quick-access bar. By default, clicking a thumbnail sends that scene to the virtual camera. To change the layout, go to **Output options** → **Show one output**. **Button below thumbnail** puts the virtual camera action below the preview. **Off (both outputs)** shows separate projection and virtual camera buttons. In these two layouts, click the thumbnail to open scene controls.

   Use the panel menu to pin it to the right or bottom, or use a card’s expand icon to open a scene in a separate window. Use the arrow keys to move between cards, `Tab` to move between controls, and `Enter` or `Space` to activate a control.
2. **Record the Program feed**

   In the editor, open **Output options** → **Recording…**. Choose a destination and a resolution of 360p, 540p, 720p, or 1080p. Set **Microphone** and **System audio** separately. System audio includes sounds from Solin and other apps. On macOS, grant microphone or system audio access if prompted.

   Turn on the virtual camera and wait until it starts. Select **Record** in the quick-access panel. To finish, click the elapsed time and wait for the MP4 to finish saving before turning the camera off or switching scene profiles.
3. **Set up and move a PTZ camera**

   In **Configure camera…**, choose **ONVIF**, **VISCA over IP**, or **VISCA over serial** under **Pan, tilt and zoom (PTZ)**. With ONVIF, use **Find PTZ settings…** to select a control profile. For VISCA, enter the connection details for your camera.

   Select the scene or camera layer and open **Camera controls**. Hold a direction or zoom button to move and release it to stop. With the motion pad focused, hold an arrow to pan or tilt, `+` or `=` to zoom in, or `-` to zoom out. Solin asks before moving a camera that’s on air.
4. **Save and recall positions**

   Use **New preset…** to store the current view on the camera or link an existing preset. In a separate scene window, press `1`–`9` to recall presets in list order, or `Ctrl+Page Up` and `Ctrl+Page Down` to cycle through cameras. Press `Space` to stop manual movement.

   To prepare a position automatically, open **Scene entry actions…** from **Camera controls** and assign a preset. Solin recalls it when you send the scene to Program. Set the timeout and choose whether Solin should keep the current scene or switch anyway if the camera takes too long.

For more ways to switch scenes, see [keyboard and controller shortcuts](#control-shortcuts) and [Solin Media remote control](#remote-control-use). While the Online Room controls the outputs, the **Scenes** panel keeps its thumbnails visible and disables scene switching. Select **View part** there to open the active part and [switch room scenes](#room-live-scenes).

<!-- figures -->

![Solin Scenes quick-access panel with scene thumbnails and output controls](assets/solin-scenes-popup.webp "Switch scenes, open a scene window, or start a recording from the panel.")

## Online Room <!-- #online-room -->

Host the meeting in Solin so remote participants can watch, listen and comment from a browser. Use a video room to bring remote participants onto the hall screens and into the online broadcast.

### Set Up and Open the Room <!-- #room-setup -->

Open **Online room** and select **Set up room**. In **Room settings**, enable **Host meetings on this computer**, enter the hall name and choose **Audio only**, **360p** or **720p**. Under **Invitations**, choose **Permanent link** to reuse the same invitation or **Link per meeting** for separate invitations. Set up the audio before saving.

Keep Solin open on the hosting profile. Scheduled meetings open automatically 30 minutes before they start. Use **Add meeting** for a special meeting, **Open this meeting now** in a scheduled meeting’s menu to open it early, or **Open room** to start manually.

### Send Invitations and Join <!-- #room-invitations -->

Open **Invitations**, or select **Invite** next to the scheduled meeting. Share the **Participant** link or QR code with attendees. The participant link includes the password, so share it only with the intended recipients. Reserve the **Stage** link for a display of raised hands and the **Moderator** link for an assistant who will manage attendees. Give staff the meeting password separately and use **Approve device** for each trusted browser when its request appears.

Attendees open the link in a browser, enter their name and the number of people watching on that device, including themselves, then select **Join**. Enter the password if prompted. Use **Already counted** when those viewers are counted on another device. Keep the page open in the waiting room until admitted. Select **Tap for sound** if the browser starts the meeting without sound.

On the **Stage** page, use the screen icon in the corner to show the meeting video. On the **Moderator** page, turn on **Show meeting video** in **More options**. The video is small, and each device remembers the choice. It always starts muted, so a device in the hall makes no sound by itself. To listen, select **Muted** on the video. Every device showing it uses about as much of the hall’s upload as one more participant.

If the **Stage** or **Moderator** page loses its connection, a yellow **Connection lost** card says whether to check that device’s internet or the computer running Solin. The page reconnects by itself.

### Admit Participants and Manage Comments <!-- #room-participants -->

In the **Participants** tab, use **Admit** for each expected arrival. **Admit all** admits everyone in the waiting room. Use **Pin to the right** to keep the participant controls available while working on another Solin page.

Ask attendees to select **Raise hand**. In **Raised hands**, use the microphone button (**Unmute**) to invite someone to speak. The browser requests microphone access if needed. Their page shows **You can speak now** once the hall can hear them, usually about a second later. End the turn with **Mute**, or let the attendee select **Done**, which keeps their microphone open for another moment so the last word is not cut. Use the hand button (**Lower hand**) to clear a request without opening the microphone. Leave microphones locked for managed turns. **Unlock microphones** lets attendees turn on their own microphones.

<!-- figures -->

![Solin’s Online room with the broadcast and participant controls](assets/online-room.webp "The online room workspace with the participant panel open.")

### Set Up the Hall Audio <!-- #room-audio -->

Under **Room settings** → **Audio**, choose the mixer or microphone feed in **Hall audio** and the device that plays remote voices in **Participants**. On macOS, allow Solin to use the microphone if prompted. If access was denied, enable it in System Settings before opening the next meeting. **No hall audio** turns off the hall feed while Solin media can still play in the broadcast.

Keep remote voices out of the mixer feed sent to Solin and use **Echo cancellation** to reduce echo picked up in the hall. Rehearse with someone on headphones outside the hall. Check the **Hall** and **Broadcast** meters, adjust **Gain** if needed, and use **Delay (ms)** to align hall sound with the camera. With hall echo cancellation off, the browser pauses meeting sound during ordinary comments. Ask spotlighted speakers to wear headphones.

With hall audio active, you can switch inputs or adjust gain and delay during the meeting. Save to apply the changes immediately. Set up echo cancellation and the output for remote voices before opening the room.

### Set Up Room Scenes <!-- #room-scenes -->

Select **Room scenes** in the **Online room** header to open the scene editor. You can set up the layouts before opening the room. Use **Back** in the title bar to return to the room.

- **Participants** is the default return scene. Its **Part participants** source arranges up to four people automatically. One speaker fills the frame.
- **Media** uses **Solin content** to show a photo or video full screen. The source also shows the idle screen when there is no visual presentation. This scene is assigned to automatic media switching by default.
- **Media with participants** keeps the media full screen and adds the participants in a lower-right picture-in-picture inset. Select it manually when you want the speakers to stay visible.

In the room editor, use **Output options** → **Auto-switch media** to control automatic switching for the room. To use a different media scene, choose **Set as media** in its menu.

Use the [scene editing controls](#solin-scenes-setup) to build custom layouts. You can add a saved camera, such as a hall camera for an interpreter, alongside the remote participants. Camera settings and PTZ presets are shared with the app’s scenes. Each layer has its own framing, and a camera’s physical position is shared across all layouts. You can nest other room scenes. Selecting a scene for editing or adjusting its framing leaves camera positions and scene selection on the outputs as they were. Saved edits update layouts that use the edited scene.

<!-- figures -->

![The Room scenes editor with the media and participants layers](assets/room-scenes-editor.webp "Open Room scenes to prepare the room’s layouts.")

### Prepare and Spotlight a Part <!-- #room-groups -->

1. In a video room, open **Parts** and select **New part**. Name it and choose one to four admitted participants. To change a saved part’s title or participants, use **Edit part**.
2. Select **Prepare part**. Cameras start off. Preparing the part doesn’t prompt for camera access. Microphones stay off, and viewers still see the current broadcast. On the meeting page on their phone, participants can tap **Camera on** and allow access if asked. During preparation, their video is visible only in the private preview. They can tap **Camera off** at any time. Choose **Cancel preparation** if the part comes later.
3. When the broadcast is live, select **Spotlight for everyone**, even if all cameras are off. The part takes over **Projection** and **Program** together. To speak, participants tap **Microphone on** and allow access if asked. At the end, select **End spotlight** and wait for both outputs to return. Solin then releases the part’s cameras and microphones.

Each participant without video has a person icon in the private preview and in room scenes that show participants. Turning a camera off clears its picture immediately and leaves the microphone as it was.

If a participant disconnects, Solin keeps their place for 30 seconds. If they don’t return in time during a spotlight, the layout adjusts to the remaining participants. The saved part stays unchanged.

On the **Moderator** page, use **Prepare part** or **Cancel preparation** in each participant’s menu. Use **End part** to clear all prepared participants. On the host computer, select **Review prepared part** in **Parts** to open the private preview and control the spotlight.

<!-- figures -->

![The New part dialog with two of four participants selected](assets/room-part.webp "Choose up to four admitted participants before saving the part.")

### Show Media During a Spotlight <!-- #room-live-scenes -->

In **Parts**, select a scene thumbnail below the active part’s preview. The selected room scene goes to **Projection** and **Program** together. The on-air indicator shows the confirmed scene. You can switch to **Participants** to manage attendees and return to **Parts** to see the same active part. Scene changes keep the participants connected and preserve their microphone state.

With automatic media switching on for the room, starting a photo or video switches both outputs to **Media**. If a visual is already showing when you spotlight a part, the room starts on its media scene. The part starts on the room’s return scene when no visual is showing or automatic switching is off. Select **Media with participants** to keep the remote speakers visible over a photo or video. Pausing, resuming, or seeking keeps the inset in place. The next visual switches back to the assigned media scene. Closing the visual returns to the room’s return scene, **Participants** by default.

When you select **End spotlight**, the app takes control of the outputs again. A visual still on screen uses the app’s media scene if its automatic switching is on. Otherwise, each output uses its own return scene. The video keeps its playback position and paused or playing state throughout the handoff.

<!-- figures -->

![An active part with media and the remote participants in a lower-right inset](assets/room-spotlight-scenes.webp "Select a scene below the active part’s preview to switch both outputs.")

### End the Meeting <!-- #room-end -->

Finish any active spotlight, then select **End meeting** and confirm. Everyone will be disconnected. Closing the participant panel or going to another page keeps the room open. Keep the hosting profile active until the meeting is over.

### Troubleshoot the Room <!-- #room-troubleshooting -->

- **Someone outside the hall cannot join.** Test the current participant link from a different network before the meeting. In **Details**, check the server and connection. A local-network link works only on the host’s network. Use a working public HTTPS invitation for remote attendees. If you replace an invitation, share the new link.
- **Someone cannot hear or speak.** Check **Tap for sound**, device volume and browser permissions. At the host, check **Hall audio**, the meters and the output selected for remote voices. If there is echo, check the mixer return and use headphones on remote devices.
- **A participant wants to turn on their camera.** Ask them to tap **Camera on** on the meeting page. If access was blocked, allow the camera for the meeting site in the browser’s settings, then tap **Camera on** again. If the camera is still unavailable, close other apps using it and retry.

## Shortcut Automations <!-- #shortcut-automations -->

In Settings → Automations, select Manage under Shortcuts and controls. Use Receive to control Solin and Send to trigger a keyboard shortcut or USB relay. These settings are saved per profile.

### Send Keys from Solin <!-- #automatic-shortcuts -->

Use a shortcut the receiving app already recognizes. Keep that app in focus or configure it to accept the shortcut globally. On macOS, allow Solin in **Accessibility**. On Linux, use an X11 session with `xdotool` installed.

<!-- steps -->

1. **Choose the event**

   On **Send**, select **Add action** and choose an **Event**. Use **Media projection starts** or **Media projection ends** for visual items. Use **Video pauses** or **Video resumes** to follow playback. Audio-only playback skips these events. On Windows, Zoom events run when the corresponding meeting action completes successfully.
2. **Record and test**

   Choose **Keyboard shortcut**, press the combination, and leave **Enabled** on. **Test shortcut** sends it immediately, even with automatic sending off. Put the receiving app in a safe state before testing.
3. **Save and turn on automatic sending**

   Select **Save** and turn on **Send commands automatically**. Trigger the chosen event once with the receiving app ready.

<!-- callout -->

> **Use a USB relay**
>
> For a compatible relay, choose **USB relay · LCUS-1**, select the port and set the relay state. Use automatic port selection for a single compatible relay. **Test relay** switches it immediately.

### Control Solin with Keys or a Controller <!-- #control-shortcuts -->

Use this for playback, projection screens, the timer or scene selection. Choose **Virtual camera** actions for the Program output and **Projection** actions for the room display. A binding to a specific scene belongs to its profile.

<!-- steps -->

1. **Choose a Solin action**

   On **Receive**, select **Add shortcut** and choose a **Solin action**, such as **Play or pause**.
2. **Assign and test**

   Press the key combination. On Windows, you can also press a button or direction on a connected game controller. Leave **Enabled** on, select **Save**, and try the shortcut.
3. **Choose where keys work**

   On macOS and Linux, keep Solin active. On Windows, **Listen for shortcuts in the background** is on by default. Prefer a modified combination or function key to avoid intercepting typing in other apps. If Windows cannot register a shortcut or you turn this option off, use it with Solin active. Controller buttons work in the background independently.

## OBS Studio Integration <!-- #obs-studio-integration -->

Use OBS Studio on the same computer as Solin to switch between your regular camera view and the projected media.

### What Solin Controls <!-- #obs-what-solin-controls -->

Solin switches external OBS Studio to the selected media scene when it projects a visual item to an open projection output. When projection ends, Solin returns to the previous scene or uses the default scene if the previous one is unavailable. A manual scene change takes precedence.

Open **OBS Studio** in Solin’s quick access panel to switch scenes or start and stop OBS recording.

Scene thumbnails are on by default. Use the picture button in the panel header to switch to a compact list. Solin remembers this choice for each profile.

### Create the OBS Scenes <!-- #obs-create-scenes -->

<!-- steps -->

1. **Set up the regular view**

   Create an OBS scene with the camera or layout you normally show. Give it a recognizable name, such as **Camera**.
2. **Capture the projection**

   Create a second scene, such as **Solin Media**. Add a display capture source for the monitor where Solin projects. Project a song, image or video and check the OBS preview.

<!-- figures -->

![Example of a camera scene and a media scene in OBS](assets/obs-scenes.png)

### Enable the WebSocket Server in OBS <!-- #obs-connect-obs-studio -->

<!-- steps -->

1. **Open the server settings**

   In OBS Studio, open **Tools** → **WebSocket Server Settings** and enable the server. Use a current version of OBS Studio with WebSocket v5.
2. **Check the connection details**

   Keep authentication on. Note the password and port. The usual port is `4455`.

<!-- figures -->

![OBS WebSocket server settings](assets/obs-websocket-settings.png)

### Connect Solin to OBS <!-- #obs-connect-solin -->

<!-- steps -->

1. **Connect to OBS**

   Open **Settings** → **OBS Studio** and turn on **Enable OBS Studio integration**. Select **Edit connection…**, enter the same port and password as in OBS, and save.
2. **Choose the scenes**

   Set **Media scene** to the one that captures projection and **Default scene** to your fallback view.
3. **Check the switch and return**

   Project a visual item and then stop it. Confirm that OBS switches to the media scene and returns to the regular view. If scenes are missing, check that OBS is open and that the server, port and password match. If you rename a scene in OBS, select it again in Solin.

<!-- figures -->

![OBS Studio connection and scene settings in Solin](assets/solin-obs-integration.webp)

### Use the OBS Output as a Camera <!-- #obs-ndi-program-stream -->

Solin’s OBS integration uses WebSocket for control. To send the OBS picture to Zoom or another meeting app, click **Start Virtual Camera** in OBS and select **OBS Virtual Camera** in the meeting app. Set up sound separately.

<!-- figures -->

![Start Virtual Camera control in OBS](assets/obs-virtual-cam.png)

## Audio for Zoom or Other Meeting Apps <!-- #audio-for-online-meetings -->

### Test the Microphone and Media Sound <!-- #test-meeting-audio -->

A virtual camera sends video only. In Zoom, use **Share sound** when sharing the screen to send Solin’s playback audio, and use the hall microphone or mixer as Zoom’s microphone input. If you use video from a virtual camera without screen sharing, you can route the hall microphone and Solin playback through a virtual mixer and select its output as the microphone in the meeting app. Keep an existing audio setup if it works reliably.

If you host in Solin, choose the hall input in **Room settings** → **Audio**. The broadcast mixes it with Solin media. See [Set Up the Hall Audio](#room-audio).

Before the meeting, play a short clip and speak into the hall microphone. Have someone listen on headphones from another device and check levels and echo.

## Zoom Meetings Integration <!-- #zoom-meetings-integration -->

### Control the Meeting on Windows <!-- #zoom-meeting-controls -->

For meeting controls on Windows, turn on **Zoom Meetings** under **Settings** → **Automations** → **Integrations** and open the **Zoom Meetings** quick access panel. With host permissions, use **Start of meeting** to connect your audio and video and mute participants. **Before or after the meeting** disconnects your audio, stops your video, and allows participants to unmute and asks them to do so. If you enable separate automation rules for these phases, use the separate before and after commands. The panel also offers optional microphone muting during playback and raised-hand monitoring.

Automatic screen sharing is configured separately and is available on Windows, macOS and Linux X11.

### Automatic Screen Sharing <!-- #zoom-auto-share-overview -->

Solin uses Zoom’s share shortcut and a marked position in the Zoom sharing dialog. It shares visual media while a Solin projection window is open. Open a projection output in **Monitors**. On macOS, grant Solin Accessibility access and allow it to control System Events if prompted. On Linux, use an X11 session with `xdotool` installed.

### Set the Zoom Share Shortcut <!-- #zoom-configure-hotkey -->

<!-- steps -->

1. **Enable the global shortcut in Zoom**

   In Zoom’s keyboard shortcut settings, find the shortcut that starts and stops screen sharing and enable it globally.
2. **Record the same keys in Solin**

   Open **Settings** → **Automations** → **Screen sharing in Zoom**. Under **Share shortcut**, select **Record shortcut**, press the combination and select **Save**. If Zoom prevents Solin from recording it, quit Zoom completely, record it, then reopen Zoom.

### Set the Share Target <!-- #zoom-configure-click-position -->

<!-- steps -->

1. **Open Zoom’s sharing dialog**

   In a test meeting, open the sharing dialog on your main display. For a hybrid meeting, look for the secondary display that shows Solin’s projection.
2. **Mark the target**

   Under **Share target** in Solin, select **Choose…** or **Change…**. With the picker open, click once on the screen or window tile in the Zoom dialog.
3. **Enable sharing**

   Close the Zoom dialog, then turn on **Share automatically** in Solin. Mark the target again if the Zoom layout or display scaling changes.

### Share a Window in a Fully Online Meeting <!-- #zoom-fully-online-meetings -->

For a fully online meeting on Zoom with one display, open **Monitors** → **Windowed preview** in Solin. With the projection window open, mark its tile in the Zoom sharing dialog. Test that participants see only the intended window. Other open windows can change where the tile appears. If you host the meeting from Solin itself, see [Online Room](#online-room).

### Use It During the Meeting <!-- #zoom-auto-share-during-meeting -->

Do a short rehearsal. Share once manually to verify Zoom’s sound and video options, then stop the manual share. Play a visual item in Solin, keep the mouse still while Zoom starts sharing, and check what attendees see. Stop projection and confirm Zoom stops sharing.

If sharing fails, a video can stay paused. Check the share shortcut and target. If needed, share manually and press **Play** in Solin. If sharing fails to stop, stop it in Zoom.
