"""Desktop tests opt into explicit network responses only."""

import pytest

from solin.core.jw import languages, transport


@pytest.fixture(autouse=True)
def offline_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    def offline(url: str, **_: object):
        raise OSError("Offline desktop test")

    monkeypatch.setattr(transport, "open_resource", offline)
    monkeypatch.setattr(
        languages,
        "read_json",
        lambda url: {
            "languages": [
                {"code": "E", "vernacular": "English", "locale": "en"},
                {"code": "T", "vernacular": "Português", "locale": "pt"},
                {"code": "ASL", "vernacular": "American Sign Language", "isSignLanguage": True},
            ]
        },
    )
