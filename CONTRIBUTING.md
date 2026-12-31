# Contributing to Solin

For a packaged release, see [Installing Solin](docs/installation.md).
For a code change, start with the relevant [technical reference](docs/README.md)
and inspect the callers and tests for the behavior you plan to change.
See [Translation](docs/README.md#translation) for UI catalogs and locale support.
For user-facing instructions and screenshots, see the [public guide and FAQ](docs/public/README.md).

## Run

Use [uv](https://docs.astral.sh/uv/) from the checkout root. For media, first install Git, a native C/C++ toolchain, CMake 3.28+ and the Qt 6.12.1 development SDK matching PySide6 and the target architecture. Set `CMAKE_PREFIX_PATH` to the Qt SDK prefix containing `lib/cmake/Qt6`. See [platform requirements](native/media_playback/README.md) and the [Quality workflow](.github/workflows/quality.yml) for Linux packages and the pinned SDK setup. On Linux, video preview requires X11 or XWayland, EGL and DMA-BUF.

```sh
uv run --locked python -m tools.native prepare
uv run solin
```

uv creates `.venv` on first use and keeps it in sync with [pyproject.toml](pyproject.toml) and [uv.lock](uv.lock). Solin targets Python 3.13.x. PyObjC is installed on macOS only. Use `uv run --locked solin` to reject a stale lockfile or `uv run python -m solin` to see console output on Windows.

The [builder](tools/native/__main__.py) verifies pinned inputs, applies the [playback](native/media_playback/) and [Windows core](native/obs_runtime/) patches, runs native contract checks and stages the private runtime in `build/runtime`. Close the app before rebuilding. Repeat preparation after native, patch, SDK or runtime changes. For subsequent launches use only `uv run solin`. The shell can run without preparation. Audio/video import needs the [extractor](native/media_extract/) and playback needs the sidecar runtime. `prepare --skip-surface` omits the Qt build and preserves any existing surface.

Edit [branding SVGs](src/solin/resources/assets/) to change app, document or remote icons. Edit the [TS catalogs](src/solin/ui/i18n/) to change translations. The [wheel hook](tools/resources.py) generates the ignored PNG, ICO and QM files on editable installs and packages them in wheels. `uv run` and `uv sync` track the sources and generators. To restore deleted outputs without rebuilding native components, run `uv run --locked python -m tools.resources`. When upgrading PySide6, align the `pyside6-essentials` build requirement in [pyproject.toml](pyproject.toml).

The `native` dependency group locks the official [pylibobs](https://pypi.org/project/pylibobs/) wheels. The builder reads the target wheel URL and SHA-256 from `uv.lock` and stages the binding directly in the private runtime. The default environment needs no separate installation. When upgrading, align the pin with the [OBS version](tools/native/inputs.py), update the [source digest](tools/native/obs_sources.py), review both patch series and regenerate the lock.

Pass `--native-frame` to use the system title bar and a separate Back strip. Use `uv build --no-sources` to build the source distribution and wheel, including QML, translations, and icons. The native runtime is a separate build artifact. For an installed wheel set `SOLIN_RUNTIME` to the absolute path of its prepared runtime directory.

**Already have an environment?** Activate it, set `PYTHONPATH` to `src` for the current shell and run `python -m tools.resources` to generate icons and translations, then `python -m solin`. Repeat the first command after changing their sources. In PowerShell use `$env:PYTHONPATH = "src"`. In a POSIX shell use `export PYTHONPATH=src`. Run the Python commands below without the `uv run --locked` prefix. Keep shared environments separate from project synchronization.

## Python environments

Declare direct dependencies and development groups in [pyproject.toml](pyproject.toml). Commit [uv.lock](uv.lock) with dependency changes. Install uv separately from environments that it manages. An exact sync can remove packages outside the selected groups.

| Task | Environment |
| --- | --- |
| Develop | `uv sync --locked` installs the editable application and the default `dev` group, including checks, Pyright and benchmark tools. |
| Static checks | `uv sync --locked --only-group checks` installs Ruff, pytest and packaging without Qt. |
| Release automation | `uv sync --locked --only-group release` installs version and HTTP tools without the desktop app. |
| Native packaging | `uv sync --locked --no-default-groups --group build` installs the application, compiler, image and compression tools, smoke tests and release tools. It includes Meson and Ninja on Windows and macOS. Linux uses the distribution packages. |

Use separate environments for these profiles. Set `UV_PROJECT_ENVIRONMENT` to a dedicated directory when sharing a checkout. To execute a command in a previously synced profile without changing its groups, use `uv run --no-sync`.

Run Ruff and Pyright from the repository root. [One configuration](pyproject.toml) covers the Python sources, tests, benchmarks, tools and release scripts. Keep Python helpers in visible source directories, including [native build tools](tools/native/), so Pyright discovers them. CI checks platform-specific branches using the corresponding runner.

The [CI setup action](.github/actions/setup-environment/action.yml) selects Python and uv and rejects stale locks. Quality builds a wheel from the source distribution and runs tests against that installed wheel. GitHub Actions reads `requires-python` from `pyproject.toml` and selects the latest compatible stable patch available for each runner. The resolved version is part of the dependency and native build cache keys. The native builds and macOS bundle share the [deployment target](src/solin/core/releases/manifest.py) for Intel and Apple silicon. It follows the [Qt 6.12 supported platforms](https://doc.qt.io/qt-6.12/supported-platforms.html).

When updating a dependency, change its direct constraint where needed, run `uv lock --upgrade-package <name>`, review the lock diff and run [verification](#verification). Check platform-specific wheels, minimum OS versions and native integration before shipping Qt or PyObjC updates.

## Verification

Run from the root. Keep the dependency lock synchronized with pyproject changes.

```sh
uv lock --check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pyright
uv run --locked python tools/qt.py
uv run --locked python -m pytest
```

| Suite | Scope |
| --- | --- |
| [unit](tests/unit) | Domain rules, release metadata and change classification |
| [integration](tests/integration) | Persistence, model notifications, lifetimes and artwork |
| [ui](tests/ui) | QML interaction, navigation, media and settings |
| [platform](tests/platform) | Native frame behavior, surface recreation and rollback |
| [support](tests/support) | Shared window fixtures, temporary profile databases and dynamic QML access |

For Qt tests, use [owned and dispose](tests/support/qt.py) for fixture roots on their owning thread. Register roots before worker shutdown callbacks so workers finish first. Keep fake clocks independent of test cases. Use [signal waits](tests/support/signals.py) for asynchronous assertions. Deadlines and receivers must be released even when a traceback keeps a test alive. Avoid relying on Python garbage collection to destroy Qt objects.

For QML windows, use [create_component_window](tests/support/window_case.py) with a `QQmlComponent` after registering its engine for cleanup. For windows loaded by `QQmlApplicationEngine`, register `WindowTestCase.dispose_engine` instead. Both paths release pending delegates while their actions and QML contexts still exist.

Use `python -m pytest tests/ui/test_playback.py` in an active environment to isolate playback. With a prepared runtime and a visible hardware-accelerated desktop, set `SOLIN_TEST_GPU=1` and run `python -m pytest tests/ui/test_trim_dialog.py tests/integration/test_video_surface.py tests/integration/test_content_frames.py tests/integration/test_scene_compositor.py tests/integration/test_window_capture.py tests/platform/test_graphics_runtime.py tests/integration/test_scene_program.py tests/integration/test_virtual_camera_output.py` to check private trim playback, pixel channels across paused reattachment and resize, projected framing while the editor is closed, and operation without an editor window. The window capture probe opens a disposable colored window on Windows, macOS or X11, terminates its process and verifies reconnection by reading back pixels. The graphics probe also checks loss and reconnection through the QML editor surface. Both window probes skip on macOS without existing Screen Recording access. For the Windows program delivery probes, first build the [isolated DirectShow test binaries](native/virtual_camera/README.md) with `python -m tools.native virtual-camera`. Registration is unnecessary for these checks. The GPU tests use pixel readback only for verification. Set `SOLIN_TEST_BROWSER=1` on a native desktop with the updated SideView and run `python -m pytest tests/ui/test_browser.py` to exercise local pages and site-scoped reload. Set both flags to verify hidden casting and cropping. [CI](.github/workflows/quality.yml) runs against installed packages on Windows and macOS and uses the offscreen backend on Linux. The offscreen run cannot validate native desktop integration. Check skipped cases before claiming platform coverage.

Run `python -m pytest tests/ui/test_projection_windows.py::DisplayConnectionTests` on an extended desktop to verify actual window placement. These tests use all secondary displays. Quality runs them separately with virtual displays on Cocoa and X11. The [macOS helper](tests/support/virtual_display.m) uses private CoreGraphics interfaces only on disposable test runners. Set `SOLIN_TEST_SECONDARIES` to require an exact secondary display count instead of skipping on a single screen.

For manual verification, exercise small and wide windows, focus transfer, language and theme changes, scrolling up to dividers, audio resume and history restoration. On Windows check caption buttons, drag, double click, resize and Snap across monitor scales. On macOS check full-screen transitions, VoiceOver labels after language changes and restoration of the system appearance. On Linux check the desktop window manager and the separate Back strip.

See [AGENTS.md](AGENTS.md) for project conventions and [the desktop skill](.agents/skills/solin-desktop/SKILL.md) for task-specific entry points.

## Pull requests

Keep the change focused. Describe the user scenario, the expected behavior
and the checks you ran in the [pull request template](.github/pull_request_template.md).
Mention any platform or hardware you could not check. Update the relevant
documentation when a public contract changes.

[Quality](.github/workflows/quality.yml) validates the desktop package. [Distribution](docs/README.md#distribution-and-updates) uses the same lock for all native installers. [CalVer](src/solin/version.py) supplies both package and release versions. Qualify each target on a disposable runner before shipping.
