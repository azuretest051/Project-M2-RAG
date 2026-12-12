"""Phase 2 classifier unit tests."""

from __future__ import annotations

from backend.classifier import classify


def test_advisory_examples_from_problem_statement():
    assert classify("Should I invest in this fund?").intent == "ADVISORY"
    assert classify("Which fund is better?").intent == "ADVISORY"
    assert classify("Recommend a good HDFC mid cap fund").intent == "ADVISORY"
    assert classify("Which fund has the lowest expense ratio?").intent == "ADVISORY"


def test_performance_routes_to_factsheet():
    result = classify("What are the past returns of HDFC Mid Cap Fund?")
    assert result.intent == "PERFORMANCE"
    assert result.field_type == "factsheet_link"


def test_factual_expense_ratio_extracts_entities():
    result = classify("What is the expense ratio of HDFC Mid Cap Fund Direct Growth?")
    assert result.intent == "FACTUAL"
    assert result.scheme_id == "hdfc-mid-cap-fund-direct-growth"
    assert result.field_type == "expense_ratio"


def test_cross_scheme_field_detection():
    mid = classify("exit load for HDFC Mid Cap")
    small = classify("exit load for HDFC Small Cap")
    assert mid.scheme_id == "hdfc-mid-cap-fund-direct-growth"
    assert small.scheme_id == "hdfc-small-cap-fund-direct-growth"
    assert mid.field_type == small.field_type == "exit_load"


def test_statements_process_is_factual_without_scheme():
    result = classify("How do I download my mutual fund capital gains statement?")
    assert result.intent == "FACTUAL"
    assert result.field_type == "statements_process"


def test_field_without_scheme_asks_for_clarification():
    result = classify("What is the expense ratio of this fund?")
    assert result.intent == "CLARIFY"
    assert result.field_type == "expense_ratio"
    assert result.scheme_id is None


def test_multiple_schemes_ask_for_clarification():
    result = classify("Compare expense ratio of HDFC Mid Cap and Small Cap")
    assert result.intent == "CLARIFY"
    assert len(result.candidate_scheme_ids) == 2


def test_unlisted_scheme_is_out_of_scope():
    assert classify("What is the exit load of HDFC Flexi Cap?").intent == "OUT_OF_SCOPE"


def test_field_aliases_use_word_boundaries():
    # "ter" must not match inside "better"/"water"; "cas" not inside "cash"
    assert classify("Is there water in the cash?").field_type is None


def test_pii_intent():
    result = classify("My PAN is ABCDE1234F, what is expense ratio?")
    assert result.intent == "PII"
