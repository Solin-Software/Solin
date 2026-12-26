"""Bounded desktop diagnostics. Only structured, local metadata crosses the queue."""

import logging
import re
import sys
import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from io import FileIO
from logging.handlers import QueueHandler
from pathlib import Path
from queue import Full, Queue, ShutDown
from types import TracebackType

from PySide6.QtCore import qVersion
from PySide6.QtQml import QQmlError

from .core.diagnostics import Diagnostic, identifier
from .core.diagnostics import events as event_logger
from .version import VERSION

_FILE_BYTES = 2 * 1024 * 1024
_BACKUPS = 5
_QUEUE_LIMIT = 1024
_CRITICAL_RESERVE = 16
_TRACE_DEPTH = 16
_DRAIN_SECONDS = 1.0
_DIAGNOSTIC = re.compile(
    r'Binding loop detected for property "[\w.]+"'
    r"|Detected recursive rearrange"
    r"|(?:TypeError|ReferenceError): (?:Cannot read property '\w+' of (?:undefined|null)|\w+ is not defined)"
)


def _description(error: QQmlError) -> str:
    # Free-form warnings can contain URLs, local paths and even user-supplied text.
    message = error.description()
    if match := _DIAGNOSTIC.search(message):
        return match[0]
    if "Cannot open" in message:
        icon = re.search(r"/design/icons/([\w-]+\.svg)$", message)
        return f"Cannot open {icon[1]}" if icon else "Cannot open resource"
    return "QML warning"


def _exception_summary(kind: type[BaseException], trace: TracebackType | None) -> str:
    """Extract code identities only. Never format the exception, source lines or frame locals."""
    frames: deque[str] = deque(maxlen=_TRACE_DEPTH)
    while trace is not None:
        frame = trace.tb_frame
        module = identifier(frame.f_globals.get("__name__"), "unknown")
        function = identifier(frame.f_code.co_name, "unknown")
        frames.append(f"{module}.{function}:{trace.tb_lineno}")
        trace = trace.tb_next
    name = identifier(kind.__name__, "Exception")
    return f"{name} stack={' > '.join(frames)}" if frames else name


class DesktopLog(QueueHandler):
    def __init__(self, events: Queue[logging.LogRecord]) -> None:
        super().__init__(events)
        self._events = events

    def enqueue(self, record: logging.LogRecord) -> None:
        assert self.lock is not None
        with self.lock:
            if record.levelno < logging.CRITICAL and self._events.qsize() >= _QUEUE_LIMIT:
                return
            try:
                self._events.put_nowait(record)
            except (Full, ShutDown):
                # Even a storm of failing callbacks must not block the GUI.
                return

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        # Keep the emitting site and exception type, never arguments or traceback objects.
        event = isinstance(record.msg, Diagnostic)
        detail = str(record.msg) if event else identifier(record.funcName, "unknown")
        if record.exc_info and record.exc_info[0]:
            detail += " " + _exception_summary(record.exc_info[0], record.exc_info[2])
        source = identifier(record.module if event else record.name, "solin")
        return logging.LogRecord(source, record.levelno, "", record.lineno, detail, (), None)

    def uncaught(self, origin: str, kind: type[BaseException], trace: TracebackType | None) -> None:
        if issubclass(kind, (KeyboardInterrupt, SystemExit, GeneratorExit)):
            return
        detail = _exception_summary(kind, trace)
        self.enqueue(logging.LogRecord(origin, logging.CRITICAL, "", 0, detail, (), None))

    def qml_warnings(self, errors: list[QQmlError]) -> None:
        for error in errors:
            url = error.url()
            source = url.fileName() if url.isLocalFile() or url.scheme() == "qrc" else ""
            name = source if re.fullmatch(r"[\w-]+\.qml", source) else "QML"
            self.enqueue(
                logging.LogRecord(name, logging.WARNING, "", error.line(), _description(error), (), None)
            )


