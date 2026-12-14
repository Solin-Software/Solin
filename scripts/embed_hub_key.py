"""Prepare the host key in a disposable release checkout, before Nuitka compilation."""

import argparse
import os
import re
import secrets
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "src/solin/core/hosted_meeting/hub_access.py"
PLACEHOLDER = '_MASK, _DATA = b"", b""'


def prepare(value: str, target: Path | None) -> None:
    if not re.fullmatch(r"shk_[A-Za-z0-9_-]{43}", value):
        raise SystemExit("SOLIN_HUB_API_KEY is missing or invalid")
    if target is None:
        return
    source = target.read_text(encoding="utf-8")
    if source.count(PLACEHOLDER) != 1:
        raise SystemExit("Expected an unmodified Hub key placeholder")
    # Obfuscation only. Both byte strings are recoverable from the distributed application.
    mask = secrets.token_bytes(len(value))
    data = bytes(a ^ b for a, b in zip(mask, value.encode("ascii"), strict=True))
    pair = f'_MASK, _DATA = bytes.fromhex("{mask.hex()}"), bytes.fromhex("{data.hex()}")'
    target.write_text(source.replace(PLACEHOLDER, pair), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    prepare(os.getenv("SOLIN_HUB_API_KEY", ""), None if args.check else TARGET)
