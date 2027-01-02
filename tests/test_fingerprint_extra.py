"""Extra coverage for `qscreen_fingerprint`: loader, CLI and edge branches."""

from __future__ import annotations

import json
import runpy
import sys

import pytest

import qscreen_fingerprint as fp


def _raw_filing(symbol="QNBK", year=2024, audit="audit v1", statements=None, notes=None):
    filing = {
        "metadata": {"symbol": symbol, "fiscal_year": year},
        "audit": {"verbatim_text": audit},
        "statements": statements
        if statements is not None
        else [{"type": "balance_sheet", "verbatim_text": "Total assets 1000 Equity 300"}],
    }
    if notes is not None:
        filing["notes"] = notes
    return filing


def test_text_fingerprint_known_digest():
    # sha256 of the whitespace-normalized text, truncated to 16 hex chars.
    assert fp.text_fingerprint("Total assets\n1,077,000  980,000") == "1c1299d9e4700f46"
    assert fp.text_fingerprint("audit v1") == "ca3289dad9301dd3"


def test_fingerprint_filing_skips_non_dict_statements_and_notes():
    filing = _raw_filing(
        statements=["junk", {"type": "balance_sheet", "verbatim_text": "Balance sheet text"}],
        notes=[None, {"category": "going_concern", "verbatim_text": "Going concern note"}],
    )
    out = fp.fingerprint_filing(filing)
    assert [item["key"] for item in out["items"]] == [
        "audit.verbatim_text",
        "statements[1].balance_sheet.verbatim_text",
        "notes[1].going_concern.verbatim_text",
    ]
    assert out["items"][0]["fingerprint"] == fp.text_fingerprint("audit v1")
    assert out["items"][1]["fingerprint"] == fp.text_fingerprint("Balance sheet text")
    assert out["items"][2]["fingerprint"] == fp.text_fingerprint("Going concern note")
    joined = "|".join(sorted(item["fingerprint"] for item in out["items"]))
    assert out["overall_fingerprint"] == fp.text_fingerprint(joined)


def test_fingerprint_filing_defaults_unknown_type_and_category():
    filing = {
        "audit": "not-a-dict",
        "statements": [{"verbatim_text": "untyped statement"}],
        "notes": [{"verbatim_text": "uncategorised note"}],
    }
    out = fp.fingerprint_filing(filing)
    assert [item["key"] for item in out["items"]] == [
        "statements[0].?.verbatim_text",
        "notes[0].?.verbatim_text",
    ]


def test_fingerprint_filing_filing_id_from_metadata_and_fallback():
    out = fp.fingerprint_filing(_raw_filing(symbol="QNBK", year=2024))
    assert out["filing_id"] == "QNBK/2024"
    for meta in ({}, {"symbol": "QNBK"}, {"fiscal_year": 2024}):
        assert fp.fingerprint_filing({"metadata": meta})["filing_id"] == "<unnamed-filing>"
    assert fp.fingerprint_filing({})["filing_id"] == "<unnamed-filing>"


def test_diff_against_missing_current_marks_everything_removed():
    prev = fp.fingerprint_filing(_raw_filing(audit="v1", statements=[]))
    d = fp.diff_fingerprints(prev, None)
    assert d["identical"] is False
    assert d["added"] == []
    assert d["removed"] == ["audit.verbatim_text"]
    assert d["modified"] == []
    assert d["unchanged"] == 0
    assert d["prev_overall"] == prev["overall_fingerprint"]
    assert d["cur_overall"] is None


def test_diff_against_empty_current_dict():
    prev = fp.fingerprint_filing(_raw_filing(statements=[]))
    d = fp.diff_fingerprints(prev, {"items": []})
    assert d["identical"] is False
    assert d["removed"] == ["audit.verbatim_text"]
    assert d["cur_overall"] is None


def test_diff_reports_added_removed_modified_and_unchanged_together():
    prev = fp.fingerprint_filing(
        _raw_filing(
            audit="audit v1",
            statements=[
                {"type": "balance_sheet", "verbatim_text": "BS text"},
                {"type": "income_statement", "verbatim_text": "IS text"},
            ],
        )
    )
    cur = fp.fingerprint_filing(
        _raw_filing(
            audit="audit v2",
            statements=[
                {"type": "balance_sheet", "verbatim_text": "BS text"},
                {"type": "cash_flow", "verbatim_text": "CF text"},
            ],
        )
    )
    d = fp.diff_fingerprints(prev, cur)
    assert d["identical"] is False
    assert d["added"] == ["statements[1].cash_flow.verbatim_text"]
    assert d["removed"] == ["statements[1].income_statement.verbatim_text"]
    assert d["modified"] == ["audit.verbatim_text"]
    assert d["unchanged"] == 1
    assert d["prev_overall"] == prev["overall_fingerprint"]
    assert d["cur_overall"] == cur["overall_fingerprint"]
    assert d["prev_overall"] != d["cur_overall"]


def test_load_filing_returns_baked_in_fingerprint(tmp_path):
    baked = {
        "filing_id": "QNBK/2024",
        "overall_fingerprint": "0123456789abcdef",
        "items": [{"key": "audit.verbatim_text", "fingerprint": "fedcba9876543210"}],
    }
    path = tmp_path / "QNBK_2024.json"
    path.write_text(
        json.dumps({"fingerprint": baked, "metadata": {"symbol": "QNBK"}}), encoding="utf-8"
    )
    assert fp._load_filing(str(path)) == baked


