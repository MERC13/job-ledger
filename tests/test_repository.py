"""Guards on the repository itself: nothing private is tracked, and workflows are pinned."""

from __future__ import annotations

import codecs
import os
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
# A YAML key, quoted or not, at the start of a line or inside a flow mapping
# such as "- { uses: owner/repo@sha }". Comments are removed first.
_KEY = r"""(?:^|[\s{{,])['"]?{name}['"]?\s*:"""
# The value on the same line. An empty one means the value is on the next
# line, which these checks cannot read, so it counts as not pinned.
_VALUE = r"""[ \t]*['"]?([^\s'"#,}]*)"""
_USES = re.compile(_KEY.format(name="uses") + _VALUE)
_IMAGE = re.compile(_KEY.format(name="image") + _VALUE)
# "container:" may hold a mapping with an "image:" key, checked above.
_CONTAINER = re.compile(_KEY.format(name="container") + r"""[ \t]*['"]?([^\s'"#,}]+)""")
_PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
_WRITE = re.compile(_KEY.format(name=r"[\w-]+") + r"""\s*['"]?write\b|write-all""")
_PERMISSIONS = re.compile(_KEY.format(name="permissions"))
MAX_TEST_FILE_BYTES = 100_000
# A resume, a cover letter or a spreadsheet export belongs in profile/.
_DOCUMENTS = frozenset(
    {".pdf", ".doc", ".docx", ".odt", ".rtf", ".pages", ".csv", ".tsv", ".xls", ".xlsx"}
    | {".ods", ".numbers"}
)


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
    """Every file git tracks or would add: the ignored ones are left out."""
    if shutil.which("git") is None or git("rev-parse", "--is-inside-work-tree").returncode != 0:
        if os.environ.get("CI"):
            pytest.fail("CI must run these checks in a git checkout")
        pytest.skip("not a git checkout")
    # -z: without it, git quotes a name with unusual characters, and the
    # quoted name matches no file.
    listing = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return [ROOT / name for name in listing.stdout.split("\0") if name and (ROOT / name).is_file()]


def workflows() -> list[Path]:
    folder = ROOT / ".github" / "workflows"
    found = sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")])
    assert found, "no workflow files found"
    return found


def without_comments(text: str) -> list[str]:
    return [line.split(" #")[0] for line in text.splitlines() if not line.lstrip().startswith("#")]


