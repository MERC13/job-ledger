"""The profile builder: what reaches the profile text, and what never does.

Every name, address and number here is invented.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from job_ledger import cli
from job_ledger.applying.application import profile_facts
from job_ledger.errors import ConfigError
from job_ledger.matching.profile import (
    TEAM_NOTE,
    build_profile,
    contact_details_in,
    decode_secret,
    entry_kind,
    load_resume,
    normalize_text,
    profile_fingerprint,
    upload_command,
)

PRIVATE = (
    "Alex Example",
    "alex@example.com",
    "alexexample",
    "Springfield",
    "Sam Sample",
    "Robin Placeholder",
    "https://",
    "example.org",
)


def resume(**sections: Any) -> dict[str, Any]:
    return {
        "cv": {
            "name": "Alex Example",
            "email": "alex@example.com",
            "phone": "+15550100199",
            "location": "Springfield",
            "website": "https://alexexample.example.org",
            "social_networks": [{"network": "GitHub", "username": "alexexample"}],
            "sections": sections or SECTIONS,
        },
        "design": {"theme": "classic"},
    }


SECTIONS: dict[str, Any] = {
    "Education": [
        {
            "institution": "Example State University",
            "area": "Computer Science",
            "degree": "B.S.",
            "date": "Expected May 2029",
            "summary": "GPA: 3.90",
            "highlights": ["**Classes:** Algorithms (A), Databases (A-)"],
        }
    ],
    "Experience": [
        {
            "company": "Sample Labs",
            "position": "Software Intern",
            "location": "Remote",
            "start_date": "2025-06",
            "end_date": "2025-08",
            "summary": "Python, SQL",
            "highlights": [
                "Built a *fast* importer for **10,000+** records",
                "Wrote the [design notes](https://notes.example.org/a) with the team",
                "Questions went to alex@example.com or (555) 010-0199",
            ],
        },
        {"company": "Placeholder Inc", "position": "Researcher", "start_date": 2024},
    ],
    "Projects": [
        {
            "name": "Route Planner (w/ Sam Sample and Robin Placeholder)",
            "date": "2025-09",
            "url": "https://example.org/planner",
            "highlights": ["See www.example.org/planner for a demo"],
        },
        {"name": "Chess Engine (with Sam Sample)", "start_date": "2023-01-15"},
    ],
    "Publications": [
        {"title": "A Small Result", "authors": ["Sam Sample", "Alex Example"], "journal": "Demo"}
    ],
    "Skills": [{"label": "Languages", "details": "Python, Go"}],
    "Notes": [{"bullet": "Call +44 20 7946 0958 after six"}],
    "Awards": ["Dean's list, two terms", "Hackathon winner"],
    "Summary": ["Builds data tools."],
}


def test_the_profile_keeps_the_resume_and_leaves_out_contact_details() -> None:
    built = build_profile(resume())
    text = built.text
    for private in (*PRIVATE, "555", "0199", "7946"):
        assert private not in text, private
    assert text.startswith("# Profile for matching\n\nThe candidate's resume")
    assert (
        "## Education\n\n- B.S. Computer Science, Example State University, Expected May 2029\n"
        in text
    )
    assert "  - GPA: 3.90\n  - Classes: Algorithms (A), Databases (A-)\n" in text
    assert "- Software Intern, Sample Labs (Remote), 2025-06 to 2025-08\n  - Python, SQL\n" in text
    assert "  - Built a fast importer for 10,000+ records\n" in text
    # A link keeps its words and loses its address.
    assert "  - Wrote the design notes with the team\n" in text
    assert "- Researcher, Placeholder Inc, 2024 to present\n" in text
    assert f"- Route Planner {TEAM_NOTE}, 2025-09\n" in text
    assert f"- Chess Engine {TEAM_NOTE}, 2023-01-15 to present\n" in text
    assert "- A Small Result, Demo\n" in text
    assert "- Languages: Python, Go\n" in text
    assert "\nDean's list, two terms\n\nHackathon winner\n\n## Summary\n" in text
    assert text.endswith("\n") and "\n\n\n" not in text and "**" not in text
    assert contact_details_in(text) == []
    assert built.left_out == {
        "header:name": 1,
        "header:email": 1,
        "header:phone": 1,
        "header:location": 1,
        "header:website": 1,
        "header:social_networks": 1,
        "link": 2,
        "email address": 1,
        "phone number": 2,
        "collaborator note": 2,
        "'url' field": 1,
        "author list": 1,
    }


def test_links_without_a_scheme_are_left_out_but_names_like_them_are_kept() -> None:
    built = build_profile(
        resume(Work=[{"company": "Sample Labs", "position": "Analyst", "highlights": [
            "Code at github.com/alexexample/planner and linkedin.com/in/alex-example",
            "Portfolio at alexexample.dev/work",
            "Shipped with Node.js/Express, .NET, C++/C# and Scale.ai data",
            "Moved ASP.NET/Core and Socket.io/Redis to a queue",
        ]}])
    )  # fmt: skip
    assert "alexexample" not in built.text and "alex-example" not in built.text
    assert "Node.js/Express, .NET, C++/C# and Scale.ai data" in built.text
    assert "ASP.NET/Core and Socket.io/Redis" in built.text
    assert built.left_out["link"] == 3
    assert contact_details_in("see github.com/alexexample") == ["a link"]


def test_international_phone_numbers_are_left_out_and_plus_counts_are_kept() -> None:
    text = build_profile(
        resume(Work=[{"company": "Sample Labs", "position": "Analyst", "highlights": [
            "UK office +44 (0)20 7946 0958", "Berlin +49 (0) 30 1234567",
            "Mumbai +91 (22) 1234 5678", "Grew to +15000000 users", "Saved +25 000 000 dollars",
        ]}])
    ).text  # fmt: skip
    for gone in ("7946", "1234567", "1234 5678"):
        assert gone not in text
    assert "+15000000 users" in text and "+25 000 000 dollars" in text
    assert contact_details_in("Grew to +15000000 users") == []


def test_package_versions_are_not_email_addresses() -> None:
    # Put together here so that this file does not look like it holds an address.
    versions = "Upgraded to react" + "@" + "18.2.0 and python" + "@" + "3.13"
    text = build_profile(
        resume(Work=[{"company": "Sample Labs", "position": "Analyst", "highlights": [
            versions, "Mail o'brien@example.com",
        ]}])
    ).text  # fmt: skip
    assert versions in text
    assert "brien" not in text and "example.com" not in text


def test_with_in_a_sentence_is_kept() -> None:
    text = build_profile(
        resume(Work=[{"company": "Sample Labs", "position": "Analyst", "highlights": [
            "Raised accuracy (with a new loss) by 3%", "Built an API (w/ FastAPI and PostgreSQL)",
            "Cut build time 40% (w/o caching)",
        ]}, {"company": "Placeholder Inc", "position": "Researcher (w/ Sam Sample (UX) and Robin)"}])
    ).text  # fmt: skip
    assert "(with a new loss)" in text and "(w/o caching)" in text
    # A note in a sentence is removed, not turned into a claim of a team.
    assert "- Built an API\n" in text and "FastAPI" not in text
    # In a heading, a note with brackets inside it is still a team.
    assert f"Researcher {TEAM_NOTE}, Placeholder Inc" in text
    assert "Sam Sample" not in text and "Robin" not in text


def test_a_collaborator_note_with_brackets_inside_is_left_out() -> None:
    text = build_profile(
        resume(Projects=[{"name": "Planner (w/ Sam Sample (UX) and Robin Placeholder)"}])
    ).text
    assert f"- Planner {TEAM_NOTE}\n" in text and "Sam" not in text


def test_counts_and_dates_are_not_taken_for_phone_numbers() -> None:
    text = build_profile(
        resume(Work=[{"company": "Sample Labs", "position": "Analyst", "highlights": [
            "Processed 1,000,000 rows in 2024-2025", "Scored 1600/1600", "Ran 5000000000 steps"
        ]}])
    ).text  # fmt: skip
    for kept in ("1,000,000 rows in 2024-2025", "1600/1600", "5000000000 steps"):
        assert kept in text


@pytest.mark.parametrize(
    ("sections", "message"),
    [
        ({"Work": [{"company": "Sample Labs", "position": "Analyst", "boss": "Sam"}]}, "boss"),
        ({"Work": [{"colour": "blue"}]}, "not an entry type"),
        ({"Work": "Sample Labs"}, "not a list"),
        ({"Work": [["Sample Labs"]]}, "not text or a table"),
        ({"Work": [{"name": "Thing", "highlights": "one"}]}, "highlights that are not a list"),
        ({"Work": [{"name": {"first": "Sam"}}]}, "not text"),
    ],
)
def test_unknown_shapes_are_refused_without_their_values(
    sections: dict[str, Any], message: str
) -> None:
    with pytest.raises(ConfigError, match=message) as caught:
        build_profile(resume(**sections))
    assert "Sam" not in str(caught.value) and "blue" not in str(caught.value)
    assert "section 1" in str(caught.value)


def test_a_resume_without_sections_is_refused() -> None:
    with pytest.raises(ConfigError, match="no sections"):
        build_profile({"cv": {"name": "Alex Example"}})
    with pytest.raises(ConfigError, match="no 'cv' table"):
        build_profile({})


def test_load_resume_reads_plain_yaml_only(tmp_path: Path) -> None:
    path = tmp_path / "resume.yaml"
    path.write_bytes(
        b"\xef\xbb\xbfcv:\n  name: Alex Example\n  sections:\n    Awards:\n      - Honors\n"
    )
    assert load_resume(path)["cv"]["sections"] == {"Awards": ["Honors"]}
    path.write_text("cv: !!python/object/apply:os.system ['echo hi']\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid YAML") as caught:
        load_resume(path)
    assert "echo" not in str(caught.value)
    path.write_text("cv:\n  name: [Alex Example\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"not valid YAML \(line \d+\)") as caught:
        load_resume(path)
    assert "Alex" not in str(caught.value)
    path.write_text("- just a list\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="no 'cv' table"):
        load_resume(path)
    with pytest.raises(ConfigError, match="does not exist"):
        load_resume(tmp_path / "missing.yaml")
    path.write_text(
        "cv:\n  sections:\n    Work:\n      - name: Thing\n        date: 2024-13-01\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="not a real date"):
        load_resume(path)


def test_normalized_text_and_its_fingerprint_ignore_line_endings_and_trailing_space() -> None:
    plain = "# Profile\n\n- One\n"
    for variant in ("\ufeff# Profile\r\n\r\n- One\r\n", "\n# Profile  \n\n- One\n\n\n", plain):
        assert normalize_text(variant) == plain
        assert profile_fingerprint(variant) == profile_fingerprint(plain)
    assert profile_fingerprint(plain).startswith("p1:")
    assert profile_fingerprint(plain) != profile_fingerprint("# Profile\n\n- Two\n")
    assert normalize_text("") == ""


def test_a_secret_decodes_from_one_line_of_base64() -> None:
    text = "# Profile\r\n- One\r\n"
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    assert decode_secret(encoded + "\n", name="PROFILE_TEXT") == "# Profile\n- One\n"
    for bad, message in (
        ("", "is empty"),
        ("# Profile\n- One", "not one line of base64"),
        ("not*base64", "not valid base64"),
        (base64.b64encode(b"\xff\xfe\x00").decode("ascii"), "not decode to UTF-8"),
        ("Cg==", "decodes to empty text"),
    ):
        with pytest.raises(ConfigError, match=message) as caught:
            decode_secret(bad, name="PROFILE_TEXT")
        assert "Profile" not in str(caught.value).replace("PROFILE_TEXT", "")


def test_the_upload_command_quotes_a_path_with_spaces() -> None:
    assert upload_command("my profile/profile_for_matching.md", "PROFILE_TEXT") == (
        "base64 -w0 'my profile/profile_for_matching.md' | gh secret set PROFILE_TEXT"
    )


def test_contact_details_are_found_by_kind_only() -> None:
    assert contact_details_in("mail alex@example.com, see https://example.org") == [
        "a link",
        "an email address",
    ]
    assert contact_details_in("call (555) 010-0199") == ["a phone number"]
    assert contact_details_in("nothing here") == []


PREFERENCES = """
[search]
employment_types = ["internship"]
seasons = ["Summer 2027"]

