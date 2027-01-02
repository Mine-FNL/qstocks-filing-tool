"""Edge-case coverage for qscreen_ingest: CLI, batch runner, guards, helpers.

Offline only: no real PDF extraction, no network, no LLM calls. Every
filesystem write goes through pytest's tmp_path (via chdir or explicit paths).
"""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import qscreen_ingest as e

_ENV_KEYS = (
    "MINIMAX_API_KEY",
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "MOONSHOT_API_KEY",
    "KIMI_API_KEY",
    "OLLAMA_API_KEY",
    "LMSTUDIO_API_KEY",
    "LLAMACPP_API_KEY",
    "JAN_API_KEY",
    "GPT4ALL_API_KEY",
    "QSCREEN_PROVIDER",
    "LLM_PROVIDER",
    "QSCREEN_MODEL",
    "LLM_API_KEY",
    "QSCREEN_BASE_URL",
    "LLM_BASE_URL",
    "QSCREEN_GUIDED",
    "QSCREEN_JURISDICTION",
    "QSCREEN_CURRENCY",
    "QSCREEN_FRAMEWORK",
    "QSCREEN_JOBS",
    "QSCREEN_STATE_DB",
    "QSCREEN_API_URL",
    "QSCREEN_UPLOAD_RETRIES",
    "QSCREEN_UPLOAD_BACKOFF",
    "QSCREEN_UPLOAD_TIMEOUT",
    "INGEST_TOKEN",
)


@pytest.fixture
def clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


# ── helpers ──────────────────────────────────────────────────────────────────


def _good_filing():
    f = e.empty_filing()
    f["metadata"].update(
        {
            "symbol": "QNBK",
            "sector": "conventional_bank",
            "fiscal_year": 2023,
            "fiscal_period": "FY",
            "unit_scale": 1000,
        }
    )
    f["audit"].update({"opinion_type": "unqualified", "verbatim_text": "In our opinion ..."})
    f["statements"].append(
        {
            "type": "income_statement",
            "title": "Income Statement",
            "period_label": "2023",
            "verbatim_text": "Net interest income 50",
            "line_items": [
                {
                    "account_code": "IS_NET_INTEREST",
                    "label_verbatim": "Net interest income",
                    "value": 50,
                    "comparatives": [{"period_label": "2022", "value": 45}],
                    "note_ref": None,
                    "depth": 0,
                    "is_subtotal": False,
                }
            ],
        }
    )
    f["notes"].append(
        {
            "number": "27",
            "title": "Contingencies",
            "category": "contingent_liabilities",
            "structured": {},
            "verbatim_text": "Note text",
        }
    )
    return f


def _filing_args(**over):
    base = {
        "pdf": "f.pdf",
        "symbol": "QNBK",
        "sector": "conventional_bank",
        "year": 2023,
        "period": "FY",
        "currency": None,
        "framework": None,
        "jurisdiction": None,
        "auto_detect": True,
        "provider": None,
        "base_url": None,
        "model": None,
        "llm_key": None,
        "no_llm": True,
        "guided": True,
        "no_guided": False,
        "basic": False,
        "pro": False,
        "mode": None,
        "guided_notes": False,
        "ocr": "auto",
        "quiet": False,
        "dry_run": True,
        "token": None,
        "export": None,
        "analyze": False,
        "with_analysis": False,
        "report": False,
        "price": None,
        "shares": None,
        "manifest": None,
        "resume": False,
        "jobs": 1,
        "state_db": None,
        "max_tokens": 16,
        "timeout": 5,
        "retries": 1,
        "pages_per_chunk": 12,
        "overlap": 1,
        "no_chunk": False,
        "no_json_mode": False,
        "debug": False,
        "api_url": "http://localhost:3004",
        "upload_retries": 0,
        "upload_backoff": 0.0,
        "upload_timeout": 5,
    }
    base.update(over)
    return SimpleNamespace(**base)


def _out_args(**over):
    base = {
        "symbol": "QNBK",
        "year": 2023,
        "period": "FY",
        "export": None,
        "analyze": False,
        "with_analysis": False,
        "report": False,
        "price": None,
        "shares": None,
        "_profile": None,
    }
    base.update(over)
    return SimpleNamespace(**base)


def _stub_pipeline(monkeypatch, filing=None, pages=None):
    filing = filing if filing is not None else _good_filing()
    pages = pages if pages is not None else [{"num": 1, "text": "Statement of Financial Position"}]

    def fake_pdf_to_pages(path, ocr_mode="auto"):
        return pages, "a" * 64

    def fake_extract(pages_arg, args):
        return filing

    monkeypatch.setattr(e, "pdf_to_pages", fake_pdf_to_pages)
    monkeypatch.setattr(e, "extract_filing", fake_extract)
    return filing


def _sink_recorder():
    events = []

    def sink(name, **labels):
        events.append((name, labels))

    return sink, events


