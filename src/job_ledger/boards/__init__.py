"""Adapters for the job-board systems that are read. One module per system."""

from __future__ import annotations

from job_ledger.boards import ashby, greenhouse, lever
from job_ledger.boards.common import READ_VERSION, Adapter, FetchResult, JsonClient, Validator

ADAPTERS: dict[str, Adapter] = {
    "greenhouse": Adapter(
        "greenhouse", greenhouse.api_host, greenhouse.fetch, greenhouse.board_path
    ),
    "lever": Adapter("lever", lever.api_host, lever.fetch, lever.board_path),
    "ashby": Adapter("ashby", ashby.api_host, ashby.fetch, ashby.board_path),
}

# Regions a system offers besides its default host.
REGIONS: dict[str, frozenset[str]] = {
    "greenhouse": frozenset({"global"}),
    "lever": frozenset(lever.API_HOSTS),
    "ashby": frozenset({"global"}),
}

__all__ = [
    "ADAPTERS",
    "READ_VERSION",
    "REGIONS",
    "Adapter",
    "FetchResult",
    "JsonClient",
    "Validator",
]
