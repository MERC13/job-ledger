"""The tailored resume, made on the laptop from the owner's own file (SPEC.md 2.5, A24, A101).

The daily run stores line numbers, never resume text. Here the numbers are
turned back into the entries and highlights of ``resume.yaml``, which code
copies as they are: nothing in a tailored resume is written by a model. The
result is a RenderCV file, and RenderCV turns it into a PDF on this computer.
"""

from __future__ import annotations

import copy
import hashlib
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from job_ledger.applying.application import Fact, profile_facts
from job_ledger.errors import ConfigError
from job_ledger.matching.profile import (
    HIGHLIGHT,
    ProfileBuild,
    build_profile,
    entry_kind,
    profile_fingerprint,
)

RENDER_TIMEOUT_S = 180
# The kinds of entry whose highlights are chosen. The rest, education among
# them, is kept whole.
_CHOSEN_KINDS = ("experience", "normal")
# Used when the owner's file names no design: one column, black on white, US
# letter, and no "last updated" note or page footer (A104).
DEFAULT_DESIGN: dict[str, Any] = {
    "theme": "engineeringresumes",
    "page": {"size": "us-letter", "show_top_note": False, "show_footer": False},
}
# What RenderCV may see of the environment: where Windows and Python keep
# their files, never a database address or a key.
_PASSED_ON = (
    "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE",
    "APPDATA", "LOCALAPPDATA", "XDG_CACHE_HOME", "XDG_DATA_HOME", "LANG",
)  # fmt: skip


class OtherResume(ConfigError):
    """The resume is not the version an application was made from."""


class RenderError(ConfigError):
    """RenderCV did not make the PDF. The message holds none of its output."""


@dataclass(frozen=True)
class Tailored:
    """A tailored resume, with the numbers of the lines it keeps and leaves out."""

    data: dict[str, Any] = field(repr=False)
    kept: tuple[int, ...]
    left_out: tuple[int, ...]


def resume_facts(
    resume: Mapping[str, Any], profile_fp: str
) -> tuple[ProfileBuild, tuple[Fact, ...]]:
    """The resume's numbered lines, if they are the ones an application was made from."""
    built = build_profile(resume)
    if profile_fingerprint(built.text) != profile_fp:
        raise OtherResume(
            "this application was made from another version of your resume, so its line numbers "
            "do not fit resume.yaml as it is now. Build and upload the profile again "
            "(build-profile), then ask again with draft"
        )
    return built, numbered_lines(built)


def numbered_lines(built: ProfileBuild) -> tuple[Fact, ...]:
    """The profile's lines, if each number names one line of the resume."""
    facts = profile_facts(built.text)
    if len(facts) != len(built.lines):
        raise ConfigError(
            "the resume's lines cannot be numbered: a section has no title, or a line begins "
            'with "## " as a heading does'
        )
    return facts


def tailor(resume: Mapping[str, Any], built: ProfileBuild, bullets: Sequence[int]) -> Tailored:
    """Keep the chosen highlights, in the order chosen, word for word.

    Sections and entries keep the file's order, and an entry its summary. An
    experience or project with no chosen line is left out; every other entry
    is kept whole. With no line chosen at all, the whole resume is kept.
    """
    chosen: dict[tuple[int, int], list[int]] = {}
    touched: set[tuple[int, int]] = set()
    kept: set[int] = set()
    for number in bullets:
        line = built.lines[number - 1]
        touched.add((line.section, line.entry))
        if line.part == HIGHLIGHT and line.highlight is not None:
            chosen.setdefault((line.section, line.entry), []).append(line.highlight)
    data = copy.deepcopy(dict(resume))
    sections: dict[str, Any] = {}
    for place, (title, entries) in enumerate(data["cv"]["sections"].items()):
        left = []
        for number, original in enumerate(entries):
            # Its own copy: a YAML alias makes two entries one object.
            entry = copy.deepcopy(original)
            where = (place, number)
            lines = [
                (index, line)
                for index, line in enumerate(built.lines, start=1)
                if (line.section, line.entry) == where
            ]
            if not bullets or entry_kind(entry) not in _CHOSEN_KINDS or not entry.get("highlights"):
                left.append(entry)
                kept.update(index for index, _ in lines)
                continue
            if where not in touched:
                continue
            picked = chosen.get(where, [])
            highlights = entry["highlights"]
            if picked:
                entry["highlights"] = [highlights[item] for item in picked]
            else:
                del entry["highlights"]
            left.append(entry)
            kept.update(
                index for index, line in lines if line.part != HIGHLIGHT or line.highlight in picked
            )
        if left:
            sections[title] = left
    data["cv"]["sections"] = sections
    data.setdefault("design", copy.deepcopy(DEFAULT_DESIGN))
    everything = range(1, len(built.lines) + 1)
    return Tailored(
        data=data,
        kept=tuple(number for number in everything if number in kept),
        left_out=tuple(number for number in everything if number not in kept),
    )


