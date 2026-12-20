"""Environment-variable lookup helpers for MailMate configuration."""
from __future__ import annotations

import os
from collections.abc import Mapping


def resolve_env(
    primary: str,
    *aliases: str,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Return the first non-empty value, preferring the canonical name."""
    source = os.environ if environ is None else environ
    for name in (primary, *aliases):
        value = source.get(name, "").strip()
        if value:
            return value
    return None


def resolve_generation_model(model_name: str) -> str:
    """Map the retired MailMate model ID to its current replacement."""
    if model_name.strip() == "gemini-2.5-flash":
        return "gemini-3.5-flash-lite"
    return model_name.strip()
