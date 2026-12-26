# Licensing and third-party components

Solin is licensed under the **GNU General Public License, version 3 or, at your
option, any later version** (`GPL-3.0-or-later`). See the [license text](../LICENSE)
and [application notice](../NOTICE).

## Dependencies and content

- [OBS Studio and libobs](https://github.com/obsproject/obs-studio) and the
  [pylibobs Python binding](https://pypi.org/project/pylibobs/) use
  `GPL-2.0-or-later`. The [native builder](../tools/native/) uses a verified
  PyPI wheel and matching OBS sources. The [playback module](../native/media_playback/patches/series.json)
  and [Windows core](../native/obs_runtime/patches/series.json) have separate
  patch series. Both include the OBS license in their data directories.
- The Windows virtual camera includes Microsoft DirectShow BaseClasses and
  libyuv. See the [component versions and notices](../native/virtual_camera/THIRD_PARTY.md)
  and [vendored sources](../native/virtual_camera/third_party/).
- The online room bundles Galène, a [native bridge](../native/room/THIRD_PARTY.md)
  and a [browser protocol client](../src/solin/resources/hosted_meeting_web/protocol.LICENSE.txt).
- Qt, PySide6, SideView, codecs and other bundled components retain their
  upstream licenses. Check the versions and components in each platform build.

Third-party and user-provided content retain their respective terms. Solin's
license grants no rights to redistribute that content.

## Distributing a build

Keep the license and copyright notices for the application and its dependencies.
Provide the corresponding source as required by the applicable licenses. Use
the exact release tag, build scripts, dependency sources and modifications for
the binary being distributed. Some dependency sources live outside this repository.

Standalone builds include Solin's `LICENSE` and `NOTICE` under `licenses/solin/`,
the binding license at `runtime/pylibobs/LICENSE` and room notices under
`runtime/room/licenses/`. Linux packaging collects notices for copied system
libraries. Windows camera notices are under
`native/virtual-camera/share/licenses/solin-virtual-camera/`.

See [building the runtime](../CONTRIBUTING.md#run) and
[distribution and updates](README.md#distribution-and-updates) for the release workflow.
