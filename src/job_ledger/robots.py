"""robots.txt rules, read as RFC 9309 describes them.

Each job-board host's robots.txt is read once per run, before the first board
on that host (SPEC.md, section 2.1). The rules of the groups that name this
client's product token apply; if no group does, the ``*`` groups apply; if
there are none, nothing is restricted. Among the rules that match an address,
the longest wins, and ``allow`` wins a tie. ``*`` matches any run of
characters and a final ``$`` anchors the end.

``Crawl-delay`` is not part of the RFC, but one of the hosts sets it, so it is
honoured as the least gap between two requests to that host.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

# An escape for a character that never needs one: RFC 3986 calls these unreserved.
_UNRESERVED = re.compile(
    r"%(2[dDeE]|3[0-9]|4[1-9a-fA-F]|5[0-9aA]|5[fF]|6[1-9a-fA-F]|7[0-9aA]|7[eE])"
)
_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}")


def product_token(user_agent: str) -> str:
    """The part of a User-Agent that a robots.txt group names, such as ``job-board-reader``."""
    first = user_agent.strip().split(None, 1)[0] if user_agent.strip() else ""
    return first.split("/", 1)[0].lower()


def _normalize(path: str) -> str:
    """Compare escaped and plain forms of the same address equally."""
    decoded = _UNRESERVED.sub(lambda match: chr(int(match.group(1), 16)), path)
    return _ESCAPE.sub(lambda match: match.group(0).upper(), decoded)


def _wildcard_match(pattern: str, text: str) -> bool:
    """Whether ``pattern``, in which ``*`` matches any run of characters, matches all of ``text``.

    The classic two-pointer method: at most len(pattern) x len(text) steps,
    however many ``*`` a robots.txt line holds. A regular expression would
    backtrack exponentially on a line with many of them.
    """
    p = t = 0
    star = -1
    resume = 0
    while t < len(text):
        if p < len(pattern) and pattern[p] == "*":
            star, resume = p, t
            p += 1
        elif p < len(pattern) and pattern[p] == text[t]:
            p += 1
            t += 1
        elif star >= 0:
            # Let the last * take one more character and try again from there.
            p = star + 1
            resume += 1
            t = resume
        else:
            return False
    return all(char == "*" for char in pattern[p:])


@dataclass(frozen=True)
class Rule:
    allow: bool
    pattern: str

    @cached_property
    def _pattern(self) -> str:
        pattern = _normalize(self.pattern)
        # A final $ anchors the end; otherwise the rule matches any address
        # that starts with it.
        return pattern[:-1] if pattern.endswith("$") else pattern + "*"

    def matches(self, path: str) -> bool:
        return _wildcard_match(self._pattern, path)


@dataclass(frozen=True)
class RobotsPolicy:
    """What one host's robots.txt asks of this client."""

    rules: tuple[Rule, ...] = ()
    crawl_delay: float | None = None

    def allows(self, path: str) -> bool:
        """Whether this client may request ``path``, which includes any query."""
        path = _normalize(path if path.startswith("/") else "/" + path)
        best: Rule | None = None
        for rule in self.rules:
            if not rule.matches(path):
                continue
            if (
                best is None
                or len(rule.pattern) > len(best.pattern)
                or (len(rule.pattern) == len(best.pattern) and rule.allow and not best.allow)
            ):
                best = rule
        return best is None or best.allow


ALLOW_ALL = RobotsPolicy()


@dataclass
class _Group:
    agents: list[str]
    rules: list[Rule]
    delays: list[float]


def parse_robots(text: str, token: str) -> RobotsPolicy:
    """Return the rules of a robots.txt that apply to the product token ``token``."""
    groups: list[_Group] = []
    current: _Group | None = None
    in_agents = False
    # A file saved with a byte-order mark must not lose its first line.
    for raw_line in text.removeprefix("\ufeff").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        key, colon, value = line.partition(":")
        if not colon:
            continue
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            if not in_agents:
                current = _Group([], [], [])
                groups.append(current)
                in_agents = True
            assert current is not None
            # A value with a version, such as "name/1.0", still names "name".
            current.agents.append(value.split("/", 1)[0].strip().lower())
            continue
        if key in ("allow", "disallow", "crawl-delay"):
            in_agents = False
            if current is None:
                # A rule before any user-agent line belongs to no group.
                continue
            if key == "crawl-delay":
                try:
                    delay = float(value)
                except ValueError:
                    continue
                if delay >= 0:
                    current.delays.append(delay)
            elif value:
                # An empty value matches nothing, so it is no rule at all.
                current.rules.append(Rule(key == "allow", value))
    token = token.lower()
    chosen = [group for group in groups if token and token in group.agents]
    if not chosen:
        chosen = [group for group in groups if "*" in group.agents]
    rules = tuple(rule for group in chosen for rule in group.rules)
    delays = [delay for group in chosen for delay in group.delays]
    return RobotsPolicy(rules, max(delays) if delays else None)
