### Added

- **Scenes:**
  - An app window can now be used as a source in a scene. Under **Sources**, choose **Add source → Window capture…**. Solin remembers the window and tries to resume the capture when it is reopened. On Linux, capture works with X11 or XWayland windows.
  - The camera picture can be corrected in Solin itself, with adjustments for brightness, contrast, saturation, gamma, hue, and sharpness. Right-click the camera and choose **Adjust image…**. The adjustments apply to every scene that uses the camera.

### Changed

- **Browser:** The button shown when hovering over an image or video on a web page now projects it with one click, without opening the download dialog. To save it or add it to a meeting or playlist, right-click the image or video itself.
- **Online room (beta):**
  - If the **Stage** or **Moderator** page loses its connection, a prominent notice says whether to check the device’s internet connection or the computer running Solin. The page reconnects on its own.
  - On the **Stage** page, a hand icon appears next to the name of each person who wants to comment.
- **OBS Studio:** When the panel is pinned to the bottom, scene thumbnails appear in a single row and use the full width. While the media scene is live, right-click another scene to choose which one to return to.

### Fixed

- **Displays on macOS:** The projection and the clock could open on the main screen instead of the selected display. Depending on the macOS Spaces settings, the main screen could also go black during projection.
- **Cropping sources in scenes:** When cropping a camera or another source by dragging its edge with `Alt` (`Option` on macOS), the picture could move or change size. Now only the cropped part is removed, and the rest stays in place.
- **Scene menu:** When right-clicking a scene in the floating panel, the menu of the source behind it could open instead of the scene menu.
- **Theme:** When switching between light and dark, some dialogs could keep the previous background, making them hard to read.
