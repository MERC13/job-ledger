"""Passwords for the two database roles of milestone 4, as SCRAM-SHA-256 secrets (SPEC.md, A73).

PostgreSQL stores a password given in its own SCRAM-SHA-256 form as it is,
without hashing it again. ``role-password`` therefore makes that form on the
laptop, and only one ``alter role`` line holding it is pasted into Supabase's
SQL editor: the password itself never reaches Supabase, its logs, the
editor's history or a Claude Code session. The secret lets a server check a
login; it cannot be used to log in.

The secret is computed as PostgreSQL computes it (``scram_build_secret``):
PBKDF2 with HMAC-SHA-256 over a random 16-byte salt, 4,096 rounds, then the
stored key and the server key of RFC 5802 and RFC 7677. Passwords are
letters and digits only, which SASLprep leaves as they are, and which need no
escaping in SQL or in a connection address.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

from job_ledger.errors import ConfigError

ROLES = ("job_ledger_dashboard", "job_ledger_owner")
# PostgreSQL's defaults: scram_iterations and SCRAM_DEFAULT_SALT_LEN.
ITERATIONS = 4096
SALT_BYTES = 16
MIN_LENGTH = 24
MAX_LENGTH = 128
MIN_DISTINCT = 8
_LETTERS_AND_DIGITS = re.compile(r"[A-Za-z0-9]+")
SECRET_PATTERN = re.compile(
    r"SCRAM-SHA-256\$(?P<iterations>[0-9]+):(?P<salt>[A-Za-z0-9+/=]+)"
    r"\$(?P<stored_key>[A-Za-z0-9+/=]+):(?P<server_key>[A-Za-z0-9+/=]+)"
)


class PasswordError(ConfigError):
    """A password that is refused. The message never repeats any of it."""


def check_password(password: str) -> str:
    """Return the password if it is long and varied enough, or say why not."""
    if not password:
        raise PasswordError("no password was given; nothing was printed")
    if not _LETTERS_AND_DIGITS.fullmatch(password):
        raise PasswordError(
            "the password may hold only letters and digits (openssl rand -hex 24 makes one); "
            "nothing was printed"
        )
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise PasswordError(
            f"the password has {len(password)} characters; it needs {MIN_LENGTH} to "
            f"{MAX_LENGTH} (openssl rand -hex 24 makes 48); nothing was printed"
        )
    if len(set(password)) < MIN_DISTINCT:
        raise PasswordError(
            f"the password repeats too few characters (fewer than {MIN_DISTINCT} different "
            "ones); make a random one with openssl rand -hex 24; nothing was printed"
        )
    return password


def scram_secret(password: str, *, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    """The ``SCRAM-SHA-256$<iterations>:<salt>$<StoredKey>:<ServerKey>`` form of a password."""
    if salt is None:
        salt = secrets.token_bytes(SALT_BYTES)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()

    def text(raw: bytes) -> str:
        return base64.b64encode(raw).decode("ascii")

    return f"SCRAM-SHA-256${iterations}:{text(salt)}${text(stored_key)}:{text(server_key)}"


def alter_role_line(role: str, secret: str) -> str:
    """The one SQL line the owner pastes into Supabase's SQL editor."""
    if role not in ROLES:
        raise ConfigError(f"the role must be one of {', '.join(ROLES)}")
    if not SECRET_PATTERN.fullmatch(secret):
        raise ValueError("not a SCRAM-SHA-256 secret")
    return f"alter role {role} with login password '{secret}';"
