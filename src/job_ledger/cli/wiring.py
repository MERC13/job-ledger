"""What the commands reach the outside with: the database, the web and the Claude API.

The commands use these as ``wiring.NAME``, so a test that replaces one here
hands its fake to every command. The backup commands are the exception: they
open their own connections (``maintenance/backup.py``), and only their tools
come from here.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from job_ledger.applying.forms import FormReader
from job_ledger.database import connect
from job_ledger.maintenance import backup
from job_ledger.migrate import pending_migrations
from job_ledger.prep.sources import PageReader
from job_ledger.public_list.entries import LIST_HOST
from job_ledger.storage.store import PgStore
from job_ledger.web.http import PoliteClient

if TYPE_CHECKING:
    from job_ledger.applying.forms import FormSource
    from job_ledger.claude.messages import ClaudeTransport
    from job_ledger.public_list.second_source import ListClient

__all__ = [
    "PgStore",
    "PoliteClient",
    "connect",
    "make_backup_tools",
    "make_forms",
    "make_list_client",
    "make_reader",
    "make_transport",
    "pending_migrations",
]


def make_transport(api_key: str) -> ClaudeTransport:
    """The Claude API client that decisions use. Tests replace it."""
    # Loading the SDK takes seconds, and most commands never call Claude.
    from job_ledger.claude.client import AnthropicTransport

    return AnthropicTransport(api_key)


def make_reader(urls: Sequence[str], *, user_agent: str) -> PageReader:
    """The reader of the owner's addresses that prep uses. Tests replace it."""
    return PageReader(urls, user_agent=user_agent)


def make_forms(*, user_agent: str) -> FormSource:
    """The reader of public application forms that drafting uses. Tests replace it."""
    return FormReader(user_agent=user_agent)


def make_list_client(*, user_agent: str) -> ListClient:
    """The client the public list is read with (SPEC.md A18). Tests replace this with a fake one."""
    return PoliteClient(user_agent=user_agent, allowed_hosts=frozenset({LIST_HOST}))


def make_backup_tools(image: str) -> backup.Tools:
    """Where pg_dump and pg_restore run. Tests replace it."""
    return backup.DockerTools(backup.require_pinned(image))
