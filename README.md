# payroll-martech-recon

**Reconciliation and data-quality pipeline for B2B payroll marketing operations.**
It takes marketing-automation execution logs, paid and CPA-partner lead captures, and the active-client / suppression list. It works out which records belong to the same small business, checks every send and lead against compliance and attribution rules, and publishes the results as an Excel audit workbook, a Markdown summary and an interactive dashboard on GitHub Pages.

> Built for a **Marketing Automation Specialist / Martech Engineer** role at a payroll company. Python 3.11+, `numpy`, `pandas`, `rapidfuzz`, `phonenumbers`, `openpyxl`, `pytest`. All data is synthetic (seed 42). No real companies or people appear in it.

---

## 🔴 Live interactive dashboard

The repository ships a static dashboard at [`docs/index.html`](docs/index.html). It reads the pipeline output from `docs/data/dashboard_data.json`, so reviewers can look at real results without installing anything.

**Turn it on (one time, about 1 minute):**

1. Open the repository on GitHub, then go to **Settings → Pages**.
2. Under **Build and deployment**, set **Source** to *Deploy from a branch*.
3. Set **Branch** to **`main`** and the folder to **`/docs`**, then click **Save**.
4. After about a minute the dashboard is live at `https://<your-github-username>.github.io/payroll-martech-recon/`.

You can also open `docs/index.html` straight from disk (`file://`). Every run of the pipeline embeds a snapshot of the data in the page, so it works without a web server. The header badge shows whether the page is reading the live JSON or the embedded snapshot.

What it shows: KPI scorecard · discrepancy breakdown · NumPy match-confidence histogram with P25/P50/P75/P95 · channel attribution before and after CPA precedence · top engagement spikes · an exception explorer with filter, search and pagination over 500 balanced exception rows.

---

## Business context

Payroll is sold to SMBs, where one business shows up in the marketing stack in many forms. The owner, the office manager, the HR lead and the outside CPA all interact separately. They use personal and work inboxes and type the company name however they like. If those records aren't reconciled, four expensive problems follow:

| Problem | Why it matters in payroll | What this repo does |
| --- | --- | --- |
| **Messy SMB identity** | `"Joe's Plumbing LLC"`, `"Joes Plumbing, Inc."`, `"Joe's Plumbing DBA JP Services"` and `owner@gmail.com` are one customer. | Normalizes names, phones and domains, then matches in two tiers: exact identifiers first, fuzzy name + ZIP second. Contacts are clustered into one `unified_account_id` per business. |
| **Active-client suppression hygiene** | Sending "switch your payroll provider" emails to current clients causes churn risk and support tickets. Emailing unsubscribed / do-not-contact records is a CAN-SPAM and brand risk. | Audits every `email_send` against `ACTIVE_PAYROLL_CLIENT`, `GLOBAL_UNSUBSCRIBE` and `DO_NOT_CONTACT` accounts at the **company** level, so a freemail address can't slip past. |
| **CPA partner vs paid attribution** | Accountants are the top referral channel for SMB payroll. Their partner payouts must not be lost to a LinkedIn or G2 click that happened the same week. | Detects CPA-portal + paid-channel leads for the same account within 7 days, gives the CPA partner precedence, and demotes the paid touch to an influence touch. |
| **Inflated funnel & bot traffic** | A 3-person buying committee counted as 3 net-new leads inflates CPL math. Click farms hitting a tax calculator distort campaign ROI. | Flags duplicate net-new leads per unified account, and finds touchpoint spikes with a vectorized NumPy z-score (`z > 3.0`). |
| **UTM taxonomy drift** | Bad `utm_segment` / `utm_campaign` values break segment-level reporting and budget allocation. | Validates segment values (`smb`, `mid_market`, `enterprise`) and the campaign naming convention `<yyyy>q<n>_<segment>_<theme>`. |

---

## Architecture

```mermaid
graph TD
    subgraph Ingestion
        A1[campaign_engagement_logs.csv<br/>email_send / tax_calc_download / demo_request]
        A2[partner_and_paid_leads.csv<br/>LinkedIn_Ads / G2_Intent / CPA_Partner_Portal]
        A3[active_client_and_suppression_list.csv<br/>ACTIVE / UNSUBSCRIBE / DNC]
    end

    A1 --> U[Unified record frame<br/>recon_engine.build_unified_frame]
    A2 --> U
    U --> S[Standardization<br/>normalize_company · normalize_phone E.164<br/>extract_corporate_domain · ZIP5]
    A3 --> R[Reference index<br/>email · domain · phone · ZIP to accounts]

    S --> T1{Tier 1 deterministic<br/>email, corporate domain, phone}
    R --> T1
    T1 -- no hit --> T2[Tier 2 fuzzy<br/>rapidfuzz token_sort_ratio<br/>same 5-digit ZIP only]
    T1 -- hit --> NP
    T2 --> NP[NumPy scoring<br/>feature_matrix · weights<br/>np.select into AUTO / REVIEW / NO_MATCH]
    NP --> G[Buying-committee grouping<br/>union-find to unified_account_id]
    G --> Z[NumPy z-score spike detection<br/>touchpoints per account]

    G --> RULES[Reconciliation rules]
    Z --> RULES
    RULES --> F1[ACTIVE_CLIENT_LEAKAGE]
    RULES --> F2[SUPPRESSION_COMPLIANCE_BREACH]
    RULES --> F3[PARTNER_ATTRIBUTION_CONFLICT]
    RULES --> F4[CAMPAIGN_TAXONOMY_DRIFT]
    RULES --> F5[DUPLICATE_ACCOUNT_BLOAT]
    RULES --> F6[BOT_OR_SPIKE_ANOMALY]
    RULES --> F7[CLEAN_RECONCILED]

    F1 & F2 & F3 & F4 & F5 & F6 & F7 --> OUT[audit_reporter]
    OUT --> X[output/payroll_recon_audit.xlsx<br/>5 formatted tabs]
    OUT --> M[output/recon_audit_report.md<br/>Slack / Jira ready]
    OUT --> J[docs/data/dashboard_data.json]
    J --> W[docs/index.html<br/>GitHub Pages dashboard]
```

