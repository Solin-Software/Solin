import pytest

from solin.features.receive.uploads import ACCEPT, MAX_FILE_BYTES, refusal, safe_name


@pytest.mark.parametrize(
    ("offered", "expected"),
    [
        ("Férias 2026 (1).MP4", "Férias 2026 (1).mp4"),
        ("../../outside.png", "outside.png"),
        ("C:\\Windows\\system.ini\\a.jpg", "a.jpg"),
        ("photo.jpg:stream.exe", "photo.jpg_stream.exe"),
        ("con.jpg", "_con.jpg"),
        ("LPT1.final.pdf", "_LPT1.final.pdf"),
        ("trailing . .mp3", "trailing.mp3"),
        ("line\nbreak\u202egpj.png", "line_break_gpj.png"),
        ("...", "file"),
        ("", "file"),
        ("e\u0301.png", "é.png"),
    ],
)
def test_offered_names_are_valid_in_one_folder(offered, expected):
    assert safe_name(offered) == expected


def test_long_names_keep_the_extension_within_filesystem_limits():
    name = safe_name("日" * 400 + ".jpeg")
    assert name.endswith("日.jpeg")
    assert len(name.encode()) <= 255


@pytest.mark.parametrize(
    ("name", "size", "office", "reason"),
    [
        ("a.mp4", 1, False, ""),
        ("a.solinplaylist", 1, False, ""),
        ("a.docx", 1, False, "type"),
        ("a.docx", 1, True, ""),
        ("a.exe", 1, True, "type"),
        ("a", 1, True, "type"),
        ("a.heic", 1, False, "heic"),
        ("a.png", 0, False, "empty"),
        ("a.mkv", MAX_FILE_BYTES, False, ""),
        ("a.mkv", MAX_FILE_BYTES + 1, False, "large"),
    ],
)
def test_refusal_names_the_reason(name, size, office, reason):
    assert refusal(name, size, office=office) == reason


def test_picker_asks_ios_for_jpeg_pictures():
    kinds = ACCEPT.split(",")
    assert kinds[0] == "image/jpeg"
    assert not {"image/*", "image/heic", "image/heif", ".heic"} & set(kinds)
