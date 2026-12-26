"""Shipped interface languages and their external publication identifiers."""

from dataclasses import dataclass
from types import MappingProxyType

from PySide6.QtCore import QLocale


@dataclass(frozen=True, slots=True)
class Language:
    label: str
    aliases: str
    catalog: str
    jw_path: str
    wol_edition: str
    media_code: str


SOURCE_LANGUAGE = "en_US"
LANGUAGES = MappingProxyType(
    {
        "de_DE": Language(
            label="Deutsch",
            aliases="German Germany alemão Alemanha",
            catalog="qml_de",
            jw_path="de",
            wol_edition="r10/lp-x",
            media_code="X",
        ),
        SOURCE_LANGUAGE: Language(
            label="English",
            aliases="United States inglês Estados Unidos",
            catalog="qml_en",
            jw_path="en",
            wol_edition="r1/lp-e",
            media_code="E",
        ),
        "es_ES": Language(
            label="Español",
            aliases="Spanish espanhol",
            catalog="qml_es",
            jw_path="es",
            wol_edition="r4/lp-s",
            media_code="S",
        ),
        "fr_FR": Language(
            label="Français",
            aliases="French France francês França",
            catalog="qml_fr",
            jw_path="fr",
            wol_edition="r30/lp-f",
            media_code="F",
        ),
        "id_ID": Language(
            label="Indonesia",
            aliases="Indonesian Bahasa indonésio",
            catalog="qml_id",
            jw_path="id",
            wol_edition="r25/lp-in",
            media_code="IN",
        ),
        "it_IT": Language(
            label="Italiano",
            aliases="Italian Italy Itália",
            catalog="qml_it",
            jw_path="it",
            wol_edition="r6/lp-i",
            media_code="I",
        ),
        "sw_TZ": Language(
            label="Kiswahili",
            aliases="Swahili suaíli",
            catalog="qml_sw",
            jw_path="sw",
            wol_edition="r13/lp-sw",
            media_code="SW",
        ),
        "nl_NL": Language(
            label="Nederlands",
            aliases="Dutch Netherlands holandês Holanda",
            catalog="qml_nl",
            jw_path="nl",
            wol_edition="r18/lp-o",
            media_code="O",
        ),
        "pl_PL": Language(
            label="Polski",
            aliases="Polish Poland polonês Polônia",
            catalog="qml_pl",
            jw_path="pl",
            wol_edition="r12/lp-p",
            media_code="P",
        ),
        "pt_BR": Language(
            label="Português (Brasil)",
            aliases="Brazilian Portuguese Brazil",
            catalog="qml_pt",
            jw_path="pt",
            wol_edition="r5/lp-t",
            media_code="T",
        ),
        "fi_FI": Language(
            label="Suomi",
            aliases="Finnish Finland finlandês Finlândia",
            catalog="qml_fi",
            jw_path="fi",
            wol_edition="r16/lp-fi",
            media_code="FI",
        ),
        "sv_SE": Language(
            label="Svenska",
            aliases="Swedish Sweden sueco Suécia",
            catalog="qml_sv",
            jw_path="sv",
            wol_edition="r14/lp-z",
            media_code="Z",
        ),
        "fil_PH": Language(
            label="Tagalog",
            aliases="Filipino Philippines Filipinas tl",
            catalog="qml_fil",
            jw_path="tl",
            wol_edition="r27/lp-tg",
            media_code="TG",
        ),
        "ru_RU": Language(
            label="Русский",
            aliases="Russian Russia russo Rússia",
            catalog="qml_ru",
            jw_path="ru",
            wol_edition="r2/lp-u",
            media_code="U",
        ),
        "uk_UA": Language(
            label="Українська",
            aliases="Ukrainian Ukraine ucraniano Ucrânia",
            catalog="qml_uk",
            jw_path="uk",
            wol_edition="r15/lp-k",
            media_code="K",
        ),
        "ja_JP": Language(
            label="日本語",
            aliases="Japanese Japan japonês Japão",
            catalog="qml_ja",
            jw_path="ja",
            wol_edition="r7/lp-j",
            media_code="J",
        ),
        "zh_CN": Language(
            label="简体中文",
            aliases="Simplified Chinese Mandarin China chinês simplificado mandarim",
            catalog="qml_zh",
            jw_path="cmn-Hans",
            wol_edition="r23/lp-chs",
            media_code="CHS",
        ),
        "ko_KR": Language(
            label="한국어",
            aliases="Korean Korea coreano Coreia",
            catalog="qml_ko",
            jw_path="ko",
            wol_edition="r8/lp-ko",
            media_code="KO",
        ),
    }
)


def media_language_label(code: str) -> str:
    """Name a publication in a shipped interface language, even offline."""
    name = media_locale(code)
    return LANGUAGES[name].label if name else code


def media_locale(code: str) -> str:
    """Find the shipped locale of a publication language, or an empty string."""
    return next((name for name, locale in LANGUAGES.items() if locale.media_code == code), "")


def accepted_locale(header: str) -> str:
    """Choose the interface language for an HTTP Accept-Language header."""
    preferences: list[tuple[float, str, int]] = []
    refused: dict[str, int] = {}
    reject_fallback = False
    for item in header.split(","):
        tag, _, quality = item.partition(";")
        try:
            weight = float(quality.strip().removeprefix("q=") or 1)
        except ValueError:
            continue
        tag = tag.strip().replace("_", "-")
        if tag == "*" and weight == 0:
            reject_fallback = True
            continue
        if not (locale := supported_locale(tag)):
            continue

        specificity = _match_specificity(tag, locale)
        if weight == 0 and specificity:
            refused[locale] = max(specificity, refused.get(locale, 0))
        elif weight > 0:
            preferences.append((weight, locale, specificity))

    allowed = (
        (weight, locale)
        for weight, locale, specificity in preferences
        if specificity > refused.get(locale, 0 if reject_fallback else -1)
    )
    return max(allowed, key=lambda preference: preference[0], default=(0, SOURCE_LANGUAGE))[1]


def _match_specificity(tag: str, locale: str) -> int:
    """Rank a shipped variant above its language and an unmatched regional fallback."""
    _, separator, suffix = tag.partition("-")
    if not separator:
        return 1
    # Canonicalize the language alias without letting Qt replace an unsupported region.
    language = locale.partition("_")[0]
    requested = f"{language}-{suffix}".casefold()
    return 2 if any(name.casefold() == requested for name in QLocale(locale).uiLanguages()) else 0


def supported_locale(tag: str) -> str:
    """Find the shipped locale of an external language tag, or an empty string."""
    # Qt maps former tags that browsers and older profiles still carry, such as "tl" and "in".
    return _shipped_locale(QLocale(tag).name())


def resolve_locale(locale: str) -> str:
    """Prefer the exact locale, then the first shipped variant, then the source language."""
    return _shipped_locale(locale) or SOURCE_LANGUAGE


def _shipped_locale(locale: str) -> str:
    tag = locale.replace("-", "_").casefold()
    for code in LANGUAGES:
        if code.casefold() == tag:
            return code
    language = tag.partition("_")[0]
    return next((code for code in LANGUAGES if code.partition("_")[0] == language), "")
