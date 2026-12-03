"""B2B SMB entity standardization, multi-tier identity matching and buying-committee grouping.

Pipeline position: raw CSV rows -> standardized keys -> Tier 1 / Tier 2 match against the
active-client & suppression reference -> deterministic ``unified_account_id`` clusters.

Matching tiers
--------------
* Tier 1 (deterministic): exact normalized email, corporate (non-freemail) domain, or E.164 phone.
* Tier 2 (fuzzy account + geo): ``rapidfuzz.fuzz.token_sort_ratio`` on the normalized company
  name, compared only against reference accounts that share the record's 5-digit ZIP code.
  Raw signals are turned into a composite confidence by :mod:`src.numpy_analytics`.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src.numpy_analytics import compute_weighted_match_scores

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------------------
# Optional-dependency shims.
# rapidfuzz and phonenumbers are declared in requirements.txt and are always used when
# installed. The fallbacks below are exact/conservative re-implementations so the pipeline
# still runs in locked-down environments where packages cannot be installed.
# --------------------------------------------------------------------------------------
try:  # pragma: no cover - exercised implicitly depending on the environment
    from rapidfuzz import fuzz as _rf_fuzz

    def token_sort_ratio(a: str, b: str) -> float:
        """Order-insensitive similarity (0-100) via ``rapidfuzz.fuzz.token_sort_ratio``."""
        return float(_rf_fuzz.token_sort_ratio(a or "", b or ""))

    FUZZY_BACKEND = "rapidfuzz"
except ImportError:  # pragma: no cover

    def _lcs_length(a: str, b: str) -> int:
        """Bit-parallel longest-common-subsequence length (Hyyrö 2004)."""
        if not a or not b:
            return 0
        masks: dict[str, int] = {}
        for i, ch in enumerate(a):
            masks[ch] = masks.get(ch, 0) | (1 << i)
        full = (1 << len(a)) - 1
        v = full
        for ch in b:
            u = v & masks.get(ch, 0)
            v = ((v + u) | (v - u)) & full
        return len(a) - bin(v).count("1")

    def token_sort_ratio(a: str, b: str) -> float:
        """Exact re-implementation of rapidfuzz's token_sort_ratio (normalized Indel similarity)."""
        sa = " ".join(sorted((a or "").split()))
        sb = " ".join(sorted((b or "").split()))
        total = len(sa) + len(sb)
        if total == 0:
            return 100.0
        return 100.0 * 2 * _lcs_length(sa, sb) / total

    FUZZY_BACKEND = "builtin-indel"

try:  # pragma: no cover
    import phonenumbers as _phonenumbers

    PHONE_BACKEND = "phonenumbers"
except ImportError:  # pragma: no cover
    _phonenumbers = None
    PHONE_BACKEND = "builtin-nanp"


FREEMAIL_DOMAINS: frozenset[str] = frozenset(
    {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com"}
)

LEGAL_SUFFIXES: frozenset[str] = frozenset(
    {"llc", "inc", "incorporated", "corp", "corporation", "ltd", "co", "dba", "group", "associates"}
)

_DBA_PATTERN = re.compile(r"\b(?:d\s*/\s*b\s*/\s*a|d\.b\.a\.?|dba|doing business as)\b.*$", re.IGNORECASE)
_EMAIL_PATTERN = re.compile(r"^[a-z0-9._%+\-]+@([a-z0-9\-]+\.)+[a-z]{2,}$")
_ZIP_PATTERN = re.compile(r"^\d{5}")
_NANP_PATTERN = re.compile(r"^1?([2-9]\d{2})([2-9]\d{2})(\d{4})$")


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, float) and np.isnan(value)) or str(value).strip() == ""