### Repository layout

```text
payroll-martech-recon/
├── README.md
├── requirements.txt
├── run_recon.py                  # CLI entry point
├── docs/
│   ├── index.html                # GitHub Pages dashboard (Tailwind + Chart.js via CDN)
│   └── data/dashboard_data.json  # generated payload consumed by the dashboard
├── data/raw/                     # generated synthetic CSVs
├── output/                       # generated Excel + Markdown audit reports
├── src/
│   ├── generate_payroll_data.py  # deterministic synthetic data with injected anomalies
│   ├── b2b_matcher.py            # normalization, Tier 1/Tier 2 matching, account grouping
│   ├── numpy_analytics.py        # dot-product confidence scoring, percentiles, z-scores
│   ├── recon_engine.py           # discrepancy rules, attribution, KPIs
│   └── audit_reporter.py         # Excel, Markdown and GitHub Pages JSON outputs
└── tests/test_recon_pipeline.py  # pytest suite
```

---

## Quickstart

```bash
git clone https://github.com/DevKarthika/payroll-martech-recon.git
cd payroll-martech-recon
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python run_recon.py --company-threshold 85               # generates data/raw/*.csv automatically if missing
pytest                                                   # 26 tests
```

Other options:

```bash
python run_recon.py --generate-data          # force-regenerate the synthetic CSVs
python run_recon.py --company-threshold 90   # stricter Tier 2 auto-match (more goes to manual review)
python run_recon.py --output-dir reports     # write Excel/Markdown somewhere else
python run_recon.py --z-threshold 2.5 -v     # more sensitive spike detection, debug logs
```

To preview the dashboard locally with the live JSON: `python -m http.server -d docs 8000`, then open <http://localhost:8000>.

Example console output:

```text
2026-12-03T17:10:23 | INFO    | payroll_recon          | run.start company_threshold=85 z_threshold=3.0 output_dir=output
2026-12-03T17:10:24 | INFO    | payroll_recon          | data.load engagement_rows=2500 lead_rows=2500 suppression_rows=2500
2026-12-03T17:10:26 | INFO    | payroll_recon          | match.tier1 total=57 email=32 domain=10 phone=15
2026-12-03T17:10:26 | INFO    | payroll_recon          | match.tier2 auto=32 manual_review=194 unmatched=4717
2026-12-03T17:10:26 | INFO    | payroll_recon          | numpy.outliers accounts=1157 mean=2.161 std=3.849 max_z=9.831 flagged=15
2026-12-03T17:10:26 | INFO    | payroll_recon          | recon.flag ACTIVE_CLIENT_LEAKAGE             36
2026-12-03T17:10:26 | INFO    | payroll_recon          | recon.kpi suppression_accuracy=95.57% partner_conflicts=128
2026-12-03T17:10:26 | INFO    | payroll_recon          | run.complete duration_seconds=2.88
```

---

## How the matching works

**Standardization** (`src/b2b_matcher.py`)

* `normalize_company`: lowercases and spells `&` as `and`. It drops apostrophes and periods (so `L.L.C.` becomes `llc` and `Joe's` becomes `joes`), strips other punctuation, and removes legal suffixes (`llc, inc, incorporated, corp, corporation, ltd, co, dba, group, associates`). It cuts any `DBA …` trade-name clause so the legal name is what gets compared. `"Acme Payroll, LLC"` and `"ACME PAYROLL INC."` both become `acme payroll`.
* `normalize_phone`: E.164 (`+15127342290`) via `phonenumbers`. Returns `None` for junk such as `123`, `N/A` or `000-000-0000`.
* `extract_corporate_domain`: returns the email domain, or `None` for `gmail/yahoo/hotmail/outlook/aol/icloud`.

**Tier 1 (deterministic):** exact normalized email, then corporate domain, then E.164 phone against the reference list.

**Tier 2 (fuzzy account + geo):** used only when Tier 1 finds nothing. The record is compared with `rapidfuzz.fuzz.token_sort_ratio` against reference accounts **in the same 5-digit ZIP**. Blocking on ZIP keeps comparisons cheap and stops "Summit Dental" in Austin from matching "Summit Dental" in Boston.

