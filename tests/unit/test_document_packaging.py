"""Check file association contracts without installing handlers on the test host."""

import configparser
import plistlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import pytest
from PySide6.QtGui import QImageReader

from scripts.configure_macos_bundle import configure_bundle
from tests.support.packaging import DOCUMENTS, export_documents

_ROOT = Path(__file__).resolve().parents[2]
_ICONS = _ROOT / "src/solin/resources/assets"
_TEMPLATES = _ROOT / "packaging/linux/appimage"


@pytest.mark.parametrize("kind", DOCUMENTS)
def test_linux_declares_document_handler(kind):
    mime_type = f"application/vnd.solin.{kind}+zip"
    desktop = configparser.ConfigParser(interpolation=None)
    desktop.read(_TEMPLATES / "com.solin.Solin.desktop")
    handlers = desktop["Desktop Entry"]
    assert "%F" in handlers["Exec"]
    assert mime_type in handlers["MimeType"].split(";")
    metadata = ET.parse(_TEMPLATES / "com.solin.Solin.appdata.xml")
    assert mime_type in {item.text for item in metadata.findall("provides/mediatype")}

    icon = mime_type.replace("/", "-")
    xml = ET.parse(_TEMPLATES / f"{icon}.xml")
    mime = xml.find(f"{{*}}mime-type[@type='{mime_type}']")
    assert mime is not None
    assert mime.find(f"{{*}}glob[@pattern='*.{DOCUMENTS[kind].extension}']") is not None
    assert mime.find("{*}sub-class-of[@type='application/zip']") is not None
    assert mime.find(f"{{*}}icon[@name='{icon}']") is not None
    assert (_ICONS / f"{kind}.svg").is_file()


def test_linux_magic_matches_exported_documents(tmp_path):
    for kind, path in export_documents(tmp_path).items():
        mime_type = f"application/vnd.solin.{kind}+zip"
        xml = ET.parse(_TEMPLATES / f"application-vnd.solin.{kind}+zip.xml")
        match = xml.find("{*}mime-type/{*}magic/{*}match/{*}match")
        assert match is not None and match.attrib["value"] == mime_type
        with ZipFile(path) as archive:
            marker = archive.infolist()[0]
            assert marker.filename == "mimetype" and marker.compress_type == ZIP_STORED
            assert archive.read(marker) == mime_type.encode()
        assert path.read_bytes().startswith(mime_type.encode(), int(match.attrib["offset"]))


@pytest.mark.parametrize("kind", DOCUMENTS)
def test_windows_offers_handler_without_taking_over_defaults(kind):
    script = (_ROOT / "packaging/windows/installer/setup.iss").read_text(encoding="utf-8-sig")
    for key, value in re.findall(r'^#define\s+(\w+)\s+"([^"]+)"', script, re.MULTILINE):
        script = script.replace("{#" + key + "}", value)
    rows = [line for line in script.splitlines() if line.startswith("Root:")]
    document = DOCUMENTS[kind]
    extension = f".{document.extension}"
    progid = document.progid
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
    assert any('"FriendlyTypeName"' in row and f'"{document.name}"' in row for row in registration)
    assert any(f"application/vnd.solin.{kind}+zip" in row for row in registration)
    assert any(r"\DefaultIcon" in row and f"{kind}.ico,0" in row for row in registration)
    assert any(r"\shell\open\command" in row and r'""{app}\Solin.exe"" ""%1""' in row for row in registration)


@pytest.mark.parametrize("kind", DOCUMENTS)
@pytest.mark.parametrize(("suffix", "size"), [(".ico", 16), ("-512.png", 512), ("-1024.png", 1024)])
def test_document_icons_decode(kind, suffix, size):
    reader = QImageReader(str(_ICONS / f"{kind}{suffix}"))
    sizes = set()
    for index in range(reader.imageCount()):
        if index:
            assert reader.jumpToImage(index)
        icon = reader.read()
        assert not icon.isNull() and icon.hasAlphaChannel()
        sizes.add((icon.width(), icon.height()))
    assert (size, size) in sizes
    if suffix == ".ico":
        assert (256, 256) in sizes


@pytest.mark.parametrize("missing", DOCUMENTS)
def test_macos_registers_types_atomically_and_idempotently(tmp_path, missing):
    app = tmp_path / "Solin.app"
    icons = app / "Contents/Resources"
    icons.mkdir(parents=True)
    plist = app / "Contents/Info.plist"
    foreign = {"LSItemContentTypes": ["public.image"]}
    original = plistlib.dumps({"CFBundleDocumentTypes": [foreign]})
    plist.write_bytes(original)
    for kind in DOCUMENTS:
        if kind != missing:
            (icons / f"{kind}.icns").write_bytes(b"icon")

    def configure():
        configure_bundle(app, short_version="1.0", bundle_version="1", minimum_system_version="14")

    with pytest.raises(FileNotFoundError):
        configure()
    assert plist.read_bytes() == original
    (icons / f"{missing}.icns").write_bytes(b"icon")
    configure()
    configure()
    info = plistlib.loads(plist.read_bytes())
    documents = info["CFBundleDocumentTypes"]
    declarations = info["UTExportedTypeDeclarations"]
    assert foreign in documents and len(documents) == len(DOCUMENTS) + 1
    assert len(declarations) == len(DOCUMENTS)
    for kind, expected in DOCUMENTS.items():
        uti = f"com.solin.{kind}"
        [handler] = [doc for doc in documents if doc["LSItemContentTypes"] == [uti]]
        [declaration] = [item for item in declarations if item["UTTypeIdentifier"] == uti]
        assert handler["CFBundleTypeIconFile"] == declaration["UTTypeIconFile"] == f"{kind}.icns"
        assert handler["CFBundleTypeName"] == declaration["UTTypeDescription"] == expected.name
        tags = declaration["UTTypeTagSpecification"]
        assert tags["public.filename-extension"] == handler["CFBundleTypeExtensions"] == [expected.extension]
        assert tags["public.mime-type"] == [f"application/vnd.solin.{kind}+zip"]