def _write_manifest(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text(
        "pdf,symbol,sector,year,period\n"
        "a.pdf,QNBK,conventional_bank,2023,FY\n"
        "b.pdf,QIBK,islamic_bank,2023,FY\n",
        encoding="utf-8",
    )
    return p


# ── .env loader ──────────────────────────────────────────────────────────────


def test_load_dotenv_sets_only_missing_env_vars(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".env").write_text(
        "QSCREEN_EDGE_PROBE=from-env\n  export QSCREEN_EDGE_PROBE2 = two\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(e, "__file__", str(proj / "qscreen_ingest.py"))
    monkeypatch.setenv("QSCREEN_EDGE_PROBE", "real")
    monkeypatch.delenv("QSCREEN_EDGE_PROBE2", raising=False)
    try:
        e._load_dotenv()
        assert os.environ["QSCREEN_EDGE_PROBE"] == "real"
        assert os.environ["QSCREEN_EDGE_PROBE2"] == "two"
    finally:
        os.environ.pop("QSCREEN_EDGE_PROBE2", None)


def test_set_dotenv_value_defaults_next_to_script(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setattr(e, "__file__", str(proj / "qscreen_ingest.py"))
    monkeypatch.delenv("QSCREEN_EDGE_DEFAULT", raising=False)
    try:
        path = e.set_dotenv_value("QSCREEN_EDGE_DEFAULT", "val")
        assert path == proj / ".env"
        parsed = e._parse_dotenv(path.read_text(encoding="utf-8"))
        assert parsed == {"QSCREEN_EDGE_DEFAULT": "val"}
        assert os.environ["QSCREEN_EDGE_DEFAULT"] == "val"
    finally:
        os.environ.pop("QSCREEN_EDGE_DEFAULT", None)


# ── contract validator ───────────────────────────────────────────────────────


def test_validate_rejects_non_object_input_and_sections():
    assert e.validate_filing("nope") == ["top-level value is not an object"]
    probs = e.validate_filing(
        {
            "metadata": None,
            "audit": "not-a-dict",
            "statements": [{"type": "bogus", "verbatim_text": "", "line_items": []}],
            "segments": "not-a-list",
            "notes": "not-a-list",
        }
    )
    assert "metadata: missing or not an object" in probs
    assert "audit: missing or not an object" in probs
    assert any("statements[0].type: invalid 'bogus'" in p for p in probs)
    assert "statements[0].verbatim_text: empty (lossy)" in probs
    assert "segments: must be a list" in probs
    assert "notes: missing or not a list" in probs
    assert "statements: missing or not a list" in e.validate_filing(
        {"metadata": {}, "audit": {}, "statements": "nope", "notes": []}
    )


def test_validate_reports_metadata_audit_segment_and_note_defects():
    f = _good_filing()
    f["metadata"].update({"fiscal_period": "H9", "unit_scale": 100})
    f["audit"]["key_audit_matters"] = [
        {"title": "", "text": "t"},
        {"title": "T", "text": ""},
    ]
    f["segments"] = ["junk", {"dimension": "planet", "name": "X", "metrics": "bad"}]
    f["notes"] = [{"category": "weird", "verbatim_text": ""}]
    probs = e.validate_filing(f)
    assert any("metadata.fiscal_period" in p for p in probs)
    assert any("metadata.unit_scale" in p for p in probs)
    assert any("key_audit_matters[0]" in p for p in probs)
    assert any("key_audit_matters[1]" in p for p in probs)
    assert "segments[0]: not an object" in probs
    assert any("segments[1].dimension" in p for p in probs)
    assert any("segments[1].metrics" in p for p in probs)
    assert any("notes[0].category" in p for p in probs)
    assert any("notes[0].verbatim_text" in p for p in probs)


# ── profile / provider resolution ────────────────────────────────────────────


def test_resolve_profile_real_lookup_and_failure(monkeypatch):
    prof = e._resolve_profile("QNBK", 2023, "qatar")
    assert prof and prof["ticker"] == "QNBK"
    assert e._resolve_profile(None, 2023, "qatar") is None

    def boom(*args, **kwargs):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(e.profiles, "profile_for_year", boom)
    assert e._resolve_profile("QNBK", 2023, "qatar") is None


def test_resolve_provider_error_paths(clean_env):
    with pytest.raises(SystemExit) as exc:
        e.resolve_provider(SimpleNamespace(provider=None, base_url=None, model=None, llm_key=None))
    assert "No LLM provider selected" in str(exc.value)

    with pytest.raises(SystemExit) as exc:
        e.resolve_provider(
            SimpleNamespace(provider="mystery", base_url=None, model=None, llm_key=None)
        )
    assert "Unknown provider 'mystery'" in str(exc.value)

    with pytest.raises(SystemExit) as exc:
        e.resolve_provider(
            SimpleNamespace(
                provider="custom",
                base_url="http://localhost:9999/v1",
                model=None,
                llm_key=None,
            )
        )
    assert "No model for provider 'custom'" in str(exc.value)


# ── OCR helpers ──────────────────────────────────────────────────────────────


def test_get_rapidocr_unavailable_when_import_fails(monkeypatch):
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", None)
    monkeypatch.setattr(e, "_RAPIDOCR_ENGINE", None)
    with pytest.raises(e.OcrUnavailable):
        e._get_rapidocr()


def test_ocr_flat_text_groups_rows_by_top():
    words = [
        {"text": "Total", "x0": 10.0, "x1": 40.0, "top": 100.0},
        {"text": "assets", "x0": 45.0, "x1": 80.0, "top": 101.0},
        {"text": "1,000", "x0": 300.0, "x1": 340.0, "top": 100.5},
        {"text": "Prior", "x0": 10.0, "x1": 40.0, "top": 130.0},
    ]
    assert e._ocr_flat_text(words) == "Total assets 1,000\nPrior"


def test_ocr_pages_raises_when_no_engine_available(monkeypatch):
    def no_rapid():
        raise e.OcrUnavailable("no rapidocr")

    monkeypatch.setattr(e, "_get_rapidocr", no_rapid)
    monkeypatch.setitem(sys.modules, "pytesseract", None)
    with pytest.raises(e.OcrUnavailable):
        e._ocr_pages("scan.pdf", [1])


def test_ocr_pages_collects_only_non_empty_words(monkeypatch):
    monkeypatch.setattr(e, "_get_rapidocr", lambda: object())
    monkeypatch.setattr(
        e,
        "_render_page_bitmaps",
        lambda path, nums, dpi: {
            1: ("img1", 2.0),
            2: ("img2", 2.0),
            3: ("img3", 2.0),
        },
    )

    def fake_words(img, scale):
        if img == "img1":
            return [{"text": "A", "x0": 0.0, "x1": 1.0, "top": 0.0}]
        if img == "img2":
            raise RuntimeError("ocr boom")
        return []

    monkeypatch.setattr(e, "_ocr_image_words", fake_words)
    out = e._ocr_pages("scan.pdf", [1, 2, 3])
    assert out == {1: [{"text": "A", "x0": 0.0, "x1": 1.0, "top": 0.0}]}


# ── table helpers ────────────────────────────────────────────────────────────


def test_render_tables_handles_extract_errors_and_tiny_tables():
    class BoomPage:
        def extract_tables(self):
            raise RuntimeError("broken page")

        def extract_words(self, **kwargs):
            raise RuntimeError("no words either")

    assert e._render_tables(BoomPage()) == ""

    class MixedPage:
        def extract_tables(self):
            return [[["only one row"]], [["A", None], ["B", "1\n2"]]]

        def extract_words(self, **kwargs):
            return []

    assert e._render_tables(MixedPage()) == "-- table 2 --\nA | \nB | 1 2"


def test_words_to_table_rows_empty_and_blank_words():
    assert e._words_to_table_rows([]) == ""
    assert e._words_to_table_rows([{"text": "   ", "x0": 0, "x1": 1, "top": 0}]) == ""
    cells, n_nums = e._split_label_and_numbers([{"text": "  "}, {"text": "Total"}, {"text": "10"}])
    assert cells == ["Total", "10"]
    assert n_nums == 1


# ── JSON parsing and LLM retries ─────────────────────────────────────────────


def test_parse_llm_json_handles_escapes_and_unclosed_object():
    raw = 'note: {"a": "x\\"y", "b": {"c": 1}} trailing'
    assert e.parse_llm_json(raw) == {"a": 'x"y', "b": {"c": 1}}
    with pytest.raises(ValueError, match="no JSON object found"):
        e.parse_llm_json('prefix {"a": 1')


def test_call_llm_network_errors_exhaust_retries(monkeypatch):
    import requests

    def boom(*args, **kwargs):
        raise requests.ConnectionError("network down")

    monkeypatch.setattr(requests, "post", boom)
    monkeypatch.setattr(e.time, "sleep", lambda seconds: None)
    args = SimpleNamespace(
        provider="minimax",
        base_url=None,
        model=None,
        llm_key="sk-test",
        max_tokens=16,
        timeout=5,
        retries=2,
        no_json_mode=False,
    )
    with pytest.raises(SystemExit) as exc:
        e.call_llm([{"role": "user", "content": "hi"}], args)
    assert "minimax call failed after 2 attempts" in str(exc.value)


def test_merge_system_into_user_keeps_following_turns():
    msgs = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U1"},
        {"role": "assistant", "content": "A"},
        {"role": "user", "content": "U2"},
    ]
    out = e._merge_system_into_user(msgs)
    assert out[0] == {"role": "user", "content": "S\n\nU1"}
    assert out[1] == {"role": "assistant", "content": "A"}
    assert out[2] == {"role": "user", "content": "U2"}
    assert msgs[1]["content"] == "U1"


# ── normalization / merge helpers ────────────────────────────────────────────


def test_normalize_dimension_and_sector_edge_cases():
    assert e._normalize_dimension("geography") == "geography"
    assert e._normalize_dimension("Legal Entity") == "legal_entity"
    assert e._normalize_sector("Islamic finance") == "islamic_bank"


def test_normalize_skips_junk_and_records_unmapped_codes():
    drifted = {
        "metadata": {"sector": "Islamic finance"},
        "audit": {"key_audit_matters": [{"matter": "M", "verbatim_text": "VT"}, "junk"]},
        "statements": [
            "not-a-dict",
            {
                "type": "balance_sheet",
                "line_items": [
                    "junk",
                    {"value": 1},
                    {"label_verbatim": "Cash", "account_code": "BAD_CODE", "value": 2},
                ],
            },
        ],
        "segments": [
            "junk",
            {"name": "", "dimension": "geography"},
            {"name": "Retail", "dimension": "Business"},
        ],
        "notes": "not-a-list",
        "extraction_quality": "not-a-dict",
    }
    n = e.normalize_filing(drifted)
    assert n["metadata"]["sector"] == "islamic_bank"
    assert n["audit"]["key_audit_matters"] == [{"title": "M", "text": "VT"}]
    assert len(n["statements"]) == 1
    assert [li["label_verbatim"] for li in n["statements"][0]["line_items"]] == ["Cash"]
    assert any("BAD_CODE" in u for u in n["extraction_quality"]["unmapped_labels"])
    assert n["notes"] == []
    assert n["segments"] == [{"name": "Retail", "dimension": "business_line"}]


def test_normalize_defaults_missing_sections_and_passes_through_non_dicts():
    assert e.normalize_filing(["not", "a", "dict"]) == ["not", "a", "dict"]
    out = e.normalize_filing({"notes": None, "extraction_quality": None})
    assert out["notes"] == []
    assert out["statements"] == []
    assert out["extraction_quality"] == {
        "confidence": None,
        "warnings": [],
        "unmapped_labels": [],
    }


def test_merge_skips_typeless_statements_and_nameless_segments():
    a = e.empty_filing()
    a["statements"].append({"type": "", "line_items": []})
    a["statements"].append(
        {
            "type": "cash_flow",
            "verbatim_text": "CF",
            "line_items": [
                "junk",
                {"value": 1},
                {"label_verbatim": "Net cash", "value": 9},
            ],
        }
    )
    a["segments"] = [
        "junk",
        {"name": ""},
        {"name": "Retail", "dimension": "business_line"},
    ]
    merged = e.merge_filings([a])
    assert [s["type"] for s in merged["statements"]] == ["cash_flow"]
    assert [li["label_verbatim"] for li in merged["statements"][0]["line_items"]] == ["Net cash"]
    assert [s["name"] for s in merged["segments"]] == ["Retail"]


def test_map_label_to_code_handles_empty_label():
    assert e.map_label_to_code("") is None
    assert e.map_label_to_code(None) is None


# ── title / date / number helpers ────────────────────────────────────────────


def test_heading_tail_ok_accepts_dates_and_parentheticals():
    assert e._heading_tail_ok("(Continued)") is True
    assert e._heading_tail_ok("2024") is True
    assert e._heading_tail_ok("for the year ended") is True
    assert e._heading_tail_ok("Items") is False


def test_parse_report_date_iso_and_invalid():
    iso = e._DATE_ISO_RE.search("2024-03-31")
    assert e._parse_report_date(iso) == ("2024-03-31", 2024, 3)
    absurd = e._DATE_ISO_RE.search("2024-13-45")
    assert e._parse_report_date(absurd) is None


def test_detect_fiscal_year_period_variants():
    assert e.detect_fiscal_year_period([]) == {
        "fiscal_year": None,
        "fiscal_period": None,
        "period_end": None,
    }
    iso = e.detect_fiscal_year_period(
        [{"num": 1, "text": "Annual report for the year ended 2024-12-31"}]
    )
    assert iso == {"fiscal_year": 2024, "fiscal_period": "FY", "period_end": "2024-12-31"}

    absurd = e.detect_fiscal_year_period([{"num": 1, "text": "year ended 2024-13-45"}])
    assert absurd["fiscal_year"] is None
    assert absurd["period_end"] is None

    fallback = e.detect_fiscal_year_period([{"num": 1, "text": "Annual report 31 December 2023"}])
    assert fallback == {"fiscal_year": 2023, "fiscal_period": "FY", "period_end": "2023-12-31"}


def test_coerce_number_negative_spacing_and_non_numeric():
    assert e._coerce_number("- 1,000") == -1000
    assert e._coerce_number("(56)") == -56
    assert e._coerce_number("no digits here") is None


# ── deterministic statements branches ────────────────────────────────────────


def test_deterministic_statements_skips_notes_tables():
    text = (
        "Consolidated Statement of Financial Position\n"
        "[TABLES on page 1]\n-- table 1 --\n"
        "Total assets | 1,000 | 900\n"
        "Notes to the consolidated financial statements\n"
        "[TABLES on page 1]\n-- table 1 --\n"
        "Cash | 5 | 4\n"
    )
    titles = e.detect_statement_titles(text)
    det = e.deterministic_statements(text, titles, "2022", "2023")
    labels = [li["label_verbatim"] for li in det["balance_sheet"]["line_items"]]
    assert labels == ["Total assets"]


def test_deterministic_statements_skips_bad_rows_and_duplicates():
    assert (
        e.deterministic_statements(
            "[TABLES on page 1]\n-- table 1 --\nTotal assets | 1,000 | 900\n",
            [],
            "2022",
            "2023",
        )
        == {}
    )
    text = (
        "Consolidated Statement of Financial Position\n"
        "[TABLES on page 1]\n-- table 1 --\n"
        "100 | 200\n"
        "Total assets | \n"
        "Total assets | 1,000 | 900\n"
        "Total assets | 1,000 | 900\n"
        "Cash and balances with central banks | 5 | 4\n"
    )
    titles = e.detect_statement_titles(text)
    det = e.deterministic_statements(text, titles, "2022", "2023")
    labels = [li["label_verbatim"] for li in det["balance_sheet"]["line_items"]]
    assert labels == ["Total assets", "Cash and balances with central banks"]


# ── guided extraction helpers ────────────────────────────────────────────────


def test_guided_extract_rows_skips_bad_entries(monkeypatch):
    payload = json.dumps(
        {
            "line_items": [
                "not-a-dict",
                {"current": 5},
                {"name": "Total assets", "current": "1,000", "prior": "(50)"},
                {"label": "Revenue", "value": 10},
            ]
        }
    )
    monkeypatch.setattr(e, "_call_with_schema", lambda msgs, args, schema: payload)
    rows = e.guided_extract_rows("chunk", "balance_sheet", "BS", SimpleNamespace())
    assert rows == [
        {"label": "Total assets", "current": 1000, "prior": -50},
        {"label": "Revenue", "current": 10, "prior": None},
    ]
    assert e._rows_from_response({"rows": "bad"}) == []


def test_build_line_item_rejects_missing_label():
    assert e._build_line_item({}, "balance_sheet", "2023") is None
    assert e._build_line_item({"label": None}, "balance_sheet", "2023") is None


def test_guided_extract_audit_returns_default_on_bad_json(monkeypatch):
    monkeypatch.setattr(e, "_call_with_schema", lambda msgs, args, schema: "not json")
    audit = e.guided_extract_audit("auditor text", SimpleNamespace())
    assert audit["opinion_type"] == "unknown"
    assert audit["verbatim_text"] == ""
    assert audit["auditor_name"] is None


def test_guided_extract_notes_filters_and_categorises(monkeypatch):
    monkeypatch.setattr(e, "_call_with_schema", lambda msgs, args, schema: "garbage")
    assert e.guided_extract_notes("notes text", SimpleNamespace()) == []

    payload = json.dumps(
        {
            "notes": [
                "not-a-dict",
                {"number": "1"},
                {"number": 2, "name": "Contingent liabilities"},
            ]
        }
    )
    monkeypatch.setattr(e, "_call_with_schema", lambda msgs, args, schema: payload)
    notes = e.guided_extract_notes("notes text", SimpleNamespace())
    assert notes == [
        {
            "number": "2",
            "title": "Contingent liabilities",
            "category": "contingent_liabilities",
            "structured": {},
            "verbatim_text": "notes text",
        }
    ]


def test_extract_filing_guided_flags_ocr_values():
    pages = [
        {
            "num": 1,
            "text": (
                "Consolidated Statement of Financial Position\n"
                "[OCR TABLES on page 1]\n-- table 1 --\n"
                "Cash and Balances with Central Banks | 8 | 79,489,167 | 84,535,430\n"
                "Total Assets | 1,391,346,423 | 1,297,916,820\n"
            ),
        }
    ]
    args = _filing_args(no_llm=True, guided=True, year=2024, pages_per_chunk=3, overlap=1)
    out = e.extract_filing_guided(pages, args)
    warnings = out["extraction_quality"]["warnings"]
    assert any("OCR" in w for w in warnings)
    assert out["extraction_quality"]["confidence"] == 0.6


# ── orchestration helpers ────────────────────────────────────────────────────


def test_apply_pre_flags_merges_and_emits_metrics(monkeypatch):
    import profiles.qatar.pre_flags as pf

    flags = [
        SimpleNamespace(severity="warn", rule_id="rule_warn"),
        SimpleNamespace(severity="block", rule_id="rule_block"),
        SimpleNamespace(severity="info", rule_id="rule_info"),
    ]
    merged = []
    monkeypatch.setattr(pf, "run_pre_flags", lambda filing: flags)
    monkeypatch.setattr(pf, "merge_into_filing", lambda filing, fl: merged.extend(fl))
    sink, events = _sink_recorder()
    args = SimpleNamespace(quiet=False, _metric_sink=sink)
    filing = _good_filing()
    out = e._apply_pre_flags(filing, args)
    assert out is filing
    assert merged == flags
    assert events == [("qscreen_pre_flags_warn_total", {"case": "rule_warn"})]


def test_apply_language_detection_and_fingerprint_survive_errors(monkeypatch):
    import qscreen_fingerprint
    import qscreen_langdetect

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(qscreen_langdetect, "apply_language_metadata", boom)
    filing = _good_filing()
    assert e._apply_language_detection(filing, [{"num": 1, "text": "x"}]) is filing
    assert "languages" not in filing["metadata"]

    monkeypatch.setattr(qscreen_fingerprint, "fingerprint_filing", boom)
    assert e._apply_fingerprint(filing, SimpleNamespace()) is filing
    assert "fingerprint" not in filing


def test_extract_filing_all_windows_unparseable_raises(monkeypatch):
    monkeypatch.setattr(e, "call_llm", lambda messages, args: "not json at all")
    args = _filing_args(
        guided=False,
        no_llm=False,
        guided_notes=False,
        pages_per_chunk=1,
        overlap=0,
        no_chunk=False,
    )
    pages = [{"num": 1, "text": "one"}, {"num": 2, "text": "two"}]
    with pytest.raises(SystemExit, match="all windows failed to parse"):
        e.extract_filing(pages, args)


# ── self-test failure branches ───────────────────────────────────────────────


def test_self_test_reports_rejected_filing(monkeypatch, capsys):
    monkeypatch.setattr(e, "validate_filing", lambda filing: ["broken"])
    assert e.run_self_test() == 1
    assert "valid filing rejected" in capsys.readouterr().out


def test_self_test_reports_normalize_failure(monkeypatch, capsys):
    def fake_normalize(d):
        out = e.empty_filing()
        out["audit"]["key_audit_matters"] = [{"title": "ECL", "text": "judgemental ECL"}]
        out["statements"] = [{"period_label": None, "line_items": [{}, {}]}]
        return out

    monkeypatch.setattr(e, "normalize_filing", fake_normalize)
    assert e.run_self_test() == 1
    assert "normalize failed: ticker" in capsys.readouterr().out


def test_self_test_reports_merge_failure(monkeypatch, capsys):
    monkeypatch.setattr(e, "merge_filings", lambda parts: e.empty_filing())
    assert e.run_self_test() == 1
    assert "merge failed to combine windows" in capsys.readouterr().out


# ── dedup key / error sidecar / outputs ──────────────────────────────────────


def test_dedup_key_from_filing_matches_state_contract():
    from qscreen_state import dedup_key

    f = e.empty_filing()
    f["metadata"].update(
        {"symbol": "QNBK", "fiscal_year": 2023, "fiscal_period": "FY", "source_sha256": "abc"}
    )
    assert e._dedup_key_from_filing(f) == dedup_key("QNBK", 2023, "FY", "abc")
    assert e._dedup_key_from_filing({}) == dedup_key("", None, None, "")


def test_write_error_sidecar_uses_metadata_then_args_fallbacks(tmp_path):
    headline = SimpleNamespace(rule="skeleton_empty", message="no items", evidence={"n": 0})
    findings = [
        SimpleNamespace(
            rule="skeleton_empty", severity="block_save", message="no items", evidence={"n": 0}
        ),
        SimpleNamespace(
            rule="bs_identity_a_le_q", severity="warn", message="mismatch", evidence={"delta": 5}
        ),
    ]
    filing = e.empty_filing()
    filing["metadata"].update(
        {"symbol": "qnbk", "fiscal_year": 2023, "fiscal_period": "FY", "source_file": "dir/f.pdf"}
    )
    args = SimpleNamespace(
        symbol="IGN", year=1999, period="Q1", pdf="other.pdf", out_dir=str(tmp_path)
    )
    path = e._write_error_sidecar(filing, args, headline, findings)
    assert os.path.basename(path) == "QNBK_2023_FY_f.error.json"
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    assert payload["reason"] == "skeleton_empty"
    assert payload["message"] == "no items"
    assert payload["all_findings"][1] == {
        "rule": "bs_identity_a_le_q",
        "severity": "warn",
        "message": "mismatch",
        "evidence": {"delta": 5},
    }
    assert payload["source_file"] == "dir/f.pdf"
    assert payload["schema_version"] == "1.1"


def test_write_error_sidecar_falls_back_to_args_and_unknowns(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    headline = SimpleNamespace(rule="r", message="m", evidence={})
    args = SimpleNamespace(symbol="abc", year=2024, period="H1", pdf="/x/scan.pdf")
    path = e._write_error_sidecar(e.empty_filing(), args, headline, [])
    assert os.path.basename(path) == "ABC_2024_H1_scan.error.json"
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    assert payload["source_file"] == "scan.pdf"

    bare = e._write_error_sidecar(e.empty_filing(), SimpleNamespace(), headline, [])
    assert os.path.basename(bare) == "UNK_UNK_UNK_UNK.error.json"
    assert json.loads(Path(bare).read_text(encoding="utf-8"))["source_file"] == "UNK"


def test_save_json_writes_expected_filename(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    filing = _good_filing()
    out = e.save_json(filing, _filing_args(symbol="qnbk", year=2024, period="Q1"))
    assert out == "QNBK_2024_Q1_filing.json"
    assert json.loads((tmp_path / out).read_text(encoding="utf-8")) == filing


def test_write_outputs_survives_failed_analysis_and_report(tmp_path, monkeypatch):
    import qscreen_report

    monkeypatch.chdir(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("step failed")

    monkeypatch.setattr(e, "build_analysis_artifacts", boom)
    written, artifacts = e.write_outputs(_good_filing(), _out_args(analyze=True))
    assert written == [] and artifacts is None

    monkeypatch.setattr(qscreen_report, "build_report", boom)
    written, artifacts = e.write_outputs(_good_filing(), _out_args(report=True))
    assert written == [] and artifacts is None


def test_write_outputs_writes_valuation_artifact(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        e,
        "build_analysis_artifacts",
        lambda filing, args: {
            "analysis": None,
            "valuation": {"valuation": {"model": "DCF"}, "fair_value": 1.5},
        },
    )
    written, artifacts = e.write_outputs(_good_filing(), _out_args(analyze=True))
    assert written == ["QNBK_2023_FY_valuation.json"]
    payload = json.loads((tmp_path / written[0]).read_text(encoding="utf-8"))
    assert payload["valuation"]["model"] == "DCF"
    assert artifacts is not None


# ── run_filing paths ─────────────────────────────────────────────────────────


def test_run_filing_auto_offline_dry_run(tmp_path, monkeypatch, clean_env):
    monkeypatch.chdir(tmp_path)
    _stub_pipeline(monkeypatch)
    sink, events = _sink_recorder()
    args = _filing_args(
        pdf="QNBK_2023.pdf",
        jurisdiction="qatar",
        no_llm=False,
        dry_run=True,
        token=None,
        _metric_sink=sink,
    )
    assert e.run_filing(args) == 0
    saved = tmp_path / "QNBK_2023_FY_filing.json"
    assert saved.is_file()
    payload = json.loads(saved.read_text(encoding="utf-8"))
    assert payload["metadata"]["symbol"] == "QNBK"
    assert payload["metadata"]["currency"] == "QAR"
    assert payload["metadata"]["reporting_framework"] == "IFRS"
    assert args.no_llm is True
    assert args.guided is True
    assert ("qscreen_filings_processed_total", {"mode": "basic", "status": "dry_run"}) in events


def test_run_filing_guided_cloud_dry_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _stub_pipeline(monkeypatch)
    cfg = {
        "name": "openai",
        "base_url": "https://api.openai.com/v1",
        "kind": "openai",
        "model": "gpt-4o",
        "key": "sk-test",
        "local": False,
        "no_system": False,
        "schema_style": None,
    }
    monkeypatch.setattr(e, "resolve_provider", lambda args: cfg)
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    args = _filing_args(no_llm=False, guided=True, provider="openai")
    assert e.run_filing(args) == 0
    assert args.no_llm is False
    assert args.guided is True
    assert (tmp_path / "QNBK_2023_FY_filing.json").is_file()


def test_run_filing_local_pro_mode_warns(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _stub_pipeline(monkeypatch)
    cfg = {
        "name": "ollama",
        "base_url": "http://localhost:11434/v1",
        "kind": "openai",
        "model": "gemma2:2b",
        "key": "local",
        "local": True,
        "no_system": False,
        "schema_style": "ollama_format",
    }
    monkeypatch.setattr(e, "resolve_provider", lambda args: cfg)
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    args = _filing_args(no_llm=False, guided=False, no_guided=True, provider="ollama")
    assert e.run_filing(args) == 0
    assert args.guided is False


def test_run_filing_explicit_provider_error_reraises(monkeypatch):
    def no_provider(args):
        raise SystemExit("no provider")

    monkeypatch.setattr(e, "resolve_provider", no_provider)
    sink, events = _sink_recorder()
    args = _filing_args(no_llm=False, guided=False, provider="openai", _metric_sink=sink)
    with pytest.raises(SystemExit, match="no provider"):
        e.run_filing(args)
    assert ("qscreen_filings_processed_total", {"mode": "pro", "status": "error"}) in events


def test_run_filing_generic_exception_reraises(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("extract exploded")

    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    monkeypatch.setattr(e, "pdf_to_pages", boom)
    sink, events = _sink_recorder()
    args = _filing_args(no_llm=True, guided=True, _metric_sink=sink)
    with pytest.raises(RuntimeError, match="extract exploded"):
        e.run_filing(args)
    assert ("qscreen_filings_processed_total", {"mode": "basic", "status": "error"}) in events


def test_run_filing_no_llm_without_provider_uses_deterministic(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _stub_pipeline(monkeypatch)

    def no_provider(args):
        raise SystemExit("no key")

    monkeypatch.setattr(e, "resolve_provider", no_provider)
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    args = _filing_args(no_llm=True, guided=True, dry_run=True)
    assert e.run_filing(args) == 0


def test_run_filing_gate_blocked_writes_sidecar(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    empty = e.empty_filing()
    empty["metadata"].update({"symbol": "QNBK", "fiscal_year": 2023, "fiscal_period": "FY"})
    _stub_pipeline(monkeypatch, filing=empty)
    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    args = _filing_args(no_llm=True, guided=True, dry_run=True)
    assert e.run_filing(args) == 6
    sidecar = tmp_path / "QNBK_2023_FY_f.error.json"
    assert sidecar.is_file()
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    assert payload["reason"] == "skeleton_empty"
    assert payload["all_findings"][0]["severity"] == "block_save"
    assert not (tmp_path / "QNBK_2023_FY_filing.json").exists()


def test_run_filing_gate_blocked_metric_reason_is_the_rule(tmp_path, monkeypatch):
    """Regression: the blocked-gate metric read headline.rule_id, which
    GateFinding does not define, so the reason label was always "unknown"."""

    monkeypatch.chdir(tmp_path)
    empty = e.empty_filing()
    empty["metadata"].update({"symbol": "QNBK", "fiscal_year": 2023, "fiscal_period": "FY"})
    _stub_pipeline(monkeypatch, filing=empty)
    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    sink, events = _sink_recorder()
    args = _filing_args(no_llm=True, guided=True, dry_run=True, _metric_sink=sink)

    assert e.run_filing(args) == 6

    blocked = [labels for name, labels in events if name == "qscreen_gates_block_total"]
    assert blocked == [{"reason": "skeleton_empty"}]


def test_run_filing_with_nonblocking_gate_finding(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    filing = _good_filing()
    filing["statements"].append(
        {
            "type": "balance_sheet",
            "title": "Balance Sheet",
            "period_label": "2023",
            "verbatim_text": "BS",
            "line_items": [
                {
                    "account_code": "BS_TOTAL_ASSETS",
                    "label_verbatim": "Total assets",
                    "value": 1000,
                },
                {
                    "account_code": "BS_TOTAL_LIABILITIES",
                    "label_verbatim": "Total liabilities",
                    "value": 100,
                },
                {
                    "account_code": "BS_TOTAL_EQUITY",
                    "label_verbatim": "Total equity",
                    "value": 100,
                },
            ],
        }
    )
    _stub_pipeline(monkeypatch, filing=filing)
    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    args = _filing_args(no_llm=True, guided=True, dry_run=True)
    assert e.run_filing(args) == 0
    warning = json.loads((tmp_path / "QNBK_2023_FY_filing.json").read_text(encoding="utf-8"))
    assert warning["extraction_quality"]["warnings"]


def test_run_filing_nonconforming_saves_and_returns_2(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bad = _good_filing()
    bad["audit"]["verbatim_text"] = ""
    _stub_pipeline(monkeypatch, filing=bad)
    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    args = _filing_args(no_llm=True, guided=True, dry_run=False, token=None)
    assert e.run_filing(args) == 2
    assert (tmp_path / "QNBK_2023_FY_filing.json").is_file()


def test_run_filing_without_token_saves_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    sink, events = _sink_recorder()
    args = _filing_args(
        no_llm=True, guided=True, dry_run=False, token=None, quiet=True, _metric_sink=sink
    )
    assert e.run_filing(args) == 0
    assert ("qscreen_filings_processed_total", {"mode": "basic", "status": "no_token"}) in events


def test_run_filing_uploads_with_analysis_and_marks_state(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    monkeypatch.setattr(
        e, "build_analysis_artifacts", lambda filing, args: {"analysis": {"red_flags": []}}
    )
    uploaded = {}

    def fake_upload(filing, args, analysis=None, dedup_key=None):
        uploaded["analysis"] = analysis
        uploaded["dedup_key"] = dedup_key
        return {"status": "uploaded"}

    monkeypatch.setattr(e, "upload_filing", fake_upload)

    class FakeState:
        def __init__(self):
            self.marked = []

        def mark_uploaded(self, manifest_id, row_index, filing_id):
            self.marked.append((manifest_id, row_index, filing_id))

    state = FakeState()
    sink, events = _sink_recorder()
    args = _filing_args(
        no_llm=True,
        guided=True,
        dry_run=False,
        token="tok",
        with_analysis=True,
        _metric_sink=sink,
    )
    args._state = state
    args._row_index = 3
    assert e.run_filing(args) == 0
    assert uploaded["analysis"] == {"red_flags": []}
    assert isinstance(uploaded["dedup_key"], str) and len(uploaded["dedup_key"]) == 64
    assert state.marked == [("manifest_id", 3, "f")]
    assert ("qscreen_filings_processed_total", {"mode": "basic", "status": "uploaded"}) in events


def test_run_filing_autodetect_mirrors_metadata_into_args(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    import qscreen_autodetect

    def fake_detect(filing, text, profile=None):
        filing["metadata"]["sector"] = "industrial"
        filing["metadata"]["fiscal_period"] = "H1"
        filing["metadata"]["reporting_framework"] = "IFRS"

    monkeypatch.setattr(qscreen_autodetect, "apply_detected_metadata", fake_detect)
    args = _filing_args(no_llm=True, guided=True, sector=None)
    assert e.run_filing(args) == 0
    assert args.sector == "industrial"
    assert args.fiscal_period == "H1"
    assert args.reporting_framework == "IFRS"


def test_run_filing_autodetect_failure_is_skipped(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _stub_pipeline(monkeypatch)
    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: None)
    import qscreen_autodetect

    def boom(*args, **kwargs):
        raise RuntimeError("detector unavailable")

    monkeypatch.setattr(qscreen_autodetect, "apply_detected_metadata", boom)
    args = _filing_args(no_llm=True, guided=True)
    assert e.run_filing(args) == 0


def test_run_filing_uses_profile_framework_timeline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _stub_pipeline(monkeypatch)
    fake_profile = {
        "ticker": "QNBK",
        "jurisdiction": "Qatar",
        "archetype": "conventional_bank",
        "name_as_of": "Qatar National Bank",
        "active_events": [],
        "reporting_currency": "SAR",
        "framework_as_of": None,
        "framework_timeline": [{"framework": "AAOIFI"}],
    }
    monkeypatch.setattr(e, "resolve_provider", lambda args: e.deterministic_cfg())
    monkeypatch.setattr(e, "_resolve_profile", lambda *args: fake_profile)
    args = _filing_args(no_llm=True, guided=True)
    assert e.run_filing(args) == 0
    payload = json.loads((tmp_path / "QNBK_2023_FY_filing.json").read_text(encoding="utf-8"))
    assert payload["metadata"]["currency"] == "SAR"
    assert payload["metadata"]["reporting_framework"] == "AAOIFI"


# ── batch runner ─────────────────────────────────────────────────────────────


def test_run_batch_serial_tracks_state_and_resume(tmp_path, monkeypatch):
    manifest = _write_manifest(tmp_path)
    args = _filing_args(manifest=str(manifest), state_db=str(tmp_path / "state.db"))
    calls = []
    codes = {1: 0, 2: 6}

    def fake_run(ra):
        calls.append((ra.pdf, ra.sector, ra.year, ra.period))
        return codes[ra._row_index]

    monkeypatch.setattr(e, "run_filing", fake_run)
    assert e.run_batch(args) == 6
    assert calls == [
        ("a.pdf", "conventional_bank", 2023, "FY"),
        ("b.pdf", "islamic_bank", 2023, "FY"),
    ]
    mid = f"m-{hashlib.sha256(str(manifest).encode()).hexdigest()[:8]}"
    from qscreen_state import BatchState

    state = BatchState(tmp_path / "state.db")
    assert state.get_row(mid, 1).status == "done"
    row2 = state.get_row(mid, 2)
    assert row2.status == "error"
    assert row2.last_error == "gate_blocked_save"
    state.close()

    calls.clear()
    args.resume = True
    codes[2] = 0
    assert e.run_batch(args) == 0
    assert [c[0] for c in calls] == ["b.pdf"]

    calls.clear()
    assert e.run_batch(args) == 0
    assert calls == []


def test_run_batch_reclaims_in_flight_rows(tmp_path, monkeypatch):
    from qscreen_state import BatchState, dedup_key

    manifest = _write_manifest(tmp_path)
    db = tmp_path / "state.db"
    mid = f"m-{hashlib.sha256(str(manifest).encode()).hexdigest()[:8]}"
    state = BatchState(db)
    state.start_manifest(mid, 2)
    state.ensure_row(mid, 1, dedup_key("QNBK", 2023, "FY", "manifest"))
    assert state.claim_row(mid, 1) is True
    state.close()

    monkeypatch.setattr(e, "run_filing", lambda ra: 0)
    args = _filing_args(manifest=str(manifest), state_db=str(db))
    assert e.run_batch(args) == 0


def test_run_batch_without_state_module_is_one_shot(tmp_path, monkeypatch):
    manifest = _write_manifest(tmp_path)
    monkeypatch.setitem(sys.modules, "qscreen_state", None)
    monkeypatch.setattr(e, "run_filing", lambda ra: 0)
    args = _filing_args(manifest=str(manifest), state_db=str(tmp_path / "state.db"))
    assert e.run_batch(args) == 0


def test_run_batch_parallel_dispatches_starmap(tmp_path, monkeypatch):
    manifest = _write_manifest(tmp_path)
    args = _filing_args(manifest=str(manifest), state_db=str(tmp_path / "state.db"), jobs=2)
    pool_ref = {}

    class FakePool:
        def __init__(self, processes):
            self.processes = processes
            self.calls = None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starmap(self, func, arglist):
            self.calls = (func, list(arglist))
            return [0, 6]

    def make_pool(processes):
        pool_ref["pool"] = FakePool(processes)
        return pool_ref["pool"]

    monkeypatch.setattr(multiprocessing, "Pool", make_pool)
    assert e.run_batch(args) == 6
    pool = pool_ref["pool"]
    assert pool.processes == 2
    func, arglist = pool.calls
    assert func is e._run_batch_row_worker
    assert [item[0] for item in arglist] == [1, 2]
    assert arglist[0][4] == str(tmp_path / "state.db")


class _FakeRowState:
    def __init__(self, claim=True):
        self.claim_result = claim
        self.calls = []

    def claim_row(self, manifest_id, row_index):
        self.calls.append(("claim", manifest_id, row_index))
        return self.claim_result

    def mark_done(self, manifest_id, row_index, filing_id=None):
        self.calls.append(("done", manifest_id, row_index, filing_id))

    def mark_error(self, manifest_id, row_index, error=None):
        self.calls.append(("error", manifest_id, row_index, error))


def test_run_batch_row_maps_exit_codes_and_normalises_row(tmp_path, monkeypatch):
    row = {"pdf": "x.pdf", "symbol": "QNBK", "sector": "Weird Sector", "year": "2024"}
    seen = []
    for code, expect in (
        (0, ("done", "mid", 1, "QNBK")),
        (2, ("done", "mid", 1, "QNBK")),
        (6, ("error", "mid", 1, "gate_blocked_save")),
        (7, ("error", "mid", 1, "exit 7")),
    ):
        state = _FakeRowState()
        monkeypatch.setattr(e, "run_filing", lambda ra, code=code: (seen.append(ra), code)[1])
        args = _filing_args(manifest=str(tmp_path / "m.csv"))
        assert e._run_batch_row(1, row, args, "mid", state) == code
        assert state.calls[0] == ("claim", "mid", 1)
        assert state.calls[-1] == expect
    assert all(ra.sector == "other" and ra.period == "FY" and ra.year == 2024 for ra in seen)

    state = _FakeRowState()
    monkeypatch.setattr(e, "run_filing", lambda ra: (seen.append(ra), 0)[1])
    args = _filing_args(manifest=str(tmp_path / "m.csv"))
    row_empty = {
        "pdf": "y.pdf",
        "symbol": "QNBK",
        "sector": "",
        "year": "2024",
        "period": "h1",
    }
    assert e._run_batch_row(2, row_empty, args, "mid", state) == 0
    assert seen[-1].sector == "other"
    assert seen[-1].period == "H1"


def test_run_batch_row_skips_claimed_and_handles_failures(tmp_path, monkeypatch):
    row = {
        "pdf": "x.pdf",
        "symbol": "QNBK",
        "sector": "industrial",
        "year": "2024",
        "period": "FY",
    }
    args = _filing_args(manifest=str(tmp_path / "m.csv"))
    state = _FakeRowState(claim=False)

    def never(ra):
        raise AssertionError("should not run")

    monkeypatch.setattr(e, "run_filing", never)
    assert e._run_batch_row(1, row, args, "mid", state) == 0

    state = _FakeRowState()

    def sysexit(ra):
        raise SystemExit("stop now")

    monkeypatch.setattr(e, "run_filing", sysexit)
    assert e._run_batch_row(1, row, args, "mid", state) == 1
    assert state.calls[-1] == ("error", "mid", 1, "stop now")

    state = _FakeRowState()

    def kaboom(ra):
        raise ValueError("bad data")

    monkeypatch.setattr(e, "run_filing", kaboom)
    assert e._run_batch_row(1, row, args, "mid", state) == 1
    assert state.calls[-1] == ("error", "mid", 1, "ValueError: bad data")

    monkeypatch.setattr(e, "run_filing", lambda ra: 0)
    assert e._run_batch_row(1, row, args, "mid", None) == 0


def test_run_batch_row_worker_handles_codes_and_errors(tmp_path, monkeypatch):
    import qscreen_state

    created = []

    class FakeBatchState:
        claim_result = True

        def __init__(self, db_path):
            self.db_path = db_path
            self.calls = []
            created.append(self)

        def claim_row(self, manifest_id, row_index):
            self.calls.append(("claim", manifest_id, row_index))
            return FakeBatchState.claim_result

        def mark_done(self, manifest_id, row_index, filing_id=None):
            self.calls.append(("done", manifest_id, row_index, filing_id))

        def mark_error(self, manifest_id, row_index, error=None):
            self.calls.append(("error", manifest_id, row_index, error))

    monkeypatch.setattr(qscreen_state, "BatchState", FakeBatchState)
    args = _filing_args(manifest=str(tmp_path / "m.csv"), state_db=str(tmp_path / "s.db"))
    row = {
        "pdf": "x.pdf",
        "symbol": "QNBK",
        "sector": "industrial",
        "year": "2024",
        "period": "q1",
    }
    seen = []

    def fake(ra):
        seen.append(ra)
        return fake.code

    monkeypatch.setattr(e, "run_filing", fake)

    fake.code = 0
    assert e._run_batch_row_worker(1, row, args, "mid", str(tmp_path / "s.db")) == 0
    assert created[-1].db_path == str(tmp_path / "s.db")
    assert created[-1].calls == [("claim", "mid", 1), ("done", "mid", 1, "QNBK")]
    assert seen[-1].period == "Q1"
    assert seen[-1].sector == "industrial"

    fake.code = 6
    assert e._run_batch_row_worker(2, row, args, "mid", None) == 6
    assert created[-1].calls == [("claim", "mid", 2)]

    fake.code = 5
    assert e._run_batch_row_worker(3, row, args, "mid", None) == 5
    assert created[-1].calls[-1] == ("error", "mid", 3, "exit 5")

    FakeBatchState.claim_result = False
    assert e._run_batch_row_worker(4, row, args, "mid", None) == 0
    assert created[-1].calls == [("claim", "mid", 4)]
    FakeBatchState.claim_result = True

    def boom(ra):
        raise SystemExit("nope")

    monkeypatch.setattr(e, "run_filing", boom)
    assert e._run_batch_row_worker(5, row, args, "mid", None) == 1
    assert created[-1].calls[-1] == ("error", "mid", 5, "SystemExit: nope")


# ── CLI main() / _run_with_debug ─────────────────────────────────────────────


def _run_cli(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", argv)
    return e.main()


def test_main_version_flag(clean_env, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        _run_cli(monkeypatch, ["qscreen_ingest", "--version"])
    assert exc.value.code == 0
    assert e.__version__ in capsys.readouterr().out


def test_main_list_providers(clean_env, monkeypatch, capsys):
    assert _run_cli(monkeypatch, ["qscreen_ingest", "--list-providers"]) == 0
    out = capsys.readouterr().out
    assert "Cloud providers" in out
    assert "Local runtimes" in out
    assert "No provider detected" in out


def test_main_self_test(clean_env, monkeypatch, capsys):
    assert _run_cli(monkeypatch, ["qscreen_ingest", "--self-test"]) == 0
    assert "self-test passed" in capsys.readouterr().out


def test_main_requires_core_arguments(clean_env, monkeypatch, capsys):
    assert _run_cli(monkeypatch, ["qscreen_ingest"]) == 2
    assert "missing required argument(s): pdf, symbol, year" in capsys.readouterr().err


def test_main_no_auto_detect_requires_sector(clean_env, monkeypatch, capsys):
    rc = _run_cli(
        monkeypatch,
        [
            "qscreen_ingest",
            "f.pdf",
            "--symbol",
            "QNBK",
            "--year",
            "2024",
            "--no-auto-detect",
        ],
    )
    assert rc == 2
    assert "missing required argument(s): sector" in capsys.readouterr().err


def test_main_rejects_bad_choice(clean_env, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        _run_cli(monkeypatch, ["qscreen_ingest", "f.pdf", "--period", "ZZ"])
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_main_routes_manifest_to_batch(clean_env, monkeypatch):
    seen = {}

    def fake_batch(args):
        seen["manifest"] = args.manifest
        return 7

    monkeypatch.setattr(e, "run_batch", fake_batch)
    assert _run_cli(monkeypatch, ["qscreen_ingest", "--manifest", "m.csv"]) == 7
    assert seen["manifest"] == "m.csv"


def test_main_runs_filing_with_parsed_args(clean_env, monkeypatch):
    seen = {}

    def fake_run(args):
        seen.update(
            pdf=args.pdf,
            symbol=args.symbol,
            sector=args.sector,
            year=args.year,
            period=args.period,
            dry_run=args.dry_run,
            auto_detect=args.auto_detect,
        )
        return 0

    monkeypatch.setattr(e, "run_filing", fake_run)
    rc = _run_cli(
        monkeypatch,
        [
            "qscreen_ingest",
            "f.pdf",
            "--symbol",
            "QNBK",
            "--sector",
            "industrial",
            "--year",
            "2024",
            "--dry-run",
        ],
    )
    assert rc == 0
    assert seen == {
        "pdf": "f.pdf",
        "symbol": "QNBK",
        "sector": "industrial",
        "year": 2024,
        "period": "FY",
        "dry_run": True,
        "auto_detect": True,
    }


def test_main_turns_exceptions_into_clean_diagnostic(clean_env, monkeypatch, capsys):
    def boom(args):
        raise ValueError("boom")

    monkeypatch.setattr(e, "run_filing", boom)
    rc = _run_cli(monkeypatch, ["qscreen_ingest", "f.pdf", "--symbol", "QNBK", "--year", "2024"])
    assert rc == 1
    assert "qscreen_ingest: ValueError: boom" in capsys.readouterr().err


def test_main_debug_flag_reraises(clean_env, monkeypatch):
    def boom(args):
        raise ValueError("boom")

    monkeypatch.setattr(e, "run_filing", boom)
    with pytest.raises(ValueError, match="boom"):
        _run_cli(
            monkeypatch,
            ["qscreen_ingest", "f.pdf", "--symbol", "QNBK", "--year", "2024", "--debug"],
        )


def test_main_handles_keyboard_interrupt(clean_env, monkeypatch, capsys):
    def interrupt(args):
        raise KeyboardInterrupt

    monkeypatch.setattr(e, "run_filing", interrupt)
    rc = _run_cli(monkeypatch, ["qscreen_ingest", "f.pdf", "--symbol", "QNBK", "--year", "2024"])
    assert rc == 130
    assert "interrupted" in capsys.readouterr().err


def test_main_propagates_system_exit(clean_env, monkeypatch):
    def bail(args):
        raise SystemExit(4)

    monkeypatch.setattr(e, "run_filing", bail)
    with pytest.raises(SystemExit) as exc:
        _run_cli(monkeypatch, ["qscreen_ingest", "f.pdf", "--symbol", "QNBK", "--year", "2024"])
    assert exc.value.code == 4


def test_runpy_main_entrypoint_self_test(clean_env, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["qscreen_ingest", "--self-test"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("qscreen_ingest", run_name="__main__")
    assert exc.value.code == 0
    assert "self-test passed" in capsys.readouterr().out
