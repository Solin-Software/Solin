"""Packaged resources shared by the HTTPS host and localized app shells."""

from pathlib import Path

WEB_ROOT = Path(__file__).resolve().parents[2] / "resources" / "remote_control"
