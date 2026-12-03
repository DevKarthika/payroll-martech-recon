"""Synchronized audit outputs: Excel workbook, Markdown executive summary, GitHub Pages JSON."""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from src import __version__
from src.recon_engine import (
    ACTIVE_CLIENT_LEAKAGE,
    ALL_FLAGS,
    BOT_OR_SPIKE_ANOMALY,
    CAMPAIGN_TAXONOMY_DRIFT,
    CLEAN_RECONCILED,
    DUPLICATE_ACCOUNT_BLOAT,
    FLAG_SEVERITY,
    PARTNER_ATTRIBUTION_CONFLICT,
    SUPPRESSION_COMPLIANCE_BREACH,
    ReconResult,
)

logger = logging.getLogger(__name__)

EXCEL_FILENAME = "payroll_recon_audit.xlsx"
MARKDOWN_FILENAME = "recon_audit_report.md"
DASHBOARD_JSON = Path("docs/data/dashboard_data.json")
DASHBOARD_HTML = Path("docs/index.html")
MAX_EXCEPTION_ROWS = 500

HEADER_FILL = PatternFill("solid", start_color="1F3A5F", end_color="1F3A5F")
HEADER_FONT = Font(bold=True, color="FFFFFF")
SECTION_FILL = PatternFill("solid", start_color="E8EEF6", end_color="E8EEF6")
THIN = Side(style="thin", color="C9D3E0")

FLAG_DESCRIPTIONS = {
    SUPPRESSION_COMPLIANCE_BREACH: "email_send to a GLOBAL_UNSUBSCRIBE / DO_NOT_CONTACT account",
    ACTIVE_CLIENT_LEAKAGE: "Acquisition email_send to an ACTIVE_PAYROLL_CLIENT",
    BOT_OR_SPIKE_ANOMALY: "Account touchpoints with z-score > 3.0 (NumPy)",
    PARTNER_ATTRIBUTION_CONFLICT: "CPA partner lead + paid lead within 7 days (CPA wins)",
    DUPLICATE_ACCOUNT_BLOAT: "Extra contact from an existing account counted as net-new",
    CAMPAIGN_TAXONOMY_DRIFT: "Missing/invalid utm_segment or malformed utm_campaign",
    CLEAN_RECONCILED: "Passed every check",
}
RECOMMENDED_ACTIONS = {
    ACTIVE_CLIENT_LEAKAGE: "Add account to acquisition suppression segment; route to CSM",
    SUPPRESSION_COMPLIANCE_BREACH: "Stop sends immediately; audit list sync; log for compliance",
    "EXISTING_CLIENT_INBOUND": "Existing client re-submitted via paid channel; route to Account Management, exclude from net-new",
}


# --------------------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------------------
def _fmt_ts(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)) or pd.isna(value):
        return ""
    return pd.Timestamp(value).strftime("%Y-%m-%d %H:%M:%S")


def _json_safe(value):
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, np.ndarray):
        return [_json_safe(v) for v in value.tolist()]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return None if math.isnan(float(value)) else round(float(value), 4)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (pd.Timestamp, datetime)):
        return _fmt_ts(value)
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    return value


def describe_exception(row: pd.Series) -> str:
    """Human-readable reason for the record's primary flag."""
    flag = row["primary_flag"]
    if flag in (ACTIVE_CLIENT_LEAKAGE, SUPPRESSION_COMPLIANCE_BREACH):
        return (
            f"email_send matched {row['suppression_account_id']} ({row['suppression_company_name']}, "
            f"{row['suppression_status']}) via {row['match_tier']}"
        )
    if flag == BOT_OR_SPIKE_ANOMALY:
        return f"Account z-score {row['engagement_z_score']:.2f} on touchpoint volume"
    if flag == PARTNER_ATTRIBUTION_CONFLICT:
        if row["lead_channel"] == "CPA_Partner_Portal":
            return f"CPA referral {row['cpa_partner_id']} kept as attributed source"
        return f"Paid {row['lead_channel']} lead re-attributed to {row['attributed_cpa_partner_id']} (CPA precedence)"
    if flag == DUPLICATE_ACCOUNT_BLOAT:
        return f"Lead #{int(row['lead_sequence'])} for the same unified account"
    if flag == CAMPAIGN_TAXONOMY_DRIFT:
        return row["taxonomy_issue"]
    return ""