def not_from_resume(tailored: Mapping[str, Any], resume: Mapping[str, Any]) -> list[str]:
    """Where a tailored file holds something the resume does not, by section and entry.

    An entry must be one of the resume's, apart from highlights left out or
    reordered; every highlight must be there word for word.
    """
    ours, theirs = tailored.get("cv"), resume.get("cv")
    if not isinstance(ours, Mapping) or not isinstance(theirs, Mapping):
        return ["cv"]
    found = [
        f"cv.{key}"
        for key in ours
        if key != "sections" and (key not in theirs or ours[key] != theirs[key])
    ]
    sections = ours.get("sections")
    originals = theirs.get("sections") or {}
    if not isinstance(sections, Mapping):
        return [*found, "cv.sections"]
    for place, (title, entries) in enumerate(sections.items(), start=1):
        known = originals.get(title)
        if not isinstance(entries, list) or not isinstance(known, list):
            found.append(f"section {place}")
            continue
        for number, entry in enumerate(entries, start=1):
            if not any(_comes_from(entry, original) for original in known):
                found.append(f"section {place}, entry {number}")
    return found


def _comes_from(entry: object, original: object) -> bool:
    if not isinstance(entry, Mapping) or not isinstance(original, Mapping):
        return entry == original
    mine = {key: value for key, value in entry.items() if key != "highlights"}
    if mine != {key: value for key, value in original.items() if key != "highlights"}:
        return False
    highlights, known = entry.get("highlights") or [], original.get("highlights") or []
    return isinstance(highlights, list) and all(item in known for item in highlights)


def dump_resume(data: Mapping[str, Any]) -> str:
    """The tailored resume as RenderCV YAML, checked to read back as the same data."""
    import yaml

    text = yaml.safe_dump(dict(data), sort_keys=False, allow_unicode=True, width=1_000_000)
    if yaml.safe_load(text) != data:  # pragma: no cover - PyYAML reads what it writes
        raise ConfigError("the tailored resume could not be written as YAML")
    return str(text)


def _with_photo(text: bytes, folder: Path) -> bytes:
    """The RenderCV file with a photo named from ``folder`` found wherever it is rendered."""
    import yaml

    try:
        data = yaml.safe_load(text.decode("utf-8"))
        photo = data["cv"].get("photo")
    except (yaml.YAMLError, UnicodeDecodeError, AttributeError, KeyError, TypeError):
        # RenderCV says what is wrong with it.
        return text
    if not isinstance(photo, str) or "://" in photo or Path(photo).is_absolute():
        return text
    data["cv"]["photo"] = str((folder / photo).resolve())
    return dump_resume(data).encode("utf-8")


def render_pdf(source: Path, target: Path, photos: Path | None = None) -> dict[str, str]:
    """Turn a RenderCV file into a PDF on this computer, or raise ``RenderError``.

    Returns the SHA-256 of both files, so that a later edit of either shows.
    The file is read once: what is saved while RenderCV runs is not in the
    PDF, and its hash says so. ``photos`` is the folder a photo is named from.

    RenderCV sends no resume text anywhere. It asks pypi.org for its own
    newest version number, and on first use Typst, which it runs, downloads
    one icon package from packages.typst.org. It gets none of the owner's
    settings.
    """
    environment = {name: os.environ[name] for name in _PASSED_ON if name in os.environ}
    environment["PYTHONUTF8"] = "1"
    try:
        text = source.read_bytes()
    except OSError:
        raise RenderError(f"{source.as_posix()} cannot be read, so there is no PDF") from None
    with tempfile.TemporaryDirectory(prefix="job-ledger-") as folder:
        made = Path(folder) / "resume.pdf"
        copied = Path(folder) / "resume.yaml"
        copied.write_bytes(text if photos is None else _with_photo(text, photos))
        command = [
            sys.executable, "-m", "rendercv", "render", str(copied),
            "--dont-generate-markdown", "--dont-generate-html", "--dont-generate-png",
            "--typst-path", str(Path(folder) / "resume.typ"),
            "--pdf-path", str(made),
            "--quiet",
        ]  # fmt: skip
        try:
            done = subprocess.run(
                command,
                env=environment,
                cwd=folder,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=RENDER_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise RenderError("RenderCV did not run, so there is no PDF") from None
        if done.returncode != 0 or not made.is_file():
            if b"No module named rendercv" in done.stderr:
                raise RenderError(
                    "RenderCV is not installed, so there is no PDF: run the install command in "
                    "README.md"
                )
            raise RenderError(
                "RenderCV could not read the tailored resume, so there is no PDF. To see why, "
                f"run: .venv/Scripts/python.exe -m rendercv render {source.as_posix()}"
            )
        pdf = made.read_bytes()
        target.write_bytes(pdf)
    return {
        source.name: hashlib.sha256(text).hexdigest(),
        target.name: hashlib.sha256(pdf).hexdigest(),
    }
