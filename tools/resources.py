"""Generate the ignored icons and translation catalogs that the application loads."""

import sys
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

# Hatch loads this file by path, without the checkout on sys.path.
if __package__ != "tools":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import branding, translations


def generate(root: Path, *, drafts: bool) -> list[str]:
    catalogs = root / "src/solin/ui/i18n"
    compiled = translations.compile_catalogs(catalogs, catalogs, drafts=drafts)
    return branding.generate(root) + [path.relative_to(root).as_posix() for path in compiled]


class ResourceHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        # An unfinished translation must not block a development launch.
        artifacts = generate(Path(self.root), drafts=version == "editable")
        build_data["artifacts"].extend(artifacts)


if __name__ == "__main__":
    generate(Path(__file__).resolve().parents[1], drafts=True)