def select_exception_rows(records: pd.DataFrame, limit: int = MAX_EXCEPTION_ROWS) -> pd.DataFrame:
    """Balanced sample of flagged rows: every discrepancy type is represented, rare types in full."""
    flagged = records[records["primary_flag"] != CLEAN_RECONCILED]
    groups = {flag: flagged[flagged["primary_flag"] == flag] for flag in FLAG_SEVERITY}
    order = sorted(groups, key=lambda f: len(groups[f]))
    remaining, chosen = limit, []
    for i, flag in enumerate(order):
        quota = remaining // (len(order) - i)
        part = groups[flag].sort_values(["timestamp", "record_id"]).head(quota)
        chosen.append(part)
        remaining -= len(part)
    if not chosen:
        return flagged.head(0)
    out = pd.concat(chosen)
    severity = {f: i for i, f in enumerate(FLAG_SEVERITY)}
    return out.assign(_sev=out["primary_flag"].map(severity)).sort_values(["_sev", "timestamp", "record_id"]).drop(columns="_sev")


# --------------------------------------------------------------------------------------
# Frames for the individual outputs
# --------------------------------------------------------------------------------------
def scorecard_frame(result: ReconResult) -> pd.DataFrame:
    k, ms = result.kpis, result.match_summary
    rows = [
        ("Volume", "Total events processed", k["total_events_processed"], "engagement events + lead captures"),
        ("Volume", "Engagement events", k["engagement_events"], "campaign_engagement_logs.csv"),
        ("Volume", "Lead captures", k["lead_captures"], "partner_and_paid_leads.csv"),
        ("Identity", "Unique SMB accounts resolved", k["unique_smb_accounts_resolved"], "unified_account_id clusters"),
        ("Identity", "Buying-committee accounts (2+ contacts)", k["buying_committee_accounts"], ""),
        ("Identity", "Tier 1 matches (email / domain / phone)", f"{ms.tier1_email} / {ms.tier1_domain} / {ms.tier1_phone}", "deterministic"),
        ("Identity", "Tier 2 fuzzy auto-matches", ms.tier2_auto, f"composite >= {result.company_threshold}"),
        ("Identity", "Tier 2 manual-review queue", ms.tier2_manual_review, f"70 <= composite < {result.company_threshold}"),
        ("Compliance", "Email sends audited", k["email_sends"], ""),
        ("Compliance", "Client suppression accuracy %", k["client_suppression_accuracy_pct"], "1 - suppressed sends / sends"),
        ("Compliance", "Active-client leakage % of sends", k["active_client_leakage_pct_of_sends"], ""),
        ("Attribution", "Partner conflicts resolved (CPA precedence)", k["partner_conflicts_resolved"], f"{k['partner_conflict_accounts']} accounts"),
        ("Attribution", "Duplicate net-new leads", k["duplicate_net_new_leads"], ""),
        ("Attribution", "Existing clients re-entering as leads", k["existing_client_inbound_leads"], "informational"),
        ("Analytics", "NumPy spike outliers flagged", k["spike_outliers_flagged"], f"z > {result.outlier_stats['threshold']}"),
        ("Analytics", "Touchpoints per account mean / std", f"{result.outlier_stats['mean']} / {result.outlier_stats['std']}", ""),
        ("Analytics", "Taxonomy error rate %", k["taxonomy_error_rate_pct"], ""),
    ]
    rows += [("Confidence", f"Match confidence {p.upper()}", v, "np.percentile") for p, v in result.confidence_percentiles.items()]
    rows += [("Discrepancies", flag, result.flag_counts[flag], FLAG_DESCRIPTIONS[flag]) for flag in ALL_FLAGS]
    return pd.DataFrame(rows, columns=["Section", "Metric", "Value", "Notes"])


