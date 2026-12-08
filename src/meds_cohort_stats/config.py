"""Extraction configuration and the disclosure-control thresholds it encodes."""

from __future__ import annotations

import dataclasses
from typing import Any

#: Bump when the meaning of an emitted field changes.
STATS_SCHEMA_VERSION = 1

#: Key of the rollup that replaces cells dropped for being below a floor.
SUPPRESSED = "<suppressed>"

#: Key for label subjects that have no row in ``metadata/subject_splits.parquet``.
UNASSIGNED = "<unassigned>"

#: Key for subjects with no mapped demographic code, or with codes for conflicting categories.
OTHER = "<other>"


@dataclasses.dataclass(frozen=True)
class ExtractConfig:
    """Controls how aggressively extraction suppresses and rounds.

    Every floor counts *distinct subjects*, never samples: a subject can contribute many prediction
    samples, so a cell of 25 samples can be two people.

    Args:
        min_cell_size: A keyed cell (a split, later a year or an age bin) backed by fewer subjects
            than this is dropped into a ``<suppressed>`` rollup. A single count outside a table (a
            quality counter, the number of null labels) between 1 and this is withheld as well.
        min_outcome_cell_size: Positive counts and prevalence are reported for a cell only when at
            least this many subjects have a positive sample *and* at least this many have a
            negative one. This also withholds 0% and 100% prevalence, which would reveal every
            member's label. ``0`` turns the rule off: every cell then reports its outcome, one-sided
            or not. That is for open data only.
        min_numeric_cell_size: A quantile is reported only when at least this many observations lie
            beyond it on each side; a distribution with fewer observations is suppressed.
        min_cohort_size: A cohort with fewer subjects than this is not summarized at all.
        round_counts: Every count is rounded to the nearest multiple of this, and prevalence is
            computed from the rounded counts, so related cohorts cannot be subtracted to isolate a
            few subjects. ``1`` turns rounding off.
        quantiles: The quantiles to attempt; each is still subject to ``min_numeric_cell_size``.

    Examples:
        >>> ExtractConfig().to_dict()
        {'min_cell_size': 20, 'min_outcome_cell_size': 20, 'min_numeric_cell_size': 20,
         'min_cohort_size': 20, 'round_counts': 5, 'quantiles': [0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99]}

        Configs are frozen, so nothing downstream can weaken a threshold in flight:

        >>> ExtractConfig().min_cell_size = 1
        Traceback (most recent call last):
            ...
        dataclasses.FrozenInstanceError: cannot assign to field 'min_cell_size'

        Only the outcome floor can be turned off, with ``0``; even a floor of 1 withholds an outcome
        that is all negative or all positive:

        >>> ExtractConfig(min_outcome_cell_size=0).min_outcome_cell_size
        0
        >>> ExtractConfig(min_outcome_cell_size=-1)
        Traceback (most recent call last):
            ...
        ValueError: min_outcome_cell_size must be an integer >= 0, got -1

        The other thresholds are meaningless below one and are rejected:

        >>> ExtractConfig(round_counts=0)
        Traceback (most recent call last):
            ...
        ValueError: round_counts must be an integer >= 1, got 0
        >>> ExtractConfig(quantiles=(0.5, 1.0))
        Traceback (most recent call last):
            ...
        ValueError: quantiles must lie strictly between 0 and 1, got 1.0
    """

    min_cell_size: int = 20
    min_outcome_cell_size: int = 20
    min_numeric_cell_size: int = 20
    min_cohort_size: int = 20
    round_counts: int = 5
    quantiles: tuple[float, ...] = (0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99)

    def __post_init__(self):
        """Validates the thresholds and normalizes the quantile list."""
        for name in (
            "min_cell_size",
            "min_outcome_cell_size",
            "min_numeric_cell_size",
            "min_cohort_size",
            "round_counts",
        ):
            value = getattr(self, name)
            lowest = 0 if name == "min_outcome_cell_size" else 1
            if not isinstance(value, int) or isinstance(value, bool) or value < lowest:
                raise ValueError(f"{name} must be an integer >= {lowest}, got {value!r}")
        for q in self.quantiles:
            if not 0 < q < 1:
                raise ValueError(f"quantiles must lie strictly between 0 and 1, got {q!r}")
        object.__setattr__(self, "quantiles", tuple(sorted(set(self.quantiles))))

    def to_dict(self) -> dict[str, Any]:
        """The config as plain JSON types, for embedding in the stats document."""
        out = dataclasses.asdict(self)
        out["quantiles"] = list(self.quantiles)
        return out
