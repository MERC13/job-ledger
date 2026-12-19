"""Guards on the repository itself: nothing private is tracked, and workflows are pinned."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from job_ledger.http import ALLOWED_HOSTS

ROOT = Path(__file__).resolve().parents[1]

# Anything shaped like an email address is refused, unless its domain is one
# reserved for examples, this machine, or a job-board host the code reads.
# (Invented database addresses in tests have this shape too.)
_RESERVED_DOMAINS = ("example.com", "example.net", "example.org")
_EXACT_DOMAINS = {"127.0.0.1", *ALLOWED_HOSTS}
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_USES = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+)", re.MULTILINE)
_PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
MAX_TEST_FILE_BYTES = 100_000


def _is_allowed(domain: str) -> bool:
    domain = domain.lower()
    return domain in _EXACT_DOMAINS or any(
        domain == reserved or domain.endswith("." + reserved) for reserved in _RESERVED_DOMAINS
    )


def git(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *arguments], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False
    )


@pytest.fixture(scope="module")
def tracked() -> list[Path]:
    if shutil.which("git") is None or git("rev-parse", "--is-inside-work-tree").returncode != 0:
        pytest.skip("not a git checkout")
    listing = git("ls-files", "--cached", "--others", "--exclude-standard")
    return [ROOT / line for line in listing.stdout.splitlines() if (ROOT / line).is_file()]


def test_no_file_holds_an_email_address(tracked: list[Path]) -> None:
    found = []
    for path in tracked:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for match in _EMAIL.finditer(text):
            if not _is_allowed(match.group(1)):
                found.append(f"{path.relative_to(ROOT)}: {match.group(0)}")
    assert found == []


def test_private_paths_are_ignored_by_git(tracked: list[Path]) -> None:
    for path in (".env", ".env.local", ".venv/pyvenv.cfg", "profile/resume.yaml"):
        assert git("check-ignore", "-q", path).returncode == 0, f"{path} is not ignored"
    assert git("check-ignore", "-q", ".env.example").returncode != 0
    assert not [path for path in tracked if path.relative_to(ROOT).parts[0] in ("profile", ".venv")]


def test_no_env_file_is_tracked(tracked: list[Path]) -> None:
    names = {path.name for path in tracked}
    assert ".env" not in names
    assert not {name for name in names if name.startswith(".env.") and name != ".env.example"}


def test_actions_are_pinned_to_a_commit() -> None:
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    assert workflows, "no workflow files found"
    for workflow in workflows:
        for used in _USES.findall(workflow.read_text(encoding="utf-8")):
            assert _PINNED.match(used), (
                f"{workflow.name}: {used} is not pinned to a full commit SHA"
            )


def test_workflows_cannot_write_to_the_repository() -> None:
    for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        text = workflow.read_text(encoding="utf-8")
        assert re.search(r"^permissions:\n  contents: read\n", text, re.MULTILINE), workflow.name
        assert "pull_request_target" not in text, workflow.name


def test_test_data_is_small_and_invented(tracked: list[Path]) -> None:
    # Real API responses run to megabytes and must never be committed as fixtures.
    tests = [path for path in tracked if path.relative_to(ROOT).parts[0] == "tests"]
    assert tests
    for path in tests:
        assert path.stat().st_size < MAX_TEST_FILE_BYTES, path.name
        assert path.suffix == ".py", f"{path.name}: test data lives in code, not in data files"
