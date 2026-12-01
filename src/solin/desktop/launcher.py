from __future__ import annotations

import sys

from solin.bootstrap.entrypoint import dispatch_process_role
from solin.bootstrap.startup_timeline import startup_timeline
from solin.core.foundation.constants import IS_DEV


def run() -> None:
    dispatch_process_role(sys.argv[1:])
    if IS_DEV and sys.platform == "darwin":
        from solin.bootstrap.macos_dev_host import ensure_development_bundle

        ensure_development_bundle("SolinQmlDev")

    from .application import run_application

    startup_timeline().mark("application_imported")
    raise SystemExit(run_application(sys.argv))
