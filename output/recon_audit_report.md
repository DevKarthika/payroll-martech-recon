# Payroll Martech Reconciliation - Audit Report

_Run: 2026-12-03 22:10:26 UTC | Fuzzy company threshold: 85 | Spike z-threshold: 3.0 | Pipeline v1.0.0_

## Executive KPIs

| KPI | Value |
| --- | --- |
| Total events processed | 5,000 |
| Unique SMB accounts resolved | 2,282 |
| Buying-committee accounts (2+ contacts) | 816 |
| Client suppression accuracy | 95.57% of 1,220 email sends |
| Partner conflicts resolved (CPA precedence) | 128 |
| NumPy spike outliers flagged | 15 accounts |
| Duplicate net-new leads | 201 |
| Clean reconciled records | 75.36% |

## Discrepancy Breakdown

| Recon flag | Records | Share | Rule |
| --- | --- | --- | --- |
| SUPPRESSION_COMPLIANCE_BREACH | 18 | 0.4% | email_send to a GLOBAL_UNSUBSCRIBE / DO_NOT_CONTACT account |
| ACTIVE_CLIENT_LEAKAGE | 36 | 0.7% | Acquisition email_send to an ACTIVE_PAYROLL_CLIENT |
| BOT_OR_SPIKE_ANOMALY | 512 | 10.2% | Account touchpoints with z-score > 3.0 (NumPy) |
| PARTNER_ATTRIBUTION_CONFLICT | 254 | 5.1% | CPA partner lead + paid lead within 7 days (CPA wins) |
| DUPLICATE_ACCOUNT_BLOAT | 201 | 4.0% | Extra contact from an existing account counted as net-new |
| CAMPAIGN_TAXONOMY_DRIFT | 275 | 5.5% | Missing/invalid utm_segment or malformed utm_campaign |
| CLEAN_RECONCILED | 3768 | 75.4% | Passed every check |

_A record can carry more than one flag, so the flag counts can add up to more than the record total._

## Identity Resolution

| Match tier | Records |
| --- | --- |
| Tier 1 - exact email | 32 |
| Tier 1 - corporate domain | 10 |
| Tier 1 - E.164 phone | 15 |
| Tier 2 - fuzzy company + ZIP (auto) | 32 |
| Tier 2 - manual review | 194 |
| No reference match (prospect) | 4717 |

**Match confidence percentiles (records with a same-ZIP or Tier 1 candidate):**

| P25 | P50 | P75 | P95 |
| --- | --- | --- | --- |
| 44.03 | 47.61 | 53.18 | 70.0 |

## Suppression Compliance - Top Findings

| finding | record_id | email | company_name | suppression_company_name | match_tier |
| --- | --- | --- | --- | --- | --- |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-000023 | sanderson@rajssalon.com | Raj's Salon Incorporated | Raj's Salon Inc. | TIER_1_EMAIL |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-000255 | timothy.martinez@chenveterinaryclinic.com | Chen Veterinary Clinic LLC | Chen Veterinary Clinic LLC | TIER_1_EMAIL |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-000313 | barbara.robinson@kimsmarketing.com | Kims Marketing, inc | Kim's Marketing LLC | TIER_1_EMAIL |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-000643 | mark@tonyslandscaping.com | Tony's Landscaping, Co | Tony's Landscaping | TIER_1_EMAIL |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-000929 | patricia.campbell@kimshvac.com | Kim's HVAC, Inc. | Kim's HVAC Incorporated | TIER_1_EMAIL |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-000946 | joshua.diaz@whitakerconsulting.com | Whitaker Consulting, LLC | Whitaker Consulting Group | TIER_1_EMAIL |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-000952 | carol.collins@summitroofing.com | Summit Roofing | Summit Roofing | TIER_1_EMAIL |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-000970 | gary.carter@libertyoptometry.com | Liberty Optometry | Liberty Optometry | TIER_1_EMAIL |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-000977 | etorres@redwooddaycare.com | REDWOOD DAYCARE | Redwood Daycare | TIER_1_EMAIL |
| SUPPRESSION_COMPLIANCE_BREACH | EVT-001217 | eric.hill@ortizsingharchitects.com | Ortiz & Singh Architects, Corp | Ortiz & Singh Architects | TIER_1_EMAIL |

Full list: `Suppress_Existing_Clients` tab (89 rows, incl. 35 existing clients re-entering via paid channels).

## CPA Partner Attribution Conflicts (first 10 of 128)

| company_name | cpa_partner_id | paid_channel | days_apart | attributed_channel |
| --- | --- | --- | --- | --- |
| Jada's Staffing | CPA-39068 | G2_Intent | 0.73 | CPA_Partner_Portal |
| Walker and Larsen Advisors | CPA-88228 | LinkedIn_Ads | 4.43 | CPA_Partner_Portal |
| Northstar Flooring Inc. | CPA-46514 | LinkedIn_Ads | 4.8 | CPA_Partner_Portal |
| Quinn Chiropractic Inc. | CPA-40538 | G2_Intent | 5.79 | CPA_Partner_Portal |
| Thompson & Quinn Accounting LLC DBA TQA Solutions | CPA-17513 | LinkedIn_Ads | 2.84 | CPA_Partner_Portal |
| Hughes Veterinary Clinic Group | CPA-76506 | G2_Intent | 2.18 | CPA_Partner_Portal |
| LOPEZ & ABBOTT ARCHITECTS | CPA-40538 | G2_Intent | 3.66 | CPA_Partner_Portal |
| Fischer Bakery Incorporated | CPA-39068 | G2_Intent | 2.73 | CPA_Partner_Portal |
| Keller Pharmacy llc | CPA-22794 | G2_Intent | 4.25 | CPA_Partner_Portal |
| Mendez Electric DBA ME Services | CPA-88479 | G2_Intent | 1.14 | CPA_Partner_Portal |

## Channel Attribution After Conflict Resolution

| channel | raw_leads | attributed_leads | net_new_accounts | delta |
| --- | --- | --- | --- | --- |
| LinkedIn_Ads | 998 | 937 | 837 | -61 |
| G2_Intent | 751 | 684 | 615 | -67 |
| CPA_Partner_Portal | 751 | 879 | 717 | 128 |

## Engagement Spike Outliers (z > 3.0)

Mean touchpoints per account: **2.161**, std: **3.849**.

| unified_account_id | touchpoints | z_score |
| --- | --- | --- |
| UA-46E92564AA | 40 | 9.831 |
| UA-7B7D3CEA8D | 40 | 9.831 |
| UA-70429D5BEB | 39 | 9.571 |
| UA-798408AA3C | 39 | 9.571 |
| UA-02FA61D919 | 38 | 9.311 |
| UA-DE869B104D | 36 | 8.791 |
| UA-5BE50546B9 | 35 | 8.532 |
| UA-C93AD0B078 | 34 | 8.272 |
| UA-DB1E1531E8 | 34 | 8.272 |
| UA-827B9FE274 | 33 | 8.012 |
| UA-D71DEE28EC | 32 | 7.752 |
| UA-79D1D4F760 | 30 | 7.233 |
| UA-03848B9E57 | 29 | 6.973 |
| UA-F6D1D7C550 | 28 | 6.713 |
| UA-2621D303E8 | 25 | 5.934 |

---
_Generated by `run_recon.py`. Workbook: `payroll_recon_audit.xlsx`. Dashboard payload: `docs/data/dashboard_data.json`._
