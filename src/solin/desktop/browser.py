from __future__ import annotations

import logging
from uuid import NAMESPACE_URL, uuid5

from PySide6.QtCore import QCoreApplication, QObject, Property, QUrl, Slot

from solin.core.foundation.runtime_paths import RuntimePaths
from solin.core.network.browser_urls import normalize_browser_input

log = logging.getLogger(__name__)


class BrowserSession(QObject):
    def __init__(
        self,
        session_id: str,
        session_root: str,
        registered: bool,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._session_id = session_id
        self._session_root = session_root
        self._registered = registered

    @Property(str, constant=True)
    def sessionId(self) -> str:
        return self._session_id

    @Property(str, constant=True)
    def sessionDataRoot(self) -> str:
        return self._session_root

    @Property(bool, constant=True)
    def registered(self) -> bool:
        return self._registered

    @Slot(str, result=QUrl)
    def resolveAddress(self, text: str) -> QUrl:
        try:
            url = QUrl(normalize_browser_input(text, search_if_text=True))
        except ValueError:
            return QUrl()
        if not url.isValid() or (url.scheme() in {"http", "https"} and not url.host()):
            return QUrl()
        return url


def create_browser_session(
    profile_id: str,
    *,
    runtime_paths: RuntimePaths | None = None,
) -> BrowserSession:
    """Register SideView on the GUI thread and resolve the profile's Quick session."""
    paths = runtime_paths if runtime_paths is not None else RuntimePaths.from_standard_locations()
    # WKWebView also keys its persistent store by session ID, independently of the path.
    session_id = uuid5(NAMESPACE_URL, f"solin-qml-browser:{profile_id}").hex
    try:
        from sideview.quick import register_types

        register_types()
    except (ImportError, OSError, RuntimeError):
        log.exception("Could not register the SideView QML types")
        registered = False
    else:
        registered = True
    return BrowserSession(
        session_id,
        str(paths.data_dir / "NativeWebView"),
        registered,
        QCoreApplication.instance(),
    )
