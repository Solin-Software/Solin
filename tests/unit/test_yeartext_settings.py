import uuid

from solin.core.foundation.constants import QSETTINGS_PREFS_APP
from solin.core.foundation.settings_keys import SettingsKey
from solin.core.foundation.settings_store import SettingsStore
from solin.core.jw.yeartext_settings import YeartextSettingsStore
from solin.core.profiles.settings import ProfileSettings


def _store() -> tuple[YeartextSettingsStore, SettingsStore]:
    profile_settings = ProfileSettings.for_profile_id(f"yeartext_{uuid.uuid4().hex}")
    settings = SettingsStore.for_namespace(
        profile_settings.organization,
        QSETTINGS_PREFS_APP,
    )
    return YeartextSettingsStore(settings), settings


def test_yeartext_settings_roundtrips_quote_reference_and_source_language():
    store, settings = _store()
    settings.clear()
    try:
        assert store.text("J") == ("", "", "J")

        store.set_text("Happy are those conscious of their spiritual need.", "Matthew 5:3", "E")

        assert YeartextSettingsStore(settings).text("J") == (
            "Happy are those conscious of their spiritual need.",
            "Matthew 5:3",
            "E",
        )
    finally:
        settings.clear()


def test_yeartext_settings_reads_legacy_text_until_a_new_snapshot_is_saved():
    store, settings = _store()
    try:
        settings.set_value(SettingsKey.YEARLY_QUOTE, "Previous quote")
        settings.set_value(SettingsKey.YEARLY_REFERENCE, "Previous reference")
        assert store.text("J") == ("Previous quote", "Previous reference", "J")

        store.set_text("", "", "E")

        assert store.text("J") == ("", "", "E")
    finally:
        settings.clear()
