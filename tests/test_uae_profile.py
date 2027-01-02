"""Tests for the UAE (ADX / DFM) profile stub and the jurisdiction registry."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import profiles
import profiles.uae as uae

# ── fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture
def restore_registry():
    before = dict(profiles._REGISTRY)
    yield
    profiles._REGISTRY.clear()
    profiles._REGISTRY.update(before)


@pytest.fixture
def uae_data(monkeypatch):
    company_names = {
        "EMIRATES": "Emirates NBD Bank PJSC",
        "FAB": "First Abu Dhabi Bank PJSC",
        "ALDAR": "الدار العقارية ش.م.ع.",
    }
    enrich = {
        "FAB": {"sector": "conventional_bank", "framework": "IFRS", "fy_end": "12-31"},
        "ALDAR": {"sector": "real_estate", "framework": "IFRS-for-SME", "fy_end": "03-31"},
    }
    watch_kpis = {"FAB": ["NIM", "CET1", "LCR"]}
    monkeypatch.setattr(uae, "COMPANY_NAMES", company_names)
    monkeypatch.setattr(uae, "ENRICH", enrich)
    monkeypatch.setattr(uae, "WATCH_KPIS", watch_kpis)
    return company_names, enrich, watch_kpis


# ── profiles/uae/__init__.py ─────────────────────────────────────────────────


def test_uae_market_constants():
    assert uae.JURISDICTION_NAME == "UAE"
    assert uae.EXCHANGES == ("ADX", "DFM")
    assert uae.FRAMEWORKS == ("IFRS", "IFRS-for-SME", "AAOIFI")
    assert uae.CURRENCY == "AED"
    assert "conventional_bank" in uae.SECTORS
    assert "islamic_bank" in uae.SECTORS
    assert "real_estate" in uae.SECTORS


def test_uae_stub_starts_empty_and_returns_none_for_unknown_tickers():
    assert uae.all_tickers() == []
    assert uae.build_profile("EMIRATES") is None
    assert uae.build_profile("") is None
    assert uae.profile_for_year("EMIRATES", 2024) is None
    assert uae.taxonomy() == {}
    assert uae.symbol_subsector() == {}
    assert uae.subsector_to_archetype() == {}


def test_uae_all_tickers_returns_sorted_keys(uae_data):
    assert uae.all_tickers() == ["ALDAR", "EMIRATES", "FAB"]


def test_uae_build_profile_applies_defaults_when_not_enriched(uae_data):
    assert uae.build_profile("EMIRATES") == {
        "ticker": "EMIRATES",
        "name": "Emirates NBD Bank PJSC",
        "jurisdiction": "UAE",
        "sector": "other",
        "framework": "IFRS",
        "currency": "AED",
        "fiscal_year_end": "12-31",
        "watch_kpis": [],
    }


def test_uae_build_profile_uses_enrichment_and_watch_kpis(uae_data):
    assert uae.build_profile("FAB") == {
        "ticker": "FAB",
        "name": "First Abu Dhabi Bank PJSC",
        "jurisdiction": "UAE",
        "sector": "conventional_bank",
        "framework": "IFRS",
        "currency": "AED",
        "fiscal_year_end": "12-31",
        "watch_kpis": ["NIM", "CET1", "LCR"],
    }
    aldar = uae.build_profile("ALDAR")
    assert aldar["sector"] == "real_estate"
    assert aldar["framework"] == "IFRS-for-SME"
    assert aldar["fiscal_year_end"] == "03-31"
    assert aldar["watch_kpis"] == []
    assert uae.build_profile("NO_SUCH_TICKER") is None


def test_uae_profile_for_year_is_alias_of_build_profile(uae_data):
    assert uae.profile_for_year("FAB", 2024) == uae.build_profile("FAB")
    assert uae.profile_for_year("FAB", 2010) == uae.build_profile("FAB")
    assert uae.profile_for_year("FAB", None) == uae.build_profile("FAB")
    assert uae.profile_for_year("GHOST", 2024) is None


def test_uae_taxonomy_and_subsector_maps(monkeypatch):
    mapping = {
        "real_estate_developer": "real_estate",
        "conventional_bank": "conventional_bank",
    }
    monkeypatch.setattr(uae, "SUBSECTOR_TO_ARCHETYPE", mapping)
    assert uae.taxonomy() is mapping
    assert uae.taxonomy() == {
        "real_estate_developer": "real_estate",
        "conventional_bank": "conventional_bank",
    }
    assert uae.subsector_to_archetype() is mapping
    assert uae.symbol_subsector() == {}


def test_uae_export_json_creates_data_dir_and_writes_nothing_when_empty(tmp_path):
    target = tmp_path / "export"
    assert uae.export_json(str(target)) == 0
    data_dir = target / "data"
    assert data_dir.is_dir()
    assert list(data_dir.iterdir()) == []


def test_uae_export_json_writes_one_file_per_ticker(uae_data, tmp_path):
    target = tmp_path / "export"
    assert uae.export_json(str(target)) == 3
    data_dir = target / "data"
    assert sorted(p.name for p in data_dir.iterdir()) == [
        "ALDAR.json",
        "EMIRATES.json",
        "FAB.json",
    ]
    for ticker in uae.all_tickers():
        text = (data_dir / f"{ticker}.json").read_text(encoding="utf-8")
        expected = json.dumps(uae.build_profile(ticker), indent=2, ensure_ascii=False)
        assert text == expected
        assert json.loads(text) == uae.build_profile(ticker)
    aldar_text = (data_dir / "ALDAR.json").read_text(encoding="utf-8")
    assert "الدار العقارية" in aldar_text  # ensure_ascii=False keeps Arabic literal


def test_uae_export_json_skips_tickers_that_build_none(uae_data, monkeypatch, tmp_path):
    monkeypatch.setattr(uae, "all_tickers", lambda: ["FAB", "GHOST"])
    target = tmp_path / "export"
    assert uae.export_json(str(target)) == 1
    assert [p.name for p in (target / "data").iterdir()] == ["FAB.json"]


# ── profiles/__init__.py registry branches ───────────────────────────────────


def _loader(build=None, for_year=None, export_json=None):
    build = build or (lambda t: None)
    for_year = for_year or (lambda t, y: None)
    return profiles.JurisdictionLoader(
        build_profile=build,
        profile_for_year=for_year,
        taxonomy=lambda: {"sector": ["sub"]},
        symbol_subsector=lambda: {"SYM": "sub"},
        subsector_to_archetype=lambda: {"sub": "other"},
        export_json=export_json,
    )


@pytest.mark.parametrize("bad_id", ["", "   ", "bad id", "bad-id", "a.b", "!!!"])
def test_register_rejects_invalid_jurisdiction_ids(bad_id, restore_registry):
    with pytest.raises(ValueError) as ex:
        profiles.register(bad_id, "Bad", _loader())
    assert str(ex.value) == f"invalid jurisdiction id: {bad_id!r}"


def test_register_lowercases_id_and_serves_registered_loader(restore_registry):
    profiles.register("Test_Land", "Test Land", _loader())
    assert "test_land" in profiles._REGISTRY
    assert profiles._REGISTRY["test_land"].name == "Test Land"
    assert "test_land" in profiles.all_jurisdictions()
    assert profiles.taxonomy("TEST_LAND") == {"sector": ["sub"]}
    assert profiles.symbol_subsector("test_land") == {"SYM": "sub"}
    assert profiles.subsector_to_archetype(" test_land ") == {"sub": "other"}


def test_unknown_jurisdiction_returns_empty_values(restore_registry, tmp_path):
    jid = "definitely_not_a_jurisdiction"
    assert profiles.load_profile("QNBK", jurisdiction=jid) is None
    assert profiles.profile_for_year("QNBK", 2024, jurisdiction=jid) is None
    assert profiles.taxonomy(jid) == {}
    assert profiles.symbol_subsector(jid) == {}
    assert profiles.subsector_to_archetype(jid) == {}
    assert profiles.export_json(jid, directory=tmp_path) == 0
    # Blank jurisdiction is treated as absent rather than defaulted.
    assert profiles.load_profile("QNBK", jurisdiction="   ") is None
    assert profiles.taxonomy("  ") == {}


def test_load_profile_normalizes_ticker_and_fills_jurisdiction(restore_registry):
    seen = {}

    def build(ticker):
        seen["build"] = ticker
        if ticker == "NONE":
            return None
        if ticker == "KEEP":
            return {"ticker": ticker, "jurisdiction": "Custom"}
        return {"ticker": ticker, "company_name": "Acme PJSC"}

    def for_year(ticker, year):
        seen["year"] = (ticker, year)
        if ticker == "NONE":
            return None
        if ticker == "KEEP":
            return {"ticker": ticker, "jurisdiction": "Custom", "as_of_year": year}
        return {"ticker": ticker, "as_of_year": year}

    profiles.register("testland", "Test Land", _loader(build=build, for_year=for_year))

    profile = profiles.load_profile("  acme  ", jurisdiction="testland")
    assert seen["build"] == "ACME"
    assert profile == {
        "ticker": "ACME",
        "company_name": "Acme PJSC",
        "jurisdiction": "Test Land",
    }
    assert profiles.load_profile("keep", jurisdiction="testland")["jurisdiction"] == "Custom"

    yearly = profiles.profile_for_year("acme", 2024, jurisdiction="TESTLAND")
    assert seen["year"] == ("ACME", 2024)
    assert yearly == {"ticker": "ACME", "as_of_year": 2024, "jurisdiction": "Test Land"}
    keep = profiles.profile_for_year("keep", 2024, jurisdiction="testland")
    assert keep == {"ticker": "KEEP", "jurisdiction": "Custom", "as_of_year": 2024}

    assert profiles.load_profile("none", jurisdiction="testland") is None
    assert profiles.profile_for_year("none", 2024, jurisdiction="testland") is None


def test_default_jurisdiction_prefers_bundled_qatar(restore_registry):
    assert profiles.default_jurisdiction() == "qatar"
    profile = profiles.load_profile("qnbk")
    assert profile["jurisdiction"] == "Qatar"


def test_all_jurisdictions_lists_bundled_subpackages():
    jurisdictions = profiles.all_jurisdictions()
    assert "qatar" in jurisdictions
    assert "uae" in jurisdictions
    assert jurisdictions == sorted(jurisdictions)


def test_export_json_default_directory_and_loader_default(restore_registry, tmp_path):
    seen = {}

    def fake_export(directory):
        seen["dir"] = directory
        return 7

    profiles.register("testland", "Test Land", _loader(export_json=fake_export))
    assert profiles.export_json("testland") == 7
    assert seen["dir"] == Path(profiles.__file__).resolve().parent / "testland" / "data"
    assert profiles.export_json("testland", directory=tmp_path) == 7
    assert seen["dir"] == tmp_path

    default_loader = _loader()
    assert default_loader.export_json(tmp_path) == 0
