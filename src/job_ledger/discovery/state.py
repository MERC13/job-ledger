"""What a run needs from outside: boards beyond the owner's list, the client, and where results are kept."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from job_ledger.boards import JsonClient, Validator
from job_ledger.discovery.sync import StoredPosting, SyncPlan
from job_ledger.models import BoardConfig, BoardRecord, Posting
from job_ledger.web.host_rules import RobotsClient


class CountingClient(JsonClient, RobotsClient, Protocol):
    """An HTTP client that also reports how many requests it has sent."""

    @property
    def requests_sent(self) -> int: ...


@dataclass(frozen=True)
class Sweep:
    """Boards that the public list revealed, to be read after the owner's (SPEC.md, A5)."""

    boards: tuple[BoardConfig, ...] = field(repr=False)
    # Whether a posting is stored. The rest are only counted (A118).
    wanted: Callable[[Posting], bool]
    # Revealed boards left alone: gone at their latest request, or past the
    # most that one run reads (A120).
    gone: int = 0
    over_limit: int = 0


@dataclass(frozen=True)
class BoardState:
    board_id: int
    # True until the board has had one complete read. True again when other
    # rules choose what is stored of it than at its latest read (A118): what
    # the next read adds was there before, so it is backlog, not new.
    first_read: bool
    # What the latest complete read left for the next one to send back.
    validator: Validator | None = None
    # When a run last sent the board a request, whatever came of it.
    last_request_at: datetime | None = None
    # Whether that request ended in a complete read.
    last_request_read: bool = False
    # Whether the latest read, applied or held back, was held back as
    # unconfirmed (SPEC.md, A46).
    last_read_held: bool = False


class Store(Protocol):
    """What a discovery run needs from its storage."""

    def start_run(
        self,
        *,
        started_at: datetime,
        triggered_by: str,
        code_version: str,
        boards_listed: int,
        boards_revealed: int = 0,
    ) -> int: ...

    def ensure_board(self, board: BoardConfig, api_host: str) -> BoardState: ...

    def load_postings(self, board_id: int) -> dict[str, StoredPosting]: ...

    def record_fetch(
        self,
        run_id: int,
        board_id: int,
        record: BoardRecord,
        plan: SyncPlan | None = None,
        validator: Validator | None = None,
    ) -> None:
        """Record one board's outcome. With ``plan`` (a complete read), apply it and keep ``validator``."""
        ...

    def finish_run(
        self, run_id: int, *, finished_at: datetime, status: str, requests_sent: int
    ) -> None: ...
