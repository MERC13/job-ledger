"""The tailored resume: only the owner's own words, in a PDF (SPEC.md A24, A101 and A104).

Every resume here is invented. One test runs the real RenderCV, on this computer.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

import scenario
from job_ledger.errors import ConfigError
from job_ledger.matching.profile import build_profile, load_resume, profile_fingerprint
from job_ledger.owner import tailor
from job_ledger.owner.tailor import (
    RenderError,
    dump_resume,
    not_from_resume,
    render_pdf,
    resume_facts,
)
from scenario import CAFE, CUT, EDUCATION, GUIDE, LABS, MAPPED, NIGHTLY, SKILLS, TRAINED

RESUME = scenario.APPLY_RESUME
BUILT = build_profile(RESUME)
SECTIONS = RESUME["cv"]["sections"]


def tailored(*bullets: int, resume: Any = RESUME) -> Any:
    return tailor.tailor(resume, build_profile(resume), bullets)


def test_the_chosen_lines_are_the_owners_own_words_in_the_order_chosen() -> None:
    before = copy.deepcopy(RESUME)
    made = tailored(CUT, MAPPED, NIGHTLY)
    sections = made.data["cv"]["sections"]
    assert list(sections) == ["Education", "Experience", "Projects", "Skills"]
    (labs,) = sections["Experience"]
    # The markup and the summary come from the file, not from the profile text.
    assert labs["highlights"] == [
        "Cut report time by 40%",
        "Built a *nightly* job in Python that read 12 tables",
    ]
    assert labs["summary"] == "Internal tools"
    assert sections["Projects"][0]["highlights"] == ["Mapped 30 trails with PostgreSQL"]
    # What has no line to choose is kept whole.
    assert sections["Education"] == SECTIONS["Education"]
    assert sections["Skills"] == SECTIONS["Skills"]
    assert made.data["cv"]["email"] == RESUME["cv"]["email"]
    assert before == RESUME, "the owner's file is not changed"
    assert not_from_resume(made.data, RESUME) == []


def test_every_line_is_either_kept_or_left_out() -> None:
    made = tailored(CUT)
    assert made.left_out == (NIGHTLY, GUIDE, CAFE, TRAINED, 10, 11, 12)
    assert made.kept == (EDUCATION, 2, LABS, 4, CUT, SKILLS)
    assert sorted(made.kept + made.left_out) == list(range(1, len(BUILT.lines) + 1))


def test_an_entry_chosen_by_its_summary_alone_keeps_no_highlight() -> None:
    (labs,) = tailored(4).data["cv"]["sections"]["Experience"]
    assert "highlights" not in labs and labs["summary"] == "Internal tools"


def test_with_no_line_chosen_the_whole_resume_is_kept() -> None:
    made = tailored()
    assert made.data["cv"] == RESUME["cv"]
    assert made.left_out == () and len(made.kept) == len(BUILT.lines)


def test_two_entries_that_are_one_object_are_tailored_apart() -> None:
    # What a YAML alias makes.
    resume = copy.deepcopy(RESUME)
    entries = resume["cv"]["sections"]["Experience"]
    entries.append(entries[0])
    numbers = [
        number
        for number, line in enumerate(build_profile(resume).lines, start=1)
        if (line.section, line.highlight) == (1, 1)
    ]
    kept = tailored(*numbers, resume=resume).data["cv"]["sections"]["Experience"]
    assert [entry["highlights"] for entry in kept] == [["Cut report time by 40%"]] * 2


@pytest.mark.parametrize(
    "change",
    [
        lambda sections: sections["Skills"].append("## Awards"),
        lambda sections: sections.update({"": sections.pop("Skills")}),
    ],
)
def test_a_resume_whose_lines_cannot_be_numbered_is_refused_before_it_is_paid_for(
    change: Any,
) -> None:
    resume = copy.deepcopy(RESUME)
    change(resume["cv"]["sections"])
    try:
        built = build_profile(resume)
    except ConfigError:
        return
    with pytest.raises(ConfigError, match="cannot be numbered"):
        tailor.numbered_lines(built)


def test_an_entry_without_highlights_is_kept() -> None:
    resume = copy.deepcopy(RESUME)
    del resume["cv"]["sections"]["Experience"][1]["highlights"]
    kept = tailored(CUT, resume=resume).data["cv"]["sections"]["Experience"]
    assert [entry["company"] for entry in kept] == ["Sample Labs", "Placeholder Cafe"]


def test_the_owners_design_is_kept_and_a_plain_one_is_the_default() -> None:
    assert tailored(CUT).data["design"] == tailor.DEFAULT_DESIGN
    resume = {**copy.deepcopy(RESUME), "design": {"theme": "sb2nov"}}
    assert tailored(CUT, resume=resume).data["design"] == {"theme": "sb2nov"}


def test_numbers_of_another_version_of_the_resume_are_refused() -> None:
    built, facts = resume_facts(RESUME, profile_fingerprint(BUILT.text))
    assert len(facts) == len(built.lines)
    changed = copy.deepcopy(RESUME)
    changed["cv"]["sections"]["Experience"][0]["highlights"].reverse()
    with pytest.raises(ConfigError, match="another version of your resume"):
        resume_facts(changed, profile_fingerprint(BUILT.text))


def test_the_yaml_reads_back_as_the_same_resume(tmp_path: Path) -> None:
    resume = copy.deepcopy(RESUME)
    resume["cv"]["sections"]["Skills"][0]["details"] = "C++, caf\u00e9: yes, 'quotes' # no comment"
    made = tailored(CUT, resume=resume)
    path = tmp_path / "resume.yaml"
    path.write_text(dump_resume(made.data), encoding="utf-8")
    assert load_resume(path) == made.data


# --- nothing that the resume does not hold ---------------------------------------------------


@pytest.mark.parametrize(
    ("change", "place"),
    [
        (lambda cv: cv["sections"]["Experience"][0]["highlights"].append("Led ten people"), "section 2, entry 1"),
        (lambda cv: cv["sections"]["Experience"][0].update(position="Data Scientist"), "section 2, entry 1"),
        (lambda cv: cv["sections"]["Experience"][0].update(end_date="2026-12"), "section 2, entry 1"),
        (lambda cv: cv["sections"]["Skills"].append({"label": "Tools", "details": "Spark"}), "section 3, entry 2"),
        (lambda cv: cv["sections"].update(Awards=["Best intern"]), "section 4"),
        (lambda cv: cv.update(name="Dr. Alex Example"), "cv.name"),
        (lambda cv: cv.update(headline="Ten years of Python"), "cv.headline"),
        (lambda cv: cv.update(sections=None), "cv.sections"),
    ],
)  # fmt: skip
def test_a_line_that_is_not_in_the_resume_is_found(change: Any, place: str) -> None:
    edited = copy.deepcopy(tailored(CUT, NIGHTLY).data)
    change(edited["cv"])
    assert not_from_resume(edited, RESUME) == [place]


def test_leaving_out_and_reordering_are_not_inventions() -> None:
    edited = copy.deepcopy(tailored(CUT, NIGHTLY).data)
    edited["cv"]["sections"]["Experience"][0]["highlights"].reverse()
    del edited["cv"]["sections"]["Skills"]
    del edited["cv"]["phone"]
    edited["design"] = {"theme": "classic"}
    assert not_from_resume(edited, RESUME) == []
    assert not_from_resume({}, RESUME) == ["cv"]


# --- RenderCV ----------------------------------------------------------------------------------


@pytest.fixture
def offline(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """RenderCV without the network, which it would use twice.

    Its version check finds a fresh answer in the cache. Typst finds a
    stand-in for the icon package that it downloads on first use; on Windows
    it looks in the user's own cache whatever the environment says. Any other
    request meets a proxy that does not answer.
    """
    cache = tmp_path_factory.mktemp("cache")
    package = cache / "typst/packages/preview/fontawesome/0.6.0"
    package.mkdir(parents=True)
    (package / "typst.toml").write_text(
        '[package]\nname = "fontawesome"\nversion = "0.6.0"\nentrypoint = "lib.typ"\n',
        encoding="utf-8",
    )
    (package / "lib.typ").write_text("#let fa-icon(name, ..more) = []\n", encoding="utf-8")
    (cache / "rendercv").mkdir()
    (cache / "rendercv/version_check.json").write_text(
        json.dumps({"last_check": time.time(), "latest_version": "0"}), encoding="utf-8"
    )
    if sys.platform == "win32":
        own = Path(os.environ["LOCALAPPDATA"]) / package.relative_to(cache)
        if not own.is_dir():
            pytest.skip("Typst's icon package is not on this computer: render a resume once")
    for name in ("LOCALAPPDATA", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(cache))
    for name in ("HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.setattr(tailor, "_PASSED_ON", (*tailor._PASSED_ON, "HTTPS_PROXY", "https_proxy"))


@pytest.mark.usefixtures("offline")
def test_rendercv_makes_a_pdf_of_the_tailored_resume(tmp_path: Path) -> None:
    source, target = tmp_path / "resume.yaml", tmp_path / "resume.pdf"
    source.write_text(dump_resume(tailored(CUT, NIGHTLY).data), encoding="utf-8")
    hashes = render_pdf(source, target)
    assert target.read_bytes().startswith(b"%PDF-")
    assert hashes == {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, target)
    }
    assert sorted(path.name for path in tmp_path.iterdir()) == ["resume.pdf", "resume.yaml"]


@pytest.mark.usefixtures("offline")
def test_a_file_rendercv_cannot_read_says_so_and_leaves_no_pdf(tmp_path: Path) -> None:
    source, target = tmp_path / "resume.yaml", tmp_path / "resume.pdf"
    source.write_text("cv: {name: SENTINEL, sections: {A: [{nothing: known}]}}\n", encoding="utf-8")
    with pytest.raises(RenderError, match="could not read the tailored resume") as caught:
        render_pdf(source, target)
    assert "SENTINEL" not in str(caught.value)
    assert not target.exists()


def test_rendercv_gets_no_secret_and_its_absence_is_explained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def run(command: list[str], **options: Any) -> Any:
        seen.update(options, command=command)
        return subprocess.CompletedProcess(command, 1, b"", b"No module named rendercv")

    (tmp_path / "resume.yaml").write_text("cv: {}\n", encoding="utf-8")
    monkeypatch.setattr(tailor.subprocess, "run", run)
    monkeypatch.setenv("OWNER_DATABASE_URL", "postgresql://invented")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "invented")
    with pytest.raises(RenderError, match="RenderCV is not installed"):
        render_pdf(tmp_path / "resume.yaml", tmp_path / "resume.pdf")
    assert "invented" not in str(seen["env"].values())
    assert set(seen["env"]) <= {*tailor._PASSED_ON, "PYTHONUTF8"}


def test_a_render_that_hangs_is_given_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command: list[str], **options: Any) -> Any:
        raise subprocess.TimeoutExpired(command, options["timeout"])

    (tmp_path / "resume.yaml").write_text("cv: {}\n", encoding="utf-8")
    monkeypatch.setattr(tailor.subprocess, "run", run)
    with pytest.raises(RenderError, match="did not run"):
        render_pdf(tmp_path / "resume.yaml", tmp_path / "resume.pdf")
    with pytest.raises(RenderError, match="cannot be read"):
        render_pdf(tmp_path / "none.yaml", tmp_path / "resume.pdf")


def test_what_is_saved_while_the_pdf_is_made_is_not_in_its_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, target = tmp_path / "resume.yaml", tmp_path / "resume.pdf"
    source.write_text("cv: {name: Before}\n", encoding="utf-8")
    before = hashlib.sha256(source.read_bytes()).hexdigest()

    def run(command: list[str], **options: Any) -> Any:
        source.write_text("cv: {name: After}\n", encoding="utf-8")
        made = Path(command[command.index("--pdf-path") + 1])
        made.write_bytes(Path(command[command.index("render") + 1]).read_bytes())
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(tailor.subprocess, "run", run)
    assert render_pdf(source, target)["resume.yaml"] == before
    assert b"Before" in target.read_bytes()


@pytest.mark.parametrize("photo", ["me.jpg", "https://example.com/me.jpg", None])
def test_a_photo_is_found_beside_the_owners_resume(
    photo: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = {}

    def run(command: list[str], **options: Any) -> Any:
        seen.update(yaml.safe_load(Path(command[command.index("render") + 1]).read_text("utf-8")))
        return subprocess.CompletedProcess(command, 1, b"", b"")

    data = {"cv": {"name": "Alex Example", **({"photo": photo} if photo else {})}}
    source = tmp_path / "resume.yaml"
    source.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setattr(tailor.subprocess, "run", run)
    with pytest.raises(RenderError):
        render_pdf(source, tmp_path / "resume.pdf", tmp_path / "profile")
    beside = str((tmp_path / "profile/me.jpg").resolve())
    assert seen["cv"].get("photo") == (beside if photo == "me.jpg" else photo)
    # The file the owner approves is not changed.
    assert yaml.safe_load(source.read_text(encoding="utf-8")) == data
