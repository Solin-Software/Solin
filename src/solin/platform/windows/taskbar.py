"""Windows thumbnail toolbar for the main HWND, independent of title bar decoration."""

import ctypes as ct
import logging
import sys
from contextlib import ExitStack
from ctypes import wintypes as win
from uuid import UUID

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QSettings, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPlatformSurfaceEvent, QWindow

from ..media_controls import MediaControls, MediaState

if sys.platform != "win32":
    raise ImportError("The thumbnail toolbar requires Windows")

_COMMANDS = {1: "previous", 2: "toggle", 3: "next"}
_RETRY_DELAYS_MS = (100, 500, 2000)
_WM_COMMAND, _THBN_CLICKED = 0x0111, 0x1800
_WM_SETTINGCHANGE, _WM_THEMECHANGED = 0x001A, 0x031A
_THB_ICON, _THB_TOOLTIP, _THB_FLAGS = 2, 4, 8
_THBF_DISABLED = 1
_SM_CXICON, _SM_CYICON = 11, 12
_user = ct.WinDLL("user32", use_last_error=True)
_user.RegisterWindowMessageW.argtypes = (win.LPCWSTR,)
_user.DestroyIcon.argtypes = (win.HICON,)
_comctl = ct.WinDLL("comctl32")
_message = (win.HWND, win.UINT, win.WPARAM, win.LPARAM)
_subclass = ct.WINFUNCTYPE(win.LPARAM, *_message, ct.c_size_t, ct.c_size_t)
_comctl.SetWindowSubclass.argtypes = (win.HWND, _subclass, ct.c_size_t, ct.c_size_t)
_comctl.RemoveWindowSubclass.argtypes = (win.HWND, _subclass, ct.c_size_t)
_comctl.DefSubclassProc.argtypes = _message
_comctl.DefSubclassProc.restype = win.LPARAM
_CREATED = _user.RegisterWindowMessageW("TaskbarButtonCreated")
if not _CREATED:
    raise ct.WinError(ct.get_last_error())


class _Button(ct.Structure):
    _fields_ = [
        ("mask", win.DWORD),
        ("id", win.UINT),
        ("bitmap", win.UINT),
        ("icon", win.HICON),
        ("tip", win.WCHAR * 260),
        ("flags", win.DWORD),
    ]


# ITaskbarList3 inherits IUnknown, ITaskbarList and ITaskbarList2 (ShObjIdl_core.h).
_CLSID = UUID("56fdf344-fd6d-11d0-958a-006097c9a090").bytes_le
_IID = UUID("ea1afb91-9e28-4b86-90e9-9e9f8a5eefaf").bytes_le
_release = ct.WINFUNCTYPE(win.ULONG)(2, "Release")
_init = ct.WINFUNCTYPE(ct.HRESULT)(3, "HrInit")
_buttons = ct.WINFUNCTYPE(ct.HRESULT, win.HWND, win.UINT, ct.POINTER(_Button))
_add = _buttons(15, "ThumbBarAddButtons")
_update = _buttons(16, "ThumbBarUpdateButtons")


def _foreground() -> QColor:
    # The taskbar follows the Windows mode even when the app overrides its theme.
    hints = QGuiApplication.styleHints()
    if hints.accessibility().contrastPreference() == Qt.ContrastPreference.HighContrast:
        return QGuiApplication.palette().windowText().color()
    settings = QSettings(
        r"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        QSettings.Format.NativeFormat,
    )
    return QColor("black" if settings.value("SystemUsesLightTheme", 0) else "white")


def _icon(glyph: str, size: QSize, color: QColor, enabled: bool) -> int:
    font = QFont(["Segoe Fluent Icons", "Segoe MDL2 Assets"])
    font.setPixelSize(round(size.height() * 0.8))
    image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setFont(font)
        painter.setPen(color)
        if not enabled:
            painter.setOpacity(0.45)
        bounds = painter.fontMetrics().tightBoundingRect(glyph)
        painter.drawText(image.rect().center() - bounds.center(), glyph)
    handle = image.toHICON()
    if not handle:
        raise OSError("Cannot create toolbar icon")
    return handle


