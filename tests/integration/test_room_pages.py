"""Visitors read the online room pages in their own language."""

import json
import re
from html import unescape
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

import pytest

from solin.core.hosted_meeting.runtime import MeetingRuntime, MeetingRuntimeConfig, default_assets_dir
from solin.core.hub.processes import free_tcp_port
from solin.core.languages import LANGUAGES, SOURCE_LANGUAGE
from solin.features.room import pages
from solin.features.room.pages import page_texts
from tools.translations import CATALOGS, compile_sources

CODE = "b7rw5r"
PAGES = {"index.html": "", "moderator.html": "/m", "stage.html": "/s"}


@pytest.fixture(scope="module", autouse=True)
def catalogs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("catalogs")
    compile_sources(sorted(CATALOGS.glob("*.ts")), folder, drafts=True)
    with patch.object(pages, "_CATALOGS", folder):
        page_texts.cache_clear()
        yield
    page_texts.cache_clear()


@pytest.fixture(scope="module")
def room(catalogs):
    # The pages do not depend on the media server, which is absent here.
    runtime = MeetingRuntime(
        MeetingRuntimeConfig(
            slug=CODE,
            title="Hall",
            group_key=b"key",
            galene_port=free_tcp_port(),
            web_port=free_tcp_port(),
            page_texts=page_texts,
        )
    )
    runtime.start()
    yield f"http://127.0.0.1:{runtime.config.web_port}/{CODE}"
    runtime.stop()


def fetch(address, language):
    with urlopen(Request(address, headers={"Accept-Language": language}), timeout=5) as response:
        assert response.headers.get_content_type() == "text/html"
        return response.read().decode()


@pytest.mark.parametrize(("page", "path"), PAGES.items())
def test_each_visitor_receives_a_complete_page_in_their_language(room, page, path):
    for locale in LANGUAGES:
        tag = locale.replace("_", "-")
        html = fetch(room + path, tag)
        assert f'<html lang="{tag}">' in html
        assert "{{" not in html
        embedded = re.search(r'data-texts="([^"]*)"', html)
        assert embedded
        texts = json.loads(unescape(embedded[1]))
        assert texts == page_texts(page, locale)
        assert (texts == page_texts(page, SOURCE_LANGUAGE)) == (locale == SOURCE_LANGUAGE)


@pytest.mark.parametrize("page", PAGES)
def test_every_text_a_script_uses_exists(page):
    folder: Path = default_assets_dir()
    scripts = re.findall(r'/assets/([\w.]+\.js)"', (folder / page).read_text(encoding="utf-8"))
    used = {
        key
        for script in scripts
        if script != "protocol.js"
        for key in re.findall(r"\bT\.(\w+)", (folder / script).read_text(encoding="utf-8"))
    }
    assert used and used <= page_texts(page, SOURCE_LANGUAGE).keys()
