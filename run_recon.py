#!/usr/bin/env python3
"""CLI entry point: generate (if needed) -> resolve -> score -> reconcile -> report.

Examples
--------
    python run_recon.py
    python run_recon.py --company-threshold 85
    python run_recon.py --generate-data --company-threshold 90 --output-dir output
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from src.audit_reporter import write_all_reports
from src.generate_payroll_data import (
    ENGAGEMENT_FILE,
    LEADS_FILE,
    SUPPRESSION_FILE,
    generate_all,
    load_raw,
)
from src.recon_engine import ALL_FLAGS, run_reconciliation

PROJECT_ROOT = Path(__file__).resolve().parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
DOCS_DIR = PROJECT_ROOT / "docs"

logger = logging.getLogger("payroll_recon")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reconcile B2B payroll marketing-automation logs, paid/partner leads and suppression lists."
    )
    parser.add_argument("--generate-data", action="store_true", help="force regeneration of the synthetic CSVs")
    parser.add_argument("--company-threshold", type=int, default=85,
                        help="composite confidence needed for a Tier 2 AUTO_MATCH (71-100, default: 85)")
    parser.add_argument("--output-dir", type=str, default="output", help="directory for Excel/Markdown reports")
    parser.add_argument("--z-threshold", type=float, default=3.0, help="z-score above which an account is a spike")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug-level logging")
    args = parser.parse_args(argv)
    if not 71 <= args.company_threshold <= 100:
        parser.error("--company-threshold must be between 71 and 100 (70 is the MANUAL_REVIEW floor)")
    return args


def configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)-22s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
        force=True,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    configure_logging(args.verbose)
    started = time.perf_counter()
    logger.info("run.start company_threshold=%d z_threshold=%.1f output_dir=%s", args.company_threshold, args.z_threshold, args.output_dir)

    required = [RAW_DIR / name for name in (ENGAGEMENT_FILE, LEADS_FILE, SUPPRESSION_FILE)]
    if args.generate_data or not all(p.exists() for p in required):
        reason = "forced by --generate-data" if args.generate_data else "raw CSVs missing"
        logger.info("data.generate reason=%s", reason)
        generate_all(RAW_DIR)

    engagement, leads, suppression = load_raw(RAW_DIR)
    logger.info("data.load engagement_rows=%d lead_rows=%d suppression_rows=%d", len(engagement), len(leads), len(suppression))

    result = run_reconciliation(engagement, leads, suppression, company_threshold=args.company_threshold,
                                z_threshold=args.z_threshold)
    ms = result.match_summary
    logger.info("match.tier1 total=%d email=%d domain=%d phone=%d", ms.tier1_total, ms.tier1_email, ms.tier1_domain, ms.tier1_phone)
    logger.info("match.tier2 auto=%d manual_review=%d unmatched=%d backend=%s/%s", ms.tier2_auto, ms.tier2_manual_review,
                ms.unmatched, ms.fuzzy_backend, ms.phone_backend)
    logger.info("match.confidence %s", " ".join(f"{k}={v}" for k, v in result.confidence_percentiles.items()))
    logger.info("accounts.unified unique=%d buying_committees=%d", result.kpis["unique_smb_accounts_resolved"],
                result.kpis["buying_committee_accounts"])
    s = result.outlier_stats
    logger.info("numpy.outliers accounts=%d mean=%.3f std=%.3f max_z=%.3f flagged=%d", s["accounts"], s["mean"], s["std"],
                s["max_z"], s["outliers"])
    for flag in ALL_FLAGS:
        logger.info("recon.flag %-30s %5d", flag, result.flag_counts[flag])
    logger.info("recon.kpi suppression_accuracy=%.2f%% partner_conflicts=%d", result.kpis["client_suppression_accuracy_pct"],
                result.kpis["partner_conflicts_resolved"])

    duration = time.perf_counter() - started
    meta = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "run_duration_seconds": round(duration, 2),
        "input_rows": {"engagement": len(engagement), "leads": len(leads), "suppression": len(suppression)},
    }
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir
    paths = write_all_reports(result, output_dir, meta=meta, docs_dir=DOCS_DIR)
    for name, path in paths.items():
        logger.info("report.write %-15s %s", name, path.relative_to(PROJECT_ROOT) if path.is_relative_to(PROJECT_ROOT) else path)
    logger.info("run.complete duration_seconds=%.2f", time.perf_counter() - started)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
