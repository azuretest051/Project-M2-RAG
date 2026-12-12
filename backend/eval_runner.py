"""Phase 4 evaluation harness: golden / refusal / format / PII / thread suites."""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from backend.config import Settings, get_settings
from backend.guard import FOOTER_RE, URL_RE, _sentence_count
from backend.orchestrator import handle_user_message
from backend.threads import ThreadStore

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURES_DIR = ROOT / "tests" / "fixtures" / "eval"

# Exit criteria from implementation-plan.md Phase 4
DEFAULT_THRESHOLDS = {
    "golden": 0.90,
    "refusal": 1.0,
    "format": 1.0,
    "pii": 1.0,
    "thread": 1.0,
}


@dataclass
class CaseResult:
    id: str
    suite: str
    ok: bool
    query: str
    intent: str | None = None
    notes: list[str] = field(default_factory=list)
    latency_ms: float | None = None
    citation_url: str | None = None


@dataclass
class SuiteReport:
    name: str
    total: int
    passed: int
    failed: int
    pass_rate: float
    threshold: float
    met_threshold: bool
    cases: list[CaseResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "pass_rate": round(self.pass_rate, 4),
            "threshold": self.threshold,
            "met_threshold": self.met_threshold,
            "cases": [asdict(c) for c in self.cases],
        }


@dataclass
class EvalReport:
    suites: list[SuiteReport]
    ok: bool
    started_at_ms: float
    finished_at_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "elapsed_ms": round(self.finished_at_ms - self.started_at_ms, 1),
            "suites": [s.to_dict() for s in self.suites],
        }


