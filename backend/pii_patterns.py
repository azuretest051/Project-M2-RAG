"""PII detection patterns for the Mutual Fund FAQ assistant.

Rejected inputs MUST NOT be persisted to thread storage or written to logs
in raw form. This module only defines patterns and a lightweight scanner;
enforcement belongs to the Phase 2 orchestrator.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Patterns intentionally conservative: prefer false positives over storing PII.
PII_PATTERNS: dict[str, re.Pattern[str]] = {
    # Permanent Account Number (e.g., ABCDE1234F)
    "pan": re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", re.IGNORECASE),
    # Aadhaar: 12 digits, optionally spaced in groups of 4
    "aadhaar": re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b"),
    # Generic long account-like numbers (9–18 digits, not part of a URL)
    "account_number": re.compile(r"(?<!https://)(?<!http://)(?<!\d)\d{9,18}(?!\d)"),
    # OTP-like 4–8 digit codes near OTP keywords
    "otp": re.compile(
        r"\b(?:otp|one[-\s]?time(?:\s+password)?|verification\s+code)\b[^.\n]{0,20}\b\d{4,8}\b"
        r"|\b\d{4,8}\b[^.\n]{0,20}\b(?:otp|one[-\s]?time(?:\s+password)?|verification\s+code)\b",
        re.IGNORECASE,
    ),
    # Email
    "email": re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE),
    # Indian phone numbers (+91 optional, 10 digits starting 6–9)
    "phone": re.compile(
        r"(?<!\d)(?:\+?91[-\s]?)?[6-9]\d{9}(?!\d)"
        r"|(?<!\d)(?:\+?91[-\s]?)?[6-9]\d{2}[-\s]?\d{3}[-\s]?\d{4}(?!\d)"
    ),
}

PII_REJECTION_MESSAGE = (
    "I can’t process personal or account identifiers "
    "(PAN, Aadhaar, account numbers, OTPs, email, or phone). "
    "Please rephrase your question using only scheme names and factual topics. "
    "Facts-only. No investment advice."
)


@dataclass(frozen=True)
class PIIMatch:
    category: str
    # Matched span is intentionally not exposed to callers that might log it.
    matched: bool = True


def find_pii_categories(text: str) -> list[str]:
    """Return sorted unique PII category names detected in ``text``."""
    if not text:
        return []
    found: set[str] = set()
    for category, pattern in PII_PATTERNS.items():
        if pattern.search(text):
            found.add(category)
    return sorted(found)


def contains_pii(text: str) -> bool:
    """True if any configured PII pattern matches."""
    return bool(find_pii_categories(text))
