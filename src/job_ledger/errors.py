"""The one error every setting or input the owner can put right is refused with."""

from __future__ import annotations


class ConfigError(Exception):
    """The company list or a setting cannot be used as written."""
