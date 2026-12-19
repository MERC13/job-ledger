"""Adapters for the job-board systems that are read. One module per system."""

from __future__ import annotations

from job_ledger.boards import ashby, greenhouse, lever
from job_ledger.boards.common import Adapter, FetchResult, JsonClient

ADAPTERS: dict[str, Adapter] = {
    "greenhouse": Adapter("greenhouse", greenhouse.api_host, greenhouse.fetch),
    "lever": Adapter("lever", lever.api_host, lever.fetch),
    "ashby": Adapter("ashby", ashby.api_host, ashby.fetch),
}

# Regions a system offers besides its default host.
REGIONS: dict[str, frozenset[str]] = {
    "greenhouse": frozenset({"global"}),
    "lever": frozenset(lever.API_HOSTS),
    "ashby": frozenset({"global"}),
}

__all__ = ["ADAPTERS", "REGIONS", "Adapter", "FetchResult", "JsonClient"]