def suppression_frame(records: pd.DataFrame) -> pd.DataFrame:
    mask = records["primary_flag"].isin([ACTIVE_CLIENT_LEAKAGE, SUPPRESSION_COMPLIANCE_BREACH]) | records[
        "recon_flags"
    ].str.contains(f"{ACTIVE_CLIENT_LEAKAGE}|{SUPPRESSION_COMPLIANCE_BREACH}")
    mask |= records["is_existing_client_inbound"]
    df = records[mask].copy()
    df["finding"] = np.where(
        df["is_existing_client_inbound"],
        "EXISTING_CLIENT_INBOUND",
        np.where(df["recon_flags"].str.contains(SUPPRESSION_COMPLIANCE_BREACH), SUPPRESSION_COMPLIANCE_BREACH, ACTIVE_CLIENT_LEAKAGE),
    )
    df["recommended_action"] = df["finding"].map(RECOMMENDED_ACTIONS)
    cols = [
        "finding", "record_source", "record_id", "timestamp", "event_type", "lead_channel", "email", "full_name",
        "company_name", "zip_code", "suppression_account_id", "suppression_company_name", "suppression_status",
        "match_tier", "match_confidence", "utm_campaign", "unified_account_id", "recommended_action",
    ]
    order = {SUPPRESSION_COMPLIANCE_BREACH: 0, ACTIVE_CLIENT_LEAKAGE: 1, "EXISTING_CLIENT_INBOUND": 2}
    return df.assign(_o=df["finding"].map(order)).sort_values(["_o", "timestamp"])[cols]


def taxonomy_frame(records: pd.DataFrame) -> pd.DataFrame:
    df = records[records["recon_flags"].str.contains(CAMPAIGN_TAXONOMY_DRIFT)]
    cols = ["record_source", "record_id", "timestamp", "event_type", "lead_channel", "email", "company_name",
            "utm_source", "utm_medium", "utm_campaign", "utm_segment", "taxonomy_issue", "unified_account_id"]
    return df.sort_values("timestamp")[cols]


# --------------------------------------------------------------------------------------
# Excel
# --------------------------------------------------------------------------------------
def _write_sheet(wb: Workbook, title: str, df: pd.DataFrame, first: bool = False) -> None:
    ws = wb.active if first else wb.create_sheet()
    ws.title = title
    headers = list(df.columns)
    ws.append(headers)
    for row in df.itertuples(index=False):
        values = []
        for v in row:
            if isinstance(v, pd.Timestamp):
                values.append(None if pd.isna(v) else v.to_pydatetime())
            elif v is None or (isinstance(v, float) and math.isnan(v)):
                values.append(None)
            elif isinstance(v, (np.integer,)):
                values.append(int(v))
            elif isinstance(v, (np.floating,)):
                values.append(float(v))
            elif isinstance(v, (np.bool_, bool)):
                values.append("TRUE" if v else "FALSE")
            else:
                values.append(v)
        ws.append(values)

    for cell in ws[1]:
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=False)
        cell.border = Border(bottom=THIN)
    ws.freeze_panes = "A2"
    if len(df):
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(df) + 1}"

    for idx, header in enumerate(headers, start=1):
        sample = df.iloc[:, idx - 1].head(2000)
        lengths = sample.map(lambda v: len(_fmt_ts(v)) if isinstance(v, pd.Timestamp) else len(str(v)) if v is not None else 0)
        width = max([len(str(header))] + lengths.tolist()) + 2
        ws.column_dimensions[get_column_letter(idx)].width = min(max(width, 10), 60)
        if len(df) and pd.api.types.is_datetime64_any_dtype(df.iloc[:, idx - 1]):
            for cell in ws.iter_cols(min_col=idx, max_col=idx, min_row=2):
                for c in cell:
                    c.number_format = "yyyy-mm-dd hh:mm:ss"


def write_excel(result: ReconResult, output_dir: Path) -> Path:
    path = output_dir / EXCEL_FILENAME
    wb = Workbook()
    scorecard = scorecard_frame(result)
    scorecard["Value"] = scorecard["Value"].astype(str)
    _write_sheet(wb, "Executive_Scorecard", scorecard, first=True)
    ws = wb["Executive_Scorecard"]
    previous = None
    for row in ws.iter_rows(min_row=2):
        if row[0].value != previous:
            for c in row:
                c.fill = SECTION_FILL
            row[0].font = Font(bold=True)
            previous = row[0].value

    _write_sheet(wb, "Suppress_Existing_Clients", suppression_frame(result.records))
    _write_sheet(wb, "Partner_Attribution_Conflicts", result.conflicts)
    _write_sheet(wb, "UTM_Taxonomy_Errors", taxonomy_frame(result.records))
    _write_sheet(wb, "Unified_Account_Map", result.account_map)
    wb.save(path)
    return path


