"""Pins qscreen_eval — golden-set harness comparators, renderers and CLI.

No real PDF extraction happens here: _extract_one's engine call is stubbed,
and evaluate_case/main are driven with synthetic filing dicts and fixtures.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile

import pytest

import qscreen_autodetect
import qscreen_eval as ev
import qscreen_perf
from profiles.qatar import pre_flags

# ── helpers ──────────────────────────────────────────────────────────────────


def _li(code, value=None, **extra):
    item = {
        "account_code": code,
        "value": value,
        "comparatives": [],
        "depth": 0,
        "is_subtotal": False,
    }
    item.update(extra)
    return item


def _statements_filing():
    return {
        "statements": [
            {
                "type": "balance_sheet",
                "line_items": [
                    _li("BS_TOTAL_ASSETS", 1077000),
                    _li("BS_INVESTMENT_PROPERTY", 500.0),
                ],
            },
            {
                "type": "income_statement",
                "line_items": [
                    _li("IS_NET_INTEREST", 26850),
                    _li("IS_TOTAL_INCOME", 30000),
                ],
            },
            {
                "type": "cash_flow",
                "line_items": [_li("CF_OPERATING_CASHFLOW", 12345)],
            },
        ]
    }


def _lang_filing(languages):
    return {"metadata": {"languages": languages}}


def _write_case_file(tmp_path, case, text=None):
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir(exist_ok=True)
    case_path = tmp_path / f"{case['_case']}.json"
    case_path.write_text(json.dumps(case), encoding="utf-8")
    if text is not None:
        (cases_dir / f"{case['_case']}.txt").write_text(text, encoding="utf-8")
    return case_path, cases_dir


def _write_golden_case(golden_dir, case_id):
    path = golden_dir / f"{case_id}.json"
    path.write_text(
        json.dumps({"_case": case_id, "ticker": "T", "fiscal_year": 2024}),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def golden_dirs(tmp_path, monkeypatch):
    golden_dir = tmp_path / "golden"
    golden_dir.mkdir()
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    monkeypatch.setattr(ev, "GOLDEN_DIR", golden_dir)
    monkeypatch.setattr(ev, "CASES_DIR", cases_dir)
    return golden_dir, cases_dir


@pytest.fixture
def fake_workdir(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(tempfile, "mkdtemp", lambda: str(work))
    return work


# ── dataclasses ──────────────────────────────────────────────────────────────


def test_case_report_properties_reflect_checks_and_error():
    c_ok = ev.Check("a", 1, 1, True)
    c_bad = ev.Check("b", 1, 2, False, detail="mismatch")
    rep = ev.CaseReport(
        case="x",
        ticker="X",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[c_ok, c_bad],
    )
    assert rep.total == 2
    assert rep.score == 1
    assert rep.passed is False
    assert rep.duration_s == 0.0
    assert rep.error is None
    assert rep.stages is None
    assert c_ok.detail == ""


def test_case_report_no_checks_is_passed_with_zero_score():
    rep = ev.CaseReport(case="x", ticker="X", fiscal_year=2024, fiscal_period="FY")
    assert rep.passed is True
    assert rep.score == 0
    assert rep.total == 0


def test_case_report_error_makes_it_fail_even_with_passing_checks():
    check = ev.Check("a", 1, 1, True)
    rep = ev.CaseReport(
        case="x",
        ticker="X",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[check],
        error="boom",
    )
    assert rep.passed is False
    assert rep.score == 1
    assert rep.total == 1


# ── _split_pages ─────────────────────────────────────────────────────────────


def test_split_pages_splits_markers_into_numbered_pages_and_narrative():
    text = "===== PAGE 1 =====\nFirst page\nline two\n\n===== PAGE 2 =====   \nSecond page\n"
    pages, narrative = ev._split_pages(text)
    assert pages == [
        {"num": 1, "text": "First page\nline two"},
        {"num": 2, "text": "Second page"},
    ]
    assert narrative == "First page\nline two\n\nSecond page"


@pytest.mark.parametrize(
    "text,pages,narrative",
    [
        ("", [], ""),
        ("   \n\n ", [], ""),
        ("===== PAGE 1 =====\n", [], ""),
        ("Just prose\n", [{"num": 1, "text": "Just prose"}], "Just prose"),
    ],
)
def test_split_pages_handles_plain_or_empty_text(text, pages, narrative):
    got_pages, got_narrative = ev._split_pages(text)
    assert got_pages == pages
    assert got_narrative == narrative


# ── _find_line_value ─────────────────────────────────────────────────────────


def test_find_line_value_returns_first_numeric_match_across_statements():
    filing = {
        "statements": [
            {
                "line_items": [
                    {"account_code": "OTHER", "value": 5},
                    {"account_code": "BS_TOTAL_ASSETS", "value": "100.5"},
                ]
            },
            {"line_items": [{"account_code": "BS_TOTAL_ASSETS", "value": 999}]},
        ]
    }
    assert ev._find_line_value(filing, "BS_TOTAL_ASSETS") == 100.5


def test_find_line_value_returns_float_for_zero_and_negative():
    filing = {"statements": [{"line_items": [_li("ZERO", 0), _li("NEG", "-12.5")]}]}
    zero = ev._find_line_value(filing, "ZERO")
    assert zero == 0.0
    assert isinstance(zero, float)
    assert ev._find_line_value(filing, "NEG") == -12.5


@pytest.mark.parametrize(
    "filing,code",
    [
        ({}, "X"),
        ({"statements": []}, "X"),
        ({"statements": [{"line_items": None}]}, "X"),
        ({"statements": [{"line_items": [_li("X", "n/a")]}]}, "X"),
        ({"statements": [{"line_items": [_li("X", None)]}]}, "X"),
        ({"statements": [{"line_items": [_li("X", "")]}]}, "X"),
        ({"statements": [{"line_items": [_li("X", [1, 2])]}]}, "X"),
        ({"statements": [{"line_items": [_li("X", {"a": 1})]}]}, "X"),
    ],
)
def test_find_line_value_returns_none_when_missing_or_unusable(filing, code):
    assert ev._find_line_value(filing, code) is None


# ── _red_flag_rules ──────────────────────────────────────────────────────────


def test_red_flag_rules_extracts_rules_from_dict_entries_only():
    filing = {
        "red_flags": [
            {"rule": "r1"},
            "not-a-dict",
            {"severity": "warn"},
            {"rule": "r2"},
        ]
    }
    assert ev._red_flag_rules(filing) == ["r1", "", "r2"]


def test_red_flag_rules_empty_when_key_missing_or_empty():
    assert ev._red_flag_rules({}) == []
    assert ev._red_flag_rules({"red_flags": []}) == []


# ── _within ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (100, 150, True),
        (100, 150.01, False),
        (150, 100, True),
        (0, 50, True),
        (0, 50.01, False),
        (-100, -150, True),
        (-100, -150.01, False),
    ],
)
def test_within_absolute_tolerance_boundary(a, b, expected):
    assert ev._within(a, b) is expected


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (99500, 100000, True),
        (99499, 100000, False),
        (100000, 99500, True),
        (100000, 99499, False),
        (-99500, -100000, True),
        (-99499, -100000, False),
    ],
)
def test_within_relative_tolerance_boundary(a, b, expected):
    assert ev._within(a, b) is expected


def test_within_respects_custom_rel_and_abs_tolerances():
    # 50 is outside the absolute band but inside 50% relative tolerance.
    assert ev._within(100, 150, rel=0.5, abs_=10) is True
    assert ev._within(100, 150, rel=0.1, abs_=10) is False
    assert ev._within(100, 150, rel=0.0, abs_=60) is True
    assert ev._within(100, 161, rel=0.0, abs_=60) is False


# ── _compare_metadata ────────────────────────────────────────────────────────


def test_compare_metadata_reports_passing_and_failing_keys():
    filing = {"metadata": {"symbol": "TEST", "sector": "banks", "fiscal_year": 2024}}
    checks = ev._compare_metadata(
        filing, {"symbol": "TEST", "sector": "industrials", "currency": "QAR"}
    )
    assert [c.name for c in checks] == [
        "metadata.symbol",
        "metadata.sector",
        "metadata.currency",
    ]
    by_name = {c.name: c for c in checks}
    assert by_name["metadata.symbol"].passed is True
    assert by_name["metadata.symbol"].expected == "TEST"
    assert by_name["metadata.symbol"].actual == "TEST"
    assert by_name["metadata.symbol"].detail == ""
    assert by_name["metadata.sector"].passed is False
    assert by_name["metadata.sector"].detail == "want 'industrials' got 'banks'"
    assert by_name["metadata.currency"].passed is False
    assert by_name["metadata.currency"].actual is None
    assert by_name["metadata.currency"].detail == "want 'QAR' got None"


def test_compare_metadata_treats_missing_metadata_as_empty():
    checks = ev._compare_metadata({}, {"symbol": "TEST"})
    assert len(checks) == 1
    assert checks[0].name == "metadata.symbol"
    assert checks[0].passed is False
    assert checks[0].actual is None
    assert checks[0].detail == "want 'TEST' got None"
    assert ev._compare_metadata({}, {}) == []


# ── _compare_audit ───────────────────────────────────────────────────────────


def test_compare_audit_all_checks_pass():
    filing = {
        "audit": {
            "opinion_type": "unqualified",
            "auditor_name": "KPMG",
            "verbatim_text": "In our opinion the financial statements fairly presented ...",
            "material_uncertainty_going_concern": {"present": True},
        }
    }
    want = {
        "opinion_type": "unqualified",
        "auditor_name": "KPMG",
        "verbatim_text_contains": ["In our opinion", "fairly presented"],
        "material_uncertainty_going_concern_present": True,
        "audit_keywords_in_text": ["opinion", "fairly presented", "KPMG"],
    }
    checks = ev._compare_audit(
        filing, want, "In our opinion the statements fairly presented by KPMG"
    )
    assert [c.name for c in checks] == [
        "audit.opinion_type",
        "audit.auditor_name",
        "audit.verbatim_text contains 'In our opinion'",
        "audit.verbatim_text contains 'fairly presented'",
        "audit.mugc.present",
        "audit.keywords_in_text",
    ]
    assert all(c.passed for c in checks)
    by_name = {c.name: c for c in checks}
    assert by_name["audit.opinion_type"].expected == "unqualified"
    assert by_name["audit.opinion_type"].actual == "unqualified"
    assert by_name["audit.auditor_name"].actual == "KPMG"
    assert by_name["audit.verbatim_text contains 'In our opinion'"].expected == "In our opinion"
    assert by_name["audit.verbatim_text contains 'In our opinion'"].actual is True
    assert by_name["audit.mugc.present"].expected is True
    assert by_name["audit.mugc.present"].actual is True
    assert by_name["audit.keywords_in_text"].expected == 3
    assert by_name["audit.keywords_in_text"].actual == 3


def test_compare_audit_missing_audit_block_fails_requested_fields():
    checks = ev._compare_audit(
        {},
        {
            "opinion_type": "unqualified",
            "auditor_name": "KPMG",
            "verbatim_text_contains": ["In our opinion"],
            "material_uncertainty_going_concern_present": True,
        },
        "",
    )
    assert [c.name for c in checks] == [
        "audit.opinion_type",
        "audit.auditor_name",
        "audit.verbatim_text contains 'In our opinion'",
        "audit.mugc.present",
    ]
    assert all(not c.passed for c in checks)
    by_name = {c.name: c for c in checks}
    assert by_name["audit.opinion_type"].actual is None
    assert by_name["audit.auditor_name"].actual is None
    assert by_name["audit.verbatim_text contains 'In our opinion'"].actual is False
    assert by_name["audit.mugc.present"].expected is True
    assert by_name["audit.mugc.present"].actual is False
    assert ev._compare_audit({}, {}, "") == []


def test_compare_audit_reports_mismatched_values():
    filing = {
        "audit": {
            "opinion_type": "qualified",
            "auditor_name": "PwC",
            "verbatim_text": "nothing here",
        }
    }
    checks = ev._compare_audit(
        filing,
        {
            "opinion_type": "unqualified",
            "auditor_name": "KPMG",
            "verbatim_text_contains": ["In our opinion"],
        },
        "",
    )
    by_name = {c.name: c for c in checks}
    opinion = by_name["audit.opinion_type"]
    assert opinion.expected == "unqualified"
    assert opinion.actual == "qualified"
    assert opinion.passed is False
    auditor = by_name["audit.auditor_name"]
    assert auditor.actual == "PwC"
    assert auditor.passed is False
    verbatim = by_name["audit.verbatim_text contains 'In our opinion'"]
    assert verbatim.actual is False
    assert verbatim.passed is False


def test_compare_audit_mugc_false_passes_when_absent():
    checks = ev._compare_audit(
        {"audit": {}}, {"material_uncertainty_going_concern_present": False}, ""
    )
    assert len(checks) == 1
    assert checks[0].name == "audit.mugc.present"
    assert checks[0].expected is False
    assert checks[0].actual is False
    assert checks[0].passed is True


@pytest.mark.parametrize(
    "keywords,page_text,expected_present,expected_passed",
    [
        (["alpha", "beta", "gamma"], "ALPHA beta", 2, True),
        (["alpha", "beta", "gamma"], "alpha only", 1, False),
        (["alpha", "beta"], "beta", 1, True),
        (["alpha"], "no match", 0, False),
        (["alpha"], "ALPHA", 1, True),
    ],
)
def test_compare_audit_keywords_in_text_tolerance(
    keywords, page_text, expected_present, expected_passed
):
    checks = ev._compare_audit({}, {"audit_keywords_in_text": keywords}, page_text)
    assert len(checks) == 1
    check = checks[0]
    assert check.name == "audit.keywords_in_text"
    assert check.expected == len(keywords)
    assert check.actual == expected_present
    assert check.passed is expected_passed


# ── _compare_statements ──────────────────────────────────────────────────────


def test_compare_statements_balance_sheet_value_within_tolerance_passes():
    checks = ev._compare_statements(
        _statements_filing(),
        {"balance_sheet_code": "BS_TOTAL_ASSETS", "balance_sheet_value": 1077500},
        "",
    )
    assert [c.name for c in checks] == [
        "statements.BS_present[BS_TOTAL_ASSETS]",
        "statements.BS[BS_TOTAL_ASSETS].value",
    ]
    present, value = checks
    assert present.expected == "non-null"
    assert present.actual == "non-null"
    assert present.passed is True
    assert value.expected == 1077500.0
    assert value.actual == 1077000.0
    assert value.passed is True
    assert value.detail == ""


def test_compare_statements_balance_sheet_value_outside_tolerance_fails():
    checks = ev._compare_statements(
        _statements_filing(),
        {"balance_sheet_code": "BS_TOTAL_ASSETS", "balance_sheet_value": 900000},
        "",
    )
    value = checks[1]
    assert value.name == "statements.BS[BS_TOTAL_ASSETS].value"
    assert value.expected == 900000.0
    assert value.actual == 1077000.0
    assert value.passed is False
    assert value.detail == "want ~900000.0 got 1077000.0"


@pytest.mark.parametrize(
    "filing",
    [
        {},
        {"statements": []},
        _statements_filing(),
    ],
)
def test_compare_statements_missing_balance_sheet_code_fails_presence(filing):
    checks = ev._compare_statements(filing, {"balance_sheet_code": "BS_NOT_THERE"}, "")
    assert len(checks) == 1
    check = checks[0]
    assert check.name == "statements.BS_present[BS_NOT_THERE]"
    assert check.expected == "non-null"
    assert check.actual == "null"
    assert check.passed is False


def test_compare_statements_present_but_null_value_fails_both_checks():
    filing = {"statements": [{"line_items": [_li("BS_TOTAL_ASSETS", None)]}]}
    checks = ev._compare_statements(
        filing,
        {"balance_sheet_code": "BS_TOTAL_ASSETS", "balance_sheet_value": 1000},
        "",
    )
    assert [c.name for c in checks] == [
        "statements.BS_present[BS_TOTAL_ASSETS]",
        "statements.BS[BS_TOTAL_ASSETS].value",
    ]
    present, value = checks
    assert present.passed is False
    assert present.actual == "null"
    assert value.passed is False
    assert value.actual is None
    assert value.detail == "want ~1000.0 got None"


def test_compare_statements_balance_sheet_count_is_a_minimum():
    filing = _statements_filing()
    passing = ev._compare_statements(filing, {"balance_sheet_count": 2}, "")
    assert len(passing) == 1
    check = passing[0]
    assert check.name == "statements.balance_sheet_count"
    assert check.expected == 2
    assert check.actual == 3
    assert check.passed is True
    failing = ev._compare_statements(filing, {"balance_sheet_count": 4}, "")
    assert failing[0].passed is False
    assert failing[0].actual == 3


def test_compare_statements_income_statement_code_value_and_count():
    checks = ev._compare_statements(
        _statements_filing(),
        {
            "income_statement_code": "IS_NET_INTEREST",
            "income_statement_value": 26850,
            "income_statement_count": 1,
        },
        "",
    )
    assert [c.name for c in checks] == [
        "statements.IS_present[IS_NET_INTEREST]",
        "statements.IS[IS_NET_INTEREST].value",
        "statements.income_statement_count",
    ]
    assert all(c.passed for c in checks)
    assert checks[1].expected == 26850.0
    assert checks[1].actual == 26850.0
    assert checks[2].expected == 1
    assert checks[2].actual == 1


def test_compare_statements_income_statement_count_is_exact_and_value_can_fail():
    checks = ev._compare_statements(
        _statements_filing(),
        {
            "income_statement_code": "IS_NET_INTEREST",
            "income_statement_value": 100,
            "income_statement_count": 2,
        },
        "",
    )
    by_name = {c.name: c for c in checks}
    value = by_name["statements.IS[IS_NET_INTEREST].value"]
    assert value.passed is False
    assert value.detail == "want ~100.0 got 26850.0"
    count = by_name["statements.income_statement_count"]
    assert count.actual == 1
    assert count.passed is False


def test_compare_statements_missing_income_statement_code_fails():
    checks = ev._compare_statements(_statements_filing(), {"income_statement_code": "IS_NOPE"}, "")
    assert len(checks) == 1
    assert checks[0].name == "statements.IS_present[IS_NOPE]"
    assert checks[0].actual == "null"
    assert checks[0].passed is False


def test_compare_statements_cash_flow_code_presence():
    filing = _statements_filing()
    passing = ev._compare_statements(filing, {"cash_flow_code": "CF_OPERATING_CASHFLOW"}, "")
    assert len(passing) == 1
    assert passing[0].name == "statements.CF_present[CF_OPERATING_CASHFLOW]"
    assert passing[0].expected == "non-null"
    assert passing[0].actual == "non-null"
    assert passing[0].passed is True
    failing = ev._compare_statements(filing, {"cash_flow_code": "CF_INVESTING_CASHFLOW"}, "")
    assert failing[0].actual == "null"
    assert failing[0].passed is False


def test_compare_statements_total_lines_bounds():
    filing = _statements_filing()
    checks = ev._compare_statements(filing, {"total_lines_min": 5, "total_lines_max": 5}, "")
    assert [c.name for c in checks] == [
        "statements.total_lines >= min",
        "statements.total_lines <= max",
    ]
    assert all(c.passed for c in checks)
    assert checks[0].actual == 5
    assert checks[1].actual == 5
    failing = ev._compare_statements(filing, {"total_lines_min": 6, "total_lines_max": 4}, "")
    assert [c.passed for c in failing] == [False, False]


def test_compare_statements_total_lines_handles_statements_without_line_items():
    filing = {
        "statements": [
            {"type": "balance_sheet"},
            {"type": "notes", "line_items": None},
        ]
    }
    checks = ev._compare_statements(filing, {"total_lines_min": 1}, "")
    assert checks[0].actual == 0
    assert checks[0].passed is False
    assert ev._compare_statements({}, {}, "") == []


@pytest.mark.parametrize(
    "want,expected_names",
    [
        (
            {"balance_sheet_has_BS_INVESTMENT_PROPERTY": True},
            ["statements.BS_INVESTMENT_PROPERTY_present"],
        ),
        ({"balance_sheet_has_BS_INVESTMENT_PROPERTY": False}, []),
        ({}, []),
    ],
)
def test_compare_statements_investment_property_flag(want, expected_names):
    checks = ev._compare_statements(_statements_filing(), want, "")
    assert [c.name for c in checks] == expected_names
    if expected_names:
        assert checks[0].passed is True
        assert checks[0].actual == "non-null"
        assert checks[0].expected == "non-null"


def test_compare_statements_investment_property_flag_fails_when_line_missing():
    checks = ev._compare_statements({}, {"balance_sheet_has_BS_INVESTMENT_PROPERTY": True}, "")
    assert len(checks) == 1
    assert checks[0].actual == "null"
    assert checks[0].passed is False


# ── _compare_pre_flags ───────────────────────────────────────────────────────


def test_compare_pre_flags_must_contain_reports_present_and_absent():
    filing = {
        "red_flags": [
            {"rule": "r1", "severity": "warn"},
            {"rule": "r2", "severity": "block"},
            {"rule": "r3", "severity": "warn"},
            {"rule": "r4", "severity": "info"},
        ]
    }
    checks = ev._compare_pre_flags(filing, {"red_flags_must_contain": ["r1", "r9"]})
    assert [c.name for c in checks] == ["pre_flags.contains r1", "pre_flags.contains r9"]
    first, second = checks
    assert first.expected == "present"
    assert first.actual == "present"
    assert first.passed is True
    assert first.detail == "actual rules: r1, r2, r3, r4"
    assert second.expected == "present"
    assert second.actual == "absent"
    assert second.passed is False
    assert second.detail == "actual rules: r1, r2, r3, r4"


def test_compare_pre_flags_detail_truncates_after_six_rules():
    filing = {"red_flags": [{"rule": f"r{i}"} for i in range(8)]}
    checks = ev._compare_pre_flags(filing, {"red_flags_must_contain": ["r0"]})
    assert checks[0].detail == "actual rules: r0, r1, r2, r3, r4, r5..."
    six = {"red_flags": [{"rule": f"x{i}"} for i in range(6)]}
    checks6 = ev._compare_pre_flags(six, {"red_flags_must_contain": ["x0"]})
    assert checks6[0].detail == "actual rules: x0, x1, x2, x3, x4, x5"


def test_compare_pre_flags_soft_expectations_always_pass():
    filing = {"red_flags": [{"rule": "r2"}]}
    checks = ev._compare_pre_flags(filing, {"red_flags_expect": ["r2", "missing"]})
    assert [c.name for c in checks] == [
        "pre_flags.may contain r2",
        "pre_flags.may contain missing",
    ]
    assert [c.expected for c in checks] == ["possible", "possible"]
    assert [c.actual for c in checks] == ["present", "absent"]
    assert [c.passed for c in checks] == [True, True]
    assert all(c.detail == "soft expectation" for c in checks)
    assert ev._compare_pre_flags({}, {}) == []


def test_compare_pre_flags_severity_breakdown_counts_warn_only():
    filing = {
        "red_flags": [
            {"rule": "a", "severity": "warn"},
            {"rule": "b", "severity": "block"},
            {"rule": "c", "severity": "warn"},
            {"rule": "d", "severity": "info"},
        ]
    }
    passing = ev._compare_pre_flags(filing, {"red_flags_severity_breakdown": {"warn_min": 2}})
    assert len(passing) == 1
    check = passing[0]
    assert check.name == "red_flags.warn_count >= warn_min"
    assert check.expected == 2
    assert check.actual == 2
    assert check.passed is True
    failing = ev._compare_pre_flags(filing, {"red_flags_severity_breakdown": {"warn_min": 3}})
    assert failing[0].actual == 2
    assert failing[0].passed is False


def test_compare_pre_flags_severity_breakdown_without_warn_min_emits_no_check():
    filing = {"red_flags": [{"rule": "a", "severity": "warn"}]}
    assert ev._compare_pre_flags(filing, {"red_flags_severity_breakdown": {}}) == []
    missing = ev._compare_pre_flags({}, {"red_flags_severity_breakdown": {"warn_min": 1}})
    assert len(missing) == 1
    assert missing[0].actual == 0
    assert missing[0].passed is False


# ── _compare_languages ───────────────────────────────────────────────────────


def test_compare_languages_must_contain_and_primary():
    filing = _lang_filing(
        [
            {"code": "ar", "ratio": 0.1},
            {"code": "en", "primary": True, "ratio": 0.9},
        ]
    )
    checks = ev._compare_languages(
        filing,
        {"language_must_contain": ["en", "ar", "fr"], "language_primary": "en"},
    )
    assert [c.name for c in checks] == [
        "languages.contains en",
        "languages.contains ar",
        "languages.contains fr",
        "languages.primary",
    ]
    assert [c.actual for c in checks] == ["present", "present", "absent", "en"]
    assert [c.passed for c in checks] == [True, True, False, True]
    assert checks[0].expected == "present"
    assert checks[0].detail == "actual codes: ar, en"
    assert checks[2].detail == "actual codes: ar, en"
    assert checks[3].expected == "en"
    assert checks[3].detail == "actual primary: 'en', all codes: ['ar', 'en']"


def test_compare_languages_wrong_primary_fails():
    filing = _lang_filing(
        [
            {"code": "en", "primary": True, "ratio": 0.9},
            {"code": "ar", "ratio": 0.1},
        ]
    )
    checks = ev._compare_languages(filing, {"language_primary": "ar"})
    assert len(checks) == 1
    assert checks[0].expected == "ar"
    assert checks[0].actual == "en"
    assert checks[0].passed is False
    assert checks[0].detail == "actual primary: 'en', all codes: ['en', 'ar']"


@pytest.mark.parametrize(
    "min_ratio,expected_passed",
    [
        (0.9, True),
        (0.95, False),
    ],
)
def test_compare_languages_primary_ratio_threshold(min_ratio, expected_passed):
    filing = _lang_filing(
        [
            {"code": "en", "primary": True, "ratio": 0.92},
            {"code": "ar", "ratio": 0.08},
        ]
    )
    checks = ev._compare_languages(filing, {"language_min_ratio": min_ratio})
    assert len(checks) == 1
    check = checks[0]
    assert check.name == "languages.primary.ratio >= min_ratio"
    assert check.expected == min_ratio
    assert check.actual == 0.92
    assert check.passed is expected_passed
    assert check.detail == "actual ratio: 92.00%"


def test_compare_languages_ratio_defaults_to_zero_and_no_primary():
    filing = _lang_filing([{"code": "en", "primary": True}])
    checks = ev._compare_languages(filing, {"language_min_ratio": 0.0})
    assert checks[0].actual == 0
    assert checks[0].passed is True
    assert checks[0].detail == "actual ratio: 0.00%"
    no_primary = ev._compare_languages(
        _lang_filing([{"code": "en", "ratio": 1.0}]), {"language_min_ratio": 0.5}
    )
    assert no_primary[0].actual == 0
    assert no_primary[0].passed is False
    assert no_primary[0].detail == "no primary"


def test_compare_languages_without_metadata_or_languages_reports_none():
    checks = ev._compare_languages(
        {},
        {
            "language_must_contain": ["en"],
            "language_primary": "en",
            "language_min_ratio": 0.5,
        },
    )
    assert [c.name for c in checks] == [
        "languages.contains en",
        "languages.primary",
        "languages.primary.ratio >= min_ratio",
    ]
    assert checks[0].actual == "absent"
    assert checks[0].detail == "actual codes: none"
    assert checks[0].passed is False
    assert checks[1].actual is None
    assert checks[1].passed is False
    assert checks[1].detail == "actual primary: None, all codes: []"
    assert checks[2].actual == 0
    assert checks[2].passed is False
    assert checks[2].detail == "no primary"
    none_langs = ev._compare_languages(
        {"metadata": {"languages": None}}, {"language_primary": "en"}
    )
    assert none_langs[0].passed is False
    assert ev._compare_languages(_lang_filing([]), {}) == []


# ── _compare_fingerprint ─────────────────────────────────────────────────────


def test_compare_fingerprint_valid_block_passes_all_checks():
    filing = {
        "fingerprint": {
            "overall_fingerprint": "0123456789abcdefghijKLMN",
            "items": [{"key": "audit"}, {"key": "stmt"}],
        }
    }
    checks = ev._compare_fingerprint(filing, {})
    assert [c.name for c in checks] == [
        "fingerprint.present",
        "fingerprint.overall_fingerprint.is_str",
        "fingerprint.items.len > 0",
    ]
    present, overall, items = checks
    assert present.expected == "dict"
    assert present.actual == "dict"
    assert present.passed is True
    assert overall.expected == "non-empty str"
    assert overall.actual == "0123456789abcdefghij"
    assert overall.passed is True
    assert items.expected == 1
    assert items.actual == 2
    assert items.passed is True
    assert items.detail == "audit + statements + notes should hash"


@pytest.mark.parametrize("filing", [{}, {"fingerprint": {}}])
def test_compare_fingerprint_missing_block_fails_overall_and_items(filing):
    checks = ev._compare_fingerprint(filing, {})
    by_name = {c.name: c for c in checks}
    overall = by_name["fingerprint.overall_fingerprint.is_str"]
    items = by_name["fingerprint.items.len > 0"]
    assert overall.actual == ""
    assert overall.passed is False
    assert items.actual == 0
    assert items.passed is False


@pytest.mark.parametrize(
    "overall_value,expected_actual,expected_passed",
    [
        ("", "", False),
        (None, "", False),
        (12345, "12345", False),
        ("abc", "abc", True),
    ],
)
def test_compare_fingerprint_overall_fingerprint_must_be_non_empty_str(
    overall_value, expected_actual, expected_passed
):
    filing = {
        "fingerprint": {
            "overall_fingerprint": overall_value,
            "items": [{"key": "audit"}],
        }
    }
    checks = ev._compare_fingerprint(filing, {"fingerprint_min_items": 3})
    by_name = {c.name: c for c in checks}
    overall = by_name["fingerprint.overall_fingerprint.is_str"]
    assert overall.actual == expected_actual
    assert overall.passed is expected_passed
    items = by_name["fingerprint.items.len > 0"]
    assert items.expected == 3
    assert items.actual == 1
    assert items.passed is False


# ── _stage_totals ────────────────────────────────────────────────────────────


def test_stage_totals_sums_duplicate_stages_and_rounds_to_three_decimals():
    rec = qscreen_perf.PerfRecord()
    rec.add("extract", 1.23456)
    rec.add("extract", 2.34567)
    rec.add("gates.run", 1.23456)
    rec.add("pdf_to_pages", 0.0004)
    assert ev._stage_totals(rec) == {
        "extract": 3.58,
        "gates.run": 1.235,
        "pdf_to_pages": 0.0,
    }


def test_stage_totals_empty_record_is_empty_dict():
    assert ev._stage_totals(qscreen_perf.PerfRecord()) == {}


# ── _extract_one (engine stubbed) ────────────────────────────────────────────


def test_extract_one_passes_case_args_and_overlays_metadata(monkeypatch, fake_workdir):
    seen = {}

    def fake_extract(pages, args):
        seen["pages"] = pages
        seen["args"] = vars(args).copy()
        return {
            "metadata": {
                "symbol": "",
                "sector": "banks",
                "fiscal_year": 2020,
                "custom": "kept",
            },
            "statements": [],
            "audit": {},
        }

    monkeypatch.setattr(ev.e, "extract_filing", fake_extract)

    ad_calls = []

    def fake_autodetect(filing, text_blob):
        ad_calls.append(text_blob)
        filing["metadata"]["reporting_framework"] = "IFRS"
        return filing

    monkeypatch.setattr(qscreen_autodetect, "apply_detected_metadata", fake_autodetect)

    pf_calls = []

    def fake_run_pre_flags(filing):
        pf_calls.append(filing)
        return ["SENTINEL_FLAG"]

    merged = []

    def fake_merge(filing, flags):
        merged.append((filing, flags))

    monkeypatch.setattr(pre_flags, "run_pre_flags", fake_run_pre_flags)
    monkeypatch.setattr(pre_flags, "merge_into_filing", fake_merge)

    text = "===== PAGE 1 =====\nAudit text\n\n===== PAGE 2 =====\nTotal assets 1,000\n"
    case = {
        "ticker": "TEST",
        "sector": "conventional_bank",
        "fiscal_year": 2024,
        "fiscal_period": "Q4",
        "expected": {"metadata": {"currency": "USD"}},
    }
    filing = ev._extract_one(case, text)

    assert not fake_workdir.exists()
    pages, narrative = ev._split_pages(text)
    assert seen["pages"] == pages
    args = seen["args"]
    assert args["guided"] is True
    assert args["guided_notes"] is True
    assert args["no_chunk"] is True
    assert args["pages_per_chunk"] == 12
    assert args["overlap"] == 1
    assert args["no_llm"] is True
    assert args["symbol"] == "TEST"
    assert args["sector"] == "conventional_bank"
    assert args["year"] == 2024
    assert args["period"] == "Q4"
    assert args["jurisdiction"] is None
    assert args["currency"] is None
    assert args["framework"] is None
    assert args["_perf_record"] is None

    meta = filing["metadata"]
    assert meta["symbol"] == "TEST"
    assert meta["fiscal_year"] == 2020
    assert meta["currency"] == "USD"
    assert meta["unit_scale"] == 1000
    assert meta["consolidated"] is True
    assert meta["sector"] == "banks"
    assert meta["custom"] == "kept"
    assert meta["reporting_framework"] == "IFRS"
    assert ad_calls == [narrative]
    assert pf_calls == [filing]
    assert merged == [(filing, ["SENTINEL_FLAG"])]


def test_extract_one_defaults_currency_to_qar_and_period_to_fy(monkeypatch, fake_workdir):
    seen = {}

    def fake_extract(pages, args):
        seen["args"] = vars(args).copy()
        return {"metadata": {}, "statements": [], "audit": {}}

    monkeypatch.setattr(ev.e, "extract_filing", fake_extract)
    monkeypatch.setattr(
        qscreen_autodetect, "apply_detected_metadata", lambda filing, text_blob: filing
    )
    monkeypatch.setattr(pre_flags, "run_pre_flags", lambda filing: [])
    monkeypatch.setattr(pre_flags, "merge_into_filing", lambda filing, flags: None)

    case = {"ticker": "ABC", "sector": "bank", "fiscal_year": 2024}
    filing = ev._extract_one(case, "===== PAGE 1 =====\nBody\n")
    meta = filing["metadata"]
    assert meta["currency"] == "QAR"
    assert meta["symbol"] == "ABC"
    assert meta["fiscal_year"] == 2024
    assert meta["unit_scale"] == 1000
    assert meta["consolidated"] is True
    assert "sector" not in meta
    assert seen["args"]["period"] == "FY"


def test_extract_one_never_overwrites_existing_metadata(monkeypatch, fake_workdir):
    existing = {
        "symbol": "KEEP",
        "fiscal_year": 1999,
        "currency": "EUR",
        "unit_scale": 1,
        "consolidated": False,
    }

    def fake_extract(pages, args):
        return {"metadata": dict(existing), "statements": [], "audit": {}}

    monkeypatch.setattr(ev.e, "extract_filing", fake_extract)
    monkeypatch.setattr(
        qscreen_autodetect, "apply_detected_metadata", lambda filing, text_blob: filing
    )
    monkeypatch.setattr(pre_flags, "run_pre_flags", lambda filing: [])
    monkeypatch.setattr(pre_flags, "merge_into_filing", lambda filing, flags: None)

    case = {
        "ticker": "TEST",
        "sector": "bank",
        "fiscal_year": 2024,
        "expected": {"metadata": {"currency": "USD"}},
    }
    filing = ev._extract_one(case, "===== PAGE 1 =====\nX\n")
    assert filing["metadata"] == existing


def test_extract_one_logs_and_continues_when_autodetect_and_preflags_fail(
    monkeypatch, fake_workdir, caplog
):
    monkeypatch.setattr(
        ev.e,
        "extract_filing",
        lambda pages, args: {"metadata": {}, "statements": [], "audit": {}},
    )

    def boom_autodetect(filing, text_blob):
        raise RuntimeError("ad boom")

    def boom_preflags(filing):
        raise RuntimeError("pf boom")

    monkeypatch.setattr(qscreen_autodetect, "apply_detected_metadata", boom_autodetect)
    monkeypatch.setattr(pre_flags, "run_pre_flags", boom_preflags)
    monkeypatch.setattr(pre_flags, "merge_into_filing", lambda filing, flags: None)

    with caplog.at_level(logging.WARNING, logger="qstock.eval"):
        filing = ev._extract_one(
            {"ticker": "ABC", "sector": "bank", "fiscal_year": 2024},
            "===== PAGE 1 =====\nBody\n",
        )
    assert filing["metadata"]["symbol"] == "ABC"
    messages = [rec.getMessage() for rec in caplog.records]
    assert "autodetect skipped: ad boom" in messages
    assert "pre-flag re-run failed: pf boom" in messages


def test_extract_one_records_stage_samples_when_perf_record_supplied(monkeypatch, fake_workdir):
    def fake_extract(pages, args):
        rec = qscreen_perf.get_record(args)
        assert rec is not None
        rec.add("extract", 1.25)
        return {"metadata": {}, "statements": [], "audit": {}}

    monkeypatch.setattr(ev.e, "extract_filing", fake_extract)
    monkeypatch.setattr(
        qscreen_autodetect, "apply_detected_metadata", lambda filing, text_blob: filing
    )
    monkeypatch.setattr(pre_flags, "run_pre_flags", lambda filing: [])
    monkeypatch.setattr(pre_flags, "merge_into_filing", lambda filing, flags: None)

    record = qscreen_perf.PerfRecord()
    ev._extract_one(
        {"ticker": "ABC", "sector": "bank", "fiscal_year": 2024},
        "===== PAGE 1 =====\nBody\n",
        perf_record=record,
    )
    assert record.durations("extract") == [1.25]
    assert any(s.stage == "pre_flag_catalog.rerun" for s in record.samples)


# ── evaluate_case ────────────────────────────────────────────────────────────


def test_evaluate_case_reports_missing_combined_fixture(tmp_path):
    case = {"_case": "missing_2024_fy", "ticker": "MISS", "fiscal_year": 2024}
    case_path, cases_dir = _write_case_file(tmp_path, case)
    rep = ev.evaluate_case(case_path, cases_dir)
    assert rep.case == "missing_2024_fy"
    assert rep.ticker == "MISS"
    assert rep.fiscal_year == 2024
    assert rep.fiscal_period == "FY"
    assert rep.error == f"combined case fixture missing: {cases_dir / 'missing_2024_fy.txt'}"
    assert rep.checks == []
    assert rep.passed is False
    assert rep.duration_s == 0.0
    assert rep.stages is None


def test_evaluate_case_combines_all_comparators(monkeypatch, tmp_path):
    case = {
        "_case": "rich_2024_fy",
        "ticker": "TEST",
        "fiscal_year": 2024,
        "fiscal_period": "FY",
        "expected": {
            "metadata": {"symbol": "TEST"},
            "audit": {
                "opinion_type": "unqualified",
                "audit_keywords_in_text": ["In our opinion"],
            },
            "statements": {
                "balance_sheet_code": "BS_TOTAL_ASSETS",
                "balance_sheet_value": 1000,
            },
            "red_flags_expect": ["issuer_fact_test"],
            "language_primary": "en",
            "fingerprint_min_items": 1,
        },
    }
    text = (
        "===== PAGE 1 =====\n"
        "In our opinion the statements are fine.\n"
        "\n"
        "===== PAGE 2 =====\n"
        "Total assets 1,000\n"
    )
    case_path, cases_dir = _write_case_file(tmp_path, case, text=text)
    filing = {
        "metadata": {
            "symbol": "TEST",
            "languages": [{"code": "en", "primary": True, "ratio": 0.95}],
        },
        "audit": {"opinion_type": "unqualified"},
        "statements": [{"type": "balance_sheet", "line_items": [_li("BS_TOTAL_ASSETS", 1000.0)]}],
        "red_flags": [{"rule": "issuer_fact_test", "severity": "info"}],
        "fingerprint": {
            "overall_fingerprint": "abcdef0123456789",
            "items": [{"key": "audit"}],
        },
    }
    seen = {}

    def fake_extract(case_arg, case_text, perf_record=None):
        seen["case"] = case_arg
        seen["text"] = case_text
        seen["perf"] = perf_record
        return filing

    monkeypatch.setattr(ev, "_extract_one", fake_extract)
    rep = ev.evaluate_case(case_path, cases_dir)
    assert seen["case"] == case
    assert seen["text"] == text
    assert seen["perf"] is None
    assert rep.error is None
    assert rep.case == "rich_2024_fy"
    assert rep.ticker == "TEST"
    assert rep.fiscal_year == 2024
    assert rep.fiscal_period == "FY"
    assert rep.duration_s >= 0.0
    assert rep.stages is None
    assert [c.name for c in rep.checks] == [
        "metadata.symbol",
        "audit.opinion_type",
        "audit.keywords_in_text",
        "statements.BS_present[BS_TOTAL_ASSETS]",
        "statements.BS[BS_TOTAL_ASSETS].value",
        "pre_flags.may contain issuer_fact_test",
        "languages.primary",
        "fingerprint.present",
        "fingerprint.overall_fingerprint.is_str",
        "fingerprint.items.len > 0",
    ]
    assert rep.total == 10
    assert rep.score == 10
    assert rep.passed is True


def test_evaluate_case_without_expected_only_runs_fingerprint_checks(monkeypatch, tmp_path):
    case = {"_case": "bare_2024", "ticker": "BARE", "fiscal_year": 2024}
    case_path, cases_dir = _write_case_file(tmp_path, case, text="===== PAGE 1 =====\nbody\n")
    filing = {
        "fingerprint": {
            "overall_fingerprint": "abc123",
            "items": [{"key": "audit"}],
        }
    }
    monkeypatch.setattr(ev, "_extract_one", lambda case_arg, case_text, perf_record=None: filing)
    rep = ev.evaluate_case(case_path, cases_dir)
    assert rep.fiscal_period == "FY"
    assert rep.error is None
    assert [c.name for c in rep.checks] == [
        "fingerprint.present",
        "fingerprint.overall_fingerprint.is_str",
        "fingerprint.items.len > 0",
    ]
    assert rep.score == 3
    assert rep.total == 3
    assert rep.passed is True


@pytest.mark.parametrize(
    "with_timing,expected_stages",
    [
        (False, None),
        (True, {}),
    ],
)
def test_evaluate_case_records_extraction_error(
    monkeypatch, tmp_path, with_timing, expected_stages
):
    case = {"_case": "boom_2024_fy", "ticker": "BOOM", "fiscal_year": 2024}
    case_path, cases_dir = _write_case_file(tmp_path, case, text="===== PAGE 1 =====\nbody\n")
    seen = {}

    def fake_extract(case_arg, case_text, perf_record=None):
        seen["perf"] = perf_record
        raise ValueError("boom")

    monkeypatch.setattr(ev, "_extract_one", fake_extract)
    rep = ev.evaluate_case(case_path, cases_dir, with_timing=with_timing)
    assert rep.error == "ValueError: boom"
    assert rep.passed is False
    assert rep.checks == []
    assert rep.score == 0
    assert rep.total == 0
    assert rep.duration_s >= 0.0
    assert rep.stages == expected_stages
    if with_timing:
        assert isinstance(seen["perf"], qscreen_perf.PerfRecord)
    else:
        assert seen["perf"] is None


def test_evaluate_case_with_timing_populates_stage_totals(monkeypatch, tmp_path):
    case = {"_case": "timed_2024_fy", "ticker": "TIMED", "fiscal_year": 2024}
    case_path, cases_dir = _write_case_file(tmp_path, case, text="===== PAGE 1 =====\nbody\n")

    def fake_extract(case_arg, case_text, perf_record=None):
        assert perf_record is not None
        perf_record.add("extract", 12.3456)
        perf_record.add("extract", 0.0004)
        perf_record.add("gates.run", 1.23456)
        return {
            "fingerprint": {
                "overall_fingerprint": "abc",
                "items": [{"key": "audit"}],
            }
        }

    monkeypatch.setattr(ev, "_extract_one", fake_extract)
    rep = ev.evaluate_case(case_path, cases_dir, with_timing=True)
    assert rep.error is None
    assert rep.stages == {"extract": 12.346, "gates.run": 1.235}
    assert rep.passed is True
    assert rep.checks and all(c.passed for c in rep.checks)


# ── render_markdown ──────────────────────────────────────────────────────────


def _mixed_reports():
    ok = ev.CaseReport(
        case="ok_2024_fy",
        ticker="OK",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[ev.Check("metadata.symbol", "ALPHA", "ALPHA", True)],
        duration_s=0.0123,
    )
    partial = ev.CaseReport(
        case="partial_2024_fy",
        ticker="PART",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[
            ev.Check(
                "statements.BS_present[BS_TOTAL_ASSETS]",
                "non-null",
                "non-null",
                True,
            ),
            ev.Check(
                "audit.opinion_type",
                "unqualified",
                "qualified",
                False,
                detail="want 'unqualified' got 'qualified'",
            ),
        ],
        duration_s=0.0004,
    )
    err = ev.CaseReport(
        case="err_2025_fy",
        ticker="ERR",
        fiscal_year=2025,
        fiscal_period="FY",
        error="ValueError: boom",
        duration_s=0.005,
    )
    empty = ev.CaseReport(
        case="empty_2024_q4",
        ticker="EMPTY",
        fiscal_year=2024,
        fiscal_period="Q4",
    )
    return [ok, partial, err, empty]


def test_render_markdown_mixed_reports():
    out = ev.render_markdown(_mixed_reports())
    expected_lines = [
        "# qstock-filing-tool — golden-set extraction report",
        "",
        "## Summary",
        "",
        "- Cases: **4** (passed: 2, errored: 1)",
        "- Check-level accuracy: **2/3** (66.7%)",
        "- Per-case detail:",
        "",
        "  - ✅ `ok_2024_fy` (OK 2024 FY)  — 1/1 checks, 12 ms",
        "  - ⚠️ `partial_2024_fy` (PART 2024 FY)  — 1/2 checks, 0 ms",
        "  - ❌ `err_2025_fy` (ERR 2025 FY)  — 0/0 checks, 5 ms  — error: `ValueError: boom`",
        "  - ✅ `empty_2024_q4` (EMPTY 2024 Q4)  — 0/0 checks, 0 ms",
        "",
        "## Per-case detail",
        "",
        "### `ok_2024_fy`",
        "",
        "| check | expected | actual | result |",
        "| --- | --- | --- | --- |",
        "| `metadata.symbol` | 'ALPHA' | 'ALPHA' | ✅ |",
        "",
        "### `partial_2024_fy`",
        "",
        "| check | expected | actual | result |",
        "| --- | --- | --- | --- |",
        "| `statements.BS_present[BS_TOTAL_ASSETS]` | 'non-null' | 'non-null' | ✅ |",
        "| `audit.opinion_type` | 'unqualified' | 'qualified' | ❌ — want 'unqualified' got 'qualified' |",
        "",
        "### `err_2025_fy`",
        "",
        "**ERROR**: `ValueError: boom`",
        "",
        "### `empty_2024_q4`",
        "",
        "(no checks defined)",
        "",
    ]
    assert out == "\n".join(expected_lines)


def test_render_markdown_with_no_reports_omits_accuracy_line():
    out = ev.render_markdown([])
    assert out == (
        "# qstock-filing-tool — golden-set extraction report\n"
        "\n"
        "## Summary\n"
        "\n"
        "- Cases: **0** (passed: 0, errored: 0)\n"
        "\n"
        "- Per-case detail:\n"
        "\n"
        "\n"
        "## Per-case detail\n"
    )
    assert "- Check-level accuracy" not in out


# ── render_console ───────────────────────────────────────────────────────────


def test_render_console_mixed_reports():
    out = ev.render_console(_mixed_reports())
    expected_lines = [
        "",
        "  Golden-set eval — 2/4 cases, 2/3 check(s) pass (66.7%)",
        "",
        "  ✅             ok_2024_fy  (   OK 2024 FY)   1/1      12 ms",
        "  ⚠️        partial_2024_fy  ( PART 2024 FY)   1/2       0 ms",
        "        • audit.opinion_type: want 'unqualified' got 'qualified'",
        "  ❌            err_2025_fy  (  ERR 2025)    ERROR: ValueError: boom",
        "  ✅          empty_2024_q4  (EMPTY 2024 Q4)   0/0       0 ms",
    ]
    assert out == "\n".join(expected_lines)


def test_render_console_truncates_failing_checks_to_three():
    many = ev.CaseReport(
        case="many_2024_fy",
        ticker="MANY",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[
            ev.Check(f"c{i}", "expected", "actual", False, detail=f"bad {i}") for i in range(4)
        ],
        duration_s=0.1,
    )
    out = ev.render_console([many])
    assert out == "\n".join(
        [
            "",
            "  Golden-set eval — 0/1 cases, 0/4 check(s) pass (0.0%)",
            "",
            "  ⚠️           many_2024_fy  ( MANY 2024 FY)   0/4     100 ms",
            "        • c0: bad 0",
            "        • c1: bad 1",
            "        • c2: bad 2",
        ]
    )
    assert "bad 3" not in out


def test_render_console_with_no_reports_reports_no_checks():
    assert ev.render_console([]) == "\n  no checks\n"


# ── main (CLI) ───────────────────────────────────────────────────────────────


def test_main_returns_2_when_golden_dir_missing(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "does_not_exist"
    monkeypatch.setattr(ev, "GOLDEN_DIR", missing)
    monkeypatch.setattr(ev, "CASES_DIR", tmp_path / "cases")
    assert ev.main([]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"qstock_eval: golden dir not found: {missing}\n"


def test_main_returns_2_when_case_filter_matches_nothing(golden_dirs, monkeypatch, capsys):
    golden_dir, _ = golden_dirs
    _write_golden_case(golden_dir, "alpha_2024_fy")
    called = []

    def fake_eval(path, cases_dir, with_timing=False):
        called.append(path)
        return ev.CaseReport(case=path.stem, ticker="X", fiscal_year=2024, fiscal_period="FY")

    monkeypatch.setattr(ev, "evaluate_case", fake_eval)
    assert ev.main(["--case", "zzz"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "qstock_eval: no case matched 'zzz'\n"
    assert called == []


def test_main_console_reports_failures_and_returns_1(golden_dirs, monkeypatch, capsys):
    golden_dir, cases_dir = golden_dirs
    _write_golden_case(golden_dir, "alpha_2024_fy")
    _write_golden_case(golden_dir, "beta_2023_fy")
    calls = []
    alpha = ev.CaseReport(
        case="alpha_2024_fy",
        ticker="ALPHA",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[ev.Check("metadata.symbol", "ALPHA", "ALPHA", True)],
        duration_s=0.0123,
    )
    beta = ev.CaseReport(
        case="beta_2023_fy",
        ticker="BETA",
        fiscal_year=2023,
        fiscal_period="FY",
        checks=[
            ev.Check(
                "audit.opinion_type",
                "unqualified",
                "qualified",
                False,
                detail="want 'unqualified' got 'qualified'",
            )
        ],
        duration_s=0.456,
    )

    def fake_eval(path, cases_dir_arg, with_timing=False):
        calls.append((path.name, cases_dir_arg, with_timing))
        return alpha if path.name.startswith("alpha") else beta

    monkeypatch.setattr(ev, "evaluate_case", fake_eval)
    assert ev.main([]) == 1
    out = capsys.readouterr().out
    assert out.startswith("\n  Golden-set eval — 1/2 cases, 1/2 check(s) pass (50.0%)")
    lines = out.splitlines()
    assert any("✅" in line and "alpha_2024_fy" in line for line in lines)
    assert any("⚠️" in line and "beta_2023_fy" in line for line in lines)
    assert "        • audit.opinion_type: want 'unqualified' got 'qualified'" in out
    assert calls == [
        ("alpha_2024_fy.json", cases_dir, False),
        ("beta_2023_fy.json", cases_dir, False),
    ]


def test_main_returns_0_when_all_cases_pass(golden_dirs, monkeypatch, capsys):
    golden_dir, _ = golden_dirs
    _write_golden_case(golden_dir, "only_2024_fy")
    rep = ev.CaseReport(
        case="only_2024_fy",
        ticker="ONLY",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[ev.Check("metadata.symbol", "ONLY", "ONLY", True)],
    )
    monkeypatch.setattr(ev, "evaluate_case", lambda path, cases_dir, with_timing=False: rep)
    assert ev.main([]) == 0
    out = capsys.readouterr().out
    assert "Golden-set eval — 1/1 cases, 1/1 check(s) pass (100.0%)" in out


def test_main_case_filter_is_case_insensitive_substring(golden_dirs, monkeypatch, capsys):
    golden_dir, _ = golden_dirs
    _write_golden_case(golden_dir, "qnbk_2023_fy")
    _write_golden_case(golden_dir, "qabc_2021_fy")
    seen = []

    def fake_eval(path, cases_dir, with_timing=False):
        seen.append(path.name)
        return ev.CaseReport(case=path.stem, ticker="X", fiscal_year=2024, fiscal_period="FY")

    monkeypatch.setattr(ev, "evaluate_case", fake_eval)
    assert ev.main(["--case", "QNBK"]) == 0
    assert seen == ["qnbk_2023_fy.json"]
    capsys.readouterr()


def test_main_markdown_output(golden_dirs, monkeypatch, capsys):
    golden_dir, _ = golden_dirs
    _write_golden_case(golden_dir, "md_2024_fy")
    rep = ev.CaseReport(
        case="md_2024_fy",
        ticker="MD",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[ev.Check("metadata.symbol", "MD", "MD", True)],
        duration_s=0.01,
    )
    monkeypatch.setattr(ev, "evaluate_case", lambda path, cases_dir, with_timing=False: rep)
    assert ev.main(["--md"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# qstock-filing-tool — golden-set extraction report\n")
    assert "### `md_2024_fy`" in out
    assert "| `metadata.symbol` | 'MD' | 'MD' | ✅ |" in out


def test_main_out_writes_report_to_file_without_stdout(golden_dirs, monkeypatch, capsys, tmp_path):
    golden_dir, _ = golden_dirs
    _write_golden_case(golden_dir, "out_2024_fy")
    rep = ev.CaseReport(
        case="out_2024_fy",
        ticker="OUT",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[ev.Check("metadata.symbol", "OUT", "OUT", True)],
    )
    monkeypatch.setattr(ev, "evaluate_case", lambda path, cases_dir, with_timing=False: rep)
    out_path = tmp_path / "report.txt"
    assert ev.main(["--out", str(out_path)]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    text = out_path.read_text(encoding="utf-8")
    assert "Golden-set eval — 1/1 cases, 1/1 check(s) pass (100.0%)" in text
    assert "✅" in text


def test_main_json_output_shape_and_failure_exit(golden_dirs, monkeypatch, capsys):
    golden_dir, _ = golden_dirs
    _write_golden_case(golden_dir, "ok_2024_fy")
    _write_golden_case(golden_dir, "err_2024_fy")
    ok = ev.CaseReport(
        case="ok_2024_fy",
        ticker="OK",
        fiscal_year=2024,
        fiscal_period="FY",
        checks=[ev.Check("metadata.symbol", "OK", "OK", True)],
        duration_s=0.01234,
    )
    err = ev.CaseReport(
        case="err_2024_fy",
        ticker="ERR",
        fiscal_year=2024,
        fiscal_period="Q4",
        error="RuntimeError: exploded",
        duration_s=0.5,
    )

    def fake_eval(path, cases_dir, with_timing=False):
        return ok if path.name.startswith("ok_") else err

    monkeypatch.setattr(ev, "evaluate_case", fake_eval)
    assert ev.main(["--json"]) == 1
    out = capsys.readouterr().out
    data = json.loads(out)
    assert set(data.keys()) == {"cases"}
    cases = data["cases"]
    assert [c["case"] for c in cases] == ["err_2024_fy", "ok_2024_fy"]
    err_entry, ok_entry = cases
    assert ok_entry == {
        "case": "ok_2024_fy",
        "ticker": "OK",
        "fiscal_year": 2024,
        "fiscal_period": "FY",
        "passed": True,
        "score": 1,
        "total": 1,
        "duration_ms": 12.3,
        "error": None,
        "checks": [
            {
                "name": "metadata.symbol",
                "expected": "OK",
                "actual": "OK",
                "passed": True,
                "detail": "",
            }
        ],
    }
    assert err_entry == {
        "case": "err_2024_fy",
        "ticker": "ERR",
        "fiscal_year": 2024,
        "fiscal_period": "Q4",
        "passed": False,
        "score": 0,
        "total": 0,
        "duration_ms": 500.0,
        "error": "RuntimeError: exploded",
        "checks": [],
    }
    assert "stages" not in ok_entry
    assert "stages" not in err_entry
    assert "aggregate" not in data


def test_main_json_timing_sets_env_includes_stages_and_aggregate(golden_dirs, monkeypatch, capsys):
    golden_dir, _ = golden_dirs
    _write_golden_case(golden_dir, "timed_2024_fy")
    rep = ev.CaseReport(
        case="timed_2024_fy",
        ticker="TIMED",
        fiscal_year=2024,
        fiscal_period="FY",
        duration_s=0.05,
        stages={"extract": 12.5, "gates.run": 3.25},
    )
    seen_timing = []

    def fake_eval(path, cases_dir, with_timing=False):
        seen_timing.append(with_timing)
        return rep

    monkeypatch.setattr(ev, "evaluate_case", fake_eval)
    # Record the pre-test env so teardown restores it even after main writes os.environ.
    monkeypatch.setenv("PERF_TIMING", "0")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.delenv("LOG_LEVEL")
    assert ev.main(["--json", "--timing"]) == 0
    assert seen_timing == [True]
    assert os.environ["PERF_TIMING"] == "1"
    assert os.environ["LOG_LEVEL"] == "DEBUG"
    data = json.loads(capsys.readouterr().out)
    entry = data["cases"][0]
    assert entry["passed"] is True
    assert entry["stages"] == {"extract": 12.5, "gates.run": 3.25}
    assert entry["duration_ms"] == 50.0
    agg = data["aggregate"]
    assert set(agg.keys()) == {"extract", "gates.run"}
    for stage, expected_ms in (("extract", 12.5), ("gates.run", 3.25)):
        stats = agg[stage]
        assert stats["count"] == 1.0
        # With a single sample, all percentiles and the mean equal the sample.
        assert stats["p50_ms"] == expected_ms
        assert stats["p95_ms"] == expected_ms
        assert stats["p99_ms"] == expected_ms
        assert stats["max_ms"] == expected_ms
        assert stats["mean_ms"] == expected_ms


def test_main_timing_preserves_existing_log_level(golden_dirs, monkeypatch, capsys):
    monkeypatch.setenv("PERF_TIMING", "0")
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    # Empty golden dir: no reports, so there is no aggregate block either.
    assert ev.main(["--json", "--timing"]) == 0
    assert os.environ["PERF_TIMING"] == "1"
    assert os.environ["LOG_LEVEL"] == "INFO"
    assert json.loads(capsys.readouterr().out) == {"cases": []}


def test_main_timing_writes_prometheus_aggregate_file(golden_dirs, monkeypatch, capsys, tmp_path):
    golden_dir, _ = golden_dirs
    _write_golden_case(golden_dir, "agg_2024_fy")
    rep = ev.CaseReport(
        case="agg_2024_fy",
        ticker="AGG",
        fiscal_year=2024,
        fiscal_period="FY",
        stages={"extract": 12.5},
        duration_s=0.01,
    )
    monkeypatch.setattr(ev, "evaluate_case", lambda path, cases_dir, with_timing=False: rep)
    monkeypatch.setenv("PERF_TIMING", "0")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    agg_path = tmp_path / "aggregate.prom"
    assert ev.main(["--json", "--timing", "--out-aggregate", str(agg_path)]) == 0
    assert agg_path.exists()
    text = agg_path.read_text(encoding="utf-8")
    assert "qscreen_perf_stage_duration_ms" in text
    assert 'stage="extract"' in text
    data = json.loads(capsys.readouterr().out)
    assert data["aggregate"]["extract"]["count"] == 1.0


def test_main_logs_warning_when_aggregate_emit_fails(
    golden_dirs, monkeypatch, capsys, tmp_path, caplog
):
    golden_dir, _ = golden_dirs
    _write_golden_case(golden_dir, "agg_2024_fy")
    rep = ev.CaseReport(
        case="agg_2024_fy",
        ticker="AGG",
        fiscal_year=2024,
        fiscal_period="FY",
        stages={"extract": 12.5},
        duration_s=0.01,
    )
    monkeypatch.setattr(ev, "evaluate_case", lambda path, cases_dir, with_timing=False: rep)

    def boom_emit(records):
        raise RuntimeError("agg boom")

    monkeypatch.setattr(qscreen_perf, "emit_metrics", boom_emit)
    monkeypatch.setenv("PERF_TIMING", "0")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    agg_path = tmp_path / "aggregate.prom"
    with caplog.at_level(logging.WARNING, logger="qstock.eval"):
        assert ev.main(["--json", "--timing", "--out-aggregate", str(agg_path)]) == 0
    assert not agg_path.exists()
    data = json.loads(capsys.readouterr().out)
    assert data["aggregate"]["extract"]["count"] == 1.0
    assert any("aggregate emit failed: agg boom" in r.getMessage() for r in caplog.records)
