"""Small statistics helpers: correlations, regression and quantiles."""

from __future__ import annotations

import math
from typing import Any


def _rank_array(values: list[float]) -> list[float]:
    """Compute average ranks (1-based) for Spearman correlation."""
    n = len(values)
    indexed = sorted(enumerate(values), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def pearson_corr(xs: list[float], ys: list[float]) -> float | None:
    """Compute Pearson correlation coefficient for paired samples."""
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs)
    dy = sum((y - my) ** 2 for y in ys)
    denom = math.sqrt(dx * dy)
    if denom == 0:
        return None
    return round(num / denom, 4)


def spearman_corr(xs: list[float], ys: list[float]) -> float | None:
    """Compute Spearman rank correlation coefficient for paired samples."""
    if len(xs) < 3:
        return None
    return pearson_corr(_rank_array(xs), _rank_array(ys))


def paired_correlation(
    xs: list[float | None],
    ys: list[float | None],
    total_possible: int,
) -> dict[str, Any]:
    """Compute Pearson, Spearman, sample count, and coverage over non-null pairs."""
    pairs = [(float(x), float(y)) for x, y in zip(xs, ys) if x is not None and y is not None]
    n = len(pairs)
    px = [p[0] for p in pairs]
    py = [p[1] for p in pairs]
    coverage = round((n / total_possible) * 100.0, 1) if total_possible > 0 else 0.0
    return {
        "pearson": pearson_corr(px, py),
        "spearman": spearman_corr(px, py),
        "n": n,
        "coveragePct": coverage,
    }


def linear_regression(xs: list[float], ys: list[float]) -> dict[str, Any]:
    """Ordinary least squares y = slope * x + intercept with R^2 and RMSE."""
    n = len(xs)
    if n < 3:
        return {"n": n, "slope": None, "intercept": None, "r2": None, "rmse": None, "meanResidual": None}
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return {"n": n, "slope": None, "intercept": None, "r2": None, "rmse": None, "meanResidual": None}
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = my - slope * mx
    residuals = [y - (slope * x + intercept) for x, y in zip(xs, ys)]
    ss_res = sum(r ** 2 for r in residuals)
    ss_tot = sum((y - my) ** 2 for y in ys)
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else None
    rmse = math.sqrt(ss_res / n)
    return {
        "n": n,
        "slope": round(slope, 4),
        "intercept": round(intercept, 4),
        "r2": round(r2, 4) if r2 is not None else None,
        "rmse": round(rmse, 4),
        "meanResidual": round(sum(residuals) / n, 4),
    }


def _quantiles(values: list[float]) -> dict[str, float | None]:
    """Compute min, Q1, median, Q3, max, and IQR for sorted numeric samples."""
    if not values:
        return {"min": None, "q1": None, "median": None, "q3": None, "max": None, "iqr": None}
    s = sorted(values)
    n = len(s)

    def _pct(p: float) -> float:
        idx = p * (n - 1)
        lo = int(math.floor(idx))
        hi = int(math.ceil(idx))
        if lo == hi:
            return s[lo]
        return s[lo] + (s[hi] - s[lo]) * (idx - lo)

    q1 = _pct(0.25)
    med = _pct(0.50)
    q3 = _pct(0.75)
    return {
        "min": round(s[0], 3),
        "q1": round(q1, 3),
        "median": round(med, 3),
        "q3": round(q3, 3),
        "max": round(s[-1], 3),
        "iqr": round(q3 - q1, 3),
    }
