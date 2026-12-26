"""Storage contracts for per-profile inboxes and app-wide update settings."""

from dataclasses import replace

import pytest

from solin.core.external_links import action_url
from solin.features.distribution import notices, storage
from solin.features.profiles.repository import ProfileRepository


def test_empty_broken_and_untrusted_content():
    entry = {
        "id": "welcome",
        "content": {"T": {"title": "Título"}, "E": {"title": "Hello"}},
        "action": {"url": "file:///secret"},
    }
    payload = {"notifications": [None, {}, entry, entry, {"id": "bad", "content": {"E": {}}}]}
    (result,) = notices.parse(payload, "T")
    assert result.title == "Título" and not result.url
    assert notices.parse(payload, "S")[0].title == "Hello"
    assert notices.parse({"notifications": []}, "E") == ()
    with pytest.raises(ValueError):
        notices.parse({"notifications": "missing"}, "E")
    assert action_url("https://example.org/notes")
    for url in ("https://[", "https://host@other", "https://a:wrong", "javascript:alert(1)", "https://a\\b"):
        assert not action_url(url)


def test_newest_valid_deliveries_are_retained(monkeypatch):
    monkeypatch.setattr(notices, "LIMIT", 2)
    entries = [{"id": n, "content": {"E": {"title": str(n)}}} for n in range(3)]
    items = notices.parse({"notifications": [*entries, None]}, "E")
    assert [item.key for item in items] == ["2", "1"]


def test_profile_isolation_retention_and_refresh_during_read(tmp_path, monkeypatch):
    path = tmp_path / "profiles.db"
    store = ProfileRepository(path)
    try:
        a = store.create("A")
        b = store.create("B")
        first = notices.Notice("one", "info", "One", "", "", "")
        second = replace(first, key="two")
        third = replace(first, key="three")
        monkeypatch.setattr(storage, "LIMIT", 2)
        storage.inbox(path, a, incoming=(first,))
        storage.inbox(path, b, incoming=(first,))
        rows = storage.inbox(path, a, incoming=(second, replace(first, title="Updated")), read=("one",))
        assert [(r["key"], r["seen"]) for r in rows] == [("two", 0), ("one", 1)]
        assert rows[1]["title"] == "Updated"
        assert not storage.inbox(path, b)[0]["seen"]
        assert [r["key"] for r in storage.inbox(path, a, incoming=(third,))] == ["three", "two"]
        store.remove(a)
        assert storage.inbox(path, a) == []
        assert len(storage.inbox(path, b)) == 1
    finally:
        store.close()


def test_channel_and_history_are_independent_and_persistent(tmp_path):
    path = tmp_path / "profiles.db"
    store = ProfileRepository(path)
    store.create("Test")
    store.close()
    initial = storage.settings(path)
    storage.settings(path, beta=not initial.beta)
    storage.settings(path, history=True)
    assert storage.settings(path) == replace(initial, beta=not initial.beta, history_beta=True)
