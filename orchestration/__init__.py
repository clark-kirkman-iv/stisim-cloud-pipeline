from __future__ import annotations

import re

VALID_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$")


def validate_id(value: str, field_name: str) -> None:
    """Validate that an orchestration identifier is 1-63 chars of [A-Za-z0-9_-], starting with alphanumeric."""
    if not isinstance(value, str) or VALID_ID_RE.match(value) is None:
        raise ValueError(f"{field_name} must match {VALID_ID_RE.pattern!r} (1-63 alphanumeric, '_', or '-' chars, "
                         f"starting with alphanumeric); got {value!r}.")
