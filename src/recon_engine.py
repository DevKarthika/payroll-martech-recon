"""Discrepancy classification and compliance auditing over unified marketing records.

Every engagement event and lead is evaluated against explicit operational rules. A record can
carry several flags (``recon_flags``, pipe-delimited); ``primary_flag`` is the most severe one,
and records with no flags are ``CLEAN_RECONCILED``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src.b2b_matcher import MatchSummary, resolve_entities
from src.numpy_analytics import (
    detect_engagement_outliers_zscore,
    score_histogram,
    score_percentiles,
)

logger = logging.getLogger(__name__)

ACTIVE_CLIENT_LEAKAGE = "ACTIVE_CLIENT_LEAKAGE"
SUPPRESSION_COMPLIANCE_BREACH = "SUPPRESSION_COMPLIANCE_BREACH"
PARTNER_ATTRIBUTION_CONFLICT = "PARTNER_ATTRIBUTION_CONFLICT"
CAMPAIGN_TAXONOMY_DRIFT = "CAMPAIGN_TAXONOMY_DRIFT"
DUPLICATE_ACCOUNT_BLOAT = "DUPLICATE_ACCOUNT_BLOAT"
BOT_OR_SPIKE_ANOMALY = "BOT_OR_SPIKE_ANOMALY"
CLEAN_RECONCILED = "CLEAN_RECONCILED"

#: Most severe first; drives ``primary_flag``.
FLAG_SEVERITY: tuple[str, ...] = (
    SUPPRESSION_COMPLIANCE_BREACH,
    ACTIVE_CLIENT_LEAKAGE,
    BOT_OR_SPIKE_ANOMALY,
    PARTNER_ATTRIBUTION_CONFLICT,
    DUPLICATE_ACCOUNT_BLOAT,
    CAMPAIGN_TAXONOMY_DRIFT,
)
ALL_FLAGS: tuple[str, ...] = FLAG_SEVERITY + (CLEAN_RECONCILED,)

VALID_SEGMENTS: frozenset[str] = frozenset({"smb", "mid_market", "enterprise"})
#: Campaign naming convention: ``<yyyy>q<1-4>_<segment>_<theme>`` e.g. ``2026q1_smb_tax_season_w2``.
CAMPAIGN_PATTERN = re.compile(r"^(?P<year>\d{4})q(?P<quarter>[1-4])_(?P<segment>smb|mid_market|enterprise)_(?P<theme>[a-z0-9]+(?:_[a-z0-9]+)*)$")
CPA_PARTNER_ID_PATTERN = re.compile(r"^CPA-\d{5}$")
PAID_CHANNELS: frozenset[str] = frozenset({"LinkedIn_Ads", "G2_Intent"})
CPA_CHANNEL = "CPA_Partner_Portal"
ATTRIBUTION_WINDOW = pd.Timedelta(days=7)
SUPPRESSION_PRIORITY = {"DO_NOT_CONTACT": 3, "GLOBAL_UNSUBSCRIBE": 2, "ACTIVE_PAYROLL_CLIENT": 1}

UNIFIED_COLUMNS = [
    "record_source", "record_id", "timestamp", "email", "full_name", "company_name", "phone", "zip_code",
    "employee_count_tier", "event_type", "lead_channel", "cpa_partner_id",
    "utm_source", "utm_medium", "utm_campaign", "utm_segment",
]


@dataclass
class ReconResult:
    """Everything the reporters need from one reconciliation run."""

    records: pd.DataFrame
    conflicts: pd.DataFrame
    account_map: pd.DataFrame
    outliers: pd.DataFrame
    outlier_stats: dict
    match_summary: MatchSummary
    confidence_percentiles: dict
    confidence_histogram: dict
    kpis: dict
    flag_counts: dict
    channel_attribution: pd.DataFrame
    company_threshold: int
    run_metadata: dict = field(default_factory=dict)


# --------------------------------------------------------------------------------------
# Input shaping
# --------------------------------------------------------------------------------------
def build_unified_frame(engagement: pd.DataFrame, leads: pd.DataFrame) -> pd.DataFrame:
    """Stack engagement events and lead captures into one schema."""
    eng = engagement.rename(columns={"event_id": "record_id"}).assign(
        record_source="ENGAGEMENT", lead_channel="", cpa_partner_id=""
    )
    lds = leads.rename(columns={"lead_id": "record_id", "submitted_at": "timestamp"}).assign(
        record_source="LEAD", event_type="lead_submit", utm_medium="", employee_count_tier=""
    )
    frame = pd.concat([eng.reindex(columns=UNIFIED_COLUMNS), lds.reindex(columns=UNIFIED_COLUMNS)], ignore_index=True)
    frame = frame.fillna("")
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], errors="coerce")
    return frame


# --------------------------------------------------------------------------------------
# Individual rules (pure functions over the unified frame; each returns a boolean mask)
# --------------------------------------------------------------------------------------
def taxonomy_issues(records: pd.DataFrame) -> pd.Series:
    """Describe UTM taxonomy problems per row ('' when the row is compliant)."""

    def check(segment: str, campaign: str) -> str:
        issues = []
        seg = segment if isinstance(segment, str) else ""
        camp = campaign if isinstance(campaign, str) else ""
        if seg == "":
            issues.append("utm_segment missing")
        elif seg not in VALID_SEGMENTS:
            issues.append(f"utm_segment invalid '{seg}'")
        match = CAMPAIGN_PATTERN.match(camp)
        if camp == "":
            issues.append("utm_campaign missing")
        elif match is None:
            issues.append(f"utm_campaign malformed '{camp}'")
        elif seg in VALID_SEGMENTS and match.group("segment") != seg:
            issues.append(f"segment mismatch campaign={match.group('segment')} utm_segment={seg}")
        return "; ".join(issues)

    return pd.Series(
        [check(s, c) for s, c in zip(records["utm_segment"], records["utm_campaign"])], index=records.index
    )


def detect_partner_conflicts(leads: pd.DataFrame, window: pd.Timedelta = ATTRIBUTION_WINDOW) -> pd.DataFrame:
    """Pair CPA-referred leads with paid-channel leads for the same account inside ``window``.

    Only CPA leads with a well-formed ``cpa_partner_id`` are eligible for partner precedence.
    Each paid lead is paired with its *nearest* qualifying CPA lead; the attribution hierarchy
    then credits the CPA partner and demotes the paid touch to an influence touch.
    """
    cpa = leads[
        (leads["lead_channel"] == CPA_CHANNEL) & leads["cpa_partner_id"].astype(str).str.match(CPA_PARTNER_ID_PATTERN)
    ][["unified_account_id", "record_id", "timestamp", "cpa_partner_id", "company_name", "email"]]
    paid = leads[leads["lead_channel"].isin(PAID_CHANNELS)][
        ["unified_account_id", "record_id", "timestamp", "lead_channel", "company_name", "email"]
    ]
    pairs = cpa.merge(paid, on="unified_account_id", suffixes=("_cpa", "_paid"))
    columns = [
        "unified_account_id", "company_name", "cpa_lead_id", "cpa_partner_id", "cpa_email", "cpa_submitted_at",
        "paid_lead_id", "paid_channel", "paid_email", "paid_submitted_at", "days_apart", "attributed_channel",
        "attributed_cpa_partner_id", "resolution",
    ]
    if pairs.empty:
        return pd.DataFrame(columns=columns)
    pairs["gap"] = (pairs["timestamp_paid"] - pairs["timestamp_cpa"]).abs()
    pairs = pairs[pairs["gap"] <= window].sort_values(["record_id_paid", "gap", "record_id_cpa"])
    pairs = pairs.drop_duplicates(subset="record_id_paid", keep="first")
    out = pd.DataFrame(
        {
            "unified_account_id": pairs["unified_account_id"],
            "company_name": pairs["company_name_cpa"],
            "cpa_lead_id": pairs["record_id_cpa"],
            "cpa_partner_id": pairs["cpa_partner_id"],
            "cpa_email": pairs["email_cpa"],
            "cpa_submitted_at": pairs["timestamp_cpa"],
            "paid_lead_id": pairs["record_id_paid"],
            "paid_channel": pairs["lead_channel"],
            "paid_email": pairs["email_paid"],
            "paid_submitted_at": pairs["timestamp_paid"],
            "days_apart": (pairs["gap"].dt.total_seconds() / 86400).round(2),
            "attributed_channel": CPA_CHANNEL,
            "attributed_cpa_partner_id": pairs["cpa_partner_id"],
            "resolution": "CPA_PARTNER_PRECEDENCE: credit partner, demote "
            + pairs["lead_channel"].astype(str)
            + " to influence touch",
        }
    )
    return out.sort_values(["cpa_submitted_at", "paid_lead_id"], ignore_index=True)


# --------------------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------------------
def run_reconciliation(
    engagement: pd.DataFrame,
    leads: pd.DataFrame,
    suppression: pd.DataFrame,
    company_threshold: int = 85,
    z_threshold: float = 3.0,
) -> ReconResult:
    """Resolve identities, score them, apply every reconciliation rule and compute KPIs."""
    unified_input = build_unified_frame(engagement, leads)
    records, ref, account_to_unified, match_summary = resolve_entities(
        unified_input, suppression, company_threshold=company_threshold
    )

    # ---- suppression status at account (unified) level ---------------------------------
    ref = ref.assign(unified_account_id=ref["account_id"].map(account_to_unified))
    ref["status_rank"] = ref["status"].map(SUPPRESSION_PRIORITY).fillna(0)
    ref_by_ua = ref.sort_values(["unified_account_id", "status_rank", "account_id"], ascending=[True, False, True])
    ref_by_ua = ref_by_ua.drop_duplicates("unified_account_id")
    ua_status = dict(zip(ref_by_ua["unified_account_id"], ref_by_ua["status"]))
    ua_account = dict(zip(ref_by_ua["unified_account_id"], ref_by_ua["account_id"]))
    ref_company = dict(zip(ref["account_id"], ref["company_name"]))
    ref_status = dict(zip(ref["account_id"], ref["status"]))

    direct_status = records["matched_account_id"].map(ref_status)
    records["suppression_status"] = direct_status.fillna(records["unified_account_id"].map(ua_status)).fillna("")
    records["suppression_account_id"] = records["matched_account_id"].fillna(
        records["unified_account_id"].map(ua_account)
    ).fillna("")
    records["suppression_company_name"] = records["suppression_account_id"].map(ref_company).fillna("")

    is_engagement = records["record_source"] == "ENGAGEMENT"
    is_lead = records["record_source"] == "LEAD"
    is_email_send = is_engagement & (records["event_type"] == "email_send")

    flags: dict[str, pd.Series] = {}
    flags[ACTIVE_CLIENT_LEAKAGE] = is_email_send & (records["suppression_status"] == "ACTIVE_PAYROLL_CLIENT")
    flags[SUPPRESSION_COMPLIANCE_BREACH] = is_email_send & records["suppression_status"].isin(
        ["GLOBAL_UNSUBSCRIBE", "DO_NOT_CONTACT"]
    )

    # ---- partner attribution ------------------------------------------------------------
    lead_frame = records[is_lead]
    conflicts = detect_partner_conflicts(lead_frame)
    conflict_ids = set(conflicts["cpa_lead_id"]) | set(conflicts["paid_lead_id"])
    flags[PARTNER_ATTRIBUTION_CONFLICT] = is_lead & records["record_id"].isin(conflict_ids)
    records["attributed_channel"] = np.where(is_lead, records["lead_channel"], "")
    records.loc[records["record_id"].isin(set(conflicts["paid_lead_id"])), "attributed_channel"] = CPA_CHANNEL
    partner_for_paid = dict(zip(conflicts["paid_lead_id"], conflicts["attributed_cpa_partner_id"]))
    records["attributed_cpa_partner_id"] = records["record_id"].map(partner_for_paid).fillna(records["cpa_partner_id"])

    # ---- taxonomy -----------------------------------------------------------------------
    records["taxonomy_issue"] = taxonomy_issues(records)
    flags[CAMPAIGN_TAXONOMY_DRIFT] = records["taxonomy_issue"] != ""

    # ---- duplicate net-new leads per unified account ------------------------------------
    lead_order = records[is_lead].sort_values(["unified_account_id", "timestamp", "record_id"])
    lead_rank = lead_order.groupby("unified_account_id").cumcount()
    records["lead_sequence"] = 0
    records.loc[lead_rank.index, "lead_sequence"] = lead_rank + 1
    flags[DUPLICATE_ACCOUNT_BLOAT] = is_lead & (records["lead_sequence"] > 1) & ~flags[PARTNER_ATTRIBUTION_CONFLICT]

    # ---- NumPy z-score spike detection ---------------------------------------------------
    outliers, outlier_stats = detect_engagement_outliers_zscore(
        records.loc[is_engagement, "unified_account_id"], z_threshold=z_threshold
    )
    spike_accounts = set(outliers.loc[outliers["is_outlier"], "unified_account_id"])
    flags[BOT_OR_SPIKE_ANOMALY] = is_engagement & records["unified_account_id"].isin(spike_accounts)
    z_lookup = dict(zip(outliers["unified_account_id"], outliers["z_score"]))
    records["engagement_z_score"] = records["unified_account_id"].map(z_lookup).where(is_engagement)

    # ---- combine flags -------------------------------------------------------------------
    flag_matrix = np.column_stack([flags[f].to_numpy(dtype=bool) for f in FLAG_SEVERITY])
    names = np.array(FLAG_SEVERITY, dtype=object)
    records["recon_flags"] = [
        "|".join(names[row]) if row.any() else CLEAN_RECONCILED for row in flag_matrix
    ]
    first_hit = np.argmax(flag_matrix, axis=1)
    records["primary_flag"] = np.where(flag_matrix.any(axis=1), names[first_hit], CLEAN_RECONCILED)
    records["flag_count"] = flag_matrix.sum(axis=1)
    records["is_existing_client_inbound"] = is_lead & (records["suppression_status"] == "ACTIVE_PAYROLL_CLIENT")

    flag_counts = {f: int(flags[f].sum()) for f in FLAG_SEVERITY}
    flag_counts[CLEAN_RECONCILED] = int((~flag_matrix.any(axis=1)).sum())

    # ---- account map, attribution, KPIs --------------------------------------------------
    account_map = build_account_map(records)
    channel_attribution = build_channel_attribution(records[is_lead])

    email_sends = int(is_email_send.sum())
    suppressed_sends = flag_counts[ACTIVE_CLIENT_LEAKAGE] + flag_counts[SUPPRESSION_COMPLIANCE_BREACH]
    scored = match_summary.scored_confidences
    kpis = {
        "total_events_processed": int(len(records)),
        "engagement_events": int(is_engagement.sum()),
        "lead_captures": int(is_lead.sum()),
        "unique_smb_accounts_resolved": int(records["unified_account_id"].nunique()),
        "buying_committee_accounts": int((account_map["contacts"] >= 2).sum()),
        "email_sends": email_sends,
        "suppressed_email_sends": suppressed_sends,
        "client_suppression_accuracy_pct": round(100.0 * (1 - suppressed_sends / email_sends), 2) if email_sends else 100.0,
        "active_client_leakage_pct_of_sends": round(100.0 * flag_counts[ACTIVE_CLIENT_LEAKAGE] / email_sends, 2) if email_sends else 0.0,
        "partner_conflicts_resolved": int(len(conflicts)),
        "partner_conflict_accounts": int(conflicts["unified_account_id"].nunique()) if len(conflicts) else 0,
        "spike_outliers_flagged": int(outlier_stats["outliers"]),
        "taxonomy_error_rate_pct": round(100.0 * flag_counts[CAMPAIGN_TAXONOMY_DRIFT] / len(records), 2),
        "duplicate_net_new_leads": flag_counts[DUPLICATE_ACCOUNT_BLOAT],
        "existing_client_inbound_leads": int(records["is_existing_client_inbound"].sum()),
        "tier1_matches": match_summary.tier1_total,
        "tier2_auto_matches": match_summary.tier2_auto,
        "tier2_manual_review": match_summary.tier2_manual_review,
        "clean_reconciled_pct": round(100.0 * flag_counts[CLEAN_RECONCILED] / len(records), 2),
    }

    return ReconResult(
        records=records,
        conflicts=conflicts,
        account_map=account_map,
        outliers=outliers,
        outlier_stats=outlier_stats,
        match_summary=match_summary,
        confidence_percentiles=score_percentiles(scored),
        confidence_histogram=score_histogram(scored),
        kpis=kpis,
        flag_counts=flag_counts,
        channel_attribution=channel_attribution,
        company_threshold=company_threshold,
    )


def build_account_map(records: pd.DataFrame) -> pd.DataFrame:
    """One row per unified SMB account: contacts, touchpoints, channels, match and flag summary."""
    tier_rank = {"TIER_1_EMAIL": 6, "TIER_1_DOMAIN": 5, "TIER_1_PHONE": 4, "TIER_2_FUZZY": 3, "TIER_2_REVIEW": 2, "UNMATCHED": 1}
    df = records.assign(
        _tier_rank=records["match_tier"].map(tier_rank).fillna(0),
        _email_key=records["norm_email"].fillna(records["email"].str.lower()),
    )
    grouped = df.groupby("unified_account_id", sort=True)

    def mode_or_first(series: pd.Series) -> str:
        values = series.dropna()
        values = values[values.astype(str) != ""]
        return str(values.mode().iloc[0]) if len(values) else ""

    def joined_unique(series: pd.Series, limit: int = 6) -> str:
        values = sorted({str(v) for v in series.dropna() if str(v)})
        return ", ".join(values[:limit]) + (f" (+{len(values) - limit})" if len(values) > limit else "")

    best = df.sort_values(["unified_account_id", "_tier_rank"], ascending=[True, False]).drop_duplicates("unified_account_id")
    best = best.set_index("unified_account_id")
    flags_per_account = grouped["recon_flags"].agg(
        lambda s: "|".join(sorted({f for v in s for f in v.split("|") if f != CLEAN_RECONCILED})) or CLEAN_RECONCILED
    )
    out = pd.DataFrame(
        {
            "unified_account_id": grouped.size().index,
            "primary_company_name": grouped["company_name"].agg(mode_or_first).to_numpy(),
            "zip_code": grouped["zip5"].agg(mode_or_first).to_numpy(),
            "contacts": grouped["_email_key"].nunique().to_numpy(),
            "contact_emails": grouped["_email_key"].agg(joined_unique).to_numpy(),
            "engagement_events": grouped["record_source"].agg(lambda s: int((s == "ENGAGEMENT").sum())).to_numpy(),
            "lead_captures": grouped["record_source"].agg(lambda s: int((s == "LEAD").sum())).to_numpy(),
            "lead_channels": grouped["lead_channel"].agg(joined_unique).to_numpy(),
            "campaigns": grouped["utm_campaign"].agg(lambda s: joined_unique(s, 4)).to_numpy(),
            "best_match_tier": best["match_tier"].to_numpy(),
            "max_match_confidence": grouped["match_confidence"].max().to_numpy(),
            "suppression_account_id": grouped["suppression_account_id"].agg(mode_or_first).to_numpy(),
            "suppression_status": grouped["suppression_status"].agg(mode_or_first).to_numpy(),
            "account_flags": flags_per_account.to_numpy(),
        }
    )
    return out.sort_values(["contacts", "engagement_events", "unified_account_id"], ascending=[False, False, True], ignore_index=True)


def build_channel_attribution(leads: pd.DataFrame) -> pd.DataFrame:
    """Raw vs post-resolution lead counts per channel (CPA precedence applied)."""
    channels = ["LinkedIn_Ads", "G2_Intent", CPA_CHANNEL]
    raw = leads["lead_channel"].value_counts().reindex(channels, fill_value=0)
    attributed = leads["attributed_channel"].value_counts().reindex(channels, fill_value=0)
    net_new = leads[leads["lead_sequence"] == 1]["attributed_channel"].value_counts().reindex(channels, fill_value=0)
    return pd.DataFrame(
        {
            "channel": channels,
            "raw_leads": raw.to_numpy(dtype=int),
            "attributed_leads": attributed.to_numpy(dtype=int),
            "net_new_accounts": net_new.to_numpy(dtype=int),
            "delta": (attributed - raw).to_numpy(dtype=int),
        }
    )
