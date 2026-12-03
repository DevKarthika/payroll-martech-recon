"""Vectorized NumPy analytics: composite match confidence and engagement-spike detection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np
import pandas as pd

#: Feature order used by :func:`compute_weighted_match_scores`.
FEATURE_NAMES: tuple[str, ...] = ("company_similarity", "zip_exact_match", "phone_match", "domain_match")

#: Default signal weights (sum to 1.0). Company-name similarity dominates; geo agreement is the
#: main corroborating signal for freemail sign-ups that carry no phone or corporate domain.
DEFAULT_WEIGHTS: np.ndarray = np.array([0.75, 0.15, 0.05, 0.05], dtype=float)

MANUAL_REVIEW_FLOOR: float = 70.0
BAND_AUTO, BAND_REVIEW, BAND_NONE = "AUTO_MATCH", "MANUAL_REVIEW", "NO_MATCH"
SPIKE_FLAG = "BOT_OR_SPIKE_ANOMALY"


@dataclass(frozen=True)
class MatchScoreResult:
    """Output of :func:`compute_weighted_match_scores`."""

    feature_matrix: np.ndarray  # shape (n, 4), every signal on a 0-100 scale
    weights: np.ndarray  # shape (4,)
    scores: np.ndarray  # shape (n,), composite confidence 0-100
    classifications: np.ndarray  # shape (n,), AUTO_MATCH / MANUAL_REVIEW / NO_MATCH


def compute_weighted_match_scores(
    company_similarity: Sequence[float] | np.ndarray,
    zip_exact_match: Sequence[float] | np.ndarray,
    phone_match: Sequence[float] | np.ndarray,
    domain_match: Sequence[float] | np.ndarray,
    company_threshold: float = 85,
    weights: Sequence[float] | np.ndarray | None = None,
) -> MatchScoreResult:
    """Composite confidence via a matrix dot product, then banding with ``np.select``.

    ``company_similarity`` is on a 0-100 scale (rapidfuzz output); the three binary signals are
    0/1 (or booleans) and are scaled to 0/100 so every column of the feature matrix shares one
    scale. ``scores = feature_matrix @ weights``; bands are

    * ``AUTO_MATCH``     score >= ``company_threshold``
    * ``MANUAL_REVIEW``  70 <= score < ``company_threshold``
    * ``NO_MATCH``       score < 70
    """
    similarity = np.nan_to_num(np.asarray(company_similarity, dtype=float), nan=0.0)
    binary = [np.asarray(signal, dtype=float) for signal in (zip_exact_match, phone_match, domain_match)]
    lengths = {similarity.shape[0], *(b.shape[0] for b in binary)}
    if len(lengths) != 1:
        raise ValueError(f"All signal vectors must have the same length, got {sorted(lengths)}")

    w = DEFAULT_WEIGHTS if weights is None else np.asarray(weights, dtype=float)
    if w.shape != (len(FEATURE_NAMES),) or np.any(w < 0) or w.sum() <= 0:
        raise ValueError("weights must be 4 non-negative numbers with a positive sum")
    w = w / w.sum()

    feature_matrix = np.column_stack([np.clip(similarity, 0, 100), *(np.clip(b, 0, 1) * 100.0 for b in binary)])
    scores = np.round(np.clip(np.dot(feature_matrix, w), 0.0, 100.0), 2)
    classifications = np.select(
        [scores >= company_threshold, scores >= MANUAL_REVIEW_FLOOR],
        [BAND_AUTO, BAND_REVIEW],
        default=BAND_NONE,
    )
    return MatchScoreResult(feature_matrix=feature_matrix, weights=w, scores=scores, classifications=classifications)


def score_percentiles(scores: Sequence[float] | np.ndarray, q: Sequence[float] = (25, 50, 75, 95)) -> dict[str, float]:
    """``np.percentile`` summary (P25/P50/P75/P95 by default), ignoring NaNs."""
    values = np.asarray(scores, dtype=float)
    values = values[~np.isnan(values)]
    if values.size == 0:
        return {f"p{int(p)}": 0.0 for p in q}
    return {f"p{int(p)}": round(float(v), 2) for p, v in zip(q, np.percentile(values, q))}


def score_histogram(scores: Sequence[float] | np.ndarray, bin_width: int = 5) -> dict[str, list]:
    """Fixed 0-100 histogram of confidence scores for the dashboard and audit report."""
    values = np.asarray(scores, dtype=float)
    values = values[~np.isnan(values)]
    edges = np.arange(0, 100 + bin_width, bin_width, dtype=float)
    counts, _ = np.histogram(values, bins=edges)
    labels = [f"{int(lo)}-{int(hi)}" for lo, hi in zip(edges[:-1], edges[1:])]
    return {"labels": labels, "edges": edges.tolist(), "counts": counts.astype(int).tolist()}


def detect_engagement_outliers_zscore(
    events: pd.DataFrame | pd.Series | Sequence[str],
    account_col: str = "unified_account_id",
    z_threshold: float = 3.0,
) -> tuple[pd.DataFrame, dict[str, float]]:
    """Flag accounts whose touchpoint volume is a statistical outlier.

    Touchpoints are counted per account into a NumPy vector, then
    ``z = (counts - np.mean(counts)) / np.std(counts)`` is computed in one vectorized step.
    Accounts with ``z > z_threshold`` are flagged ``BOT_OR_SPIKE_ANOMALY``.

    Returns ``(per_account_frame, stats)`` where the frame is sorted by z-score descending.
    """
    if isinstance(events, pd.DataFrame):
        ids = events[account_col].to_numpy(dtype=object)
    else:
        ids = np.asarray(list(events), dtype=object)
    ids = ids[pd.notna(ids)]
    if ids.size == 0:
        empty = pd.DataFrame(columns=[account_col, "touchpoints", "z_score", "is_outlier", "anomaly_flag"])
        return empty, {"accounts": 0, "mean": 0.0, "std": 0.0, "threshold": z_threshold, "outliers": 0, "max_z": 0.0}

    accounts, counts = np.unique(ids.astype(str), return_counts=True)
    counts = counts.astype(float)
    mean, std = float(np.mean(counts)), float(np.std(counts))
    z_scores = (counts - mean) / std if std > 0 else np.zeros_like(counts)
    is_outlier = z_scores > z_threshold

    frame = pd.DataFrame(
        {
            account_col: accounts,
            "touchpoints": counts.astype(int),
            "z_score": np.round(z_scores, 3),
            "is_outlier": is_outlier,
            "anomaly_flag": np.where(is_outlier, SPIKE_FLAG, ""),
        }
    ).sort_values(["z_score", account_col], ascending=[False, True], ignore_index=True)
    stats = {
        "accounts": int(accounts.size),
        "mean": round(mean, 3),
        "std": round(std, 3),
        "threshold": float(z_threshold),
        "outliers": int(is_outlier.sum()),
        "max_z": round(float(z_scores.max()), 3),
        "min_outlier_touchpoints": int(counts[is_outlier].min()) if is_outlier.any() else 0,
    }
    return frame, stats
