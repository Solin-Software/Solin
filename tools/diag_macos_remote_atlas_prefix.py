"""Run the original native suite through the first remote atlas case."""
from pathlib import Path
import sys

import pytest


class NativePrefix:
    def pytest_collection_modifyitems(self, config, items):
        for index, item in enumerate(items):
            if item.nodeid.endswith(
                "::test_remote_scene_atlas_delivers_all_slices_and_detaches_independently[2]"
            ):
                deselected = items[index + 1:]
                del items[index + 1:]
                config.hook.pytest_deselected(items=deselected)
                return
        raise pytest.UsageError("The original atlas test case was not collected")


if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))
    raise SystemExit(pytest.main(["-v", "tests/integration/native"], plugins=[NativePrefix()]))
