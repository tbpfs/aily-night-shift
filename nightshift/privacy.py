"""Hide personal data and secrets before the model, the page, or the history file sees them."""

from __future__ import annotations

import re
from typing import Any

# Order matters: whole tokens go first, so a later rule cannot leave half of one behind.
PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "[secret]"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), "[secret]"),
    (re.compile(r"\b(?:AIza|ya29\.|sk-|gh[pousr]_|github_pat_|xox[abpr]-|AKIA)[\w.\-]{8,}"), "[secret]"),
    (re.compile(r"\b(bearer)\s+[\w.\-~+/=]{8,}", re.I), r"\1 [secret]"),
    (re.compile(r"\b(password|passwd|secret|api[_-]?key|(?:access_|refresh_)?token)(\"?\s*[=:]\s*\"?)[^\s\"&,;]+", re.I), r"\1\2[secret]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    (re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])"), "[ip]"),
    (re.compile(r"(?<!\d)(?:\+886[ -]?|0)9\d{2}[ -]?\d{3}[ -]?\d{3}(?!\d)"), "[phone]"),
]


def mask(value: Any) -> Any:
    """Mask text, including text inside lists and dictionaries. Other values stay as they are."""
    if isinstance(value, str):
        for pattern, label in PATTERNS:
            value = pattern.sub(label, value)
        return value
    if isinstance(value, dict):
        return {k: mask(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask(v) for v in value]
    return value
