<p align="center">
  <img src="docs/assets/solin-banner.svg" alt="Solin — Open-source media management and presentation" width="100%">
</p>

<p align="center">
  <a href="https://github.com/Solin-Software/Solin/releases/latest"><img src="docs/assets/download-windows.svg" alt="Download for Windows, 64-bit" width="220" height="64"></a>
  <a href="https://github.com/Solin-Software/Solin/releases/latest"><img src="docs/assets/download-macos.svg" alt="Download for macOS, Apple Silicon or Intel" width="220" height="64"></a>
  <a href="https://github.com/Solin-Software/Solin/releases/latest"><img src="docs/assets/download-linux.svg" alt="Download for Linux, 64-bit AppImage" width="220" height="64"></a>
</p>

<p align="center">
  <a href="https://solin.run/">Website</a> ·
  <a href="#download">Download</a> ·
  <a href="https://solin.run/guide/">User guide</a> ·
  <a href="#for-contributors">Contribute</a>
</p>

---

Solin is a free, open-source desktop application for managing audio, video, and
visual presentation. It brings meeting preparation,
JW.org media, playlists, projection, and live scenes into one workspace on
Windows, macOS, and Linux.

## Download

| Platform | Download | Requirements |
| --- | --- | --- |
| Windows | `Solin-<version>-windows-x86_64.exe` | Windows 10 version 1809 or newer on 64-bit Intel/AMD |
| macOS · Apple Silicon | `Solin-<version>-macos-arm64.dmg` | macOS 14.4 or newer on Apple silicon |
| macOS · Intel | `Solin-<version>-macos-x86_64.dmg` | macOS 14.4 or newer on Intel |
| Linux | `Solin-<version>-linux-x86_64.AppImage` | 64-bit Intel/AMD with glibc 2.43+ |

See the [installation guide](docs/installation.md) for installation
steps. For beta versions and release notes, browse
[all releases](https://github.com/Solin-Software/Solin/releases).

## Features

| Workflow | What you can do |
| --- | --- |
| Prepare | Browse meeting media, songs, Original Songs, and other JW.org videos. Add [Bible audio](docs/README.md#bible-audio) or create a [Bible video](docs/README.md#bible-video) with synchronized text. Organize local files into reusable playlists. |
| Present | Play media, import documents as static pages and [project Bible passages](docs/README.md#bible-projection) with built-in or personal themes on a separate display. |
| Compose | Combine cameras, media and application windows (Windows, macOS and X11) in scenes, switch with transitions and record. Create still images with text and artwork in Compositions. |
| Coordinate | Use meeting timers and separate profiles. Integrate with OBS and Zoom for setups that need them. |
| Collaborate | Link a shared folder, keep a local cache, and exchange playlist archives. Host an online room and spotlight participants. |
| Control remotely | Browse meetings and playlists, control playback, switch scenes, manage the virtual camera and recording, and view or control the meeting timer from another device on your local network. |

Office document conversion requires LibreOffice. Linked folders use your
existing folder-sync service. Camera and meeting-app integrations depend on
your operating system and setup. Test them before the meeting.

## Help and user guides

| Resource | What you will find |
| --- | --- |
| [Installation guide](docs/installation.md) | Install Solin and resolve first-launch problems |
| [User guide](https://solin.run/guide/) | Setup and everyday use |
| [FAQ](https://solin.run/faq/) | Answers to common questions |
| [About Solin](https://solin.run/about/) | The project and its purpose |
| [Releases](https://github.com/Solin-Software/Solin/releases) | Published versions and their changes |

Start with installation, then follow the user guide to configure Solin and
prepare your meeting. You can prepare local and downloaded media for offline use.
Browsing JW.org, downloading new media and checking for updates require an
internet connection.

To report a problem or suggest an improvement, check
[existing issues](https://github.com/Solin-Software/Solin/issues?q=is%3Aissue),
then [open an issue](https://github.com/Solin-Software/Solin/issues/new/choose).
The forms help you include the details needed to investigate a bug or discuss
a suggestion. Remove private information from logs and screenshots before
sharing them.

## For contributors

Documentation improvements, translations, bug fixes, and focused pull requests
are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md) for environment setup,
running from source, validation, and the review workflow.

For implementation details, see the [technical reference](docs/README.md),
[architecture decisions](docs/adr/README.md) and
[release notes guide](docs/release-notes/README.md).

## License

Solin is licensed under the **GNU General Public License, version 3 or, at your
option, any later version** (`GPL-3.0-or-later`). See [LICENSE](LICENSE) for the
official license text and [NOTICE](NOTICE) for the application notice.

[Third-party components and content](docs/licensing.md) retain their respective licenses and terms.
