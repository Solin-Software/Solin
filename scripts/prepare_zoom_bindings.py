"""Generate UI Automation interfaces from Windows' type library before packaging.

comtypes supplies COM support; its UIAutomationClient modules are generated
separately. Creating them here lets Nuitka bundle the interfaces with the app.
"""

from __future__ import annotations

import sys
from importlib import import_module
from pathlib import Path
from typing import Protocol, cast


class _Client(Protocol):
    gen_dir: str

    def GetModule(self, library: str) -> object: ...


def main() -> None:
    if sys.platform != "win32":
        raise SystemExit("UI Automation bindings must be generated on Windows.")
    client = cast(_Client, import_module("comtypes.client"))
    generated = import_module("comtypes.gen")

    # Put generated modules in the installed package so Nuitka discovers both
    # the friendly module and its versioned type-library dependencies.
    if not generated.__file__:
        raise SystemExit("The comtypes generation directory is unavailable.")
    client.gen_dir = str(Path(generated.__file__).resolve().parent)
    module = client.GetModule("UIAutomationCore.dll")
    if not hasattr(module, "CUIAutomation8") or not hasattr(module, "IUIAutomation2"):
        raise SystemExit("Required UI Automation interfaces are unavailable.")


if __name__ == "__main__":
    main()
