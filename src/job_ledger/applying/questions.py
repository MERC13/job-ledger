"""The questions an application asks, and who may answer each (SPEC.md 2.5, A26 and A27).

Questions come from Greenhouse's public form data or from the owner's paste.
Each gets one category, decided here by fixed rules and never by a model.
Only a question in the category ``draft`` is ever sent to Claude; the database
refuses an answer to any other. The rules lean one way on purpose: a question
sorted wrongly into another category is left for the owner.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field

from job_ledger.errors import ConfigError
from job_ledger.text import squash

# Drafted by the model from the profile's facts, then checked.
DRAFT = "draft"
# Copied from the preferences file on the laptop, never generated (A26).
WORK_AUTHORIZATION = "work_authorization"
# Salary, demographic, equal-opportunity and legal questions: the owner's (A26).
SENSITIVE = "sensitive"
# Names, addresses and links, which the pipeline does not have (A10).
CONTACT = "contact"
# Uploads: the resume, and a cover letter the form does not require.
UPLOAD = "upload"
# A choice from a list, which the owner makes.
CHOICE = "choice"
CATEGORIES = (DRAFT, WORK_AUTHORIZATION, SENSITIVE, CONTACT, UPLOAD, CHOICE)

# Stands for a label of which nothing is left to show.
NO_LABEL = "(no label)"
MAX_QUESTIONS = 60
MAX_LABEL_CHARS = 1_000
MAX_OPTIONS = 60
MAX_OPTION_CHARS = 200
# Questions the owner may paste for one posting.
MAX_PASTED = 30

TEXT, LONG_TEXT, FILE = "input_text", "textarea", "input_file"
SELECT, MULTI_SELECT, HIDDEN = (
    "multi_value_single_select",
    "multi_value_multi_select",
    "input_hidden",
)
# Pasted by the owner: no form says what kind of field it is.
PASTED = "pasted"
# A part of the form that is the owner's as a whole.
SECTION = "section"
# What a form may name: the kinds Greenhouse documents, hidden fields aside.
FORM_TYPES = (TEXT, LONG_TEXT, FILE, SELECT, MULTI_SELECT)
FIELD_TYPES = (*FORM_TYPES, PASTED, SECTION)

_AI = r"(?:ai|artificial\s+intelligence|chat\s*gpt|gpt|claude|copilot|gemini|llms?|language\s+models?)"
_SENSITIVE = re.compile(
    rf"""(?ix)
    \b(?:
      # pay
      salar(?:y|ies|io|ial|iales) | gehalt\w* | salaire\w* | compensat\w* | comp(?!\s+sci) | ctc | ote
      | pay | paid | wages? | remunerat\w* | bonus(?:es)? | stipend | equity | income | earn(?:ings?)?
      | (?:hourly|daily|day|base|contract|desired|expected|target)\s+(?:rate|range|earnings|package)
      | (?:salary|benefits|total|minimum|current)\s+(?:package|rewards?) | rate\s+expectations?
      | financial\s+expectations? | (?:annual|monthly|hourly)\s+(?:amount|figure|rate) | usd
      | how\s+much\s+(?:\w+\s+){{0,5}}?(?:make|making|expect\w*|want|require)
      # demographic and equal opportunity
      | gender\w* | sex | sexual\w* | race | racial\w* | ethnic\w* | hispanic | latin[aoxe]?s?
      | ancestr\w* | trib(?:e|al) | minorit(?:y|ies) | skin\s+colou?r
      | veterans? | military | armed\s+forces | disab\w* | pronouns? | orientation | lgbt\w*
      | transgender | age | aged | how\s+old | (?:date|year)\s+of\s+birth | birth\s*(?:date|day)?
      | born | (?:over|under|least|than)\s+(?:16|18|21|sixteen|eighteen|twenty\s+one)
      | (?:16|18|21|sixteen|eighteen|twenty\s+one)\s+(?:years?|yrs?|or\s+(?:older|over|above)|and\s+(?:older|over))
      | religi\w* | faith | marital | married | spous\w* | pregnan\w* | parental | caregiv\w*
      | national\s+origin | nationality | political\w* | trade\s+union
      | demographic\w* | diversity | equal[\s-]+(?:employment[\s-]+)?opportunity | eeoc?
      | self\s*identif\w* | identify\s+(?:as|with|yourself)
      | (?:do|would|how|you)\s+(?:\w+\s+){{0,2}}?identify(?=\s*(?:$|[?.:(]))
      | under\s*represented | first\s+generation | indigenous | native\s+(?:american|language)
      | mother\s+tongue | height | weight
      # health
      | health(?!\s*care|\s*tech)\w* | medical\w* | vaccin\w* | covid\S* | accommodat\w* | adjustments?
      | special\s+needs | mental | illness\w* | injur\w* | neuro\s*(?:diver\w*|typical\w*)
      | conditions?\s+(?:that|which|we) | physical(?:ly)?\s+(?:able|requirements?|demands?|condition\w*)
      | smok\w* | alcohol | tobacco
      # legal
      | criminal\w* | crimes? | charged | convict\w* | felon\w* | misdemeanou?rs? | arrest\w* | offen[cs]es?
      | probation | parole | prison | bankrupt\w* | disciplin(?:ary|ed) | sued
      | background\s+(?:check|investigation|screening)s? | drug\s+(?:test|screen)\w* | non\s*compet\w*
      | non\s*solicit\w* | non\s*disclosure | covenants? | restrictive | bound\s+by | contractual\w*
      | obligat\w* | agree\w* | acknowledg\w* | certify | certification\s+that | attest\w* | declar\w*
      | confirm\w* | accurate | truthful\w* | i\s+(?:have\s+)?(?:read|understand|authori[sz]e)
      | consent\w* | privacy | gdpr | ccpa | arbitrat\w* | signature | initials
      | sign(?:ed)?\s+(?:an?|any|our|the|this) | lawsuit\w* | litigation | (?<!in\s)terms\s+(?:and|of|&)
      | terminated | dismissed | fired | laid\s+off | conflicts?\s+of\s+interest
      | related\s+to\s+(?:any|an|some)\w* | relatives? | family\s+members?
      | (?:government|public)\s+(?:position|official|employee)s? | politically\s+exposed
      | export\s+control\w* | itar | sanction\w* | clearance | polygraph | social\s+security | ssn
      | references? | current\s+employer
      # the use of AI for this application
      | {_AI}\s+(?:tools?|assist\w*|polic\w*|use|usage|generated|written|help\w*)
      | (?:use|used|using|usage|help|assistance|assisted|aid|support|written|generated|without)
        \s+(?:\w+\s+){{0,4}}?{_AI}
      | {_AI}\s+(?:\w+\s+){{0,2}}?(?:write|wrote|draft\w*|answer\w*|complete\w*|generate)
    )\b
    """
)
_WORK_AUTHORIZATION = re.compile(
    r"""(?ix)
    \b(?:
      sponsor\w* | visas? | passports? | immigra\w* | citizen\w* | green\s+card | refugees? | asyl\w*
      | (?:permanent|lawful|legal)\s+residen\w* | residency | u\.?\s?s\.?\s?a?\.?\s+(?:person|national)s?
      | work(?:ing)?\s+(?:authori[sz]ation|permit|status|eligibility|rights?|documents?|papers?)
      | (?:authori[sz]ed|authori[sz]ation|eligible|eligibility|rights?|permitted|permission|permit
        |able|allowed|entitled|entitlement)
        \s+(?:to|for)\s+(?:be\s+)?(?:legally\s+|lawfully\s+)?(?:work\w*|employ\w*)
      | (?:legal|lawful)(?:ly)?\s+(?:\w+\s+){0,3}?(?:to\s+)?(?:work\w*|employ\w*)
      | (?:can|may)\s+you\s+(?:\w+\s+)?work\s+(?:in|for)
      | employment\s+(?:authori[sz]ation|eligibility) | ead
      | (?:on|your|have|hold|using)\s+(?:an?\s+)?(?:opt|cpt|tn) | opt\s*/\s*cpt | stem\s+opt
      | h\s?-?1\s?-?b | f\s?-?1 | j\s?-?1 | o\s?-?1 | l\s?-?1 | e\s?-?verify
    )\b
    """
)
_CONTACT_FIELDS = frozenset(
    {
        "first_name", "last_name", "preferred_name", "email", "phone", "location", "latitude",
        "longitude", "country",
    }
)  # fmt: skip
# Only a short label is a request for a contact detail: "Tell us about a
# website you built" is not.
MAX_CONTACT_LABEL = 60
_CONTACT = re.compile(
    r"""(?ix)
    \b(?:
      (?:first|last|full|legal|preferred|middle|given|family|maiden|your)\s+name | surname | ^name
      | e-?mail | phone | mobile | (?:street|home|mailing|current)\s+address | city | (?<!please\s)state | zip
      | postal | linkedin | github | gitlab | twitter | website | web\s+site | portfolio | url | links?
      | pronunciation | pronounce | (?:current|your)\s+location
      | where\s+(?:are\s+you\s+(?:\w+\s+)?(?:based|located|living)|do\s+you\s+(?:\w+\s+)?(?:live|reside))
    )\b
    """
)
_COVER_LETTER = re.compile(r"(?i)\bcover[\s_-]*letter")
_LIST_MARK = re.compile(r"^(?:[-*\u2022]|\d{1,3}[.)])\s+")


@dataclass(frozen=True)
class Question:
    """One question of an application form, as asked, and who may answer it."""

    label: str = field(repr=False)
    required: bool
    field_type: str
    category: str
    options: tuple[str, ...] = field(default=(), repr=False)


def clean_label(text: str, limit: int = MAX_LABEL_CHARS) -> str:
    """One line that PostgreSQL can store: no control or lone-surrogate character."""
    kept = "".join(
        ch for ch in text if ch.isspace() or unicodedata.category(ch) not in ("Cc", "Cs")
    )
    kept = squash(kept)
    return kept if len(kept) <= limit else kept[: limit - 1] + "\u2026"


def _readings(text: str) -> tuple[str, str]:
    """The text as the rules read it: as written, and with its joined words apart.

    Characters that do not show are left out: one inside a word would hide it.
    """
    plain = squash("".join(ch for ch in text if unicodedata.category(ch) != "Cf"))
    return plain, squash(re.sub(r"[\W_]+", " ", plain))


def category_of(
    label: str,
    field_type: str,
    *,
    names: Sequence[str] = (),
    required: bool = False,
    detail: str = "",
) -> str:
    """Who may answer a question. The first rule that fits decides, the owner's first.

    ``detail`` is any text the form shows with the label.
    """
    text = unicodedata.normalize("NFKC", label)
    # A question that says nothing is not one to guess an answer to.
    if not any(ch.isalpha() for ch in text):
        return SENSITIVE
    readings = _readings(unicodedata.normalize("NFKC", f"{label}\n{detail}"))
    if any(_SENSITIVE.search(reading) for reading in readings):
        return SENSITIVE
    if any(_WORK_AUTHORIZATION.search(reading) for reading in readings):
        return WORK_AUTHORIZATION
    if any(name in _CONTACT_FIELDS for name in names):
        return CONTACT
    if _COVER_LETTER.search(text) or any(_COVER_LETTER.search(name) for name in names):
        # Drafted only when the posting's own form asks for one (section 3).
        return DRAFT if required or field_type == PASTED else UPLOAD
    if field_type == FILE or any(name.startswith("resume") for name in names):
        return UPLOAD
    if field_type in (SELECT, MULTI_SELECT):
        return CHOICE
    if len(text) <= MAX_CONTACT_LABEL and _CONTACT.search(text):
        return CONTACT
    # Words the rules above cannot read are not theirs to pass on.
    if sum("a" <= ch <= "z" for ch in text.lower()) * 2 < sum(ch.isalpha() for ch in text):
        return SENSITIVE
    return DRAFT


def make_question(
    label: str,
    field_type: str,
    *,
    required: bool,
    names: Sequence[str] = (),
    options: Sequence[str] = (),
    detail: str = "",
) -> Question:
    text = clean_label(f"{label} ({detail})" if squash(detail) else label)
    return Question(
        label=text or NO_LABEL,
        required=required,
        field_type=field_type,
        # The whole label decides, not only the part that is kept.
        category=category_of(label, field_type, names=names, required=required, detail=detail),
        options=tuple(clean_label(option, MAX_OPTION_CHARS) for option in options[:MAX_OPTIONS]),
    )


def pasted_questions(labels: Sequence[str]) -> tuple[Question, ...]:
    return tuple(make_question(label, PASTED, required=False) for label in labels)


def read_pasted(text: str) -> tuple[str, ...]:
    """The questions of a file the owner made: one a line, list marks removed."""
    labels = []
    for number, raw in enumerate(text.splitlines(), start=1):
        label = clean_label(_LIST_MARK.sub("", raw.strip()), MAX_LABEL_CHARS + 1)
        if not label:
            continue
        if len(label) > MAX_LABEL_CHARS:
            raise ConfigError(
                f"line {number} of the questions has more than {MAX_LABEL_CHARS} characters"
            )
        labels.append(label)
    labels = list(dict.fromkeys(labels))
    if not labels:
        raise ConfigError("the questions file has no question: write one a line")
    if len(labels) > MAX_PASTED:
        raise ConfigError(f"the questions file has {len(labels)} questions; at most {MAX_PASTED}")
    return tuple(labels)
