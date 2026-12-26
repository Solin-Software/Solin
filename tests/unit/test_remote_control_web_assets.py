from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from solin.core.remote_control.web_assets import RemoteControlWebAssets


def _asset_tree(root: Path, *, app_source: str = "window.shell = 'first';") -> Path:
    root.mkdir()
    (root / "scripts").mkdir()
    (root / "icons").mkdir()
    (root / "index.html").write_text(
        "<!doctype html>\n"
        '<link rel="manifest" href="./manifest.webmanifest">\n'
        '<link rel="icon" href="./icons/icon.png">\n'
        '<script type="module" src="./scripts/app.js"></script>\n'
        '<a href="./trust-certificate.cer">Certificate</a>\n',
        encoding="utf-8",
    )
    (root / "service-worker.js").write_text(
        'const revision = "__SOLIN_REMOTE_SHELL_REVISION__";\n'
        "const resources = __SOLIN_REMOTE_SHELL_RESOURCES__;\n",
        encoding="utf-8",
    )
    (root / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (root / "scripts" / "app.js").write_text(app_source, encoding="utf-8")
    (root / "icons" / "icon.png").write_bytes(b"png")
    (root / "README.md").write_text("not part of the shell", encoding="utf-8")
    return root


def _resources(worker: str) -> list[str]:
    match = re.search(r"const resources = (?P<resources>\[.*?\]);", worker, re.DOTALL)
    assert match is not None
    return json.loads(match.group("resources"))


def test_shell_revision_is_content_and_installation_scoped(tmp_path: Path) -> None:
    first_root = _asset_tree(tmp_path / "first")
    identical_root = _asset_tree(tmp_path / "identical")
    changed_root = _asset_tree(tmp_path / "changed", app_source="window.shell = 'second';")

    first = RemoteControlWebAssets(
        first_root,
        installation_id="installation-a",
        url_prefix="/remote",
    )
    identical = RemoteControlWebAssets(
        identical_root,
        installation_id="installation-a",
        url_prefix="/remote",
    )
    another_installation = RemoteControlWebAssets(
        identical_root,
        installation_id="installation-b",
        url_prefix="/remote",
    )
    changed = RemoteControlWebAssets(
        changed_root,
        installation_id="installation-a",
        url_prefix="/remote",
    )

    assert re.fullmatch(r"[a-f0-9]{32}", first.revision)
    assert identical.revision == first.revision
    assert another_installation.revision != first.revision
    assert changed.revision != first.revision


def test_rendered_shell_uses_versioned_assets_and_keeps_dynamic_routes_stable(
    tmp_path: Path,
) -> None:
    assets = RemoteControlWebAssets(
        _asset_tree(tmp_path / "assets"),
        installation_id="installation-a",
        url_prefix="/remote",
    )

    index = assets.render_index_html().decode("utf-8")
    worker = assets.service_worker.decode("utf-8")
    versioned_prefix = f"/remote/_assets/{assets.revision}"

    assert f"{versioned_prefix}/scripts/app.js" in index
    assert 'href="./manifest.webmanifest"' in index
    assert json.loads(assets.render_manifest())["start_url"] == "/remote/"
    assert f"{versioned_prefix}/icons/icon.png" in index
    assert 'href="./trust-certificate.cer"' in index
    assert "__SOLIN_REMOTE_" not in index
    assert "__SOLIN_REMOTE_" not in worker
    assert _resources(worker) == [
        f"./_assets/{assets.revision}/icons/icon.png",
        f"./_assets/{assets.revision}/scripts/app.js",
    ]

    versioned = assets.resolve_versioned(f"_assets/{assets.revision}/scripts/app.js")
    assert versioned == (tmp_path / "assets" / "scripts" / "app.js").resolve()
    assert assets.resolve_versioned("_assets/outdated/scripts/app.js") is None
    assert assets.resolve_versioned(f"_assets/{assets.revision}/README.md") is None
    assert assets.resolve_versioned(f"_assets/{assets.revision}/../index.html") is None


def test_media_shell_shares_scenes_glyph_with_the_desktop() -> None:
    root = Path(__file__).resolve().parents[2] / "src/solin/resources/remote_control"
    assets = RemoteControlWebAssets(
        root / "media",
        shared_root=root / "shared",
        installation_id="installation-a",
        url_prefix="/remote/K7M4/media",
    )
    index = assets.render_index_html().decode()
    symbol = re.search(r'<symbol id="icon-nav-scenes"[^>]*>(.*?)</symbol>', index)
    assert symbol is not None and symbol[1]
    assert 'href="#icon-nav-scenes"' in index


def test_shell_templates_fail_closed_when_required_placeholders_are_missing(
    tmp_path: Path,
) -> None:
    root = _asset_tree(tmp_path / "assets")
    (root / "service-worker.js").write_text("self.addEventListener('fetch', () => {});", "utf-8")

    with pytest.raises(ValueError, match="must contain exactly one"):
        RemoteControlWebAssets(
            root,
            installation_id="installation-a",
            url_prefix="/remote",
        )


def test_index_fails_closed_for_unknown_local_assets(tmp_path: Path) -> None:
    root = _asset_tree(tmp_path / "assets")
    with (root / "index.html").open("a", encoding="utf-8") as stream:
        stream.write('<script src="./missing.js"></script>')

    with pytest.raises(ValueError, match="unknown asset: missing.js"):
        RemoteControlWebAssets(
            root,
            installation_id="installation-a",
            url_prefix="/remote",
        )


def test_shared_root_maps_app_and_shared_trees_with_1_to_1_relative_imports(
    tmp_path: Path,
) -> None:
    shared_root = tmp_path / "shared"
    (shared_root / "styles").mkdir(parents=True)
    (shared_root / "scripts").mkdir(parents=True)
    (shared_root / "styles" / "tokens.css").write_text(":root {}", encoding="utf-8")
    (shared_root / "scripts" / "api.js").write_text("export const ok = true;\n", encoding="utf-8")

    app_root = tmp_path / "timer"
    (app_root / "scripts").mkdir(parents=True)
    (app_root / "icons").mkdir(parents=True)
    (app_root / "index.html").write_text(
        "<!doctype html>\n"
        '<link rel="stylesheet" href="../shared/styles/tokens.css">\n'
        '<link rel="manifest" href="./manifest.webmanifest">\n'
        '<link rel="icon" href="./icons/icon.png">\n'
        '<script type="module" src="./scripts/app.js"></script>\n'
        '<a href="/remote/trust-certificate.cer">Certificate</a>\n',
        encoding="utf-8",
    )
    (shared_root / "service-worker.js").write_text(
        'const revision = "__SOLIN_REMOTE_SHELL_REVISION__";\n'
        "const resources = __SOLIN_REMOTE_SHELL_RESOURCES__;\n",
        encoding="utf-8",
    )
    (app_root / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (app_root / "scripts" / "app.js").write_text(
        'import { ok } from "../../shared/scripts/api.js";\nconsole.log(ok);\n',
        encoding="utf-8",
    )
    (app_root / "icons" / "icon.png").write_bytes(b"png")

    assets = RemoteControlWebAssets(
        app_root,
        shared_root=shared_root,
        installation_id="installation-a",
        url_prefix="/remote/K7M4/timer",
    )
    index = assets.render_index_html().decode("utf-8")
    worker = assets.service_worker.decode("utf-8")
    rev = assets.revision

    assert f"/remote/K7M4/timer/_assets/{rev}/shared/styles/tokens.css" in index
    assert f"/remote/K7M4/timer/_assets/{rev}/app/scripts/app.js" in index
    assert 'href="/remote/trust-certificate.cer"' in index
    assert _resources(worker) == [
        f"./_assets/{rev}/app/icons/icon.png",
        f"./_assets/{rev}/app/scripts/app.js",
        f"./_assets/{rev}/shared/scripts/api.js",
        f"./_assets/{rev}/shared/styles/tokens.css",
    ]

    assert (
        assets.resolve_versioned(f"_assets/{rev}/app/scripts/app.js")
        == (app_root / "scripts" / "app.js").resolve()
    )
    assert (
        assets.resolve_versioned(f"_assets/{rev}/shared/scripts/api.js")
        == (shared_root / "scripts" / "api.js").resolve()
    )
    assert assets.resolve_versioned(f"_assets/{rev}/other/scripts/api.js") is None
    assert assets.resolve_versioned(f"_assets/{rev}/shared/../timer/index.html") is None
    assert assets.resolve_unversioned("shared/service-worker.js") is None

    (shared_root / "scripts" / "api.js").write_text("export const ok = 2;\n", encoding="utf-8")
    updated = RemoteControlWebAssets(
        app_root,
        shared_root=shared_root,
        installation_id="installation-a",
        url_prefix="/remote/K7M4/timer",
    )
    assert updated.revision != rev


def _pwa(scope: str, *, internet: bool) -> RemoteControlWebAssets:
    root = Path(__file__).resolve().parents[2] / "src/solin/resources/remote_control"
    return RemoteControlWebAssets(
        root / scope,
        shared_root=root / "shared",
        installation_id="test",
        url_prefix=f"/remote/K7M4/{scope}",
        internet=internet,
    )


@pytest.mark.parametrize("scope", ["media", "timer"])
@pytest.mark.parametrize("internet", [False, True])
def test_pwa_login_is_opt_in_and_only_local_shells_offer_device_setup(scope, internet):
    index = _pwa(scope, internet=internet).render_index_html().decode()
    assert ('href="../setup/"' in index) != internet
    checkbox = re.search(r'<input [^>]*name="staySignedIn"[^>]*>', index)
    assert checkbox and 'type="checkbox"' in checkbox[0] and "checked" not in checkbox[0]


@pytest.mark.parametrize("scope", ["media", "timer"])
def test_install_icons_follow_transport_without_changing_app_identity(scope):
    prefix = f"/remote/K7M4/{scope}/"
    local, public = (_pwa(scope, internet=mode) for mode in (False, True))
    assert local.revision != public.revision

    def installed(assets: RemoteControlWebAssets):
        manifest = json.loads(assets.render_manifest(name="Hall"))
        index = assets.render_index_html().decode()
        links = dict(re.findall(r'<link rel="(icon|apple-touch-icon)"[^>]*href="([^"]+)"', index))
        icons = manifest.pop("icons")
        assert links["icon"] in {icon["src"] for icon in icons}
        urls = {(icon["purpose"], icon["sizes"]): icon["src"] for icon in icons}
        urls["touch", "180x180"] = links["apple-touch-icon"]
        files = {}
        for key, url in urls.items():
            relative = url.removeprefix(prefix)
            path = assets.resolve_versioned(relative)
            assert path and f'"./{relative}"' in assets.service_worker.decode()
            files[key] = path
        return manifest, files

    local_manifest, originals = installed(local)
    public_manifest, badged = installed(public)
    assert local_manifest == public_manifest
    assert originals.keys() == badged.keys()
    for assets in (local, public):
        images = re.findall(r'<img [^>]*src="([^"]+/icons/[^"]+)"', assets.render_index_html().decode())
        assert images
        assert all(
            assets.resolve_versioned(url.removeprefix(prefix)) == originals["any", "192x192"]
            for url in images
        )
    for key, original in originals.items():
        assert original.read_bytes() != badged[key].read_bytes()
        assert badged[key].name not in local.service_worker.decode()