# --------------------------------------------------------------------------------------
# Standardization functions
# --------------------------------------------------------------------------------------
def normalize_company(name: str) -> str:
    """Canonical company key: lowercase, no punctuation, no legal-entity suffixes.

    A ``DBA`` clause ("Joe's Plumbing DBA JP Services") is cut at the DBA marker so the legal
    name is what gets compared; ``&`` is spelled out as ``and`` so "Smith & Co" and
    "Smith and Co." agree.

    >>> normalize_company("Acme Payroll, LLC") == normalize_company("ACME PAYROLL INC.")
    True
    """
    if _is_blank(name):
        return ""
    text = str(name).lower().strip()
    text = _DBA_PATTERN.sub("", text)
    text = text.replace("&", " and ")
    text = re.sub(r"['’`.]", "", text)  # drop apostrophes/periods without splitting words (l.l.c. -> llc)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    tokens = [tok for tok in text.split() if tok not in LEGAL_SUFFIXES]
    while tokens and tokens[-1] in {"and", "the"}:
        tokens.pop()
    while tokens and tokens[0] == "the":
        tokens.pop(0)
    return " ".join(tokens)


def normalize_phone(phone: str, region: str = "US") -> str | None:
    """Format a phone number to E.164 (``+1XXXXXXXXXX``); ``None`` when invalid or blank."""
    if _is_blank(phone):
        return None
    raw = str(phone).strip()
    if _phonenumbers is not None:
        try:
            parsed = _phonenumbers.parse(raw, region)
        except _phonenumbers.NumberParseException:
            return None
        if not _phonenumbers.is_valid_number(parsed):
            return None
        return _phonenumbers.format_number(parsed, _phonenumbers.PhoneNumberFormat.E164)
    digits = re.sub(r"\D", "", raw)
    match = _NANP_PATTERN.match(digits)
    if not match:
        return None
    area, exchange, _ = match.groups()
    if area[1:] == "11" or exchange[1:] == "11" or exchange == "555":
        return None
    return "+1" + "".join(match.groups())


def normalize_email(email: str) -> str | None:
    """Lowercase/trim an email address; ``None`` when it is not syntactically valid."""
    if _is_blank(email):
        return None
    value = str(email).strip().lower()
    return value if _EMAIL_PATTERN.match(value) else None


def extract_corporate_domain(email: str) -> str | None:
    """Return the email's domain, or ``None`` for freemail providers / invalid addresses."""
    normalized = normalize_email(email)
    if normalized is None:
        return None
    domain = normalized.rsplit("@", 1)[1]
    return None if domain in FREEMAIL_DOMAINS else domain


def normalize_zip(zip_code: str) -> str | None:
    """Return the 5-digit ZIP prefix (zero-padded if Excel stripped leading zeros)."""
    if _is_blank(zip_code):
        return None
    value = str(zip_code).strip()
    if value.isdigit() and len(value) < 5:
        value = value.zfill(5)
    match = _ZIP_PATTERN.match(value)
    return match.group(0) if match else None


def _map_clean(series: pd.Series, func) -> pd.Series:
    """Apply ``func`` element-wise and keep missing results as ``None`` (never NaN).

    NaN is truthy and ``nan in dict`` can succeed by identity, so letting NaN leak into the
    identity keys would silently glue unrelated records together.
    """
    values = [func(v) for v in series.tolist()]
    return pd.Series([v if isinstance(v, str) and v else None for v in values], index=series.index, dtype=object)


