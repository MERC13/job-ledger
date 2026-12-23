"""What a host's robots.txt decides before anything else is asked of it."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

from job_ledger.models import ErrorKind, FetchError
from job_ledger.web.http import RobotsFile
from job_ledger.web.robots import ALLOW_ALL, RobotsPolicy, parse_robots

log = logging.getLogger(__name__)

# A robots.txt that asks for a longer gap between requests than this cannot
# be honoured within one run, so its host is left alone.
MAX_CRAWL_DELAY_S = 60.0


class RobotsClient(Protocol):
    """The part of an HTTP client that reads a host's robots.txt and keeps to it."""

    def get_robots_txt(self, host: str) -> RobotsFile: ...

    def set_min_interval(self, host: str, seconds: float) -> None: ...

    def set_robots_policy(self, host: str, policy: RobotsPolicy) -> None: ...


@dataclass(frozen=True)
class HostRules:
    """What a host's robots.txt decided for this run."""

    policy: RobotsPolicy | None
    # Why the host is not read at all this run, when ``policy`` is None.
    refusal: FetchError | None = None


def host_rules(host: str, client: RobotsClient, robots_agent: str) -> HostRules:
    """Read a host's robots.txt and decide what it allows this run."""
    try:
        robots = client.get_robots_txt(host)
    except FetchError as error:
        if error.kind in (ErrorKind.REQUEST_CAP, ErrorKind.HOST_PAUSED):
            return HostRules(None, error)
        log.warning("a host's robots.txt could not be read; its boards are skipped this run")
        return HostRules(
            None,
            FetchError(
                ErrorKind.ROBOTS,
                f"not requested: the host's robots.txt could not be read ({error.detail})",
                error.http_status,
            ),
        )
    if robots.text is None:
        # RFC 9309: a robots.txt the server does not have (HTTP 4xx) restricts nothing.
        return HostRules(ALLOW_ALL)
    policy = parse_robots(robots.text, robots_agent)
    delay = policy.crawl_delay
    if delay is not None and delay > MAX_CRAWL_DELAY_S:
        return HostRules(
            None,
            FetchError(
                ErrorKind.ROBOTS,
                f"not requested: the host's robots.txt asks for {delay:g} seconds between "
                "requests, more than one run can give",
            ),
        )
    if delay is not None:
        client.set_min_interval(host, delay)
    # The board's own address is checked before it is read (_refused in
    # discovery/discovery.py); the client checks every further request, such as Lever's follow-ups.
    client.set_robots_policy(host, policy)
    return HostRules(policy)