# --------------------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------------------
def _md_table(df: pd.DataFrame) -> str:
    def cell(v) -> str:
        text = _fmt_ts(v) if isinstance(v, pd.Timestamp) else ("" if v is None or (isinstance(v, float) and math.isnan(v)) else str(v))
        return text.replace("|", "\\|").replace("\n", " ")

    header = "| " + " | ".join(df.columns) + " |"
    sep = "| " + " | ".join("---" for _ in df.columns) + " |"
    body = ["| " + " | ".join(cell(v) for v in row) + " |" for row in df.itertuples(index=False)]
    return "\n".join([header, sep, *body])


def write_markdown(result: ReconResult, output_dir: Path, meta: dict) -> Path:
    k, ms = result.kpis, result.match_summary
    total = k["total_events_processed"]
    flags = pd.DataFrame(
        [(f, result.flag_counts[f], f"{100 * result.flag_counts[f] / total:.1f}%", FLAG_DESCRIPTIONS[f]) for f in ALL_FLAGS],
        columns=["Recon flag", "Records", "Share", "Rule"],
    )
    tiers = pd.DataFrame(
        [
            ("Tier 1 - exact email", ms.tier1_email),
            ("Tier 1 - corporate domain", ms.tier1_domain),
            ("Tier 1 - E.164 phone", ms.tier1_phone),
            ("Tier 2 - fuzzy company + ZIP (auto)", ms.tier2_auto),
            ("Tier 2 - manual review", ms.tier2_manual_review),
            ("No reference match (prospect)", ms.unmatched),
        ],
        columns=["Match tier", "Records"],
    )
    pct = pd.DataFrame([result.confidence_percentiles]).rename(columns=str.upper)
    supp = suppression_frame(result.records)
    supp_top = supp[supp["finding"] != "EXISTING_CLIENT_INBOUND"][
        ["finding", "record_id", "email", "company_name", "suppression_company_name", "match_tier"]
    ].head(10)
    conflicts = result.conflicts[["company_name", "cpa_partner_id", "paid_channel", "days_apart", "attributed_channel"]].head(10)
    outliers = result.outliers[result.outliers["is_outlier"]][["unified_account_id", "touchpoints", "z_score"]]
    channels = result.channel_attribution

    md = f"""# Payroll Martech Reconciliation - Audit Report

_Run: {meta['generated_at']} | Fuzzy company threshold: {result.company_threshold} | Spike z-threshold: {result.outlier_stats['threshold']} | Pipeline v{__version__}_

## Executive KPIs

| KPI | Value |
| --- | --- |
| Total events processed | {k['total_events_processed']:,} |
| Unique SMB accounts resolved | {k['unique_smb_accounts_resolved']:,} |
| Buying-committee accounts (2+ contacts) | {k['buying_committee_accounts']:,} |
| Client suppression accuracy | {k['client_suppression_accuracy_pct']}% of {k['email_sends']:,} email sends |
| Partner conflicts resolved (CPA precedence) | {k['partner_conflicts_resolved']:,} |
| NumPy spike outliers flagged | {k['spike_outliers_flagged']} accounts |
| Duplicate net-new leads | {k['duplicate_net_new_leads']:,} |
| Clean reconciled records | {k['clean_reconciled_pct']}% |

## Discrepancy Breakdown

{_md_table(flags)}

_A record can carry more than one flag, so the flag counts can add up to more than the record total._

## Identity Resolution

{_md_table(tiers)}

**Match confidence percentiles (records with a same-ZIP or Tier 1 candidate):**

{_md_table(pct)}

## Suppression Compliance - Top Findings

{_md_table(supp_top) if len(supp_top) else '_No suppression findings._'}

Full list: `Suppress_Existing_Clients` tab ({len(supp):,} rows, incl. {k['existing_client_inbound_leads']} existing clients re-entering via paid channels).

## CPA Partner Attribution Conflicts (first 10 of {len(result.conflicts):,})

{_md_table(conflicts) if len(conflicts) else '_No conflicts._'}

## Channel Attribution After Conflict Resolution

{_md_table(channels)}

## Engagement Spike Outliers (z > {result.outlier_stats['threshold']})

Mean touchpoints per account: **{result.outlier_stats['mean']}**, std: **{result.outlier_stats['std']}**.

{_md_table(outliers) if len(outliers) else '_No outliers._'}

---
_Generated by `run_recon.py`. Workbook: `{EXCEL_FILENAME}`. Dashboard payload: `docs/data/dashboard_data.json`._
"""
    path = output_dir / MARKDOWN_FILENAME
    path.write_text(md, encoding="utf-8")
    return path


