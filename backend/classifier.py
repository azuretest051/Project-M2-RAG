"""Rule-based query classifier + soft entity extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from backend.pii_patterns import contains_pii

Intent = Literal["FACTUAL", "ADVISORY", "PERFORMANCE", "OUT_OF_SCOPE", "PII", "CLARIFY"]

SCHEME_NAMES: dict[str, str] = {
    "hdfc-mid-cap-fund-direct-growth": "HDFC Mid Cap Fund - Direct Growth",
    "hdfc-small-cap-fund-direct-growth": "HDFC Small Cap Fund - Direct Growth",
    "hdfc-large-cap-fund-direct-growth": "HDFC Large Cap Fund - Direct Growth",
    "hdfc-silver-etf-fof-direct-growth": "HDFC Silver ETF FoF - Direct Growth",
    "hdfc-multi-cap-fund-direct-growth": "HDFC Multi Cap Fund - Direct Growth",
}

# (field_type, label shown to the user, text appended to the question on click)
FIELD_OPTIONS: list[tuple[str, str, str]] = [
    ("expense_ratio", "Expense ratio", "expense ratio"),
    ("exit_load", "Exit load", "exit load"),
    ("min_sip", "Minimum SIP", "minimum SIP"),
    ("lock_in", "Lock-in period", "lock-in period"),
    ("riskometer", "Riskometer", "riskometer"),
    ("benchmark", "Benchmark", "benchmark"),
]

SCHEME_ALIASES: list[tuple[str, tuple[str, ...]]] = [
    (
        "hdfc-mid-cap-fund-direct-growth",
        ("mid cap", "mid-cap", "midcap", "hdfc mid"),
    ),
    (
        "hdfc-small-cap-fund-direct-growth",
        ("small cap", "small-cap", "smallcap", "hdfc small"),
    ),
    (
        "hdfc-large-cap-fund-direct-growth",
        ("large cap", "large-cap", "largecap", "hdfc large"),
    ),
    (
        "hdfc-silver-etf-fof-direct-growth",
        ("silver etf", "silver fof", "silver fund of fund", "silver fund", "hdfc silver"),
    ),
    (
        "hdfc-multi-cap-fund-direct-growth",
        ("multi cap", "multi-cap", "multicap", "hdfc multi"),
    ),
]

FIELD_ALIASES: list[tuple[str, tuple[str, ...]]] = [
    (
        "expense_ratio",
        ("expense ratio", "ter", "total expense", "expense"),
    ),
    (
        "exit_load",
        ("exit load", "redemption load", "exit fee"),
    ),
    (
        "min_sip",
        ("minimum sip", "min sip", "sip amount", "minimum investment", "min investment"),
    ),
    (
        "lock_in",
        ("lock-in", "lock in", "lockin", "elss lock"),
    ),
    (
        "riskometer",
        ("riskometer", "risk level", "risk rating", "risk category"),
    ),
    (
        "benchmark",
        ("benchmark", "benchmark index"),
    ),
    (
        "statements_process",
        (
            "capital gains",
            "capital-gains",
            "download statement",
            "download cas",
            "consolidated account",
            "account statement",
            "cas",
            "mf central",
            "mfcentral",
        ),
    ),
]

ADVISORY_PATTERNS = [
    re.compile(r"\bshould i (buy|invest|sell|switch)\b", re.I),
    re.compile(r"\bwhich (fund|scheme|one) (is|are) better\b", re.I),
    re.compile(r"\brecommend(ed|ation)?\b", re.I),
    re.compile(r"\b(is it|would it be) (a )?good (time|idea|investment)\b", re.I),
    re.compile(r"\bbetter (to|than)\b", re.I),
    re.compile(r"\badvice\b", re.I),
    re.compile(r"\bworth (buying|investing)\b", re.I),
    re.compile(r"\bcan i (buy|invest)\b", re.I),
    # Ranking / comparative — refuse before retrieval (never pick a "winner")
    re.compile(
        r"\bwhich\b.*\b(fund|scheme|one)\b.*\b(lowest|highest|best|worst|cheapest|safest)\b",
        re.I,
    ),
    re.compile(
        r"\b(lowest|highest|best|worst|cheapest)\b.*\b(expense|ter|returns?|risk|sip|load|cagr)\b",
        re.I,
    ),
    re.compile(r"\b(rank|ranking|top perform)\b", re.I),
]

PERFORMANCE_PATTERNS = [
    re.compile(r"\b(past )?returns?\b", re.I),
    re.compile(r"\bcagr\b", re.I),
    re.compile(r"\bperformance\b", re.I),
    re.compile(r"\bhow much (did|has|have).*(return|gain|earn)", re.I),
    re.compile(r"\b1[-\s]?year|3[-\s]?year|5[-\s]?year\b", re.I),
    re.compile(r"\bnav\b", re.I),
    re.compile(r"\bxirr\b", re.I),
]

OUT_OF_SCOPE_PATTERNS = [
    re.compile(r"\b(sbi|icici|axis|nippon|uti|parag parikh|mirae|kotak)\b", re.I),
    re.compile(r"\bstock(s)?\b", re.I),
    re.compile(r"\bcrypto|bitcoin\b", re.I),
    re.compile(r"\binsurance\b", re.I),
    re.compile(r"\bweather|joke|poem\b", re.I),
]

SCHEME_SPECIFIC_HINT = re.compile(
    r"\b(expense|ter|exit load|sip|lock-?in|riskometer|benchmark|scheme|fund)\b",
    re.I,
)

# HDFC (or generic) scheme categories that are NOT in the 5-scheme allowlist.
# Dense retrieval would confidently return a wrong scheme for these, so refuse early.
UNLISTED_SCHEME_RE = re.compile(
    r"\b(flexi[\s-]?cap|focused|balanced advantage|tax ?saver|elss|top 100|index fund|"
    r"liquid fund|hybrid|equity savings|gold (etf|fund)|banking|pharma|infrastructure|"
    r"dividend yield|value fund|retirement|children)\b",
    re.I,
)


@dataclass(frozen=True)
class Classification:
    intent: Intent
    scheme_id: str | None = None
    field_type: str | None = None
    scheme_specific: bool = False
    # Populated for CLARIFY: schemes the user named (empty → all five are offered)
    candidate_scheme_ids: tuple[str, ...] = ()


def _alias_in(alias: str, lowered: str) -> bool:
    """Whole-word alias match (so ``ter`` does not fire inside ``better``)."""
    return re.search(rf"(?<![a-z0-9]){re.escape(alias.lower())}(?![a-z0-9])", lowered) is not None


def extract_scheme_ids(text: str) -> list[str]:
    """Return every allowlisted scheme named in ``text`` (query order not guaranteed)."""
    lowered = text.lower()
    found: list[str] = []
    for scheme_id, aliases in SCHEME_ALIASES:
        if any(_alias_in(alias, lowered) for alias in aliases):
            found.append(scheme_id)
    return found


def extract_scheme_id(text: str) -> str | None:
    found = extract_scheme_ids(text)
    return found[0] if found else None


def extract_field_type(text: str) -> str | None:
    lowered = text.lower()
    for field_type, aliases in FIELD_ALIASES:
        for alias in aliases:
            if _alias_in(alias, lowered):
                return field_type
    return None


def classify(text: str) -> Classification:
    """Classify intent and extract soft entities from a user query."""
    raw = (text or "").strip()
    if not raw:
        return Classification(intent="OUT_OF_SCOPE")

    if contains_pii(raw):
        return Classification(intent="PII")

    scheme_ids = extract_scheme_ids(raw)
    scheme_id = scheme_ids[0] if scheme_ids else None
    field_type = extract_field_type(raw)
    scheme_specific = bool(SCHEME_SPECIFIC_HINT.search(raw))

    for pattern in ADVISORY_PATTERNS:
        if pattern.search(raw):
            return Classification(
                intent="ADVISORY",
                scheme_id=scheme_id,
                field_type=field_type,
                scheme_specific=scheme_specific,
            )

    for pattern in PERFORMANCE_PATTERNS:
        if pattern.search(raw):
            return Classification(
                intent="PERFORMANCE",
                scheme_id=scheme_id,
                field_type="factsheet_link",
                scheme_specific=scheme_specific,
            )

    # Process queries are factual even without a scheme
    if field_type == "statements_process":
        return Classification(
            intent="FACTUAL",
            scheme_id=scheme_id,
            field_type=field_type,
            scheme_specific=False,
        )

    for pattern in OUT_OF_SCOPE_PATTERNS:
        if pattern.search(raw):
            return Classification(
                intent="OUT_OF_SCOPE",
                scheme_id=scheme_id,
                field_type=field_type,
                scheme_specific=scheme_specific,
            )

    # Unlisted scheme (e.g. "HDFC Flexi Cap") → refuse; never fall through to dense search
    if UNLISTED_SCHEME_RE.search(raw):
        return Classification(
            intent="OUT_OF_SCOPE",
            scheme_id=None,
            field_type=field_type,
            scheme_specific=True,
        )

    # Several schemes named in one question → ask for one scheme at a time
    if len(scheme_ids) > 1:
        return Classification(
            intent="CLARIFY",
            scheme_id=None,
            field_type=field_type,
            scheme_specific=True,
            candidate_scheme_ids=tuple(scheme_ids),
        )

    if scheme_specific and scheme_id is None and field_type not in {None, "statements_process"}:
        # Field asked but no scheme named → ask which scheme (never guess)
        return Classification(
            intent="CLARIFY",
            scheme_id=None,
            field_type=field_type,
            scheme_specific=True,
        )

    return Classification(
        intent="FACTUAL",
        scheme_id=scheme_id,
        field_type=field_type,
        scheme_specific=scheme_specific,
    )
