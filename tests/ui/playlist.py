"""Open a real playlist through the active profile and wait for its tree."""

from PySide6.QtQuick import QQuickItem

from solin.features.media_tree.controller import MediaTree
from solin.features.playlists.presenter import Playlists
from solin.features.profiles.session import ProfileSession
from tests.support.qml import require_type
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


def open_playlist(case: WindowTestCase, context: str = "", *, temporary: bool = False) -> MediaTree:
    case.open_section("playlists")
    session = require_type(case.profiles.session, ProfileSession)
    playlists = require_type(session.property("playlists"), Playlists)
    if context:
        case.assertTrue(wait_until(playlists.changed, lambda: context in playlists.items))
        playlists.open(context)
    else:
        playlists.create("Test", (), temporary=temporary)
    case.assertTrue(wait_until(playlists.opened, lambda: playlists.current is not None))
    tree = require_type(playlists.current, MediaTree)
    case.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))
    case.wait_for_stack(case.stack())
    return tree


def playlist_row(case: WindowTestCase, key: str) -> QQuickItem:
    # Polish the hidden window without navigating back to the playlist catalog.
    case.engine.incubationController().incubateFor(1000)
    for item in case.visual_items(case.window.contentItem()):
        item.ensurePolished()
    return next(
        item
        for item in case.visual_items(case.workspace)
        if item.isVisible()
        and (item.property("entry") or {}).get("key") == key
        and not item.property("preview")
    )
