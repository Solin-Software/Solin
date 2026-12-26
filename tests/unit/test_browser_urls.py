from pathlib import Path

import pytest

from solin.features.browser.urls import jw_url, resolve_address, wol_url


@pytest.mark.parametrize(
    ("locale", "language", "edition"),
    [
        ("en_US", "en", "r1/lp-e"),
        ("pt_BR", "pt", "r5/lp-t"),
        ("pt-BR", "pt", "r5/lp-t"),
        ("pt_PT", "pt", "r5/lp-t"),
        ("unknown", "en", "r1/lp-e"),
        ("", "en", "r1/lp-e"),
    ],
)
def test_home_pages_follow_the_interface_locale(locale, language, edition):
    assert wol_url(locale) == f"https://wol.jw.org/{language}/wol/meetings/{edition}"
    assert jw_url(locale) == f"https://www.jw.org/{language}/"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("  ", "about:blank"),
        (" http://example.org/a?b=c#d ", "http://example.org/a?b=c#d"),
        ("example.org/path", "https://example.org/path"),
        ("localhost", "https://localhost"),
        ("localhost:8000", "https://localhost:8000"),
        ("example.org:8443/path", "https://example.org:8443/path"),
        ("[::1]:8080", "https://[::1]:8080"),
        ("kingdom song", "https://www.google.com/search?q=kingdom%20song"),
        ("fé & paz?", "https://www.google.com/search?q=f%C3%A9%20%26%20paz%3F"),
        ("file types", "https://www.google.com/search?q=file%20types"),
        ("file:C:/Temp/a.html", "file:///C:/Temp/a.html"),
        ("file://C:/Temp/a.html", "file:///C:/Temp/a.html"),
        (r"C:\Temp\A #1.html", "file:///C:/Temp/A%20%231.html"),
        ("/tmp/a b.html", "file:///tmp/a%20b.html"),
        ("file:///tmp/test%20file.pdf#page=2", "file:///tmp/test%20file.pdf#page=2"),
    ],
)
def test_normalizes_typed_and_dropped_addresses_once(text, expected):
    assert resolve_address(text) == expected
    assert resolve_address(expected) == expected


def test_relative_paths_do_not_require_a_filesystem_probe(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert resolve_address("./a b.html") == (tmp_path / "a b.html").as_uri()
    assert resolve_address("~/a b.html") == (Path.home() / "a b.html").as_uri()


@pytest.mark.parametrize(
    "text",
    [
        "JaVaScript:alert(1)",
        "data:text/html,hello",
        "custom://example.org",
        "custom.app://example.org",
        "about:config",
        "file://remote/share/test",
        r"\\remote\share\test",
        "https://[broken",
        "https://bad host",
        "https://host:99999",
        "https://host\njavascript:1",
    ],
)
def test_rejects_unsafe_or_malformed_addresses(text):
    assert resolve_address(text) == ""
