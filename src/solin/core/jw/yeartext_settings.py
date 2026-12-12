from __future__ import annotations

from dataclasses import dataclass

from solin.core.foundation.constants import QSETTINGS_PREFS_APP
from solin.core.foundation.settings_keys import SettingsKey
from solin.core.foundation.settings_store import SettingsStore
from solin.core.profiles.settings import ProfileSettings


@dataclass(frozen=True, slots=True)
class YeartextSettingsStore:
    settings: SettingsStore

    @classmethod
    def for_profile_settings(
        cls,
        profile_settings: ProfileSettings,
    ) -> "YeartextSettingsStore":
        return cls(
            SettingsStore.for_namespace(
                profile_settings.organization,
                QSETTINGS_PREFS_APP,
            )
        )

    def text(self, default_api_code: str) -> tuple[str, str, str]:
        record = self.settings.value(SettingsKey.YEARLY_TEXT)
        if (
            isinstance(record, list)
            and len(record) == 3
            and all(isinstance(value, str) for value in record)
        ):
            quote, reference, api_code = record
            return quote, reference, api_code
        # Existing profiles did not record the language of their saved quote.
        return (
            self.settings.string(SettingsKey.YEARLY_QUOTE),
            self.settings.string(SettingsKey.YEARLY_REFERENCE),
            default_api_code,
        )

    def set_text(self, quote: str, reference: str, api_code: str) -> None:
        self.settings.set_value(
            SettingsKey.YEARLY_TEXT,
            [quote, reference, api_code],
            rollback_on_error=True,
        )
