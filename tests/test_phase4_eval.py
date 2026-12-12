"""Phase 4 eval harness tests (golden / refusal / format / PII / thread)."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.config import Settings, reset_settings_cache
from backend.eval_runner import DEFAULT_THRESHOLDS, run_eval

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "eval"


@pytest.fixture()
def settings() -> Settings:
    reset_settings_cache()
    return Settings(
        vector_store_path=str(ROOT / "data" / "vector_store"),
        processed_data_path=str(ROOT / "data" / "processed"),
        sources_path=str(ROOT / "ingestion" / "sources.yaml"),
    )


def test_phase4_eval_meets_thresholds(settings: Settings):
    report = run_eval(
        settings=settings,
        fixtures_dir=FIXTURES,
        thresholds=DEFAULT_THRESHOLDS,
    )
    failures = []
    for suite in report.suites:
        if not suite.met_threshold:
            bad = [f"{c.id}:{','.join(c.notes)}" for c in suite.cases if not c.ok]
            failures.append(f"{suite.name} {suite.pass_rate:.0%}<{suite.threshold:.0%} ({bad})")
    assert report.ok, "; ".join(failures)


def test_eval_fixtures_are_present():
    for name in (
        "golden_faq.json",
        "refusal.json",
        "format.json",
        "pii.json",
        "thread_isolation.json",
    ):
        path = FIXTURES / name
        assert path.is_file(), f"missing fixture {name}"