[roles]
families = ["Software engineering"]

[locations]
country = "US"
"""


def write_inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    import yaml

    resume_path = tmp_path / "resume.yaml"
    resume_path.write_text(yaml.safe_dump(resume()), encoding="utf-8")
    prefs_path = tmp_path / "preferences.toml"
    prefs_path.write_text(PREFERENCES, encoding="utf-8")
    return resume_path, prefs_path, tmp_path / "profile_for_matching.md"


def test_build_profile_command_writes_the_file_and_prints_counts_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resume_path, prefs_path, out = write_inputs(tmp_path)
    code = cli.main(
        ["build-profile", "--resume", str(resume_path), "--preferences", str(prefs_path),
         "--out", str(out)]
    )  # fmt: skip
    printed = capsys.readouterr()
    assert code == cli.EXIT_OK, printed.err
    text = out.read_text(encoding="utf-8")
    assert "Sample Labs" in text and "Alex Example" not in text
    assert b"\r\n" not in out.read_bytes()
    output = printed.out + printed.err
    for private in (*PRIVATE, "Sample Labs", "Software engineering", "Summer 2027"):
        assert private not in output, private
    assert f"{profile_fingerprint(text)[:15]}" in output
    assert "left out: the resume's email, location, name, phone, social_networks, website" in output
    assert "rule not_a_student_role: on" in output
    assert "rule title_outside_roles: off (roles.title_words is not set)" in output
    assert "rule outside_country: on" in output
    assert f"base64 -w0 {out.as_posix()} | gh secret set PROFILE_TEXT" in output
    assert f"base64 -w0 {prefs_path.as_posix()} | gh secret set PREFERENCES_TOML" in output


def test_build_profile_command_writes_nothing_when_an_input_is_wrong(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resume_path, prefs_path, out = write_inputs(tmp_path)
    prefs_path.write_text(PREFERENCES + "\n[extra]\nsecret = 'Summer 2027'\n", encoding="utf-8")
    code = cli.main(
        ["build-profile", "--resume", str(resume_path), "--preferences", str(prefs_path),
         "--out", str(out)]
    )  # fmt: skip
    printed = capsys.readouterr()
    assert code == cli.EXIT_USAGE
    assert "a key this program does not know: extra" in printed.err
    assert "Summer 2027" not in printed.err
    assert not out.exists()


def test_build_profile_command_refuses_lines_that_cannot_be_numbered(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Found on the laptop: the daily run would find it only after paying for a draft."""
    import yaml

    resume_path, prefs_path, out = write_inputs(tmp_path)
    data = yaml.safe_load(resume_path.read_text(encoding="utf-8"))
    data["cv"]["sections"]["Notes"] = ["## SENTINEL"]
    resume_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    code = cli.main(
        ["build-profile", "--resume", str(resume_path), "--preferences", str(prefs_path),
         "--out", str(out)]
    )  # fmt: skip
    printed = capsys.readouterr()
    assert code == cli.EXIT_USAGE
    assert "the resume's lines cannot be numbered" in printed.err
    assert "SENTINEL" not in printed.err and not out.exists()


