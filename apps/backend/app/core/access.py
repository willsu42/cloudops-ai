"""Document access scopes and the caller's identity (ADR 006).

Every document has one ``access_scope``. A caller (``Principal``) holds a set of
scopes and may retrieve or open a chunk only when it holds the scope of the
chunk's document. The check runs inside the SQL that ranks or looks up chunks,
never afterwards.

Until sign-in exists (Week 5), the API acts as one fixed local identity whose
scopes come from configuration (``ACCESS_SCOPES``). Scopes are never read from a
request. Week 5 replaces ``local_principal`` with one built from a validated
token; nothing downstream changes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from fastapi import Request

DEFAULT_ACCESS_SCOPE = "public"
SCOPE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9:-]{0,63}$")  # same rule as migration 0004
LOCAL_SUBJECT = "local-dev"


def parse_scopes(value: str | Iterable[str]) -> frozenset[str]:
    """Parse a comma-separated string (or iterable) of scope names; reject bad names."""
    items = value.split(",") if isinstance(value, str) else list(value)
    scopes = frozenset(s.strip() for s in items if s.strip())
    bad = sorted(s for s in scopes if not SCOPE_PATTERN.fullmatch(s))
    if bad:
        raise ValueError(f"invalid scope name(s): {', '.join(bad)}")
    return scopes


@dataclass(frozen=True)
class Principal:
    subject: str
    scopes: frozenset[str]


def current_principal(request: Request) -> Principal:
    """FastAPI dependency: the caller. Today the fixed local identity."""
    principal: Principal = request.app.state.principal
    return principal


def local_principal(scopes: Iterable[str]) -> Principal:
    """The fixed local identity used until sign-in exists."""
    return Principal(subject=LOCAL_SUBJECT, scopes=frozenset(scopes))
