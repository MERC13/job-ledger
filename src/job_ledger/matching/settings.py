"""What the matching steps are told from outside: the model, the limits, and the owner's two texts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from job_ledger.claude.budget import BUDGET_VARIABLE, LIMIT_VARIABLES, Limits, limits_from_env
from job_ledger.claude.messages import API_KEY_NAME, check_api_key, check_sdk_environment
from job_ledger.claude.pricing import price_for
from job_ledger.errors import ConfigError
from job_ledger.matching.preferences import Preferences, parse_preferences, preferences_fingerprint
from job_ledger.matching.profile import decode_secret, profile_fingerprint

DEFAULT_MODEL = "claude-opus-5-5"

# The secrets decisions need. Either one empty means no decisions this run.
PROFILE_SECRET = "PROFILE_TEXT"
PREFERENCES_SECRET = "PREFERENCES_TOML"
SECRET_NAMES = (PROFILE_SECRET, PREFERENCES_SECRET)
# The variable that names the model; empty means DEFAULT_MODEL.
MODEL_VARIABLE = "CLAUDE_MODEL"
# Every variable decisions read besides the secrets and the key. An empty
# one, as GitHub Actions gives for an unset one, means its default.
VARIABLE_NAMES = (MODEL_VARIABLE, *LIMIT_VARIABLES)


@dataclass(frozen=True)
class MatchSettings:
    """What decisions need from the environment. The secrets are left out of the repr."""

    model: str
    limits: Limits
    profile_fp: str
    preferences_fp: str
    profile_text: str = field(repr=False)
    preferences: Preferences = field(repr=False)
    # None when the budget is 0: no call is made, so no key is needed.
    api_key: str | None = field(default=None, repr=False)


def empty_secrets(environ: Mapping[str, str]) -> list[str]:
    """The secrets decisions need that are empty or unset."""
    return [name for name in SECRET_NAMES if not environ.get(name, "").strip()]


def settings_from_env(environ: Mapping[str, str]) -> MatchSettings | None:
    """Read and check every setting decisions use, before any request is sent.

    Returns None when PROFILE_TEXT or PREFERENCES_TOML is empty: decisions are
    then skipped. Error messages name a variable, never its value.
    """
    model = environ.get(MODEL_VARIABLE, "").strip() or DEFAULT_MODEL
    price_for(model)
    limits = limits_from_env(environ)
    if empty_secrets(environ):
        return None
    profile_text = decode_secret(environ[PROFILE_SECRET], name=PROFILE_SECRET)
    preferences_text = decode_secret(environ[PREFERENCES_SECRET], name=PREFERENCES_SECRET)
    try:
        preferences = parse_preferences(preferences_text)
    except ConfigError as error:
        raise ConfigError(f"{PREFERENCES_SECRET}: {error}") from None
    api_key = None
    if limits.budget > 0:
        try:
            api_key = check_api_key(environ.get(API_KEY_NAME))
        except ConfigError as error:
            raise ConfigError(
                f"{error}, and it is needed while {BUDGET_VARIABLE} is above 0"
            ) from None
        check_sdk_environment(environ)
    return MatchSettings(
        model=model,
        limits=limits,
        profile_fp=profile_fingerprint(profile_text),
        preferences_fp=preferences_fingerprint(preferences),
        profile_text=profile_text,
        preferences=preferences,
        api_key=api_key,
    )