_MARKS = (
    # The UTF-32 marks first: the little-endian one begins with UTF-16's.
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def texts_of(path: Path) -> list[str]:
    """Every reading of a file's text that could hide an address."""
    data = path.read_bytes()
    for mark, encoding in _MARKS:
        if data.startswith(mark):
            return [data.decode(encoding, errors="replace")]
    if b"\0" in data:
        # UTF-16 or UTF-32 without a mark, in either byte order, or binary.
        encodings = ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")
        return [data.decode(encoding, errors="ignore") for encoding in encodings]
    try:
        return [data.decode("utf-8")]
    except UnicodeDecodeError:
        return [data.decode("latin-1")]


def addresses_in(text: str) -> list[str]:
    return [match.group(0) for match in _EMAIL.finditer(text) if not _is_allowed(match.group(1))]


def test_no_file_holds_an_email_address(tracked: list[Path]) -> None:
    found = [
        f"{path.relative_to(ROOT)}: {address}"
        for path in tracked
        for text in texts_of(path)
        for address in addresses_in(text)
    ]
    assert found == []


def test_the_email_check_reads_every_text_encoding(tmp_path: Path) -> None:
    # Put together here so that this file does not hold an address itself.
    address = "someone" + "@" + "private-mail.test"
    encodings = ("utf-8", "latin-1", "utf-16", "utf-16-le", "utf-16-be")
    for encoding in (*encodings, "utf-32", "utf-32-le", "utf-32-be"):
        sample = tmp_path / f"sample-{encoding}.txt"
        sample.write_bytes(f"Caf\u00e9 contact: {address}\n".encode(encoding))
        found = [found for text in texts_of(sample) for found in addresses_in(text)]
        assert found == [address], encoding


def test_private_paths_are_ignored_by_git(tracked: list[Path]) -> None:
    private = (
        ".env",
        ".env.local",
        "prod.env",
        "secrets.env.local",
        ".venv/pyvenv.cfg",
        "profile/resume.yaml",
        "config/companies.toml",
        "config/my-list.toml",
        "discovery-report.json",
        "discovery-report.md",
        "resume.pdf",
        "cover-letter.docx",
        "applications.csv",
        "applications.xlsx",
    )
    for path in private:
        assert git("check-ignore", "-q", path).returncode == 0, f"{path} is not ignored"
    for path in (".env.example", "config/companies.example.toml"):
        assert git("check-ignore", "-q", path).returncode != 0, f"{path} is ignored"
    assert not [path for path in tracked if path.relative_to(ROOT).parts[0] in ("profile", ".venv")]


def test_no_document_is_tracked(tracked: list[Path]) -> None:
    documents = [path.name for path in tracked if path.suffix.lower() in _DOCUMENTS]
    assert documents == []


def test_no_tracked_file_matches_an_ignore_rule() -> None:
    # A file added with "git add -f" stays tracked although it is ignored.
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    listing = git("ls-files", "-z", "--cached", "--ignored", "--exclude-standard")
    assert listing.returncode == 0
    assert [name for name in listing.stdout.split("\0") if name] == []


def test_no_env_file_is_tracked(tracked: list[Path]) -> None:
    names = {path.name for path in tracked}
    assert ".env" not in names
    assert not {name for name in names if name.startswith(".env.") and name != ".env.example"}


def test_actions_are_pinned_to_a_commit() -> None:
    for workflow in workflows():
        lines = without_comments(workflow.read_text(encoding="utf-8"))
        used = [match for line in lines for match in _USES.findall(line)]
        # Every workflow checks out the code, so none uses no action at all.
        assert used, f"{workflow.name}: no action found; the pattern may be out of date"
        for action in used:
            assert _PINNED.match(action), (
                f"{workflow.name}: {action} is not pinned to a full commit SHA"
            )


def test_container_images_are_pinned_to_a_digest() -> None:
    images = []
    for workflow in workflows():
        for line in without_comments(workflow.read_text(encoding="utf-8")):
            images += [(workflow.name, image) for image in _IMAGE.findall(line)]
            images += [(workflow.name, image) for image in _CONTAINER.findall(line)]
    # CI's PostgreSQL service has one, so finding none means the pattern broke.
    assert images, "no image found; the pattern may be out of date"
    for name, image in images:
        assert "@sha256:" in image, f"{name}: {image!r} is not pinned to a digest"


def test_the_pattern_checks_find_what_they_look_for() -> None:
    assert _USES.findall("      - { uses: actions/checkout@v7 }") == ["actions/checkout@v7"]
    assert _USES.findall('        uses: "actions/checkout@v7"') == ["actions/checkout@v7"]
    assert _USES.findall('      - "uses": actions/checkout@v7') == ["actions/checkout@v7"]
    # A value on the next line reads as empty, which is not pinned.
    assert _USES.findall("      - uses:") == [""]
    assert _IMAGE.findall("        image: postgres:17") == ["postgres:17"]
    assert _IMAGE.findall("        image:") == [""]
    assert _CONTAINER.findall("    container: node:22") == ["node:22"]
    assert _CONTAINER.findall("    container:") == []
    for written in (
        "permissions:\n  id-token: write\n",
        'permissions:\n  id-token: "write"\n',
        "permissions: write-all\n",
        '    "permissions": { contents: write }\n',
        "    permissions: { contents: read, packages: 'write' }\n",
    ):
        assert _WRITE.search(written), written
    assert not _WRITE.search("# the scheduled run that writes to the database\n")
    assert not _WRITE.search("permissions:\n  contents: read\n")
    assert len(_PERMISSIONS.findall('permissions:\n  "permissions": {}\n')) == 2


def test_workflows_cannot_write_to_the_repository() -> None:
    for workflow in workflows():
        text = workflow.read_text(encoding="utf-8")
        assert re.search(r"^permissions:\n  contents: read\n", text, re.MULTILINE), workflow.name
        lines = without_comments(text)
        # The one permissions block is the top-level one: no job grants itself more.
        assert sum(len(_PERMISSIONS.findall(line)) for line in lines) == 1, workflow.name
        assert not [line for line in lines if _WRITE.search(line)], workflow.name
        assert "pull_request_target" not in text, workflow.name


def test_test_data_is_small_and_invented(tracked: list[Path]) -> None:
    # Real API responses run to megabytes and must never be committed as fixtures.
    tests = [path for path in tracked if path.relative_to(ROOT).parts[0] == "tests"]
    assert tests
    for path in tests:
        assert path.stat().st_size < MAX_TEST_FILE_BYTES, path.name
        assert path.suffix == ".py", f"{path.name}: test data lives in code, not in data files"


def _workflow(name: str) -> str:
    return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def test_no_workflow_that_reads_a_secret_shows_names() -> None:
    # Names would reach logs, step summaries and reports that are kept.
    for path in workflows():
        text = "\n".join(without_comments(path.read_text(encoding="utf-8")))
        if "secrets." in text:
            assert "--show-names" not in text, f"{path.name} shows names next to a secret"


def test_secrets_are_handed_to_single_steps_only() -> None:
    for path in workflows():
        lines = without_comments(path.read_text(encoding="utf-8"))
        for number, line in enumerate(lines):
            if "secrets." not in line:
                continue
            # The nearest "env:" above must be indented as a step's, under "- name:".
            above = [item for item in lines[:number] if item.strip() == "env:"]
            assert above, f"{path.name}: a secret outside an env block"
            assert above[-1].startswith(" " * 8), f"{path.name}: a secret in job or workflow env"


def test_the_schedule_does_nothing_until_it_is_turned_on() -> None:
    text = _workflow("daily.yml")
    assert "schedule:" in text
    assert (
        "      && (github.event_name == 'workflow_dispatch' || vars.DAILY_RUN_ENABLED == 'true')"
        in text
    )
    assert "--dry-run" not in text


@pytest.mark.parametrize("name", ["daily.yml", "migrate.yml"])
def test_only_mains_code_writes_to_the_database(name: str) -> None:
    assert "github.ref == 'refs/heads/main'" in _workflow(name)


@pytest.mark.parametrize("name", ["daily.yml", "migrate.yml"])
def test_writers_to_the_database_wait_for_each_other(name: str) -> None:
    # Set on the job, not the workflow: GitHub keeps one waiting run per
    # group, so a skipped scheduled run at workflow level could cancel a
    # waiting migration.
    lines = [line.rstrip() for line in without_comments(_workflow(name))]
    assert "concurrency:" not in lines, "concurrency is set for the whole workflow"
    assert "    concurrency:" in lines
    assert "      group: database" in lines
    assert "      cancel-in-progress: false" in lines


def test_the_daily_run_applies_waiting_migrations_first() -> None:
    text = _workflow("daily.yml")
    assert text.index("python -m job_ledger migrate") < text.index("python -m job_ledger discover")


def test_the_company_list_secret_is_written_privately_and_removed() -> None:
    text = _workflow("daily.yml")
    assert "umask 077" in text
    assert '"$RUNNER_TEMP/companies.toml"' in text
    assert 'rm -f "$RUNNER_TEMP/companies.toml"' in text
