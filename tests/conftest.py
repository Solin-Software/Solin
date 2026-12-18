from __future__ import annotations

import gc
import json
import os
import sys
import time
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path

import pytest


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Establish the most capable Qt application before test modules are imported.
# A QCoreApplication created by a model-only module cannot later be upgraded to
# QApplication, which previously caused the complete QML host module to skip.
from PySide6.QtCore import (  # noqa: E402
    QCoreApplication, QEvent, QObject, Qt, QtMsgType, qFormatLogMessage, qInstallMessageHandler,
)
from PySide6.QtWidgets import QApplication  # noqa: E402


_QT_APPLICATION = QApplication.instance() or QApplication([])


@pytest.fixture
def all_controls_tab_focus() -> Iterator[None]:
    """Enable full keyboard navigation for this test and restore the host preference."""
    hints = QApplication.styleHints()
    previous = hints.tabFocusBehavior()
    hints.setTabFocusBehavior(Qt.TabFocusBehavior.TabFocusAllControls)
    try:
        yield
    finally:
        hints.setTabFocusBehavior(previous)


@pytest.fixture(scope="session")
def compiled_translation_catalogs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Compile current sources into this test session's isolated catalog directory."""
    from solin.core.i18n.compiler import compile_catalogs
    from tests._paths import REPO_ROOT

    source_directory = REPO_ROOT / "src" / "solin" / "resources" / "translations"
    output_directory = tmp_path_factory.mktemp("translation-catalogs")
    compile_catalogs(source_directory, output_directory)
    return output_directory


def _record_test_progress(nodeid: str, phase: str) -> None:
    destination = os.environ.get("SOLIN_TEST_PROGRESS_LOG")
    if destination is None:
        return
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as output:
        output.write(json.dumps({
            "nodeid": nodeid, "phase": phase, "pid": os.getpid(),
            "monotonic_ns": time.monotonic_ns(),
        }) + "\n")


_FULL_COLLECTION_EVERY = 50
_tests_since_full_collection = 0


def pytest_collection_finish(session: pytest.Session) -> None:
    # Python's cyclic collector runs on whichever thread happens to allocate. When that
    # is a worker thread, a QObject in a garbage cycle is destroyed there; it cannot
    # unregister its timers, and the next processEvents() fires one at freed memory.
    # So the collector never runs by itself during tests: it runs between tests, on the
    # Qt thread (see pytest_runtest_protocol). Modules and test items live for the
    # whole session and are frozen out of its scans.
    gc.collect()
    gc.freeze()
    gc.disable()


def _collect_garbage_on_the_qt_thread() -> None:
    global _tests_since_full_collection
    _tests_since_full_collection += 1
    if _tests_since_full_collection >= _FULL_COLLECTION_EVERY:
        _tests_since_full_collection = 0
        gc.collect()
    else:
        gc.collect(0)


def pytest_runtest_logstart(nodeid: str, location) -> None:
    _record_test_progress(nodeid, "start")


def pytest_runtest_logfinish(nodeid: str, location) -> None:
    _record_test_progress(nodeid, "finish")


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.failed:
        # A later native crash must not erase earlier assertion diagnostics by
        # preventing pytest from reaching its terminal summary.
        sys.stderr.write(f"\n{report.nodeid} [{report.when}]\n{report.longreprtext}\n")
        sys.stderr.flush()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    pool = nullcontext()
    if sys.platform == "darwin" and _QT_APPLICATION.platformName() == "cocoa":
        import objc

        # Hosts are created outside Cocoa's event dispatcher. Its local pools
        # cannot drain objects already autoreleased into an outer pool.
        pool = objc.autorelease_pool()
    with pool:
        try:
            return (yield)
        finally:
            try:
                _record_test_progress(item.nodeid, "deferred-destruction")
            finally:
                # processEvents() does not finish DeferredDelete outside an event
                # loop. Complete finalizers' scheduled destruction even when the
                # progress log fails, before draining the pool or the next test.
                capture = item.config.pluginmanager.getplugin("capturemanager")
                diagnostics = (
                    capture.global_and_fixture_disabled() if capture is not None else nullcontext()
                )
                # Fatal Qt destruction messages cannot wait for pytest's summary:
                # abort() would discard its captured output along with the process.
                with diagnostics:
                    previous = None

                    def report_destruction(mode, context, message):
                        if previous is None or mode == QtMsgType.QtFatalMsg:
                            print(qFormatLogMessage(mode, context, message), file=sys.stderr, flush=True)
                        if previous is not None:
                            previous(mode, context, message)

                    previous = qInstallMessageHandler(report_destruction)
                    try:
                        _collect_garbage_on_the_qt_thread()
                        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    finally:
                        qInstallMessageHandler(previous)


