"""Session secret resolution shared by all platforms.

``SessionMiddleware`` signs the login cookie with ``secret_key``.  A hardcoded
default (e.g. ``nanobot_commander_secret_123``) is public knowledge: anyone who
reads the source can forge a valid cookie and impersonate a logged-in user.

When ``SESSION_SECRET`` is not configured we therefore fall back to a random
per-process secret (``secrets.token_urlsafe(32)``) and warn on stderr, instead
of using a fixed literal.  The trade-off is that a random secret is lost on
restart (users have to log in again via OAuth) and is not shared across
processes -- set ``SESSION_SECRET`` in the space secrets to persist logins.
"""

from __future__ import annotations

import os
import secrets
import sys

__all__ = ["resolve_session_secret"]

_random_secret: str | None = None


def resolve_session_secret() -> str:
    """Return the SessionMiddleware secret key.

    ``SESSION_SECRET`` when set, otherwise a random per-process secret
    (generated once, with a one-line warning on stderr).
    """
    env = os.environ.get("SESSION_SECRET")
    if env:
        return env

    global _random_secret
    if _random_secret is None:
        _random_secret = secrets.token_urlsafe(32)
        sys.stderr.write(
            "[SESSION] WARNING: SESSION_SECRET is not set — using a random "
            "per-process secret. Login cookies will be invalidated on restart "
            "(OAuth login again). Set SESSION_SECRET in the space secrets to "
            "keep sessions across restarts.\n"
        )
        sys.stderr.flush()
    return _random_secret