def _publish(hwnd: int, state: MediaState, *, initial: bool) -> None:
    symbols = (
        ("\ue892", QCoreApplication.translate("PlayerBar", "Previous")),
        ("\ue769", QCoreApplication.translate("PlayerBar", "Pause"))
        if state.playing
        else ("\ue768", QCoreApplication.translate("PlayerBar", "Play")),
        ("\ue893", QCoreApplication.translate("PlayerBar", "Next")),
    )
    color = _foreground()
    size = QSize(_user.GetSystemMetrics(_SM_CXICON), _user.GetSystemMetrics(_SM_CYICON))
    buttons = (_Button * len(_COMMANDS))()
    with ExitStack() as resources:
        for button, (identifier, key), (glyph, tip) in zip(buttons, _COMMANDS.items(), symbols, strict=True):
            enabled = key in state.enabled
            icon = _icon(glyph, size, color, enabled)
            resources.callback(_user.DestroyIcon, icon)
            button.mask = _THB_ICON | _THB_TOOLTIP | _THB_FLAGS
            button.id, button.icon, button.tip = identifier, icon, tip
            button.flags = 0 if enabled else _THBF_DISABLED

        # Qt owns the GUI thread's COM apartment. Explorer copies the icons.
        taskbar = ct.c_void_p()
        ct.oledll.ole32.CoCreateInstance(_CLSID, None, 1, _IID, ct.byref(taskbar))
        resources.callback(_release, taskbar)
        _init(taskbar)
        operation = _add if initial else _update
        operation(taskbar, hwnd, len(buttons), buttons)


class Taskbar(MediaControls):
    def __init__(self, window: QWindow):
        super().__init__(window)
        self._ready = False
        self._published: MediaState | None = None
        self._retry = 0
        self._refresh = QTimer(self, singleShot=True)
        self._refresh.timeout.connect(self._flush)
        self.changed.connect(self._schedule)
        # Qt's application filter skips synchronously sent WM_COMMAND messages.
        # Keep the callback alive until the native window detaches.
        self._proc = _subclass(self._message)
        self._hwnd = 0
        self._attach(window.winId())
        window.destroyed.connect(self._detach)
        window.installEventFilter(self)

    def _attach(self, hwnd: int) -> None:
        if _comctl.SetWindowSubclass(hwnd, self._proc, 0, 0):
            self._hwnd = hwnd
        else:
            logging.getLogger(__name__).warning("Cannot attach taskbar controls")

    @Slot()
    def _detach(self) -> None:
        if self._hwnd:
            _comctl.RemoveWindowSubclass(self._hwnd, self._proc, 0)
            self._hwnd = 0
        self._refresh.stop()
        self._ready = False
        self._published = None

    def eventFilter(self, watched: QObject, event: QEvent, /) -> bool:
        if isinstance(event, QPlatformSurfaceEvent) and isinstance(watched, QWindow):
            if event.surfaceEventType() == QPlatformSurfaceEvent.SurfaceEventType.SurfaceCreated:
                self._attach(watched.winId())
            else:
                self._detach()
        elif event.type() in (QEvent.Type.LanguageChange, QEvent.Type.DevicePixelRatioChange):
            self._schedule()
        return False

    def _message(self, hwnd: int, message: int, wparam: int, lparam: int, _id: int, _data: int) -> int:
        if message == _CREATED:
            # Explorer also sends this after rebuilding its taskbar.
            self._ready = True
            self._published = None
            self._schedule()
        elif message in (_WM_SETTINGCHANGE, _WM_THEMECHANGED):
            self._schedule()
        elif (
            message == _WM_COMMAND
            and wparam >> 16 == _THBN_CLICKED
            and (key := _COMMANDS.get(wparam & 0xFFFF))
        ):
            if self._published == self.state and key in self.state.enabled:
                self.requested.emit(key)
            return 0
        return _comctl.DefSubclassProc(hwnd, message, wparam, lparam)

    @Slot()
    def _schedule(self) -> None:
        if self._ready:
            # A fresh state or Explorer notification supersedes any pending retry.
            self._retry = 0
            self._refresh.start(0)

    @Slot()
    def _flush(self) -> None:
        state = self.state
        try:
            _publish(self._hwnd, state, initial=self._published is None)
        except OSError:
            # Native calls can dispatch a new refresh or destroy the surface.
            if not self._ready or self._refresh.isActive():
                return
            if self._retry < len(_RETRY_DELAYS_MS):
                self._refresh.start(_RETRY_DELAYS_MS[self._retry])
                self._retry += 1
            else:
                logging.getLogger(__name__).warning("Could not publish taskbar controls", exc_info=True)
            return
        self._retry = 0
        self._published = state
