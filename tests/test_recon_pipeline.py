"""Pytest suite for normalization, NumPy analytics, entity matching and reconciliation rules."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.b2b_matcher import (
    extract_corporate_domain,
    normalize_company,
    normalize_phone,
    resolve_entities,
    token_sort_ratio,
)
from src.generate_payroll_data import generate_all, load_raw
from src.numpy_analytics import (
    compute_weighted_match_scores,
    detect_engagement_outliers_zscore,
    score_percentiles,
)
from src.recon_engine import (
    ACTIVE_CLIENT_LEAKAGE,
    CAMPAIGN_TAXONOMY_DRIFT,
    CLEAN_RECONCILED,
    DUPLICATE_ACCOUNT_BLOAT,
    PARTNER_ATTRIBUTION_CONFLICT,
    SUPPRESSION_COMPLIANCE_BREACH,
    build_unified_frame,
    run_reconciliation,
)


# ---------------------------------------------------------------------------- fixtures
def _suppression(rows: list[dict]) -> pd.DataFrame:
    base = {"account_id": "", "company_name": "", "primary_domain": "", "contact_email": "", "phone": "",
            "zip_code": "", "status": "ACTIVE_PAYROLL_CLIENT", "suppression_reason": "test"}
    return pd.DataFrame([{**base, **r} for r in rows])


def _engagement(rows: list[dict]) -> pd.DataFrame:
    base = {"event_id": "", "timestamp": "2026-03-01 10:00:00", "email": "", "full_name": "Test User", "company_name": "",
            "phone": "", "zip_code": "", "employee_count_tier": "1-10", "event_type": "email_send", "utm_source": "marketo",
            "utm_medium": "email", "utm_campaign": "2026q1_smb_tax_season_w2", "utm_segment": "smb"}
    return pd.DataFrame([{**base, **r} for r in rows])


def _leads(rows: list[dict]) -> pd.DataFrame:
    base = {"lead_id": "", "submitted_at": "2026-04-01 09:00:00", "email": "", "full_name": "Lead User", "company_name": "",
            "phone": "", "zip_code": "", "lead_channel": "LinkedIn_Ads", "cpa_partner_id": "", "utm_source": "linkedin",
            "utm_campaign": "2026q2_smb_payroll_switch", "utm_segment": "smb"}
    return pd.DataFrame([{**base, **r} for r in rows])


@pytest.fixture
def joes_reference() -> pd.DataFrame:
    return _suppression([
        {"account_id": "ACC-1", "company_name": "Joe's Plumbing LLC", "primary_domain": "joesplumbing.com",
         "contact_email": "joe@joesplumbing.com", "phone": "(512) 734-2290", "zip_code": "78701"},
        {"account_id": "ACC-2", "company_name": "Riverbend Dental Group", "primary_domain": "riverbenddental.com",
         "contact_email": "ops@riverbenddental.com", "phone": "", "zip_code": "78701"},
        {"account_id": "ACC-3", "company_name": "Quiet Hours Bakery", "primary_domain": "quiethoursbakery.com",
         "contact_email": "owner@quiethoursbakery.com", "phone": "", "zip_code": "30301", "status": "GLOBAL_UNSUBSCRIBE"},
    ])


# ---------------------------------------------------------------------------- normalization
def test_normalize_company_suffix_and_case_equivalence():
    assert normalize_company("Acme Payroll, LLC") == normalize_company("ACME PAYROLL INC.") == "acme payroll"


@pytest.mark.parametrize(
    "variant",
    ["Joe's Plumbing LLC", "Joes Plumbing, Inc.", "Joe's Plumbing DBA JP Services", "JOE'S PLUMBING L.L.C.", "Joe’s Plumbing Corp"],
)
def test_normalize_company_variants_collapse(variant):
    assert normalize_company(variant) == "joes plumbing"


def test_normalize_company_handles_blank_and_ampersand():
    assert normalize_company(None) == ""
    assert normalize_company("Miller & Park Accounting Group") == "miller and park accounting"


def test_extract_corporate_domain_filters_freemail():
    assert extract_corporate_domain("owner@gmail.com") is None
    assert extract_corporate_domain("Jane.Doe@Gusto.com") == "gusto.com"
    assert extract_corporate_domain("not-an-email") is None


def test_normalize_phone_e164_and_invalid():
    assert normalize_phone("(512) 734-2290") == "+15127342290"
    assert normalize_phone("+1 512.734.2290") == "+15127342290"
    assert normalize_phone("123") is None
    assert normalize_phone("") is None


def test_token_sort_ratio_is_order_insensitive():
    assert token_sort_ratio("plumbing joes", "joes plumbing") == pytest.approx(100.0)
    assert token_sort_ratio("joes plumbing", "riverbend dental") < 50


# ---------------------------------------------------------------------------- numpy analytics
def test_weighted_match_scores_dot_product_and_bands():
    similarity = np.array([100.0, 80.0, 50.0, 90.0])
    zip_match = np.array([1, 1, 1, 0])
    phone = np.array([0, 0, 0, 1])
    domain = np.array([0, 0, 0, 1])
    weights = np.array([0.75, 0.15, 0.05, 0.05])

    result = compute_weighted_match_scores(similarity, zip_match, phone, domain, company_threshold=85, weights=weights)

    expected_matrix = np.column_stack([similarity, zip_match * 100.0, phone * 100.0, domain * 100.0])
    np.testing.assert_allclose(result.feature_matrix, expected_matrix)
    np.testing.assert_allclose(result.scores, expected_matrix @ weights)
    np.testing.assert_allclose(result.scores, [90.0, 75.0, 52.5, 77.5])
    assert result.classifications.tolist() == ["AUTO_MATCH", "MANUAL_REVIEW", "NO_MATCH", "MANUAL_REVIEW"]


def test_weighted_match_scores_threshold_moves_band_boundary():
    result = compute_weighted_match_scores([100.0], [1], [0], [0], company_threshold=95)
    assert result.scores[0] == pytest.approx(90.0)
    assert result.classifications[0] == "MANUAL_REVIEW"


def test_weighted_match_scores_rejects_mismatched_lengths():
    with pytest.raises(ValueError):
        compute_weighted_match_scores([90, 80], [1], [0, 0], [0, 0])


def test_score_percentiles():
    pct = score_percentiles(np.arange(0, 101, dtype=float))
    assert pct == {"p25": 25.0, "p50": 50.0, "p75": 75.0, "p95": 95.0}


def test_zscore_flags_injected_click_burst():
    rng = np.random.default_rng(42)
    normal = [f"UA-{i:04d}" for i in range(300) for _ in range(int(rng.integers(1, 4)))]
    bursts = ["UA-BOT1"] * 35 + ["UA-BOT2"] * 28
    frame, stats = detect_engagement_outliers_zscore(pd.Series(normal + bursts))

    counts = frame.set_index("unified_account_id")["touchpoints"].to_numpy(dtype=float)
    expected_z = (counts - counts.mean()) / counts.std()
    np.testing.assert_allclose(frame["z_score"].to_numpy(), np.round(expected_z, 3))
    flagged = set(frame.loc[frame["is_outlier"], "unified_account_id"])
    assert flagged == {"UA-BOT1", "UA-BOT2"}
    assert stats["outliers"] == 2 and frame.loc[frame["is_outlier"], "z_score"].min() > 3.0
    assert (frame.loc[frame["is_outlier"], "anomaly_flag"] == "BOT_OR_SPIKE_ANOMALY").all()


def test_zscore_constant_counts_has_no_outliers():
    frame, stats = detect_engagement_outliers_zscore(["A", "B", "C"])
    assert stats["outliers"] == 0 and (frame["z_score"] == 0).all()


# ---------------------------------------------------------------------------- matching
def test_tier2_links_freemail_signup_to_active_client_same_zip(joes_reference):
    leads = _leads([{"lead_id": "L-1", "email": "owner@gmail.com", "company_name": "Joes Plumbing", "zip_code": "78701"}])
    records = build_unified_frame(_engagement([]).iloc[0:0], leads)
    resolved, _, account_map, summary = resolve_entities(records, joes_reference, company_threshold=85)
    row = resolved.iloc[0]
    assert row["corp_domain"] is None
    assert row["match_tier"] == "TIER_2_FUZZY"
    assert row["matched_account_id"] == "ACC-1"
    assert row["match_confidence"] >= 85
    assert row["unified_account_id"] == account_map["ACC-1"]
    assert summary.tier2_auto == 1


def test_tier2_requires_same_zip(joes_reference):
    leads = _leads([{"lead_id": "L-1", "email": "owner@gmail.com", "company_name": "Joes Plumbing", "zip_code": "10001"}])
    resolved, *_ = resolve_entities(build_unified_frame(_engagement([]).iloc[0:0], leads), joes_reference)
    assert resolved.iloc[0]["matched_account_id"] is None
    assert resolved.iloc[0]["match_tier"] == "UNMATCHED"


def test_tier1_precedence_email_domain_phone(joes_reference):
    eng = _engagement([
        {"event_id": "E-1", "email": "joe@joesplumbing.com", "company_name": "Totally Different Name"},
        {"event_id": "E-2", "email": "hr@joesplumbing.com", "company_name": "JP Services"},
        {"event_id": "E-3", "email": "joe.r@yahoo.com", "company_name": "JP", "phone": "512-734-2290"},
    ])
    resolved, *_ = resolve_entities(build_unified_frame(eng, _leads([]).iloc[0:0]), joes_reference)
    assert resolved["match_tier"].tolist() == ["TIER_1_EMAIL", "TIER_1_DOMAIN", "TIER_1_PHONE"]
    assert set(resolved["matched_account_id"]) == {"ACC-1"}
    assert resolved["unified_account_id"].nunique() == 1


def test_buying_committee_grouping_across_sources(joes_reference):
    eng = _engagement([
        {"event_id": "E-1", "email": "hr@brightlinehvac.com", "company_name": "Brightline HVAC LLC", "zip_code": "60601"},
        {"event_id": "E-2", "email": "cfo@brightlinehvac.com", "company_name": "Brightline HVAC, Inc.", "zip_code": "60601",
         "utm_campaign": "2026q2_smb_payroll_switch"},
    ])
    leads = _leads([{"lead_id": "L-1", "email": "brightline.owner@gmail.com", "company_name": "Brightline HVAC", "zip_code": "60601"}])
    resolved, *_ = resolve_entities(build_unified_frame(eng, leads), joes_reference)
    assert resolved["unified_account_id"].nunique() == 1
    again, *_ = resolve_entities(build_unified_frame(eng, leads), joes_reference)
    assert again["unified_account_id"].tolist() == resolved["unified_account_id"].tolist()  # deterministic


# ---------------------------------------------------------------------------- reconciliation rules
def test_active_client_leakage_and_suppression_breach(joes_reference):
    eng = _engagement([
        {"event_id": "E-1", "email": "joe@joesplumbing.com", "company_name": "Joe's Plumbing LLC", "zip_code": "78701"},
        {"event_id": "E-2", "email": "owner@gmail.com", "company_name": "Joes Plumbing, Inc.", "zip_code": "78701"},
        {"event_id": "E-3", "email": "joe@joesplumbing.com", "event_type": "tax_calc_download", "zip_code": "78701"},
        {"event_id": "E-4", "email": "owner@quiethoursbakery.com", "company_name": "Quiet Hours Bakery", "zip_code": "30301"},
        {"event_id": "E-5", "email": "sam@newprospect.com", "company_name": "New Prospect Roofing", "zip_code": "78701"},
    ])
    result = run_reconciliation(eng, _leads([]).iloc[0:0], joes_reference)
    flags = result.records.set_index("record_id")["recon_flags"]
    assert flags["E-1"] == ACTIVE_CLIENT_LEAKAGE
    assert flags["E-2"] == ACTIVE_CLIENT_LEAKAGE  # Tier 2 fuzzy: freemail + name variant + same ZIP
    assert flags["E-3"] == CLEAN_RECONCILED  # not an acquisition email_send
    assert flags["E-4"] == SUPPRESSION_COMPLIANCE_BREACH
    assert flags["E-5"] == CLEAN_RECONCILED
    assert result.kpis["client_suppression_accuracy_pct"] == pytest.approx(25.0)


def test_partner_attribution_conflict_cpa_precedence(joes_reference):
    leads = _leads([
        {"lead_id": "L-CPA", "submitted_at": "2026-05-01 09:00:00", "email": "cfo@harborlogistics.com",
         "company_name": "Harbor Logistics LLC", "zip_code": "33101", "lead_channel": "CPA_Partner_Portal",
         "cpa_partner_id": "CPA-48213", "utm_source": "cpa_portal"},
        {"lead_id": "L-LI", "submitted_at": "2026-05-05 16:30:00", "email": "hr@harborlogistics.com",
         "company_name": "Harbor Logistics", "zip_code": "33101", "lead_channel": "LinkedIn_Ads"},
        {"lead_id": "L-G2-LATE", "submitted_at": "2026-06-20 12:00:00", "email": "ops@harborlogistics.com",
         "company_name": "Harbor Logistics Inc", "zip_code": "33101", "lead_channel": "G2_Intent", "utm_source": "g2"},
        {"lead_id": "L-NOID", "submitted_at": "2026-05-02 09:00:00", "email": "a@summitroofing.com",
         "company_name": "Summit Roofing", "zip_code": "33101", "lead_channel": "CPA_Partner_Portal", "cpa_partner_id": ""},
        {"lead_id": "L-NOID-PAID", "submitted_at": "2026-05-03 09:00:00", "email": "b@summitroofing.com",
         "company_name": "Summit Roofing", "zip_code": "33101", "lead_channel": "G2_Intent", "utm_source": "g2"},
    ])
    result = run_reconciliation(_engagement([]).iloc[0:0], leads, joes_reference)
    rec = result.records.set_index("record_id")
    assert rec.loc["L-CPA", "recon_flags"] == PARTNER_ATTRIBUTION_CONFLICT
    assert rec.loc["L-LI", "recon_flags"] == PARTNER_ATTRIBUTION_CONFLICT
    assert rec.loc["L-LI", "attributed_channel"] == "CPA_Partner_Portal"
    assert rec.loc["L-LI", "attributed_cpa_partner_id"] == "CPA-48213"
    assert rec.loc["L-G2-LATE", "recon_flags"] == DUPLICATE_ACCOUNT_BLOAT  # outside the 7-day window
    assert PARTNER_ATTRIBUTION_CONFLICT not in rec.loc["L-NOID-PAID", "recon_flags"]  # no valid partner id
    assert len(result.conflicts) == 1
    conflict = result.conflicts.iloc[0]
    assert conflict["paid_channel"] == "LinkedIn_Ads" and conflict["days_apart"] == pytest.approx(4.31, abs=0.01)


def test_campaign_taxonomy_drift_rules(joes_reference):
    eng = _engagement([
        {"event_id": "E-ok", "email": "a@x1.com", "event_type": "demo_request"},
        {"event_id": "E-missing", "email": "b@x2.com", "event_type": "demo_request", "utm_segment": ""},
        {"event_id": "E-invalid", "email": "c@x3.com", "event_type": "demo_request", "utm_segment": "SMB"},
        {"event_id": "E-malformed", "email": "d@x4.com", "event_type": "demo_request", "utm_campaign": "Q3 Tax Season!!"},
        {"event_id": "E-mismatch", "email": "e@x5.com", "event_type": "demo_request", "utm_segment": "enterprise"},
    ])
    rec = run_reconciliation(eng, _leads([]).iloc[0:0], joes_reference).records.set_index("record_id")
    assert rec.loc["E-ok", "recon_flags"] == CLEAN_RECONCILED
    for rid in ["E-missing", "E-invalid", "E-malformed", "E-mismatch"]:
        assert rec.loc[rid, "recon_flags"] == CAMPAIGN_TAXONOMY_DRIFT, rid


# ---------------------------------------------------------------------------- end-to-end
@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    raw = tmp_path_factory.mktemp("raw")
    generate_all(raw)
    return load_raw(raw)


def test_generator_shapes_and_anomaly_rates(generated):
    engagement, leads, suppression = generated
    assert len(engagement) == len(leads) == len(suppression) == 2500
    seg_bad = ~engagement["utm_segment"].isin(["smb", "mid_market", "enterprise"])
    assert 0.03 <= seg_bad.mean() <= 0.10
    assert {"CPA_Partner_Portal", "LinkedIn_Ads", "G2_Intent"} == set(leads["lead_channel"])
    assert engagement["zip_code"].str.match(r"^\d{5}$|^$").all()  # leading zeros preserved


def test_generator_is_deterministic(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    generate_all(a)
    generate_all(b)
    for name in ["campaign_engagement_logs.csv", "partner_and_paid_leads.csv", "active_client_and_suppression_list.csv"]:
        assert (a / name).read_bytes() == (b / name).read_bytes()


def test_end_to_end_pipeline_detects_injected_anomalies(generated, tmp_path):
    from src.audit_reporter import write_all_reports

    engagement, leads, suppression = generated
    result = run_reconciliation(engagement, leads, suppression, company_threshold=85)
    k = result.kpis
    assert k["spike_outliers_flagged"] == 15
    assert 2.0 <= k["active_client_leakage_pct_of_sends"] <= 4.0
    assert k["partner_conflicts_resolved"] >= 100
    assert result.flag_counts[SUPPRESSION_COMPLIANCE_BREACH] > 0
    assert result.flag_counts[DUPLICATE_ACCOUNT_BLOAT] > 0
    assert k["buying_committee_accounts"] > 100

    docs = tmp_path / "docs"
    paths = write_all_reports(result, tmp_path / "out", meta={"generated_at": "test"}, docs_dir=docs)
    from openpyxl import load_workbook

    wb = load_workbook(paths["excel"], read_only=True)
    assert wb.sheetnames == ["Executive_Scorecard", "Suppress_Existing_Clients", "Partner_Attribution_Conflicts",
                             "UTM_Taxonomy_Errors", "Unified_Account_Map"]
    payload = json.loads(Path(paths["dashboard_json"]).read_text())
    assert 0 < len(payload["exceptions"]) <= 500
    assert {r["primary_flag"] for r in payload["exceptions"]} >= {ACTIVE_CLIENT_LEAKAGE, PARTNER_ATTRIBUTION_CONFLICT}
    assert set(payload["confidence"]["percentiles"]) == {"p25", "p50", "p75", "p95"}
    assert "Executive KPIs" in Path(paths["markdown"]).read_text()
