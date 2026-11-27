"""Shared pytest configuration and offscreen Qt fixtures for FilamentDB tests."""

from __future__ import annotations

import os

import pytest

# Force Qt offscreen mode before PySide6 creates any QApplication instance.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session")
def qapp():
    """Return a shared offscreen QApplication instance for GUI smoke tests."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app
