"""The parts that every other test replaces: that they can be built at all.

``conftest.py`` and most tests of the command line hand it fakes, so a wrong
import inside one of these functions would first show in the daily run or in
the Sunday backup. Building each one sends nothing.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from job_ledger import cli
from job_ledger.applying.forms import FormReader
from job_ledger.claude.client import AnthropicTransport
from job_ledger.maintenance.backup import DockerTools
from job_ledger.prep.sources import PageReader

AGENT = "job-ledger-tests/0 (+https://example.com)"
# The real function, taken before conftest.py replaces it for each test.
MAKE_TRANSPORT = cli.make_transport


def test_the_claude_client_can_be_built(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_CUSTOM_HEADERS", raising=False)
    assert isinstance(MAKE_TRANSPORT("sk-ant-invented-key"), AnthropicTransport)


def test_the_page_and_form_readers_can_be_built() -> None:
    assert isinstance(cli.make_reader(["https://example.com/a"], user_agent=AGENT), PageReader)
    assert isinstance(cli.make_forms(user_agent=AGENT), FormReader)


def test_the_backup_tools_can_be_built() -> None:
    image = "postgres@sha256:" + "0" * 64
    assert cli._tools(image) == DockerTools(image)


def test_the_command_line_starts_without_the_claude_sdk() -> None:
    # Loading the SDK takes seconds, and most commands never call Claude.
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, job_ledger.cli; print('anthropic' in sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert loaded.stdout.strip() == "False"
