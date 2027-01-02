"""Tests for the qscreen-demo and qscreen-extract command-line entry points.

Everything is exercised offline: the eval harness is stubbed via
``qscreen_demo._run_eval`` (and ``subprocess.run`` when testing ``_run_eval``
itself), and ``qscreen_extract``'s call to ``subprocess.call`` is stubbed, so no
subprocess is ever spawned and no real PDF is ever parsed.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

import qscreen_demo as demo
import qscreen_extract as extract

# ── qscreen_demo._strip_log_lines ────────────────────────────────────────────


def test_strip_log_lines_removes_every_timestamped_level():
    text = "\n".join(
        [
            "2026-01-02 03:12:00 INFO loading cases",
            "2026-01-02 03:12:01 WARNING slow chunk",
            "2026-01-02 03:12:02 ERROR boom",
            "2026-01-02 03:12:03 DEBUG detail",
            "2026-01-02 03:12:04 CRITICAL fatal",
        ]
    )
    assert demo._strip_log_lines(text) == ""


def test_strip_log_lines_keeps_json_and_non_log_lines():
    text = "\n".join(
        [
            "2026-01-02 03:12:00 INFO start",
            "{",
            '  "cases": [],',
            "2026-01-02 03:12:01 not-a-level",
            "INFO without timestamp",
            "  2026-01-02 03:12:02 INFO indented",
            "}",
            "2026-01-02 03:12:03 WARNING done",
        ]
    )
    expected = "\n".join(
        [
            "{",
            '  "cases": [],',
            "2026-01-02 03:12:01 not-a-level",
            "INFO without timestamp",
            "  2026-01-02 03:12:02 INFO indented",
            "}",
        ]
    )
    assert demo._strip_log_lines(text) == expected
    assert demo._strip_log_lines("") == ""


# ── qscreen_demo._run_eval ───────────────────────────────────────────────────


def test_run_eval_invokes_harness_and_parses_json(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(
            returncode=0,
            stdout=(
                "2026-01-02 03:12:00 INFO running\n"
                '{"cases": [{"case": "qnbk_2023_fy"}]}\n'
                "2026-01-02 03:12:01 WARNING done\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(demo.subprocess, "run", fake_run)
    rc, payload, err = demo._run_eval("qnbk_2023_fy")

    assert rc == 0
    assert payload == {"cases": [{"case": "qnbk_2023_fy"}]}
    assert err == ""
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == [
        sys.executable,
        str(demo.REPO_ROOT / "qscreen_eval.py"),
        "--case",
        "qnbk_2023_fy",
        "--json",
    ]
    assert kwargs == {"cwd": str(demo.REPO_ROOT), "capture_output": True, "text": True}


def test_run_eval_unparseable_output_with_zero_rc_reports_exit_2(monkeypatch):
    def fake_run(cmd, **kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout="2026-01-02 03:12:00 INFO running\nnot json at all",
            stderr="",
        )

    monkeypatch.setattr(demo.subprocess, "run", fake_run)
    rc, payload, err = demo._run_eval("qnbk_2023_fy")
    assert rc == 2
    assert payload is None
    assert err.startswith("could not parse eval JSON:")
    assert err.endswith("\nnot json at all")


def test_run_eval_unparseable_output_keeps_nonzero_rc_and_truncates_raw(monkeypatch):
    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="x" * 600, stderr="")

    monkeypatch.setattr(demo.subprocess, "run", fake_run)
    rc, payload, err = demo._run_eval("any_case")
    assert rc == 1
    assert payload is None
    assert err.split("\n", 1)[1] == "x" * 500


# ── qscreen_demo.main ────────────────────────────────────────────────────────


def _eval_payload(case_row):
    return {"cases": [case_row]}


def _stub_eval(monkeypatch, result):
    calls = []

    def fake(case):
        calls.append(case)
        return result

    monkeypatch.setattr(demo, "_run_eval", fake)
    return calls


def test_demo_main_json_prints_case_row_only(monkeypatch, capsys):
    row = {
        "case": "akhi_2022_fy",
        "ticker": "AKHI",
        "note": "café",
        "checks": [{"name": "c1", "passed": True}],
    }
    calls = _stub_eval(monkeypatch, (0, _eval_payload(row), ""))
    rc = demo.main(["--case", "akhi_2022_fy", "--json"])

    assert rc == 0
    assert calls == ["akhi_2022_fy"]
    captured = capsys.readouterr()
    assert captured.out == json.dumps(row, indent=2, ensure_ascii=False) + "\n"
    assert "café" in captured.out
    assert "\\u00e9" not in captured.out
    assert captured.err == ""


def test_demo_main_json_engine_crash_prints_json_error(monkeypatch, capsys):
    _stub_eval(monkeypatch, (2, None, "eval failed hard"))
    rc = demo.main(["--json", "--case", "missing"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == json.dumps({"ok": False, "error": "eval failed hard"}) + "\n"


def test_demo_main_json_case_error_prints_json_error(monkeypatch, capsys):
    row = {"case": "qnbk_2023_fy", "error": "PDF parse failed"}
    _stub_eval(monkeypatch, (0, _eval_payload(row), ""))
    rc = demo.main(["--json"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == json.dumps({"ok": False, "error": "PDF parse failed"}) + "\n"


def test_demo_main_case_missing_from_eval_output(monkeypatch, capsys):
    _stub_eval(monkeypatch, (0, {"cases": [{"case": "other_case", "score": 1}]}, ""))
    rc = demo.main(["--case", "gone", "--json"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "gone" in captured.err
    assert "not in eval output" in captured.err


def test_demo_main_empty_cases_payload_is_missing_case(monkeypatch, capsys):
    _stub_eval(monkeypatch, (0, {}, ""))
    rc = demo.main(["--case", "qnbk_2023_fy", "--json"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "qnbk_2023_fy" in captured.err
    assert "not in eval output" in captured.err


def test_demo_main_console_engine_crash_truncates_error(monkeypatch, capsys):
    raw_err = "   " + ("E" * 600) + "   "
    _stub_eval(monkeypatch, (1, None, raw_err))
    rc = demo.main(["--case", "qnbk_2023_fy"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out.startswith(demo.BANNER)
    assert captured.err == "✗ engine errored on case 'qnbk_2023_fy'\n  " + "E" * 500 + "\n"


def test_demo_main_console_case_error(monkeypatch, capsys):
    row = {"case": "qnbk_2023_fy", "error": "boom"}
    _stub_eval(monkeypatch, (0, _eval_payload(row), ""))
    rc = demo.main([])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out.startswith(demo.BANNER)
    assert captured.err == "✗ engine error: boom\n"


def _console_row():
    checks = [{"name": f"p{i}", "passed": True} for i in range(1, 8)]
    checks += [
        {"name": "f1", "passed": False, "detail": "missing cash-flow statement"},
        {"name": "f2", "passed": False},
        {"name": "f3", "passed": False, "detail": "bad total"},
        {"name": "f4", "passed": False, "detail": "bad equity"},
        {"name": "f5", "passed": False, "detail": "bad assets"},
        {"name": "f6", "passed": False, "detail": "bad liabilities"},
    ]
    return {
        "case": "qnbk_2023_fy",
        "ticker": "QNBK",
        "fiscal_year": 2023,
        "fiscal_period": "FY",
        "score": 19,
        "total": 26,
        "duration_ms": 1234.4,
        "checks": checks,
    }


def _expected_console_output(row, quiet=False):
    lines = [
        demo.BANNER,
        "→ Running engine on golden case: 'qnbk_2023_fy'",
        "  (no PDF, no API key, no setup — same code path as a real filing)",
        "",
        "✓ engine completed in 1234ms",
        "✓ QNBK 2023 FY  ·  19/26 checks passed (73.1%)",
        "",
    ]
    if not quiet:
        passed = [c for c in row["checks"] if c.get("passed")]
        failed = [c for c in row["checks"] if not c.get("passed")]
        lines.append(f"  passed checks ({len(passed)}):")
        for c in passed[:5]:
            lines.append(f"    ✓ {c.get('name')}")
        lines.append(f"    … and {len(passed) - 5} more")
        lines.append(f"  failed checks ({len(failed)}):")
        for c in failed[:5]:
            lines.append(f"    ✗ {c.get('name')}  ({c.get('detail', '')})")
        lines.append(f"    … and {len(failed) - 5} more")
    lines += [
        "",
        "Now try it with your own PDF:",
        "",
        "    qscreen-ingest report.pdf --symbol QIBK --sector islamic_bank --year 2024 --period FY --dry-run",
        "",
        "Or run the full bench:",
        "",
        "    python qscreen_eval.py --json > bench.json",
        "",
        "Repo:  https://github.com/Mine-FNL/qstocks-filing-tool",
        "Demo:  https://mine-fnl.github.io/qstocks-filing-tool/demo.html",
        "Docs:  https://mine-fnl.github.io/qstocks-filing-tool/",
        "",
        "Star ⭐ if the architecture resonates.",
    ]
    return "\n".join(lines) + "\n"


def test_demo_main_console_summary_with_truncated_checks(monkeypatch, capsys):
    row = _console_row()
    calls = _stub_eval(monkeypatch, (0, _eval_payload(row), ""))
    rc = demo.main([])
    assert rc == 0
    assert calls == [demo.DEFAULT_CASE]
    captured = capsys.readouterr()
    assert captured.out == _expected_console_output(row)
    assert "    ✓ p5\n" in captured.out
    assert "    ✓ p6" not in captured.out
    assert "    … and 2 more\n" in captured.out
    assert "    ✗ f2  ()\n" in captured.out
    assert "    ✗ f6" not in captured.out
    assert "    … and 1 more\n" in captured.out
    assert captured.err == ""


def test_demo_main_quiet_suppresses_check_detail(monkeypatch, capsys):
    row = _console_row()
    _stub_eval(monkeypatch, (0, _eval_payload(row), ""))
    rc = demo.main(["--quiet"])
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.out == _expected_console_output(row, quiet=True)
    assert "passed checks" not in captured.out
    assert "failed checks" not in captured.out
    assert captured.err == ""


def test_demo_main_summary_handles_missing_metrics(monkeypatch, capsys):
    row = {"case": demo.DEFAULT_CASE}
    _stub_eval(monkeypatch, (0, _eval_payload(row), ""))
    rc = demo.main(["--quiet"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "✓ engine completed in 0ms\n" in out
    assert "✓ ? ? ?  ·  0/0 checks passed (0.0%)\n" in out


@pytest.mark.parametrize("argv", [["--bogus"], ["--case"]])
def test_demo_main_invalid_arguments_exit_2(argv, capsys):
    with pytest.raises(SystemExit) as ex:
        demo.main(argv)
    assert ex.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "usage: qscreen-demo" in captured.err
    assert "error:" in captured.err


# ── qscreen_extract.main ─────────────────────────────────────────────────────

EXTRACT_BANNER = "qscreen-extract  ·  shorthand for: qscreen-ingest <pdf> --symbol X --year Y\n\n"


@pytest.fixture
def fake_ingest(monkeypatch):
    calls = []

    def fake_call(cmd, cwd=None):
        calls.append({"cmd": cmd, "cwd": cwd})
        return 0

    monkeypatch.setattr("subprocess.call", fake_call)
    return calls


@pytest.fixture
def pdf_file(tmp_path):
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    return pdf


def _expected_cmd(pdf, symbol, year, period="FY", extra=None):
    cmd = [
        sys.executable,
        str(extract.REPO_ROOT / "qscreen_ingest.py"),
        str(pdf),
        "--symbol",
        symbol,
        "--year",
        str(year),
        "--period",
        period,
        "--quiet",
    ]
    if extra:
        cmd += extra
    return cmd


def _run_interactive(monkeypatch, answers):
    prompts = []
    it = iter(answers)

    def fake_input(prompt):
        prompts.append(prompt)
        return next(it)

    monkeypatch.setattr("builtins.input", fake_input)
    return prompts


def test_extract_builds_ingest_command_and_returns_engine_rc(fake_ingest, pdf_file, capsys):
    rc = extract.main([str(pdf_file), "QIBK", "2024"])
    assert rc == 0
    assert len(fake_ingest) == 1
    assert fake_ingest[0]["cmd"] == _expected_cmd(pdf_file, "QIBK", 2024, extra=["--dry-run"])
    assert fake_ingest[0]["cwd"] == str(extract.REPO_ROOT)
    captured = capsys.readouterr()
    assert captured.out == EXTRACT_BANNER
    assert captured.err == ""


def test_extract_returns_nonzero_engine_exit_code(monkeypatch, pdf_file, capsys):
    monkeypatch.setattr("subprocess.call", lambda cmd, cwd=None: 3)
    rc = extract.main(["--no-banner", str(pdf_file), "QIBK", "2024"])
    assert rc == 3
    assert capsys.readouterr().out == ""


def test_extract_defaults_to_dry_run_and_no_banner_suppresses_banner(fake_ingest, pdf_file, capsys):
    rc = extract.main(["--no-banner", str(pdf_file), "QIBK", "2024"])
    assert rc == 0
    assert fake_ingest[0]["cmd"] == _expected_cmd(pdf_file, "QIBK", 2024, extra=["--dry-run"])
    assert capsys.readouterr().out == ""


def test_extract_dry_run_flag_is_a_noop_alias(fake_ingest, pdf_file, capsys):
    rc = extract.main(["--no-banner", str(pdf_file), "QIBK", "2024", "--dry-run"])
    assert rc == 0
    assert fake_ingest[0]["cmd"] == _expected_cmd(pdf_file, "QIBK", 2024, extra=["--dry-run"])
    assert capsys.readouterr().out == ""


def test_extract_passes_optional_flags_and_upload_omits_dry_run(fake_ingest, pdf_file, capsys):
    rc = extract.main(
        [
            "--no-banner",
            str(pdf_file),
            "QIBK",
            "2024",
            "--period",
            "H1",
            "--sector",
            "islamic_bank",
            "--provider",
            "openrouter",
            "--basic",
            "--no-llm",
            "--upload",
        ]
    )
    assert rc == 0
    assert fake_ingest[0]["cmd"] == _expected_cmd(
        pdf_file,
        "QIBK",
        2024,
        period="H1",
        extra=["--sector", "islamic_bank", "--provider", "openrouter", "--basic", "--no-llm"],
    )
    assert capsys.readouterr().out == ""


def test_extract_interactive_prompts_for_missing_arguments(
    monkeypatch, fake_ingest, pdf_file, capsys
):
    prompts = _run_interactive(monkeypatch, ["  " + str(pdf_file) + "  ", " qibk ", " 2023 "])
    rc = extract.main([])
    assert rc == 0
    assert prompts == [
        "Path to PDF: ",
        "Ticker symbol (e.g. QIBK): ",
        "Fiscal year (e.g. 2024): ",
    ]
    assert fake_ingest[0]["cmd"] == _expected_cmd(pdf_file, "QIBK", 2023, extra=["--dry-run"])
    assert capsys.readouterr().out == EXTRACT_BANNER


def test_extract_interactive_empty_pdf_rejected(monkeypatch, fake_ingest, capsys):
    prompts = _run_interactive(monkeypatch, ["   "])
    rc = extract.main(["--no-banner"])
    assert rc == 2
    assert len(prompts) == 1
    assert fake_ingest == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "✗ no PDF specified\n"


def test_extract_interactive_empty_symbol_rejected(monkeypatch, fake_ingest, pdf_file, capsys):
    prompts = _run_interactive(monkeypatch, [str(pdf_file), "   "])
    rc = extract.main(["--no-banner"])
    assert rc == 2
    assert len(prompts) == 2
    assert fake_ingest == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "✗ no symbol specified\n"


def test_extract_interactive_non_integer_year_rejected(monkeypatch, fake_ingest, pdf_file, capsys):
    prompts = _run_interactive(monkeypatch, [str(pdf_file), "QIBK", "twenty"])
    rc = extract.main(["--no-banner"])
    assert rc == 2
    assert len(prompts) == 3
    assert fake_ingest == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "✗ year must be an integer, got 'twenty'\n"


def test_extract_missing_pdf_file_exits_2(fake_ingest, tmp_path, capsys):
    missing = tmp_path / "nope.pdf"
    rc = extract.main(["--no-banner", str(missing), "QIBK", "2024"])
    assert rc == 2
    assert fake_ingest == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"✗ PDF not found: {missing}\n"


@pytest.mark.parametrize(
    "argv",
    [
        ["report.pdf", "QIBK", "2024", "--period", "FY2024"],
        ["report.pdf", "QIBK", "2024", "--sector", "bank"],
        ["report.pdf", "QIBK", "not-a-year"],
    ],
)
def test_extract_invalid_arguments_exit_2(argv, capsys):
    with pytest.raises(SystemExit) as ex:
        extract.main(argv)
    assert ex.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "usage: qscreen-extract" in captured.err
    assert "error:" in captured.err
