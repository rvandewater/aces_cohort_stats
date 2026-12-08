"""Disclosure-control primitives: every number in the output passes through one of these.

The moment-rounding and quantile-gating rules follow the privacy contract of ``meds_summary_stats``
(https://github.com/Medical-Event-Data-Standard/meds_summary_stats, MIT). The outcome floor, count
rounding, and secondary suppression are additions for the cohort setting.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from .config import SUPPRESSED, ExtractConfig

if TYPE_CHECKING:
    from collections.abc import Mapping

    import polars as pl


def round_count(n: int, base: int) -> int:
    """Rounds a count to the nearest multiple of ``base`` (halves round up).

    Examples:
        >>> round_count(1279, 5), round_count(132, 5), round_count(132, 1)
        (1280, 130, 132)
        >>> round_count(2, 5), round_count(3, 5)
        (0, 5)
    """
    if base <= 1:
        return int(n)
    return int(base * math.floor(n / base + 0.5))


def round_sig(value: float | None, sig_digits: int = 6) -> float | None:
    """Rounds to a number of significant digits, so floats are stable across platforms.

    Examples:
        >>> round_sig(49.93333333333), round_sig(0.000123456789), round_sig(0.0), round_sig(None)
        (49.9333, 0.000123457, 0.0, None)
    """
    if value is None or value == 0 or not math.isfinite(value):
        return value
    return round(value, sig_digits - 1 - math.floor(math.log10(abs(value))))


def round_moments(mean: float | None, std: float | None, n: int) -> tuple[float | None, float | None]:
    """Rounds a mean and standard deviation so a single member cannot be differenced out.

    Two full-precision means over cohorts that differ by one member give that member's value back:
    ``x = n_after * mean_after - n_before * mean_before``. So both moments are rounded to the
    smallest power of ten that is at least ``std / n``. Multiplied back up by ``n`` that step is at
    least one standard deviation, and it is far below the standard error ``std / sqrt(n)``.

    Examples:
        >>> round_moments(49.93, 18.7, 600)
        (49.9, 18.7)
        >>> round_moments(40.19, 10.6, 3)
        (40.0, 10.0)

        With no spread to scale by, the mean's own magnitude is used:

        >>> round_moments(42.4, 0.0, 10)
        (40.0, 0.0)
        >>> round_moments(None, None, 0)
        (None, None)
    """
    if mean is None or n <= 0:
        return None, None
    spread = std if std else max(abs(mean), 1.0)
    exponent = math.ceil(math.log10(spread / n))
    step = 10.0**exponent

    def _round(value: float | None) -> float | None:
        if value is None:
            return None
        rounded = round(value / step) * step
        return round(rounded, -exponent) if exponent < 0 else float(rounded)

    return _round(mean), _round(std)


def reportable_quantiles(n: int, floor: int, quantiles: tuple[float, ...]) -> tuple[float, ...]:
    """The quantiles that have at least ``floor`` observations beyond them on each side.

    Near the tail of a small sample a quantile sits on, or interpolates with, a single extreme
    value. With a floor of 20 the median needs 41 observations and the quartiles 81.

    Examples:
        >>> reportable_quantiles(40, 20, (0.25, 0.5, 0.75))
        ()
        >>> reportable_quantiles(41, 20, (0.25, 0.5, 0.75))
        (0.5,)
        >>> reportable_quantiles(81, 20, (0.25, 0.5, 0.75))
        (0.25, 0.5, 0.75)
        >>> reportable_quantiles(401, 20, (0.01, 0.05, 0.95, 0.99))
        (0.05, 0.95)
    """
    return tuple(q for q in quantiles if min(q, 1 - q) * (n - 1) >= floor - 1e-9)


def distribution(values: pl.Series, cfg: ExtractConfig, n_subjects: int | None = None) -> dict[str, Any]:
    """Summarizes a numeric series as rounded moments and gated quantiles. Never a min or a max.

    Args:
        values: One value per unit. Nulls are ignored.
        cfg: The extraction config.
        n_subjects: The number of distinct subjects behind ``values``, when a subject can contribute
            more than one value. Gating then uses the smaller of the two counts.

    Examples:
        >>> import polars as pl
        >>> cfg = ExtractConfig(round_counts=1)
        >>> distribution(pl.Series(range(1, 102)), cfg)
        {'n': 101, 'mean': 51.0, 'std': 29.0, 'quantiles': {'p25': 26.0, 'p50': 51.0, 'p75': 76.0}}

        The same 101 values from only 50 subjects support the median but not the quartiles:

        >>> distribution(pl.Series(range(1, 102)), cfg, n_subjects=50)["quantiles"]
        {'p50': 51.0}

        Below the floor nothing is reported, not even the count:

        >>> distribution(pl.Series(range(19)), cfg)
        {'suppressed': True}
    """
    values = values.drop_nulls()
    n = values.len()
    effective = n if n_subjects is None else min(n, n_subjects)
    if effective < cfg.min_numeric_cell_size:
        return {"suppressed": True}
    mean, std = round_moments(values.mean(), values.std(), effective)
    return {
        "n": round_count(n, cfg.round_counts),
        "mean": mean,
        "std": std,
        "quantiles": {
            f"p{round(q * 100)}": round_sig(values.quantile(q, interpolation="linear"))
            for q in reportable_quantiles(effective, cfg.min_numeric_cell_size, cfg.quantiles)
        },
    }


def with_secondary(hidden: set[str], sizes: Mapping[str, tuple[int, ...]], floor: int) -> set[str]:
    """Grows ``hidden`` until what it conceals cannot be recovered from the published totals.

    The totals of a partition are published, so subtracting the visible cells gives the pooled
    size of the hidden ones. That pool is safe only when it spans at least two cells and every
    component of its summed ``sizes`` reaches ``floor``; until then the smallest visible cell is
    hidden as well.

    Args:
        hidden: Keys already hidden for being too small.
        sizes: For every key of the partition, the subject counts the floor applies to.
        floor: The minimum each pooled component must reach.

    Examples:
        >>> sizes = {"held_out": (8,), "train": (400,), "tuning": (90,)}
        >>> sorted(with_secondary({"held_out"}, sizes, 20))
        ['held_out', 'tuning']

        Two hidden cells are still not enough when together they are tiny:

        >>> sizes = {"0-17": (3,), "90+": (4,), "80-89": (30,), "40-49": (500,)}
        >>> sorted(with_secondary({"0-17", "90+"}, sizes, 20))
        ['0-17', '80-89', '90+']

        Nothing hidden means nothing to protect, and a lone cell has no companion to take:

        >>> sorted(with_secondary(set(), sizes, 20)), sorted(with_secondary({"only"}, {"only": (5,)}, 20))
        ([], ['only'])
    """
    hidden = set(hidden)
    if not hidden:
        return hidden
    visible = sorted((k for k in sizes if k not in hidden), key=lambda k: (min(sizes[k]), k))

    def _safe() -> bool:
        pooled = [sum(component) for component in zip(*(sizes[k] for k in hidden), strict=True)]
        return len(hidden) > 1 and min(pooled) >= floor

    while visible and not _safe():
        hidden.add(visible.pop(0))
    return hidden


def small_counts(values: Mapping[str, int], cfg: ExtractConfig) -> dict[str, Any]:
    """Renders single counts that stand outside any table, withholding the small ones.

    A count from 1 to ``min_cell_size - 1`` is a handful of people (e.g. "3 samples have no birth
    date"), so it is replaced by its name in a ``<suppressed>`` list. Zero is reported: it describes
    nobody. The others are rounded like every count.

    Examples:
        >>> counts = {"n_duplicate_samples": 0, "n_samples_without_birth": 3, "n_null": 240}
        >>> small_counts(counts, ExtractConfig())
        {'n_duplicate_samples': 0, 'n_null': 240, '<suppressed>': ['n_samples_without_birth']}
        >>> small_counts({"n_samples_without_birth": 3}, ExtractConfig(min_cell_size=1, round_counts=1))
        {'n_samples_without_birth': 3}
    """
    out: dict[str, Any] = {}
    hidden = []
    for name, value in values.items():
        if 0 < value < cfg.min_cell_size:
            hidden.append(name)
        else:
            out[name] = round_count(value, cfg.round_counts)
    if hidden:
        out[SUPPRESSED] = sorted(hidden)
    return out


def outcome_cell(raw: Mapping[str, int], cfg: ExtractConfig, hide_outcome: bool = False) -> dict[str, Any]:
    """Renders one cell's raw counts: volume always, the outcome only above the outcome floor.

    Args:
        raw: ``n_samples``, ``n_subjects``, ``n_positive``, ``n_negative``,
            ``n_subjects_with_positive`` and ``n_subjects_with_negative``.
        cfg: The extraction config.
        hide_outcome: Withhold the outcome regardless (secondary suppression).

    Examples:
        >>> raw = {"n_samples": 194, "n_subjects": 90, "n_positive": 39, "n_negative": 155,
        ...        "n_subjects_with_positive": 35, "n_subjects_with_negative": 80}
        >>> outcome_cell(raw, ExtractConfig(round_counts=1))
        {'n_samples': 194, 'n_subjects': 90, 'n_positive': 39, 'prevalence': 0.201}

        Rounded counts, and a prevalence that is their ratio, so it gives nothing extra back:

        >>> outcome_cell(raw, ExtractConfig())
        {'n_samples': 195, 'n_subjects': 90, 'n_positive': 40, 'prevalence': 0.2051}

        Too few subjects on either side of the outcome, and the outcome is withheld:

        >>> outcome_cell(raw, ExtractConfig(min_outcome_cell_size=40))
        {'n_samples': 195, 'n_subjects': 90, 'outcome_suppressed': True}
    """
    out: dict[str, Any] = {
        "n_samples": round_count(raw["n_samples"], cfg.round_counts),
        "n_subjects": round_count(raw["n_subjects"], cfg.round_counts),
    }
    if hide_outcome or not outcome_reportable(raw, cfg):
        out["outcome_suppressed"] = True
        return out
    n_positive = round_count(raw["n_positive"], cfg.round_counts)
    n_labeled = n_positive + round_count(raw["n_negative"], cfg.round_counts)
    out["n_positive"] = n_positive
    out["prevalence"] = round(n_positive / n_labeled, 4) if n_labeled else None
    return out


def outcome_reportable(raw: Mapping[str, int], cfg: ExtractConfig) -> bool:
    """Whether enough subjects stand on both sides of the outcome to report it.

    Examples:
        >>> cfg = ExtractConfig()
        >>> outcome_reportable({"n_subjects_with_positive": 20, "n_subjects_with_negative": 300}, cfg)
        True
        >>> outcome_reportable({"n_subjects_with_positive": 19, "n_subjects_with_negative": 300}, cfg)
        False
        >>> outcome_reportable({"n_subjects_with_positive": 40, "n_subjects_with_negative": 0}, cfg)
        False

        A one-sided outcome is withheld even at a floor of 1. Only a floor of 0 reports it:

        >>> one_sided = {"n_subjects_with_positive": 0, "n_subjects_with_negative": 2}
        >>> outcome_reportable(one_sided, ExtractConfig(min_outcome_cell_size=1))
        False
        >>> outcome_reportable(one_sided, ExtractConfig(min_outcome_cell_size=0))
        True
    """
    return min(raw["n_subjects_with_positive"], raw["n_subjects_with_negative"]) >= cfg.min_outcome_cell_size


def keyed_outcome_cells(cells: Mapping[str, Mapping[str, int]], cfg: ExtractConfig) -> dict[str, Any]:
    """Renders a partition of the cohort (one raw cell per key), suppressing small cells.

    Cells under ``min_cell_size`` subjects are dropped and replaced by a ``<suppressed>`` rollup
    that says only how many were dropped. Both kinds of suppression take further cells with them
    (see ``with_secondary``) until the published totals no longer give the hidden ones back.

    Examples:
        >>> def raw(subjects, positive):
        ...     return {"n_samples": subjects, "n_subjects": subjects, "n_positive": positive,
        ...             "n_negative": subjects - positive, "n_subjects_with_positive": positive,
        ...             "n_subjects_with_negative": subjects - positive}
        >>> cfg = ExtractConfig(round_counts=1)
        >>> keyed_outcome_cells({"train": raw(400, 80), "tuning": raw(90, 24)}, cfg)
        {'train': {'n_samples': 400, 'n_subjects': 400, 'n_positive': 80, 'prevalence': 0.2},
         'tuning': {'n_samples': 90, 'n_subjects': 90, 'n_positive': 24, 'prevalence': 0.2667}}

        One split with too few positives hides its outcome, and the next-smallest goes with it:

        >>> out = keyed_outcome_cells(
        ...     {"train": raw(400, 80), "tuning": raw(90, 24), "held_out": raw(90, 6)}, cfg)
        >>> {k: v.get("outcome_suppressed", False) for k, v in out.items()}
        {'held_out': True, 'train': False, 'tuning': True}

        One split with too few subjects is dropped by name, again with a companion:

        >>> out = keyed_outcome_cells(
        ...     {"train": raw(400, 80), "tuning": raw(90, 24), "held_out": raw(8, 1)}, cfg)
        >>> out["<suppressed>"], sorted(out)
        ({'n_keys': 2}, ['<suppressed>', 'train'])

        With every floor off (``min_cell_size=1``, ``min_outcome_cell_size=0``) each cell is reported
        as it is, a prevalence of 0 included:

        >>> off = ExtractConfig(min_cell_size=1, min_outcome_cell_size=0, round_counts=1)
        >>> keyed_outcome_cells({"train": raw(400, 40), "held_out": raw(2, 0)}, off)
        {'held_out': {'n_samples': 2, 'n_subjects': 2, 'n_positive': 0, 'prevalence': 0.0},
         'train': {'n_samples': 400, 'n_subjects': 400, 'n_positive': 40, 'prevalence': 0.1}}
    """
    dropped = {k for k, raw in cells.items() if raw["n_subjects"] < cfg.min_cell_size}
    dropped = with_secondary(
        dropped, {k: (raw["n_subjects"],) for k, raw in cells.items()}, cfg.min_cell_size
    )

    # A dropped cell hides its outcome too, so both kinds count toward what the totals give back.
    unknown = dropped | {k for k, raw in cells.items() if not outcome_reportable(raw, cfg)}
    unknown = with_secondary(
        unknown,
        {k: (raw["n_subjects_with_positive"], raw["n_subjects_with_negative"]) for k, raw in cells.items()},
        cfg.min_outcome_cell_size,
    )

    out: dict[str, Any] = {
        k: outcome_cell(cells[k], cfg, hide_outcome=k in unknown) for k in sorted(cells) if k not in dropped
    }
    if dropped:
        out[SUPPRESSED] = {"n_keys": len(dropped)}
    return out
