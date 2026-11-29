"""Pass pytest's effective collection mode and report title to Workspace."""

import os
from pathlib import Path

import pytest


def pytest_sessionstart(session):
    if session.config.option.collectonly:
        Path(os.environ["AUTOSPAN_WORKSPACE_COLLECTION_MARKER"]).touch()


@pytest.hookimpl(optionalhook=True, tryfirst=True)
def pytest_html_report_title(report):
    pending = Path(os.environ["AUTOSPAN_WORKSPACE_COLLECTION_MARKER"]).with_suffix(".html")
    if report.title == pending.name:
        report.title = os.environ["AUTOSPAN_WORKSPACE_REPORT_TITLE"]