@pytest.fixture(autouse=True)
def isolated_linked_sync_state(tmp_path, monkeypatch):
    """Never read/write the operator's durable sync history from test replicas."""
    from solin.core.ingest.sync import journal
    from solin.core.playlists import linked_folder

    linked_folder._SERVICES.clear()
    monkeypatch.setattr(journal, "_default_state_dir", lambda: tmp_path / "replica-state")
    yield
    linked_folder._SERVICES.clear()


@pytest.fixture(autouse=True)
def no_real_meeting_server(monkeypatch):
    """Isolate meeting tests from developer credentials and the public Hub."""
    from solin.core.hosted_meeting import hub_access, hub_client

    monkeypatch.delenv(hub_access.KEY_ENV, raising=False)
    monkeypatch.delenv(hub_access.CERT_OVERRIDE, raising=False)

    def offline(self, method, path, body=None):
        raise hub_client.HubError(f"{self.server.domain} cannot be reached (tests stay offline)")

    monkeypatch.setattr(hub_client.HubClient, "_call", offline)


@pytest.fixture
def qt_object_owner() -> Iterator[QObject]:
    """Keep QObject children owned until destruction on the Qt thread."""
    owner = QObject(_QT_APPLICATION)
    try:
        yield owner
    finally:
        # The protocol hook completes DeferredDelete after all finalizers.
        # Python cyclic GC must not choose a worker thread to destroy children.
        owner.deleteLater()


@pytest.fixture
def scene_workspace_factory(request, tmp_path):
    """Own workspace writers through teardown and verify that persistence stops."""
    from solin.core.scenes.workspace import SceneWorkspaceService

    def create(*args, **kwargs) -> SceneWorkspaceService:
        workspace = SceneWorkspaceService(*args, **kwargs)

        def verify_persistence() -> None:
            queue = workspace._runtime_persistence
            # Controller.close() already closes its workspace. Inspect the owned
            # queue rather than invoking that shutdown path a second time.
            with queue._condition:
                closing = queue._closing
            if not closing:
                queue.close()
            # Closing is irreversible, but an in-flight storage call may
            # finish after the controller's deadline. Join only this writer.
            if queue._thread.is_alive():
                queue._thread.join(timeout=2.0)
            flushed = queue.flush(timeout_seconds=0)
            stopped = not queue._thread.is_alive()
            assert flushed and stopped, (
                f"Scene workspace persistence cleanup failed: flushed={flushed}, "
                f"writer_stopped={stopped}, last_error={queue.last_error!r}"
            )

        def close_workspace() -> None:
            queue = workspace._runtime_persistence
            with queue._condition:
                closing = queue._closing
            if not closing:
                workspace.close()

        # Separate finalizers let pytest verify/drain this writer and clean up
        # other workspaces even when one workspace's close raises.
        request.addfinalizer(verify_persistence)
        request.addfinalizer(close_workspace)
        return workspace

    return create


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        try:
            relative = Path(str(item.path)).resolve().relative_to(Path(__file__).resolve().parent)
        except ValueError:
            continue

        suite = relative.parts[0] if relative.parts else ""
        if suite in {"unit", "integration", "contract", "e2e"}:
            item.add_marker(getattr(pytest.mark, suite))