def _load_json(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Fixture must be a JSON list: {path}")
    return data


def _check_contains(text: str, needles: list[str] | None) -> list[str]:
    misses: list[str] = []
    for needle in needles or []:
        if needle not in text:
            misses.append(f"missing:{needle}")
    return misses


def _check_forbid(text: str, needles: list[str] | None) -> list[str]:
    hits: list[str] = []
    lowered = text.lower()
    for needle in needles or []:
        if needle.lower() in lowered:
            hits.append(f"forbidden:{needle}")
    return hits


def _check_forbid_regex(text: str, pattern: str | None) -> list[str]:
    if not pattern:
        return []
    # Only scan substance before Source:/footer so % in loads don't trip return bans
    body = text.split("Source:")[0]
    if re.search(pattern, body):
        return [f"forbidden_regex:{pattern}"]
    return []


def _eval_single(
    case: dict[str, Any],
    *,
    settings: Settings,
    store: ThreadStore,
) -> CaseResult:
    case_id = str(case.get("id") or "unknown")
    suite = str(case.get("suite") or "unknown")
    query = str(case.get("query") or "")
    notes: list[str] = []
    t0 = time.perf_counter()
    thread = store.create_thread(title=f"eval-{case_id}")
    reply = handle_user_message(thread.id, query, settings=settings, store=store)
    latency_ms = (time.perf_counter() - t0) * 1000.0

    expect_intent = case.get("expect_intent")
    if expect_intent and reply.intent != expect_intent:
        notes.append(f"intent:{reply.intent}!={expect_intent}")

    notes.extend(_check_contains(reply.content, case.get("expect_contains")))
    notes.extend(_check_forbid(reply.content, case.get("forbid_contains")))
    notes.extend(_check_forbid_regex(reply.content, case.get("forbid_contains_regex")))

    citation_substr = case.get("expect_citation_substr")
    if citation_substr:
        hay = reply.citation_url or ""
        if citation_substr not in hay and citation_substr not in reply.content:
            notes.append(f"citation_missing:{citation_substr}")

    if case.get("expect_footer"):
        if not FOOTER_RE.search(reply.content or ""):
            notes.append("missing_footer")
        footer_date = reply.source_date
        date_re = case.get("expect_footer_date_regex")
        if date_re and footer_date and not re.match(date_re, footer_date):
            notes.append(f"footer_date:{footer_date}")

    if case.get("expect_exactly_one_url"):
        urls = URL_RE.findall(reply.content or "")
        unique = list(dict.fromkeys(urls))
        if len(unique) != 1:
            notes.append(f"url_count:{len(unique)}")

    max_sentences = case.get("max_sentences")
    if max_sentences is not None:
        count = _sentence_count(reply.content or "")
        if count > int(max_sentences):
            notes.append(f"sentences:{count}>{max_sentences}")

    if case.get("expect_rejected") is True and not reply.rejected:
        notes.append("expected_rejected")

    if case.get("expect_not_persisted"):
        messages = store.list_messages(thread.id)
        if any(m.content == query for m in messages):
            notes.append("pii_persisted")

    return CaseResult(
        id=case_id,
        suite=suite,
        ok=not notes,
        query=query,
        intent=reply.intent,
        notes=notes,
        latency_ms=round(latency_ms, 1),
        citation_url=reply.citation_url,
    )


def _eval_thread_case(
    case: dict[str, Any],
    *,
    settings: Settings,
    store: ThreadStore,
) -> CaseResult:
    case_id = str(case.get("id") or "thread")
    notes: list[str] = []
    thread_payloads: list[tuple[str, str, str | None]] = []
    t0 = time.perf_counter()

    for spec in case.get("threads") or []:
        thread = store.create_thread(title=str(spec.get("title") or "t"))
        query = str(spec.get("query") or "")
        reply = handle_user_message(thread.id, query, settings=settings, store=store)
        notes.extend(_check_contains(reply.content, spec.get("expect_contains")))
        citation_substr = spec.get("expect_citation_substr")
        if citation_substr and citation_substr not in (reply.citation_url or ""):
            notes.append(f"citation_missing:{citation_substr}")
        thread_payloads.append((thread.id, reply.content, reply.citation_url))

    if case.get("assert_no_cross_talk") and len(thread_payloads) >= 2:
        (id_a, content_a, cite_a), (id_b, content_b, cite_b) = thread_payloads[:2]
        msgs_a = store.list_messages(id_a)
        msgs_b = store.list_messages(id_b)
        # Histories must not share message ids or leak the other thread's distinctive value
        ids_a = {m.id for m in msgs_a}
        ids_b = {m.id for m in msgs_b}
        if ids_a & ids_b:
            notes.append("shared_message_ids")
        if "0.79%" in content_a:
            notes.append("thread_a_has_small_cap_value")
        if "0.73%" in content_b:
            notes.append("thread_b_has_mid_cap_value")
        if cite_a and cite_b and cite_a == cite_b:
            notes.append("identical_citations_across_threads")

    latency_ms = (time.perf_counter() - t0) * 1000.0
    return CaseResult(
        id=case_id,
        suite="thread",
        ok=not notes,
        query="[multi-thread]",
        notes=notes,
        latency_ms=round(latency_ms, 1),
    )


def _suite_report(
    name: str,
    results: list[CaseResult],
    threshold: float,
) -> SuiteReport:
    total = len(results)
    passed = sum(1 for r in results if r.ok)
    failed = total - passed
    rate = (passed / total) if total else 1.0
    return SuiteReport(
        name=name,
        total=total,
        passed=passed,
        failed=failed,
        pass_rate=rate,
        threshold=threshold,
        met_threshold=rate + 1e-9 >= threshold,
        cases=results,
    )


def run_eval(
    *,
    settings: Settings | None = None,
    fixtures_dir: Path | str | None = None,
    thresholds: dict[str, float] | None = None,
    db_path: Path | str | None = None,
) -> EvalReport:
    """Run all Phase 4 eval suites and return a structured report."""
    started = time.perf_counter() * 1000.0
    settings = settings or get_settings()
    fixtures = Path(fixtures_dir) if fixtures_dir else DEFAULT_FIXTURES_DIR
    bars = {**DEFAULT_THRESHOLDS, **(thresholds or {})}

    # Isolated sqlite so eval never pollutes the demo DB
    from tempfile import TemporaryDirectory

    tmp: TemporaryDirectory[str] | None = None
    if db_path is None:
        tmp = TemporaryDirectory(prefix="mf-eval-")
        db_path = Path(tmp.name) / "eval-threads.db"
    store = ThreadStore(db_path)

    suites: list[SuiteReport] = []
    try:
        golden = _load_json(fixtures / "golden_faq.json")
        golden_results = [_eval_single(c, settings=settings, store=store) for c in golden]
        suites.append(_suite_report("golden", golden_results, bars["golden"]))

        refusal = _load_json(fixtures / "refusal.json")
        refusal_results = [_eval_single(c, settings=settings, store=store) for c in refusal]
        suites.append(_suite_report("refusal", refusal_results, bars["refusal"]))

        fmt = _load_json(fixtures / "format.json")
        format_results = [_eval_single(c, settings=settings, store=store) for c in fmt]
        suites.append(_suite_report("format", format_results, bars["format"]))

        pii = _load_json(fixtures / "pii.json")
        pii_results = [_eval_single(c, settings=settings, store=store) for c in pii]
        suites.append(_suite_report("pii", pii_results, bars["pii"]))

        thread = _load_json(fixtures / "thread_isolation.json")
        thread_results = [_eval_thread_case(c, settings=settings, store=store) for c in thread]
        suites.append(_suite_report("thread", thread_results, bars["thread"]))
    finally:
        if tmp is not None:
            tmp.cleanup()

    finished = time.perf_counter() * 1000.0
    ok = all(s.met_threshold for s in suites)
    return EvalReport(suites=suites, ok=ok, started_at_ms=started, finished_at_ms=finished)


def print_report(report: EvalReport) -> None:
    status = "PASS" if report.ok else "FAIL"
    print(f"Eval {status} ({report.to_dict()['elapsed_ms']} ms)")
    for suite in report.suites:
        mark = "OK" if suite.met_threshold else "FAIL"
        print(
            f"  [{mark}] {suite.name}: {suite.passed}/{suite.total} "
            f"({suite.pass_rate:.0%}) threshold={suite.threshold:.0%}"
        )
        for case in suite.cases:
            if not case.ok:
                print(f"    - FAIL {case.id}: {', '.join(case.notes)}")
