import json
import re
from html.parser import HTMLParser

import pytest
from PySide6.QtCore import QCoreApplication

from solin.features.receive.page import MESSAGES, render


class Page(HTMLParser):
    def __init__(self, source: str) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str | None]]] = []
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def attribute(self, tag: str, name: str) -> str:
        value = next(attributes[name] for element, attributes in self.elements if element == tag)
        assert value is not None
        return value


@pytest.fixture
def translation(monkeypatch):
    def install(translate):
        monkeypatch.setattr(QCoreApplication, "translate", lambda _context, source: translate(source))

    return install


def test_translated_markup_stays_text_and_reaches_the_script_intact(translation):
    translation(lambda source: f'<b title="x">&{source}</b>')
    source = render("pt_BR", "light")
    page = Page(source)
    assert page.attribute("html", "lang") == "pt-BR"
    assert not any(tag == "b" for tag, _attributes in page.elements)
    messages = json.loads(page.attribute("body", "data-messages"))
    assert messages == {key: f'<b title="x">&{text}</b>' for key, text in MESSAGES.items()}
    assert "$" not in re.sub(r'data-messages="[^"]*"', "", source)


def test_page_has_no_inline_code_blocked_by_its_security_policy():
    page = Page(render("en", "dark"))
    for tag, attributes in page.elements:
        assert tag != "script" or attributes.get("src")
        assert tag != "style"
        assert not any(name == "style" or name.startswith("on") for name in attributes)