# --------------------------------------------------------------------------------------
# GitHub Pages JSON
# --------------------------------------------------------------------------------------
def build_dashboard_payload(result: ReconResult, meta: dict) -> dict:
    ms = result.match_summary
    exceptions = select_exception_rows(result.records)
    rows = []
    for _, row in exceptions.iterrows():
        rows.append(
            {
                "record_id": row["record_id"],
                "source": row["record_source"],
                "timestamp": _fmt_ts(row["timestamp"]),
                "unified_account_id": row["unified_account_id"],
                "company_name": row["company_name"],
                "email": row["email"],
                "primary_flag": row["primary_flag"],
                "flags": row["recon_flags"].split("|"),
                "detail": describe_exception(row),
                "event_or_channel": row["lead_channel"] or row["event_type"],
                "match_tier": row["match_tier"],
                "match_confidence": row["match_confidence"],
                "suppression_status": row["suppression_status"],
                "utm_campaign": row["utm_campaign"],
                "utm_segment": row["utm_segment"],
            }
        )
    bands = pd.Series(result.records["match_band"]).value_counts()
    payload = {
        "meta": {**meta, "pipeline_version": __version__, "company_threshold": result.company_threshold,
                 "z_threshold": result.outlier_stats["threshold"], "fuzzy_backend": ms.fuzzy_backend,
                 "phone_backend": ms.phone_backend, "exception_rows_exported": len(rows)},
        "kpis": result.kpis,
        "flag_counts": {f: result.flag_counts[f] for f in ALL_FLAGS},
        "flag_descriptions": FLAG_DESCRIPTIONS,
        "match_tiers": {
            "TIER_1_EMAIL": ms.tier1_email, "TIER_1_DOMAIN": ms.tier1_domain, "TIER_1_PHONE": ms.tier1_phone,
            "TIER_2_FUZZY": ms.tier2_auto, "TIER_2_REVIEW": ms.tier2_manual_review, "UNMATCHED": ms.unmatched,
        },
        "confidence": {
            "histogram": result.confidence_histogram,
            "percentiles": result.confidence_percentiles,
            "bands": {b: int(bands.get(b, 0)) for b in ["AUTO_MATCH", "MANUAL_REVIEW", "NO_MATCH", "NO_CANDIDATE"]},
            "scored_records": int(len(ms.scored_confidences)),
        },
        "outliers": {
            "stats": result.outlier_stats,
            "top_accounts": result.outliers.head(25).to_dict(orient="records"),
        },
        "channel_attribution": result.channel_attribution.to_dict(orient="records"),
        "exceptions": rows,
    }
    return _json_safe(payload)


def write_dashboard_json(payload: dict, path: Path = DASHBOARD_JSON) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
    return path


def embed_fallback_snapshot(payload: dict, html_path: Path = DASHBOARD_HTML) -> bool:
    """Refresh the embedded JSON snapshot in ``docs/index.html`` so ``file://`` viewing matches the run."""
    if not html_path.exists():
        return False
    html = html_path.read_text(encoding="utf-8")
    pattern = re.compile(r'(<script id="fallback-data" type="application/json">)(.*?)(</script>)', re.DOTALL)
    if not pattern.search(html):
        return False
    snapshot = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    html = pattern.sub(lambda m: m.group(1) + snapshot + m.group(3), html, count=1)
    html_path.write_text(html, encoding="utf-8")
    return True


def write_all_reports(result: ReconResult, output_dir: str | Path, meta: dict | None = None,
                      docs_dir: str | Path = "docs") -> dict[str, Path]:
    """Write the Excel workbook, Markdown summary and GitHub Pages JSON (+ HTML snapshot)."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    meta = dict(meta or {})
    meta.setdefault("generated_at", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))
    docs = Path(docs_dir)
    paths = {
        "excel": write_excel(result, out),
        "markdown": write_markdown(result, out, meta),
    }
    payload = build_dashboard_payload(result, meta)
    paths["dashboard_json"] = write_dashboard_json(payload, docs / "data" / "dashboard_data.json")
    if embed_fallback_snapshot(payload, docs / "index.html"):
        paths["dashboard_html"] = docs / "index.html"
    return paths