@contextmanager
def _exception_hooks(handler: DesktopLog) -> Iterator[None]:
    previous = sys.excepthook
    previous_thread = threading.excepthook

    def uncaught(kind: type[BaseException], value: BaseException, trace: TracebackType | None) -> None:
        try:
            handler.uncaught("python.unhandled", kind, trace)
        finally:
            previous(kind, value, trace)

    def thread_failed(args: threading.ExceptHookArgs) -> None:
        try:
            handler.uncaught("python.thread", args.exc_type, args.exc_traceback)
        finally:
            previous_thread(args)

    sys.excepthook = uncaught
    threading.excepthook = thread_failed
    try:
        yield
    except BaseException as error:
        # The interpreter calls sys.excepthook only after this context has closed.
        handler.uncaught("python.main", type(error), error.__traceback__)
        raise
    finally:
        if sys.excepthook is uncaught:
            sys.excepthook = previous
        if threading.excepthook is thread_failed:
            threading.excepthook = previous_thread


def _rotate(path: Path) -> None:
    for index in range(_BACKUPS, 0, -1):
        source = path if index == 1 else path.with_suffix(f".log.{index - 1}")
        with suppress(FileNotFoundError):
            source.replace(path.with_suffix(f".log.{index}"))


def _write_log(events: Queue[logging.LogRecord], path: Path, stream: FileIO) -> None:
    # A registered FileHandler would be locked and flushed again by logging.shutdown(),
    # bypassing the deadline if the disk stalls. Only this worker owns the unbuffered file.
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s:%(lineno)d %(message)s")
    try:
        while True:
            try:
                record = events.get()
            except ShutDown:
                return
            try:
                data = (formatter.format(record) + "\n").encode("utf-8", errors="backslashreplace")
                if stream.closed:
                    stream = FileIO(path, "ab")
                size = stream.tell()
                if size and size + len(data) > _FILE_BYTES:
                    stream.close()
                    _rotate(path)
                    stream = FileIO(path, "ab")
                while data:
                    written = stream.write(data)
                    if not written:
                        break
                    data = data[written:]
            except OSError:
                # A full disk or a locked backup must not prevent later diagnostics.
                continue
            finally:
                events.task_done()
    finally:
        with suppress(OSError):
            stream.close()


@contextmanager
def desktop_log(directory: Path) -> Iterator[DesktopLog | None]:
    """Only the primary desktop instance owns the rotating file."""
    folder = directory / "logs"
    try:
        folder.mkdir(exist_ok=True, parents=True)
        path = folder / "solin.log"
        output = FileIO(path, "ab")
    except OSError:
        logging.getLogger(__name__).warning("Desktop log unavailable")
        yield None
        return

    events: Queue[logging.LogRecord] = Queue(maxsize=_QUEUE_LIMIT + _CRITICAL_RESERVE)
    writer = threading.Thread(target=_write_log, args=(events, path, output), name="solin-log", daemon=True)
    writer.start()
    handler = DesktopLog(events)
    handler.addFilter(lambda record: record.levelno >= logging.WARNING or isinstance(record.msg, Diagnostic))
    logger = logging.getLogger("solin")
    fallback = logging.lastResort if not logger.hasHandlers() else None
    if fallback:
        logger.addHandler(fallback)
    logger.addHandler(handler)
    previous_level = event_logger.level
    event_logger.setLevel(logging.INFO)
    try:
        startup = f"Solin {VERSION} Qt {qVersion()} {sys.platform}"
        handler.enqueue(logging.LogRecord("desktop", logging.INFO, "", 0, startup, (), None))
        with _exception_hooks(handler):
            yield handler
    finally:
        event_logger.setLevel(previous_level)
        logger.removeHandler(handler)
        if fallback:
            logger.removeHandler(fallback)
        # Reject late callbacks and let the writer drain, even if the queue is full.
        events.shutdown()
        writer.join(_DRAIN_SECONDS)
        handler.close()
