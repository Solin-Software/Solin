"""Interface language choices and Qt's own texts for Qt Quick."""

from PySide6.QtCore import Property, QCoreApplication, QLibraryInfo, QLocale, QObject, QTranslator, Slot
from PySide6.QtGui import QFont
from PySide6.QtQml import QmlElement, QmlSingleton, qmlEngine

from .core.languages import LANGUAGES, resolve_locale
from .core.script_fonts import localized_font

QML_IMPORT_NAME = "Solin.I18n"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlSingleton
class Languages(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._qt_texts = {module: QTranslator(self) for module in ("qtbase", "qtdeclarative")}
        self._qt_locale = ""

    @Property(list, constant=True)
    def choices(self) -> list[dict[str, str]]:
        return [
            {
                "code": code,
                "label": language.label,
                "aliases": f"{code.replace('_', '-')} {code.replace('_', '')} {language.aliases}",
            }
            for code, language in LANGUAGES.items()
        ]

    @Property(str, constant=True)
    def keywords(self) -> str:
        return " ".join(language.label for language in LANGUAGES.values())

    @Slot(str, result=str)
    def resolve(self, locale: str) -> str:
        return resolve_locale(locale)

    @Slot(str)
    def loadQtTexts(self, locale: str) -> None:
        """Show key names and other texts of Qt in the interface language.

        Call this before changing Qt.uiLanguage. The engine then installs the application
        catalog last, so its wording wins.
        """
        app, engine = QCoreApplication.instance(), qmlEngine(self)
        if app is None or engine is None or locale == self._qt_locale:
            return
        # QQmlApplicationEngine loads these texts once, in the system language.
        for translator in (*engine.findChildren(QTranslator), *self._qt_texts.values()):
            app.removeTranslator(translator)
        self._qt_locale = locale
        folder = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        for module, translator in self._qt_texts.items():
            if translator.load(QLocale(locale), module, "_", folder):
                app.installTranslator(translator)

    @Slot(QFont, str, result=QFont)
    def font(self, base: QFont, locale: str) -> QFont:
        return localized_font(base, locale)
