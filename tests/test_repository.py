"""Guards on the repository itself: nothing private is tracked, workflows are pinned, the
daily run hands decisions exactly what they read, and backups keep secrets to their steps."""

from __future__ import annotations

import base64
import codecs
import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

import scenario
from job_ledger.applying.drafts import draft_settings
from job_ledger.claude.budget import (
    APPLY_RUN_CAP_VARIABLE,
    BUDGET_VARIABLE,
    PREP_RUN_CAP_VARIABLE,
    RATE_RUN_CAP_VARIABLE,
    ROUGH_RUN_CAP_VARIABLE,
    RUN_CAP_VARIABLE,
    SHARE_VARIABLE,
    SINCE_VARIABLE,
)
from job_ledger.claude.messages import API_KEY_NAME
from job_ledger.claude.pricing import PRICES
from job_ledger.cli import build_parser
from job_ledger.maintenance import backup
from job_ledger.matching.rating import rate_settings
from job_ledger.matching.rough import rough_settings
from job_ledger.matching.settings import (
    DEFAULT_MODEL,
    MODEL_VARIABLE,
    PREFERENCES_SECRET,
    PROFILE_SECRET,
    SECRET_NAMES,
    VARIABLE_NAMES,
    settings_from_env,
)
from job_ledger.prep.prep import prep_settings
from job_ledger.public_list.second_source import URL_VARIABLE, url_from_env
from job_ledger.web.http import ALLOWED_HOSTS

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
        "text-retention-report.json",
        "resume.pdf",
        "cover-letter.docx",
        "applications.csv",
        "applications.xlsx",
        # The dashboard's installed packages, build output, Vercel link and env files.
        "dashboard/node_modules/next/package.json",
        "dashboard/.next/server/app/page.js",
        "dashboard/.vercel/project.json",
        "dashboard/.env",
        "dashboard/.env.local",
        "dashboard/.env.production.local",
        "dashboard/next-env.d.ts",
        "dashboard/tsconfig.tsbuildinfo",
    )
    for path in private:
        assert git("check-ignore", "-q", path).returncode == 0, f"{path} is not ignored"
    for path in (
        ".env.example",
        "config/companies.example.toml",
        "dashboard/package-lock.json",
        "dashboard/src/data/db.ts",
        "dashboard/scripts/check-build.mjs",
    ):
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


@pytest.mark.parametrize("name", ["daily.yml", "migrate.yml", "backup.yml"])
def test_only_mains_code_writes_to_the_database(name: str) -> None:
    assert "github.ref == 'refs/heads/main'" in _workflow(name)


@pytest.mark.parametrize("name", ["daily.yml", "migrate.yml", "backup.yml"])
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


# What decisions read in the daily run, by the code's own names (SPEC.md 6.5).
_DECISION_SECRETS = (*SECRET_NAMES, API_KEY_NAME)
_DECISION_VARIABLES = (
    *VARIABLE_NAMES,
    PREP_RUN_CAP_VARIABLE,
    APPLY_RUN_CAP_VARIABLE,
    RATE_RUN_CAP_VARIABLE,
    ROUGH_RUN_CAP_VARIABLE,
    URL_VARIABLE,
)
_DISCOVER = re.compile(r"\bjob_ledger\s+discover\b")
# "secrets.NAME", "vars.NAME", or the same written as secrets['NAME']. GitHub
# reads context and secret names in any case, so the pattern does too.
_REFERENCE = re.compile(
    r"""\b(secrets|vars)\s*(?:\.\s*(\w+)|\[\s*['"](\w+)['"]\s*\])""", re.IGNORECASE
)
_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
# A whole context, as in toJSON(secrets), or a name worked out by an
# expression, as in secrets[format(...)]: either can hand over any secret.
_ALL_SECRETS = re.compile(
    r"""\b(?:secrets|vars)\b(?!\s*\.|\s*\[\s*['"]\w+['"]\s*\])""", re.IGNORECASE
)