def standardize_records(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``norm_email``, ``corp_domain``, ``norm_phone``, ``norm_company`` and ``zip5`` columns."""
    out = df.copy()
    out["norm_email"] = _map_clean(out["email"], normalize_email)
    out["corp_domain"] = _map_clean(out["email"], extract_corporate_domain)
    out["norm_phone"] = _map_clean(out["phone"], normalize_phone)
    out["norm_company"] = _map_clean(out["company_name"], normalize_company)
    out["zip5"] = _map_clean(out["zip_code"], normalize_zip)
    return out


def standardize_reference(suppression: pd.DataFrame) -> pd.DataFrame:
    """Standardize the active-client / suppression list used as the matching reference."""
    ref = suppression.copy()
    ref["norm_email"] = _map_clean(ref["contact_email"], normalize_email)
    domain_from_column = _map_clean(
        ref["primary_domain"],
        lambda d: None if _is_blank(d) or str(d).strip().lower() in FREEMAIL_DOMAINS else str(d).strip().lower(),
    )
    domain_from_email = _map_clean(ref["contact_email"], extract_corporate_domain)
    ref["corp_domain"] = [a or b for a, b in zip(domain_from_column, domain_from_email)]
    ref["norm_phone"] = _map_clean(ref["phone"], normalize_phone)
    ref["norm_company"] = _map_clean(ref["company_name"], normalize_company)
    ref["zip5"] = _map_clean(ref["zip_code"], normalize_zip)
    return ref


# --------------------------------------------------------------------------------------
# Multi-tier entity resolution
# --------------------------------------------------------------------------------------
@dataclass
class ReferenceIndex:
    """Lookup structures over the reference (suppression) accounts."""

    by_email: dict[str, str]
    by_domain: dict[str, str]
    by_phone: dict[str, str]
    by_zip: dict[str, list[tuple[str, str]]]
    company_by_account: dict[str, str]
    zip_by_account: dict[str, str | None]
    phone_by_account: dict[str, str | None]
    domain_by_account: dict[str, str | None]

    @classmethod
    def build(cls, ref: pd.DataFrame) -> "ReferenceIndex":
        def first_wins(keys: pd.Series) -> dict[str, str]:
            mapping: dict[str, str] = {}
            for key, account in zip(keys, ref["account_id"]):
                if key and key not in mapping:
                    mapping[key] = account
            return mapping

        by_zip: dict[str, list[tuple[str, str]]] = {}
        for account, zip5, company in zip(ref["account_id"], ref["zip5"], ref["norm_company"]):
            if zip5 and company:
                by_zip.setdefault(zip5, []).append((account, company))
        return cls(
            by_email=first_wins(ref["norm_email"]),
            by_domain=first_wins(ref["corp_domain"]),
            by_phone=first_wins(ref["norm_phone"]),
            by_zip=by_zip,
            company_by_account=dict(zip(ref["account_id"], ref["norm_company"])),
            zip_by_account=dict(zip(ref["account_id"], ref["zip5"])),
            phone_by_account=dict(zip(ref["account_id"], ref["norm_phone"])),
            domain_by_account=dict(zip(ref["account_id"], ref["corp_domain"])),
        )


@dataclass
class MatchSummary:
    """Counts reported by the CLI logger and the audit outputs."""

    tier1_email: int = 0
    tier1_domain: int = 0
    tier1_phone: int = 0
    tier2_auto: int = 0
    tier2_manual_review: int = 0
    unmatched: int = 0
    fuzzy_backend: str = FUZZY_BACKEND
    phone_backend: str = PHONE_BACKEND
    scored_confidences: np.ndarray = field(default_factory=lambda: np.array([], dtype=float))

    @property
    def tier1_total(self) -> int:
        return self.tier1_email + self.tier1_domain + self.tier1_phone


def match_records(
    records: pd.DataFrame, index: ReferenceIndex, company_threshold: int = 85
) -> tuple[pd.DataFrame, MatchSummary]:
    """Run Tier 1 then Tier 2 matching for every standardized record.

    Adds ``match_tier``, ``matched_account_id``, ``review_account_id``, ``company_similarity``,
    ``match_confidence`` and ``match_band`` columns. Tier 2 accepts a candidate only when the
    NumPy composite confidence lands in ``AUTO_MATCH``; ``MANUAL_REVIEW`` candidates are kept in
    ``review_account_id`` for a human queue and are *not* treated as a match.
    """
    n = len(records)
    tiers = np.full(n, "UNMATCHED", dtype=object)
    candidate = np.full(n, None, dtype=object)
    similarity = np.full(n, np.nan)

    emails = records["norm_email"].to_numpy(dtype=object)
    domains = records["corp_domain"].to_numpy(dtype=object)
    phones = records["norm_phone"].to_numpy(dtype=object)
    companies = records["norm_company"].to_numpy(dtype=object)
    zips = records["zip5"].to_numpy(dtype=object)

    for i in range(n):
        account = None
        if emails[i] and emails[i] in index.by_email:
            account, tiers[i] = index.by_email[emails[i]], "TIER_1_EMAIL"
        elif domains[i] and domains[i] in index.by_domain:
            account, tiers[i] = index.by_domain[domains[i]], "TIER_1_DOMAIN"
        elif phones[i] and phones[i] in index.by_phone:
            account, tiers[i] = index.by_phone[phones[i]], "TIER_1_PHONE"
        if account is not None:
            candidate[i] = account
            similarity[i] = token_sort_ratio(companies[i] or "", index.company_by_account[account])
            continue
        # Tier 2: fuzzy company name, blocked on the same 5-digit ZIP.
        pool = index.by_zip.get(zips[i]) if zips[i] else None
        if not pool or not companies[i]:
            continue
        best_account, best_score = None, -1.0
        for ref_account, ref_company in pool:
            score = token_sort_ratio(companies[i], ref_company)
            if score > best_score:
                best_account, best_score = ref_account, score
        candidate[i] = best_account
        similarity[i] = best_score
        tiers[i] = "TIER_2_CANDIDATE"

    has_candidate = np.array([c is not None for c in candidate], dtype=bool)
    zip_match = np.array(
        [bool(c) and zips[i] is not None and index.zip_by_account.get(c) == zips[i] for i, c in enumerate(candidate)],
        dtype=float,
    )
    phone_match = np.array(
        [bool(c) and phones[i] is not None and index.phone_by_account.get(c) == phones[i] for i, c in enumerate(candidate)],
        dtype=float,
    )
    domain_match = np.array(
        [bool(c) and domains[i] is not None and index.domain_by_account.get(c) == domains[i] for i, c in enumerate(candidate)],
        dtype=float,
    )

    confidence = np.full(n, np.nan)
    band = np.full(n, None, dtype=object)
    if has_candidate.any():
        result = compute_weighted_match_scores(
            company_similarity=similarity[has_candidate],
            zip_exact_match=zip_match[has_candidate],
            phone_match=phone_match[has_candidate],
            domain_match=domain_match[has_candidate],
            company_threshold=company_threshold,
        )
        confidence[has_candidate] = result.scores
        band[has_candidate] = result.classifications

    is_tier1 = np.char.startswith(tiers.astype(str), "TIER_1")
    band[is_tier1] = "AUTO_MATCH"  # deterministic identifiers are authoritative

    is_tier2 = tiers == "TIER_2_CANDIDATE"
    matched = np.where(is_tier1 | (is_tier2 & (band == "AUTO_MATCH")), candidate, None)
    review = np.where(is_tier2 & (band == "MANUAL_REVIEW"), candidate, None)
    tiers = np.where(is_tier2 & (band == "AUTO_MATCH"), "TIER_2_FUZZY", tiers)
    tiers = np.where(is_tier2 & (band == "MANUAL_REVIEW"), "TIER_2_REVIEW", tiers)
    tiers = np.where(is_tier2 & (band == "NO_MATCH"), "UNMATCHED", tiers)

    out = records.copy()
    out["match_tier"] = tiers
    out["matched_account_id"] = matched
    out["review_account_id"] = review
    out["company_similarity"] = np.round(similarity, 2)
    out["match_confidence"] = np.round(confidence, 2)
    out["match_band"] = np.where(has_candidate, band, "NO_CANDIDATE")

    summary = MatchSummary(
        tier1_email=int((tiers == "TIER_1_EMAIL").sum()),
        tier1_domain=int((tiers == "TIER_1_DOMAIN").sum()),
        tier1_phone=int((tiers == "TIER_1_PHONE").sum()),
        tier2_auto=int((tiers == "TIER_2_FUZZY").sum()),
        tier2_manual_review=int((tiers == "TIER_2_REVIEW").sum()),
        unmatched=int((tiers == "UNMATCHED").sum()),
        scored_confidences=confidence[has_candidate],
    )
    return out, summary


# --------------------------------------------------------------------------------------
# Buying-committee grouping (union-find over shared identity keys)
# --------------------------------------------------------------------------------------
class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, node: str) -> str:
        self.parent.setdefault(node, node)
        root = node
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[node] != root:
            self.parent[node], node = root, self.parent[node]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def _identity_keys(email, domain, phone, company, zip5) -> list[str]:
    email, domain, phone, company, zip5 = (v if isinstance(v, str) and v else None for v in (email, domain, phone, company, zip5))
    keys = []
    if email:
        keys.append(f"email:{email}")
    if domain:
        keys.append(f"domain:{domain}")
    if phone:
        keys.append(f"phone:{phone}")
    if company and zip5:
        keys.append(f"namezip:{company}|{zip5}")
    return keys


def assign_unified_accounts(matched: pd.DataFrame, ref: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, str]]:
    """Cluster contacts into SMB accounts and assign a deterministic ``unified_account_id``.

    Records, reference accounts and their identity keys (email, corporate domain, E.164 phone,
    normalized-company+ZIP) become nodes of a union-find graph; resolved Tier 1/Tier 2 matches add
    an edge to the reference account. Each connected component is one SMB buying committee. The ID
    is a SHA-1 of the component's smallest identity key, so it is stable across runs.

    Returns the records with ``unified_account_id`` and a map ``account_id -> unified_account_id``.
    """
    uf = _UnionFind()
    for row in ref.itertuples(index=False):
        node = f"acct:{row.account_id}"
        uf.find(node)
        for key in _identity_keys(row.norm_email, row.corp_domain, row.norm_phone, row.norm_company, row.zip5):
            uf.union(node, key)

    record_nodes: list[str] = []
    for row in matched.itertuples(index=False):
        node = f"rec:{row.record_source}:{row.record_id}"
        record_nodes.append(node)
        uf.find(node)
        for key in _identity_keys(row.norm_email, row.corp_domain, row.norm_phone, row.norm_company, row.zip5):
            uf.union(node, key)
        if isinstance(row.matched_account_id, str) and row.matched_account_id:
            uf.union(node, f"acct:{row.matched_account_id}")

    component_label: dict[str, str] = {}
    for node in sorted(uf.parent):
        if node.startswith("rec:"):
            continue
        root = uf.find(node)
        if root not in component_label:  # sorted iteration => smallest identity key wins
            digest = hashlib.sha1(node.encode("utf-8")).hexdigest()[:10].upper()
            component_label[root] = f"UA-{digest}"

    def label_for(node: str) -> str:
        root = uf.find(node)
        if root not in component_label:  # record with no usable identity keys: its own singleton
            component_label[root] = "UA-" + hashlib.sha1(node.encode("utf-8")).hexdigest()[:10].upper()
        return component_label[root]

    out = matched.copy()
    out["unified_account_id"] = [label_for(node) for node in record_nodes]
    account_to_unified = {acct: label_for(f"acct:{acct}") for acct in ref["account_id"]}
    return out, account_to_unified


def resolve_entities(
    records: pd.DataFrame, suppression: pd.DataFrame, company_threshold: int = 85
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, str], MatchSummary]:
    """End-to-end: standardize -> Tier 1/Tier 2 match -> unified account clustering."""
    standardized = standardize_records(records)
    ref = standardize_reference(suppression)
    index = ReferenceIndex.build(ref)
    matched, summary = match_records(standardized, index, company_threshold=company_threshold)
    unified, account_map = assign_unified_accounts(matched, ref)
    logger.debug("Entity resolution complete using %s / %s", summary.fuzzy_backend, summary.phone_backend)
    return unified, ref, account_map, summary