# --- where each line comes from (SPEC.md A101) ------------------------------------------


def test_each_line_of_the_profile_names_its_place_in_the_resume() -> None:
    from job_ledger.matching.profile import ENTRY, HIGHLIGHT, SUMMARY, ResumeLine

    built = build_profile(
        resume(
            Work=[
                {
                    "company": "Sample Labs",
                    "position": "Intern",
                    "date": "2026",
                    "summary": "Tools",
                    "highlights": ["One", "https://example.org", "Three"],
                },
                {"company": "Cafe", "position": "Barista", "date": "2025", "highlights": ["Four"]},
                {"company": "Shop", "position": "Clerk", "date": "2024"},
            ],
            Skills=[{"label": "Languages", "details": "Python"}],
            Notes=["Chess"],
        )
    )
    assert built.lines == (
        ResumeLine(0, 0, ENTRY),
        ResumeLine(0, 0, SUMMARY),
        ResumeLine(0, 0, HIGHLIGHT, 0),
        # A highlight that is only a link leaves an empty line, which still counts.
        ResumeLine(0, 0, HIGHLIGHT, 1),
        ResumeLine(0, 0, HIGHLIGHT, 2),
        ResumeLine(0, 1, ENTRY),
        ResumeLine(0, 1, HIGHLIGHT, 0),
        ResumeLine(0, 2, ENTRY),
        ResumeLine(1, 0, ENTRY),
        ResumeLine(2, 0, ENTRY),
    )
    facts = profile_facts(built.text)
    assert len(facts) == len(built.lines)
    assert [fact.text for fact in facts][:5] == [
        "Intern, Sample Labs, 2026",
        "Tools",
        "One",
        "",
        "Three",
    ]
    assert not facts[3].is_bullet, "an empty line cannot be chosen"


def test_the_kind_of_each_entry_is_named() -> None:
    assert entry_kind("Chess") == "text"
    assert entry_kind({"label": "Languages", "details": "Python"}) == "one_line"
    assert entry_kind({"company": "Cafe", "position": "Barista"}) == "experience"