def test_load_filing_builds_fingerprint_from_raw_filing(tmp_path):
    path = tmp_path / "QNBK_2024_FY_filing.json"
    raw = _raw_filing(symbol="QNBK", year=2024)
    path.write_text(json.dumps(raw), encoding="utf-8")
    loaded = fp._load_filing(str(path))
    assert loaded == fp.fingerprint_filing(raw, short_label="QNBK_2024_FY_filing")
    assert loaded["filing_id"] == "QNBK_2024_FY_filing"
    assert len(loaded["items"]) == 2


def test_load_filing_rebuilds_when_fingerprint_key_is_not_a_dict(tmp_path):
    path = tmp_path / "CBQK_2023.json"
    raw = {"fingerprint": "not-a-dict", **_raw_filing(symbol="CBQK", year=2023)}
    path.write_text(json.dumps(raw), encoding="utf-8")
    loaded = fp._load_filing(str(path))
    assert loaded["filing_id"] == "CBQK_2023"
    assert loaded["overall_fingerprint"] == fp.fingerprint_filing(raw)["overall_fingerprint"]


def test_main_print_emits_fingerprint_map(tmp_path, capsys):
    path = tmp_path / "QNBK_2024.json"
    path.write_text(json.dumps(_raw_filing()), encoding="utf-8")
    rc = fp.main(["print", str(path)])
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.err == ""
    assert captured.out.endswith("\n")
    payload = json.loads(captured.out)
    assert payload["filing_id"] == "QNBK_2024"
    expected = fp.fingerprint_filing(_raw_filing(), short_label="QNBK_2024")
    assert payload["overall_fingerprint"] == expected["overall_fingerprint"]
    assert [item["key"] for item in payload["items"]] == [
        "audit.verbatim_text",
        "statements[0].balance_sheet.verbatim_text",
    ]
    assert captured.out.startswith('{\n  "filing_id": "QNBK_2024"')


def test_main_diff_console_reports_identical(tmp_path, capsys):
    path = tmp_path / "QNBK_2024.json"
    path.write_text(json.dumps(_raw_filing()), encoding="utf-8")
    rc = fp.main(["diff", str(path), str(path)])
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "identical: True",
        "added:     0",
        "removed:   0",
        "modified:  0",
        "unchanged: 2",
    ]


def test_main_diff_console_lists_added_removed_and_modified(tmp_path, capsys):
    prev_path = tmp_path / "prev.json"
    cur_path = tmp_path / "cur.json"
    prev_path.write_text(
        json.dumps(
            _raw_filing(
                audit="audit v1",
                statements=[
                    {"type": "balance_sheet", "verbatim_text": "BS text"},
                    {"type": "income_statement", "verbatim_text": "IS text"},
                ],
            )
        ),
        encoding="utf-8",
    )
    cur_path.write_text(
        json.dumps(
            _raw_filing(
                audit="audit v2",
                statements=[
                    {"type": "balance_sheet", "verbatim_text": "BS text"},
                    {"type": "cash_flow", "verbatim_text": "CF text"},
                ],
            )
        ),
        encoding="utf-8",
    )
    rc = fp.main(["diff", str(prev_path), str(cur_path)])
    captured = capsys.readouterr()
    assert rc == 0
    lines = captured.out.splitlines()
    assert lines[:5] == [
        "identical: False",
        "added:     1",
        "removed:   1",
        "modified:  1",
        "unchanged: 1",
    ]
    assert lines[5:] == [
        f"  {'+ ADDED'.rjust(10)}  statements[1].cash_flow.verbatim_text",
        f"  {'- REMOVED'.rjust(10)}  statements[1].income_statement.verbatim_text",
        f"  {'~ MODIFIED'.rjust(10)}  audit.verbatim_text",
    ]


def test_main_diff_json_emits_parseable_result(tmp_path, capsys):
    prev_path = tmp_path / "prev.json"
    cur_path = tmp_path / "cur.json"
    prev_path.write_text(json.dumps(_raw_filing(audit="audit v1")), encoding="utf-8")
    cur_path.write_text(json.dumps(_raw_filing(audit="audit v2")), encoding="utf-8")
    rc = fp.main(["diff", str(prev_path), str(cur_path), "--json"])
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out.endswith("\n")
    payload = json.loads(captured.out)
    assert payload["identical"] is False
    assert payload["modified"] == ["audit.verbatim_text"]
    assert payload["added"] == []
    assert payload["removed"] == []
    assert payload["unchanged"] == 1
    assert payload["prev_overall"] == fp._load_filing(str(prev_path))["overall_fingerprint"]
    assert payload["cur_overall"] == fp._load_filing(str(cur_path))["overall_fingerprint"]


def test_main_requires_a_subcommand(capsys):
    with pytest.raises(SystemExit) as exc:
        fp.main([])
    assert exc.value.code == 2
    assert "usage:" in capsys.readouterr().err


def test_module_entry_point_runs_print(tmp_path, monkeypatch, capsys):
    path = tmp_path / "QNBK_2024.json"
    path.write_text(json.dumps(_raw_filing()), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["qscreen_fingerprint.py", "print", str(path)])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(fp.__file__, run_name="__main__")
    assert exc.value.code == 0
    assert json.loads(capsys.readouterr().out)["filing_id"] == "QNBK_2024"