**NumPy composite confidence** (`src/numpy_analytics.py`):

```python
feature_matrix = np.column_stack([company_similarity, zip_match*100, phone_match*100, domain_match*100])
scores = np.dot(feature_matrix, weights)            # default weights [0.75, 0.15, 0.05, 0.05]
band   = np.select([scores >= threshold, scores >= 70], ["AUTO_MATCH", "MANUAL_REVIEW"], "NO_MATCH")
```

An exact name in the same ZIP scores 90 (auto-match at threshold 85). A typo such as `"Fischer Pharmcy"` scores about 87. `"Joe's Plumbing Services"` against `"Joe's Plumbing"` lands at about 70 and goes to manual review instead of being merged automatically.

**Buying-committee grouping:** records, reference accounts and their identity keys (email, domain, phone, name+ZIP) are nodes in a union-find graph. Each connected component is one SMB. Its `unified_account_id` (`UA-xxxxxxxxxx`) is a SHA-1 of the component's smallest key, so IDs stay the same from run to run.

## Reconciliation rules (`src/recon_engine.py`)

| Flag | Rule |
| --- | --- |
| `ACTIVE_CLIENT_LEAKAGE` | `email_send` to a contact or company resolved to an `ACTIVE_PAYROLL_CLIENT` account |
| `SUPPRESSION_COMPLIANCE_BREACH` | `email_send` to a contact or company resolved to `GLOBAL_UNSUBSCRIBE` / `DO_NOT_CONTACT` |
| `PARTNER_ATTRIBUTION_CONFLICT` | Same unified account has a `CPA_Partner_Portal` lead with a valid `CPA-#####` id **and** a `LinkedIn_Ads` / `G2_Intent` lead within ±7 days. The CPA partner gets credit (`attributed_channel`, `attributed_cpa_partner_id`). |
| `CAMPAIGN_TAXONOMY_DRIFT` | `utm_segment` missing or not one of `smb / mid_market / enterprise`; `utm_campaign` missing or not `<yyyy>q<1-4>_<segment>_<theme>`; or the campaign's segment disagrees with `utm_segment` |
| `DUPLICATE_ACCOUNT_BLOAT` | 2nd and later leads for a unified account that would otherwise be counted as net-new |
| `BOT_OR_SPIKE_ANOMALY` | Engagement from an account whose touchpoint z-score is above 3.0 |
| `CLEAN_RECONCILED` | No flags |

A record can carry several flags (`recon_flags`). `primary_flag` is the most severe one.

## Outputs

| File | Contents |
| --- | --- |
| `output/payroll_recon_audit.xlsx` | `Executive_Scorecard`, `Suppress_Existing_Clients`, `Partner_Attribution_Conflicts`, `UTM_Taxonomy_Errors`, `Unified_Account_Map`, each with bold filled headers, frozen header row, auto-filter and auto-sized columns |
| `output/recon_audit_report.md` | Executive summary tables ready to paste into Slack, Jira or a GitHub issue |
| `docs/data/dashboard_data.json` | KPIs, flag counts, histogram bins and percentiles, channel attribution, spike accounts, 500 exception rows |

## Synthetic data and injected anomalies

`src/generate_payroll_data.py` builds 5,200 SMBs across 18 US metros (real area codes and ZIP prefixes), then writes about 2,500 rows per file with `random_seed=42`:

* suffix, punctuation, case and DBA name variants (`Joe's Plumbing LLC` / `Joes Plumbing, Inc.` / `Joe's Plumbing DBA JP Services`)
* freemail sign-ups by owners whose payroll account uses a corporate domain (tied back only by name + ZIP, or by phone)
* buying committees (Owner, HR Manager, CFO, Controller …) engaging in different campaigns
* 110 CPA-portal / paid-channel overlaps within 7 days, plus 30 decoys 15–60 days apart that must **not** be flagged
* about 8% malformed or missing UTMs, about 3% of `email_send` events aimed at active clients, and some sends to unsubscribed / DNC accounts
* 15 click-farm accounts with 25–40 rapid-fire downloads in a single campaign

## Tests

`pytest` covers company-name equivalence, freemail filtering, E.164 parsing, dot-product scoring accuracy and `np.select` banding, z-score outlier flagging, Tier 2 freemail→active-client linking in the same ZIP (and no link across ZIPs), Tier 1 precedence, deterministic committee grouping, leakage / breach / CPA-conflict / taxonomy rules, generator determinism, and an end-to-end run that checks the workbook tabs and the dashboard payload.

## Production notes

* Swapping the synthetic loaders for warehouse extracts (Marketo or Braze activity exports, LinkedIn / G2 lead syncs, a billing-system client list) only changes `load_raw`. The rest of the pipeline works on the same column contract.
* `--company-threshold` sets the trade-off between automation and precision. Records between 70 and the threshold are queued for review rather than merged.
* The scoring weights live in `numpy_analytics.DEFAULT_WEIGHTS` and can be tuned against a labeled sample.