def _load(path: Path) -> dict[Any, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path.name
    return data


def _runs_discover(step: dict[str, Any]) -> bool:
    return bool(_DISCOVER.search(str(step.get("run", ""))))


def _discover_step() -> dict[str, Any]:
    """The daily run's one step that reads the boards and decides."""
    data = _load(ROOT / ".github" / "workflows" / "daily.yml")
    found = [
        step
        for job in data["jobs"].values()
        for step in job.get("steps", [])
        if _runs_discover(step)
    ]
    assert len(found) == 1, "the daily run should run discover in exactly one step"
    return found[0]


def _strings(node: Any) -> Iterator[str]:
    """Every key and value in a part of a workflow."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield str(key)
            yield from _strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)
    elif node is not None:
        yield str(node)


def _references(node: Any) -> set[str]:
    return {
        f"{context.lower()}.{(dotted or indexed).upper()}"
        for text in _strings(node)
        for context, dotted, indexed in _REFERENCE.findall(text)
    }


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def test_the_daily_run_decides_without_verbose_output_or_names() -> None:
    words = shlex.split(_discover_step()["run"])
    assert words[:3] == ["python", "-m", "job_ledger"]
    # The program's own parser reads the command, so an abbreviation such as
    # --verb counts as the option it stands for.
    args, unknown = build_parser().parse_known_args(words[3:])
    assert unknown == []
    assert args.command == "discover"
    assert args.decide, "the daily run does not pass --decide"
    assert args.prep, "the daily run does not pass --prep"
    assert args.miss_rate, "the daily run does not pass --miss-rate"
    assert args.rate, "the daily run does not pass --rate"
    assert args.rough, "the daily run does not pass --rough"
    assert not args.dry_run
    assert not args.show_names, "--show-names puts company names in the log"
    assert not args.verbose, "--verbose prints error details that can name the database"


def test_a_failed_daily_run_fails_its_job() -> None:
    # Exit codes 1, 4 and 5 must fail the job, so GitHub sends its email (A48).
    data = _load(ROOT / ".github" / "workflows" / "daily.yml")
    for name, job in data["jobs"].items():
        assert "continue-on-error" not in job, name
        for step in job.get("steps", []):
            assert "continue-on-error" not in step, step.get("name")


_PRUNE = re.compile(r"\bjob_ledger\s+prune-text\b")


def _daily_steps() -> list[dict[str, Any]]:
    data = _load(ROOT / ".github" / "workflows" / "daily.yml")
    return [step for job in data["jobs"].values() for step in job.get("steps", [])]


def test_the_daily_run_removes_old_text_after_reading_the_boards() -> None:
    steps = _daily_steps()
    found = [number for number, step in enumerate(steps) if _PRUNE.search(str(step.get("run")))]
    assert len(found) == 1, "the daily run should run prune-text in exactly one step"
    step = steps[found[0]]
    assert found[0] > steps.index(_discover_step())
    # Also after a failed read, but not after a cancelled run (SPEC.md A32).
    assert step.get("if") == "${{ !cancelled() }}"
    # A stuck removal or VACUUM is stopped after 20 minutes, inside the job's 110.
    assert step.get("timeout-minutes") == 20
    # Only the database: never the company list, the profile or the key.
    assert step.get("env") == {"DATABASE_URL": "${{ secrets.DATABASE_URL }}"}
    words = shlex.split(step["run"])
    assert words[:3] == ["python", "-m", "job_ledger"]
    args, unknown = build_parser().parse_known_args(words[3:])
    assert unknown == []
    assert args.command == "prune-text"
    assert not args.dry_run
    assert not args.verbose, "--verbose prints error details that can name the database"
    assert args.max_postings == 5000
    assert args.report_json == "text-retention-report.json"
    assert args.summary_file == "$GITHUB_STEP_SUMMARY"
    kept = [step for step in steps if step.get("name") == "Keep the report"]
    assert len(kept) == 1
    assert "text-retention-report.json" in kept[0]["with"]["path"].split()


def test_the_daily_run_hands_decisions_their_secrets_and_variables() -> None:
    # Exactly these: anything more that reaches this step is a choice made here too.
    expected = {"DATABASE_URL": "${{ secrets.DATABASE_URL }}"}
    expected |= {name: f"${{{{ secrets.{name} }}}}" for name in _DECISION_SECRETS}
    expected |= {name: f"${{{{ vars.{name} }}}}" for name in _DECISION_VARIABLES}
    assert _discover_step().get("env") == expected


def test_no_other_step_sees_what_decisions_read() -> None:
    private = {f"secrets.{name}" for name in _DECISION_SECRETS}
    private |= {f"vars.{name}" for name in _DECISION_VARIABLES}
    for path in workflows():
        data = _load(path)
        # The workflow and each job without their steps: env set there reaches every step.
        parts: list[Any] = [{key: value for key, value in data.items() if key != "jobs"}]
        for job in data["jobs"].values():
            assert job.get("secrets") != "inherit", f"{path.name} hands on every secret"
            parts.append({key: value for key, value in job.items() if key != "steps"})
            parts += [
                step
                for step in job.get("steps", [])
                if not (path.name == "daily.yml" and _runs_discover(step))
            ]
        found = sorted(set().union(*map(_references, parts)) & private)
        assert found == [], f"{path.name}: {found} reach more than the step that decides"
        everything = [
            expression
            for text in _strings(data)
            for expression in _EXPRESSION.findall(text)
            if _ALL_SECRETS.search(expression)
        ]
        assert everything == [], f"{path.name} hands a whole context or a computed name to a step"


def test_the_reference_pattern_finds_both_spellings() -> None:
    step = {"env": {"A": "${{ secrets.ANTHROPIC_API_KEY }}", "B": "${{ vars['CLAUDE_MODEL'] }}"}}
    assert _references(step) == {"secrets.ANTHROPIC_API_KEY", "vars.CLAUDE_MODEL"}
    # Any case: GitHub finds the secret either way.
    other = {
        "env": {"A": "${{ Secrets.anthropic_api_key }}", "B": "${{ VARS [ 'claude_model' ] }}"}
    }
    assert _references(other) == {"secrets.ANTHROPIC_API_KEY", "vars.CLAUDE_MODEL"}
    for whole in (" toJSON(secrets) ", " toJSON(vars) ", " secrets[format('{0}_TEXT', 'X')] "):
        assert _ALL_SECRETS.search(whole), whole
    for single in (" secrets.DATABASE_URL ", " vars['CLAUDE_MODEL'] ", " Secrets . X "):
        assert not _ALL_SECRETS.search(single), single


def test_the_names_handed_over_are_the_ones_the_code_reads() -> None:
    # Every value differs from its default, so a name the code does not read fails here.
    model = sorted(set(PRICES) - {DEFAULT_MODEL})[0]
    environ = {
        PROFILE_SECRET: _b64(scenario.STORY_PROFILE),
        PREFERENCES_SECRET: _b64(scenario.STORY_PREFERENCES),
        API_KEY_NAME: "test-key",
        MODEL_VARIABLE: model,
        RUN_CAP_VARIABLE: "0.50",
        BUDGET_VARIABLE: "10",
        SHARE_VARIABLE: "5",
        SINCE_VARIABLE: "2026-01-04T02:37:00Z",
        PREP_RUN_CAP_VARIABLE: "0.75",
        APPLY_RUN_CAP_VARIABLE: "0.60",
        RATE_RUN_CAP_VARIABLE: "0.40",
        ROUGH_RUN_CAP_VARIABLE: "0.30",
        URL_VARIABLE: scenario.LIST_URL,
    }
    assert url_from_env(environ) == scenario.LIST_URL
    assert set(environ) == {*_DECISION_SECRETS, *_DECISION_VARIABLES}
    settings = settings_from_env(environ)
    assert settings is not None
    assert settings.model == model
    assert settings.api_key == "test-key"
    limits = settings.limits
    assert (limits.run_cap, limits.budget, limits.share) == (
        Decimal("0.50"),
        Decimal("10"),
        Decimal("5"),
    )
    assert limits.since == datetime(2026, 1, 4, 2, 37, tzinfo=UTC)
    prep = prep_settings(settings, environ)
    assert (prep.limits.run_cap, prep.limits.budget) == (Decimal("0.75"), Decimal("10"))
    assert (prep.model, prep.api_key) == (model, "test-key")
    drafts = draft_settings(settings, environ)
    assert (drafts.limits.run_cap, drafts.limits.budget) == (Decimal("0.60"), Decimal("10"))
    assert (drafts.model, drafts.api_key) == (model, "test-key")
    rate = rate_settings(settings, environ)
    assert (rate.limits.run_cap, rate.limits.budget) == (Decimal("0.40"), Decimal("10"))
    assert (rate.model, rate.api_key) == (model, "test-key")
    rough = rough_settings(settings, environ)
    assert (rough.limits.run_cap, rough.limits.budget) == (Decimal("0.30"), Decimal("10"))
    assert (rough.model, rough.api_key) == (model, "test-key")


# --- The weekly backup (SPEC.md, A33 and A55 to A59) ----------------------------

_MAIN_ONLY = "github.ref == 'refs/heads/main'"
_BACKUP_COMMAND = re.compile(r"\bjob_ledger\s+(backup-[a-z]+)\b")
# Not the user name in an address such as postgresql://postgres:...
_POSTGRES_IMAGE = re.compile(r"(?<![/\w])postgres:[^\s\"']+")
_DATABASE_ADDRESS = re.compile(r"postgres(?:ql)?://\S+")


def _jobs(name: str) -> dict[str, Any]:
    return _load(ROOT / ".github" / "workflows" / name)["jobs"]


def _backup_steps(name: str) -> list[tuple[str, dict[str, Any]]]:
    """Each step that runs a backup command, with the command's name."""
    return [
        (match[1], step)
        for job in _jobs(name).values()
        for step in job.get("steps", [])
        if (match := _BACKUP_COMMAND.search(str(step.get("run", ""))))
    ]


def _ci_postgres_image() -> str:
    image = _jobs("ci.yml")["test"]["services"]["postgres"]["image"]
    assert re.fullmatch(r"postgres:17@sha256:[0-9a-f]{64}", image)
    return str(image)


def test_backups_read_the_database_only_from_main() -> None:
    jobs = _jobs("backup.yml")
    assert jobs["dump"]["if"] == _MAIN_ONLY
    # The restore test runs only after a dump, so only from main too.
    assert jobs["restore-test"]["needs"] == "dump"
    assert set(jobs) == {"dump", "restore-test"}


def test_the_backup_waits_for_the_daily_run_and_migrations() -> None:
    data = _load(ROOT / ".github" / "workflows" / "backup.yml")
    assert "concurrency" not in data
    database = {"group": "database", "cancel-in-progress": False}
    assert data["jobs"]["dump"]["concurrency"] == database
    # The restore test never touches the database, so it does not wait.
    assert "concurrency" not in data["jobs"]["restore-test"]
    for other in ("daily.yml", "migrate.yml"):
        assert [job.get("concurrency") for job in _jobs(other).values()] == [database], other


@pytest.mark.parametrize("name", ["backup.yml", "backup-round-trip.yml"])
def test_the_backup_tools_are_the_image_ci_tests_against(name: str) -> None:
    expected = _ci_postgres_image()
    text = "\n".join(without_comments(_workflow(name)))
    found = _POSTGRES_IMAGE.findall(text)
    # backup.yml: the restore test's service, and pg_dump and pg_restore.
    assert len(found) >= 3
    assert set(found) == {expected}, f"{name}: every PostgreSQL image must be CI's, by digest"
    for command, step in _backup_steps(name):
        args, unknown = build_parser().parse_known_args(shlex.split(step["run"])[3:])
        assert unknown == [] and args.command == command
        if hasattr(args, "image"):
            assert args.image == expected


@pytest.mark.parametrize("name", ["backup.yml", "backup-round-trip.yml"])
def test_the_backup_steps_run_the_four_commands_in_order_and_never_verbose(name: str) -> None:
    steps = _backup_steps(name)
    assert [command for command, _ in steps] == [
        "backup-dump",
        "backup-encrypt",
        "backup-decrypt",
        "backup-check",
    ]
    for _, step in steps:
        words = shlex.split(step["run"])
        assert words[:3] == ["python", "-m", "job_ledger"]
        args, unknown = build_parser().parse_known_args(words[3:])
        assert unknown == []
        assert not args.verbose, "--verbose prints error details that can name the database"


def test_no_passphrase_is_ever_given_as_an_argument() -> None:
    # gpg reads it from a file descriptor; --passphrase and --passphrase-file
    # would put it, or its file, on a command line.
    argument = re.compile(r"--passphrase(?!-fd\b)")
    sources = sorted((ROOT / "src" / "job_ledger").rglob("*.py"))
    for path in [*workflows(), *sources]:
        assert not argument.search(path.read_text(encoding="utf-8")), path.name
    assert "--passphrase-fd" in " ".join(backup.GPG_OPTIONS)


def test_the_restore_job_never_sees_the_database_address() -> None:
    job = _jobs("backup.yml")["restore-test"]
    texts = list(_strings(job))
    assert not [text for text in texts if re.search(r"(?<![A-Z_])DATABASE_URL", text)]
    assert not {ref for ref in _references(job) if ref != "secrets.BACKUP_PASSPHRASE"}
    (address,) = [address for text in texts for address in _DATABASE_ADDRESS.findall(text)]
    assert address == "postgresql://postgres:postgres@localhost:5432/job_ledger_restore_test"
    service = job["services"]["postgres"]["env"]
    assert service["POSTGRES_DB"] == "job_ledger_restore_test"


def test_only_the_encrypted_dump_is_kept_and_for_90_days() -> None:
    uploads = [
        step
        for job in _jobs("backup.yml").values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert len(uploads) == 1
    options = uploads[0]["with"]
    paths = str(options["path"]).splitlines()
    names = [path.rsplit("/", 1)[1] for path in paths]
    assert names == [backup.ENCRYPTED_NAME, backup.COUNTS_NAME, backup.SUMS_NAME]
    assert not [path for path in paths if path.endswith(backup.DUMP_NAME) or "*" in path]
    assert options["retention-days"] == 90
    assert options["compression-level"] == 0
    assert options["if-no-files-found"] == "error"
    assert options["name"] == "database-backup"
    # With no condition the upload runs only if every step before it passed,
    # so a dump over BACKUP_MAX_MB, which fails the encrypt step, is not kept.
    steps = _jobs("backup.yml")["dump"]["steps"]
    assert "if" not in uploads[0]
    encrypt = next(step for step in steps if "backup-encrypt" in str(step.get("run", "")))
    assert steps.index(encrypt) < steps.index(uploads[0])
    downloads = [
        step["with"]["name"]
        for step in _jobs("backup.yml")["restore-test"]["steps"]
        if str(step.get("uses", "")).startswith("actions/download-artifact@")
    ]
    assert downloads == ["database-backup"]


@pytest.mark.parametrize("job", ["dump", "restore-test"])
def test_the_plaintext_dump_is_removed_whatever_happens(job: str) -> None:
    steps = _jobs("backup.yml")[job]["steps"]
    removals = [step for step in steps if "rm -f" in str(step.get("run", ""))]
    assert [step["run"] for step in removals] == [f'rm -f "$RUNNER_TEMP/backup/{backup.DUMP_NAME}"']
    assert removals[0]["if"] == "always()"
    if job == "dump":
        upload = next(step for step in steps if "upload-artifact" in str(step.get("uses", "")))
        assert steps.index(removals[0]) < steps.index(upload)


def test_each_backup_secret_reaches_only_the_steps_that_need_it() -> None:
    found: dict[str, list[str]] = {}
    for job in _jobs("backup.yml").values():
        for step in job.get("steps", []):
            match = _BACKUP_COMMAND.search(str(step.get("run", "")))
            for reference in _references(step):
                found.setdefault(reference, []).append(match[1] if match else step["name"])
    assert found == {
        "secrets.DATABASE_URL": ["backup-dump"],
        "secrets.BACKUP_PASSPHRASE": ["backup-encrypt", "backup-decrypt"],
        "vars.BACKUP_MAX_MB": ["backup-encrypt"],
    }
    for path in workflows():
        if path.name != "backup.yml":
            refs = _references(_load(path))
            assert "secrets.BACKUP_PASSPHRASE" not in refs, path.name


def test_a_failed_backup_fails_its_job() -> None:
    # A failed backup sends GitHub's failed-run email; a cancelled or dropped
    # one sends nothing (A59).
    for name, job in _jobs("backup.yml").items():
        assert "continue-on-error" not in job, name
        for step in job.get("steps", []):
            assert "continue-on-error" not in step, step.get("name")


def test_the_round_trip_uses_no_secret_and_only_throwaway_local_databases() -> None:
    data = _load(ROOT / ".github" / "workflows" / "backup-round-trip.yml")
    text = _workflow("backup-round-trip.yml")
    assert _references(data) == set()
    assert "secrets" not in "\n".join(without_comments(text)).lower()
    addresses = _DATABASE_ADDRESS.findall(text)
    assert len(addresses) == 3
    for address in addresses:
        assert re.fullmatch(r"postgresql://postgres:postgres@localhost:543[23]/\w+_test", address)
    # It runs on the pull requests that change what it tries ("on" reads as True in YAML).
    paths = data[True]["pull_request"]["paths"]
    for path in (
        "src/job_ledger/maintenance/backup.py",
        "src/job_ledger/migrations/**",
        # The seed writes the owner's statuses through it.
        "src/job_ledger/owner/owner.py",
        ".github/workflows/backup.yml",
        ".github/workflows/backup-round-trip.yml",
    ):
        assert path in paths


def test_every_path_a_workflow_waits_for_exists(tracked: list[Path]) -> None:
    # GitHub reports nothing when a filter names a moved file: the workflow
    # just stops running for it.
    names = [path.relative_to(ROOT).as_posix() for path in tracked]
    checked = 0
    for workflow in workflows():
        events = _load(workflow)[True]
        for event in events.values() if isinstance(events, dict) else ():
            for pattern in (event or {}).get("paths", ()) if isinstance(event, dict) else ():
                folder = pattern.removesuffix("**")
                assert any(
                    name.startswith(folder) if folder != pattern else name == pattern
                    for name in names
                ), f"{workflow.name}: {pattern}"
                checked += 1
    assert checked > 20


# --- The dashboard (milestone 4) ---------------------------------------------------------

_DASHBOARD = ROOT / "dashboard"
_DASHBOARD_STEPS = [
    "npm ci",
    "npm run lint",
    "npm run typecheck",
    "npm test",
    "npm run build",
    "npm run check:build",
]
_EXACT_VERSION = re.compile(r"\d+\.\d+\.\d+")


def _dashboard_job() -> dict[str, Any]:
    return _jobs("ci.yml")["dashboard"]


def _package() -> dict[str, Any]:
    data = json.loads((_DASHBOARD / "package.json").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_ci_lints_tests_and_builds_the_dashboard() -> None:
    job = _dashboard_job()
    assert job["defaults"] == {"run": {"working-directory": "dashboard"}}
    steps = job["steps"]
    assert [step.get("run") for step in steps if "run" in step] == _DASHBOARD_STEPS
    assert steps[0]["uses"].startswith("actions/checkout@")
    assert steps[0]["with"] == {"persist-credentials": False}
    for step in steps:
        assert "continue-on-error" not in step, step.get("name")
    assert "continue-on-error" not in job


def test_the_dashboard_runs_on_the_node_that_vercel_will_use() -> None:
    [setup] = [
        step for step in _dashboard_job()["steps"] if "actions/setup-node@" in step.get("uses", "")
    ]
    engines = _package()["engines"]["node"]
    assert re.fullmatch(r"\d+\.x", engines)
    assert setup["with"]["node-version"] == engines.removesuffix(".x")
    assert setup["with"]["cache-dependency-path"] == "dashboard/package-lock.json"


def test_the_dashboard_tests_run_against_ci_postgres_and_fail_if_skipped() -> None:
    job = _dashboard_job()
    assert job["services"]["postgres"]["image"] == _ci_postgres_image()
    database = job["services"]["postgres"]["env"]["POSTGRES_DB"]
    assert database.endswith("_test")
    assert job["env"]["TEST_DATABASE_URL"] == (
        f"postgresql://postgres:postgres@localhost:5432/{database}"
    )
    assert job["env"]["REQUIRE_POSTGRES_TESTS"] == "1"


def test_the_dashboard_job_sees_no_secret_and_builds_with_an_invented_address() -> None:
    job = _dashboard_job()
    assert _references(job) == set()
    text = "\n".join(without_comments(_workflow("ci.yml")))
    assert "secrets" not in text.lower()
    by_run = {step.get("run"): step for step in job["steps"]}
    build = by_run["npm run build"]["env"]["DASHBOARD_DATABASE_URL"]
    # The check reads the address the build had, to look for it in the output.
    assert by_run["npm run check:build"]["env"]["DASHBOARD_DATABASE_URL"] == build
    assert re.fullmatch(
        r"postgresql://job_ledger_dashboard\.\w+:\w{8,}@[\w-]{8,}\.example\.com:6543/postgres",
        build,
    )
    for step in job["steps"]:
        if step.get("run") not in ("npm run build", "npm run check:build"):
            assert "DASHBOARD_DATABASE_URL" not in step.get("env", {}), step.get("name")
    assert "DASHBOARD_DATABASE_URL" not in job["env"]


def test_the_dashboard_pins_exact_versions_in_a_committed_lockfile() -> None:
    package = _package()
    wanted = {**package["dependencies"], **package["devDependencies"]}
    assert wanted
    for name, version in wanted.items():
        assert _EXACT_VERSION.fullmatch(version), f"{name} {version} is not an exact version"
    lock = json.loads((_DASHBOARD / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["lockfileVersion"] == 3
    root = lock["packages"][""]
    assert root["dependencies"] == package["dependencies"]
    assert root["devDependencies"] == package["devDependencies"]
    for name, version in wanted.items():
        assert lock["packages"][f"node_modules/{name}"]["version"] == version, name
    npmrc = (_DASHBOARD / ".npmrc").read_text(encoding="utf-8").splitlines()
    assert "save-exact=true" in npmrc


def test_the_architecture_guide_names_every_folder_and_nothing_that_is_gone(
    tracked: list[Path],
) -> None:
    text = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    named = set(re.findall(r"`([^`\s]+)`", text))
    paths = {path.relative_to(ROOT).as_posix() for path in tracked if path.exists()}
    package = "src/job_ledger/"
    inside = {path.removeprefix(package) for path in paths if path.startswith(package)}
    folders = {f"{path.split('/')[0]}/" for path in inside if "/" in path}
    files = {path for path in inside if "/" not in path} - {"__init__.py"}
    site = {f"{path.rsplit('/', 1)[0]}/" for path in paths if path.startswith("dashboard/src/")}
    site = {"/".join(folder.split("/")[:3]) + "/" for folder in site}
    workflows = {Path(path).name for path in paths if path.startswith(".github/workflows/")}
    assert sorted((folders | files | site | workflows) - named) == []
    # Whatever reads like a file or a folder is one.
    places = [ROOT, ROOT / package, ROOT / ".github" / "workflows", ROOT / "dashboard/src/app"]
    told = [name for name in named if re.search(r"/$|\.(?:py|ts|toml|yml|sql|md)$", name)]
    gone = [name for name in told if not any((place / name).exists() for place in places)]
    assert sorted(gone) == []
