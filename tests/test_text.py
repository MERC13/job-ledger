from __future__ import annotations

from fakes import board, posting
from job_ledger.text import (
    HASH_VERSION,
    clean_text,
    content_hash,
    escaped_html_to_text,
    hash_version,
    html_to_text,
    squash,
)


def test_html_becomes_one_block_per_line() -> None:
    markup = "<h3>About</h3><p>We build <b>things</b>.</p><ul><li>One</li><li>Two</li></ul>"
    assert html_to_text(markup) == "About\n\nWe build things.\n\n- One\n\n- Two"


def test_html_line_breaks_and_entities() -> None:
    assert html_to_text("Pay &amp; perks<br>Remote&nbsp;first") == "Pay & perks\nRemote first"


def test_script_and_style_are_left_out() -> None:
    markup = "<style>p {color: red}</style><p>Visible</p><script>alert('x')</script>"
    assert html_to_text(markup) == "Visible"


def test_escaped_html_is_unescaped_then_stripped() -> None:
    content = "&lt;p&gt;Fish &amp;amp; chips&lt;/p&gt;&lt;p&gt;Daily&lt;/p&gt;"
    assert escaped_html_to_text(content) == "Fish & chips\n\nDaily"


def test_escaped_html_keeps_text_that_was_meant_to_show_a_tag() -> None:
    # Escaped twice in the feed: the reader is meant to see "<b>" as text.
    content = "&lt;p&gt;Wrap it in &amp;lt;b&amp;gt; tags&lt;/p&gt;"
    assert escaped_html_to_text(content) == "Wrap it in <b> tags"


def test_plain_html_is_not_unescaped_twice() -> None:
    assert escaped_html_to_text("<p>Wrap it in &lt;b&gt; tags</p>") == "Wrap it in <b> tags"


def test_clean_text_normalizes_spacing_and_line_endings() -> None:
    text = "First\u00a0line  \r\n\r\n\r\n\r\nSecond\tline\rThird"
    assert clean_text(text) == "First line\n\nSecond line\nThird"


def test_nul_characters_are_removed() -> None:
    # PostgreSQL text columns reject them.
    assert clean_text("a\x00b") == "ab"
    assert squash("a\x00 b") == "a b"


def test_a_lone_surrogate_becomes_the_replacement_character() -> None:
    # JSON can carry half of a character ("\ud83d"); it cannot be encoded or stored.
    assert clean_text("a\ud83db") == "a\ufffdb"
    assert squash("a \udc00 b") == "a \ufffd b"
    assert html_to_text("<p>a\ud83d</p>") == "a\ufffd"
    assert content_hash(
        title="a\ud83d",
        location=None,
        locations=(),
        workplace_type=None,
        employment_type=None,
        description_text="",
    ).startswith(f"{HASH_VERSION}:")


def test_fingerprints_are_fixed_for_this_hash_version() -> None:
    # Stored fingerprints are compared with new ones on every read. If one of
    # these values changes, every posting would read as changed: raise
    # HASH_VERSION instead, and update the values here.
    assert HASH_VERSION == 1
    of = board()
    assert posting(of).content_hash == (
        "1:c0d9f23cb9411875399db8a996d034d29afcafcea3f859a5bd8f9982ac8c7843"
    )
    assert posting(of).meta_hash == (
        "9ebca4f0ea192dc3a82489d1b2ef4498ada0713f5da5ed105ff078e2afe3f2f8"
    )
    assert (
        content_hash(
            title="Ingeni\u00f8r \u00e9",
            location=None,
            locations=(),
            workplace_type=None,
            employment_type=None,
            description_text="Caf\u00e9 \u4f8b",
        )
        == "1:d997f77a7a48cdb8db000d0dfb9c8415b223a3bfe2f3d27f5b6379c1a8a8fc3d"
    )


def test_fingerprint_ignores_whitespace_differences() -> None:
    parts = {
        "title": "Engineer",
        "location": "Springfield",
        "locations": ("Springfield",),
        "workplace_type": "remote",
        "employment_type": "Full-time",
    }
    first = content_hash(description_text="Build  things.\n\nRun them.", **parts)
    second = content_hash(description_text="Build things. Run them.", **parts)
    assert first == second


def test_fingerprint_carries_its_version() -> None:
    fingerprint = posting(board()).content_hash
    assert hash_version(fingerprint) == str(HASH_VERSION)
    assert len(fingerprint.partition(":")[2]) == 64


def test_fingerprint_changes_with_content_but_not_with_links() -> None:
    of = board()
    base = posting(of)
    assert posting(of, title="Senior Software Engineer").content_hash != base.content_hash
    assert posting(of, description_text="Something else.").content_hash != base.content_hash
    assert posting(of, locations=("Springfield", "Shelbyville")).content_hash != base.content_hash
    moved = posting(of, url="https://careers.example.com/1", department="Platform")
    assert moved.content_hash == base.content_hash
    assert moved.meta_hash != base.meta_hash


def test_stable_id_uses_the_lowercased_token_and_the_region() -> None:
    assert posting(board("ashby", "ExampleCo"), "abc").posting_id == "ashby:exampleco:abc"
    assert posting(board("lever", "exampleco", region="eu"), "abc").posting_id == (
        "lever.eu:exampleco:abc"
    )
