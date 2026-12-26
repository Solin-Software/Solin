"""Check file association contracts without installing handlers on the test host."""

import configparser
import plistlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtGui import QImageReader

from scripts.configure_macos_bundle import configure_bundle
from solin.features.compositions.model import Document, Preset
from solin.features.compositions.transfer import export_preset

_ROOT = Path(__file__).resolve().parents[2]
_ICONS = _ROOT / "src/solin/resources/assets"
_MIME = "application/vnd.solin.composition+zip"


def test_linux_recognizes_exported_package_by_content_and_extension(tmp_path):
    templates = _ROOT / "packaging/linux/appimage"
    desktop = configparser.ConfigParser(interpolation=None)
    desktop.read(templates / "com.solin.Solin.desktop")
    handlers = desktop["Desktop Entry"]
    assert "%F" in handlers["Exec"]
    assert _MIME in handlers["MimeType"].split(";")
    metadata = ET.parse(templates / "com.solin.Solin.appdata.xml")
    assert _MIME in {item.text for item in metadata.findall("provides/mediatype")}

    icon = _MIME.replace("/", "-")
    xml = ET.parse(templates / f"{icon}.xml")
    mime = xml.find(f"{{*}}mime-type[@type='{_MIME}']")
    assert mime is not None
    assert mime.find("{*}glob[@pattern='*.solincomposition']") is not None
    assert mime.find(f"{{*}}icon[@name='{icon}']") is not None
    match = mime.find("{*}magic/{*}match/{*}match")
    assert match is not None and match.attrib["value"] == _MIME
    path = tmp_path / "sample.solincomposition"
    export_preset(Preset("test", "Sample", Document(())), path, tmp_path, Event())
    assert path.read_bytes().startswith(_MIME.encode(), int(match.attrib["offset"]))
    assert (_ICONS / "composition.svg").is_file()


@pytest.mark.parametrize("kind", ["playlist", "composition"])
def test_windows_offers_handler_without_taking_over_defaults(kind):
    script = (_ROOT / "packaging/windows/installer/setup.iss").read_text(encoding="utf-8-sig")
    for key, value in re.findall(r'^#define\s+(\w+)\s+"([^"]+)"', script, re.MULTILINE):
        script = script.replace("{#" + key + "}", value)
    rows = [line for line in script.splitlines() if line.startswith("Root:")]
    extension = f".solin{kind}"
    progid = f"Solin.{kind.title()}"
    handlers = [row for row in rows if rf"Software\Classes\{extension}" in row]
    assert len(handlers) == 1 and r"\OpenWithProgids" in handlers[0]
    assert f'ValueName: "{progid}"' in handlers[0]
    supported = [row for row in rows if r"\SupportedTypes" in row and f'"{extension}"' in row]
    assert len(supported) == 1
    # Inno's "none" creates the key only. Windows requires a named value, even when empty.
    for row in (handlers[0], supported[0]):
        assert "ValueType: string" in row and 'ValueData: ""' in row
    assert any(
        r"\Capabilities\FileAssociations" in row and f'"{extension}"' in row and f'"{progid}"' in row
        for row in rows
    )
    registration = [row for row in rows if rf"Software\Classes\{progid}" in row]
    assert any(f"application/vnd.solin.{kind}+zip" in row for row in registration)
    assert any(r"\DefaultIcon" in row and f"{kind}.ico,0" in row for row in registration)
    assert any(r"\shell\open\command" in row and r'""{app}\Solin.exe"" ""%1""' in row for row in registration)


@pytest.mark.parametrize(
    ("filename", "size"),
    [("composition.ico", 16), ("composition-512.png", 512), ("composition-1024.png", 1024)],
)
def test_document_icons_decode(filename, size):
    reader = QImageReader(str(_ICONS / filename))
    sizes = set()
    for index in range(reader.imageCount()):
        if index:
            assert reader.jumpToImage(index)
        icon = reader.read()
        assert not icon.isNull() and icon.hasAlphaChannel()
        sizes.add((icon.width(), icon.height()))
    assert (size, size) in sizes
    if filename.endswith(".ico"):
        assert (256, 256) in sizes


def test_macos_registers_both_types_atomically_and_idempotently(tmp_path):
    app = tmp_path / "Solin.app"
    icons = app / "Contents/Resources"
    icons.mkdir(parents=True)
    plist = app / "Contents/Info.plist"
    foreign = {"LSItemContentTypes": ["public.image"]}
    original = plistlib.dumps({"CFBundleDocumentTypes": [foreign]})
    plist.write_bytes(original)
    (icons / "playlist.icns").write_bytes(b"playlist")

    def configure():
        configure_bundle(app, short_version="1.0", bundle_version="1", minimum_system_version="14")

    with pytest.raises(FileNotFoundError):
        configure()
    assert plist.read_bytes() == original
    (icons / "composition.icns").write_bytes(b"composition")
    configure()
    configure()
    info = plistlib.loads(plist.read_bytes())
    documents = info["CFBundleDocumentTypes"]
    declarations = info["UTExportedTypeDeclarations"]
    assert foreign in documents and len(documents) == 3 and len(declarations) == 2
    for kind in ("playlist", "composition"):
        uti = f"com.solin.{kind}"
        [handler] = [doc for doc in documents if doc["LSItemContentTypes"] == [uti]]
        [declaration] = [item for item in declarations if item["UTTypeIdentifier"] == uti]
        assert handler["CFBundleTypeIconFile"] == declaration["UTTypeIconFile"] == f"{kind}.icns"
        tags = declaration["UTTypeTagSpecification"]
        assert tags["public.filename-extension"] == handler["CFBundleTypeExtensions"] == [f"solin{kind}"]
        assert tags["public.mime-type"] == [f"application/vnd.solin.{kind}+zip"]
