"""Turning a job-board or job-posting link into a company-list entry.

Used by ``python -m job_ledger add-board``. The link is only read, never
requested. A link to a system that is not read yet still gives an entry, so
that the company is reported every run as "not covered" instead of being
forgotten. Links to Greenhouse's EU host, which is not read yet and has no
region in the company list, are refused.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlsplit

from job_ledger.boards import ADAPTERS
from job_ledger.boards.company_list import parse_boards
from job_ledger.errors import ConfigError


class LinkError(ConfigError):
    """The link does not show which board it belongs to."""


@dataclass(frozen=True)
class BoardLink:
    """The board a link belongs to: its system, its name there and its region."""

    ats: str
    token: str
    region: str = "global"

    @property
    def supported(self) -> bool:
        return self.ats in ADAPTERS


# Systems whose boards are named by the first part of the host name, such as
# example.bamboohr.com. Not read yet; an entry makes them "not covered".
_SUBDOMAIN_SYSTEMS = {
    "bamboohr.com": "bamboohr",
    "breezy.hr": "breezy",
    "icims.com": "icims",
    "jobs.personio.com": "personio",
    "jobs.personio.de": "personio",
    "myworkdayjobs.com": "workday",
    "pinpointhq.com": "pinpoint",
    "recruitee.com": "recruitee",
    "taleo.net": "taleo",
    "teamtailor.com": "teamtailor",
    "workable.com": "workable",
}

# Path parts that some systems put before the board's name, as in
# jobs.jobvite.com/careers/<name>/job/... or
# jobs.smartrecruiters.com/oneclick-ui/company/<name>/publication/...
_LEADING_PARTS = {
    "jobvite": frozenset({"careers"}),
    "smartrecruiters": frozenset({"oneclick-ui", "company"}),
}

# First path parts after which no board name follows: apply.workable.com/j/<code>
# is a posting's short link, which does not say whose board it is on.
_POSTING_ONLY = {"workable": frozenset({"j"})}

# Systems whose boards are named by the first part of the path.
_PATH_SYSTEMS = {
    "apply.workable.com": "workable",
    "ats.rippling.com": "rippling",
    "careers.smartrecruiters.com": "smartrecruiters",
    "jobs.gem.com": "gem",
    "jobs.jobvite.com": "jobvite",
    "jobs.smartrecruiters.com": "smartrecruiters",
}

# First host labels that name a service, not a company.
_GENERIC_LABELS = frozenset({"api", "app", "apply", "careers", "jobs", "www"})

# Workday's data-centre labels, as in wd5.myworkdayjobs.com: the company's own
# label comes before them, as in exampleco.wd5.myworkdayjobs.com.
_DATA_CENTRE = re.compile(r"^wd\d+$")

# A scheme at the start, as in https:// (a URL later in the text is not one).
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")

_NO_BOARD = (
    "this link does not show which job board it belongs to. Use the address of the "
    "company's board, or of one posting on it, such as boards.greenhouse.io/<name>, "
    "jobs.lever.co/<name> or jobs.ashbyhq.com/<name>"
)


def board_from_link(link: str) -> BoardLink:
    """Return the board a job-board or posting link belongs to, or raise ``LinkError``."""
    text = link.strip()
    if not _SCHEME.match(text):
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        raise LinkError("this is not a web address") from None
    path = [unquote(part) for part in parts.path.split("/") if part]
    query = parse_qs(parts.query)

    found = _supported(host, path, query)
    if found is not None:
        return found
    if "gh_jid" in query or "ashby_jid" in query:
        raise LinkError(
            "this is a company's own page showing a posting from a job board, and it does "
            "not name the board: open the posting's application form and use that address"
        )
    found = _not_read_yet(host, path, query)
    if found is None:
        raise LinkError(_NO_BOARD)
    return found


def _first(path: list[str], skip: int = 0) -> str | None:
    return path[skip] if len(path) > skip else None


def _supported(host: str, path: list[str], query: dict[str, list[str]]) -> BoardLink | None:
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        if _first(path) == "embed":
            name = (query.get("for") or [None])[0]
            return _board("greenhouse", name)
        return _board("greenhouse", _first(path))
    if host == "boards-api.greenhouse.io" and path[:2] == ["v1", "boards"]:
        return _board("greenhouse", _first(path, 2))
    if host.endswith(".greenhouse.io") and ".eu." in f".{host}":
        raise LinkError("boards on Greenhouse's EU host are not read yet")
    if host in ("jobs.lever.co", "jobs.eu.lever.co"):
        return _board("lever", _first(path), "eu" if ".eu." in host else "global")
    if host in ("api.lever.co", "api.eu.lever.co") and path[:2] == ["v0", "postings"]:
        return _board("lever", _first(path, 2), "eu" if ".eu." in host else "global")
    if host == "jobs.ashbyhq.com":
        return _board("ashby", _first(path))
    if host == "api.ashbyhq.com" and path[:2] == ["posting-api", "job-board"]:
        return _board("ashby", _first(path, 2))
    return None


def _not_read_yet(host: str, path: list[str], query: dict[str, list[str]]) -> BoardLink | None:
    if host in _PATH_SYSTEMS:
        ats = _PATH_SYSTEMS[host]
        rest = list(path)
        while rest and rest[0].lower() in _LEADING_PARTS.get(ats, ()):
            rest.pop(0)
        name = _first(rest)
        if name is not None and name.lower() in _POSTING_ONLY.get(ats, ()):
            name = None
        return _board(ats, name)
    if host.endswith(".myworkdaysite.com") and _first(path) == "recruiting":
        return _board("workday", _first(path, 1))
    if host.endswith((".successfactors.com", ".successfactors.eu", ".sapsf.com", ".sapsf.eu")):
        return _board("successfactors", (query.get("company") or [None])[0])
    if host.endswith(".oraclecloud.com") and "candidateexperience" in "/".join(path).lower():
        return _board("oracle", host.split(".", 1)[0])
    for suffix, ats in _SUBDOMAIN_SYSTEMS.items():
        if host.endswith("." + suffix):
            label = host.removesuffix("." + suffix).split(".")[0]
            generic = label in _GENERIC_LABELS or _DATA_CENTRE.match(label)
            return _board(ats, None if generic else label)
    return None


def _board(ats: str, token: str | None, region: str = "global") -> BoardLink:
    if not token or token.lower() in ("embed", "v0", "v1"):
        raise LinkError(_NO_BOARD)
    return BoardLink(ats, token, region)


def _toml_string(value: str) -> str:
    # JSON's escapes are all valid in a TOML basic string.
    return json.dumps(value, ensure_ascii=False)


def entry_text(link: BoardLink, company: str) -> str:
    """The ``[[board]]`` entry for a board, checked against the company-list rules."""
    entry = {"company": company, "ats": link.ats, "token": link.token}
    if link.region != "global":
        entry["region"] = link.region
    # The same checks as a list file, so the entry is never refused later.
    parse_boards({"board": [entry]})
    lines = []
    if not link.supported:
        lines.append(f'# {link.ats} is not read yet: reported every run as "not covered".')
    lines.append("[[board]]")
    lines += [f"{key} = {_toml_string(value)}" for key, value in entry.items()]
    return "\n".join(lines) + "\n"
